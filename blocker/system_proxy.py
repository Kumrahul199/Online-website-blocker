"""Turn the OS auto-proxy on and off without administrator rights.

On this Mac, ``networksetup`` can change the current user's proxy settings
with no password. Windows uses the per-user Internet Settings registry key.
Linux uses GNOME ``gsettings`` when it is available.

Previous settings are saved first and restored on exit, including after a
crash the next time the app starts.
"""

from __future__ import annotations

import json
import platform
import subprocess
from pathlib import Path
from typing import Callable, Dict, List, Optional

Runner = Callable[..., subprocess.CompletedProcess]


class SystemProxyError(RuntimeError):
    """The operating system proxy settings could not be changed."""


def default_state_path() -> Path:
    return Path.home() / ".website_blocker" / "system_proxy_backup.json"


class SystemProxy:
    def __init__(self, runner: Optional[Runner] = None,
                 state_path: Optional[Path] = None,
                 system: Optional[str] = None):
        self.runner = runner or subprocess.run
        self.state_path = Path(state_path) if state_path else default_state_path()
        self.system = system or platform.system()
        self._enabled_url: Optional[str] = None

    def recover_if_needed(self) -> None:
        """If a previous run left our PAC in place, put the old settings back."""
        if self.state_path.exists():
            self.restore()

    def enable(self, pac_url: str) -> None:
        if not self.state_path.exists():
            self._save_backup(self._snapshot())
        self._apply_pac(pac_url)
        self._enabled_url = pac_url

    def refresh(self, pac_url: str) -> None:
        if self._enabled_url is None:
            self.enable(pac_url)
            return
        if pac_url != self._enabled_url:
            self._apply_pac(pac_url)
            self._enabled_url = pac_url

    def restore(self) -> None:
        if not self.state_path.exists():
            self._enabled_url = None
            return
        try:
            snapshot = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SystemProxyError(f"Could not read proxy backup: {exc}") from exc
        self._restore_snapshot(snapshot)
        try:
            self.state_path.unlink()
        except OSError:
            pass
        self._enabled_url = None

    # ----- snapshots ---------------------------------------------------
    def _snapshot(self) -> dict:
        if self.system == "Darwin":
            return {"system": "Darwin", "services": self._darwin_snapshot()}
        if self.system == "Windows":
            return {"system": "Windows", "settings": self._windows_snapshot()}
        if self.system == "Linux":
            return {"system": "Linux", "settings": self._linux_snapshot()}
        raise SystemProxyError(f"Unsupported system: {self.system}")

    def _restore_snapshot(self, snapshot: dict) -> None:
        system = snapshot.get("system") or self.system
        if system == "Darwin":
            self._darwin_restore(snapshot.get("services") or {})
        elif system == "Windows":
            self._windows_restore(snapshot.get("settings") or {})
        elif system == "Linux":
            self._linux_restore(snapshot.get("settings") or {})
        else:
            raise SystemProxyError(f"Unsupported system: {system}")

    def _apply_pac(self, pac_url: str) -> None:
        if self.system == "Darwin":
            self._darwin_apply(pac_url)
        elif self.system == "Windows":
            self._windows_apply(pac_url)
        elif self.system == "Linux":
            self._linux_apply(pac_url)
        else:
            raise SystemProxyError(f"Unsupported system: {self.system}")

    def _save_backup(self, snapshot: dict) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(snapshot, indent=2) + "\n", encoding="utf-8")

    def _run(self, cmd: List[str]) -> subprocess.CompletedProcess:
        try:
            result = self.runner(cmd, check=False, capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError) as exc:
            raise SystemProxyError(f"Could not run {' '.join(cmd)}: {exc}") from exc
        if result.returncode != 0:
            err = (result.stderr or result.stdout or "").strip()
            raise SystemProxyError(err or f"{' '.join(cmd)} failed")
        return result

    # ----- macOS -------------------------------------------------------
    def _darwin_services(self) -> List[str]:
        result = self._run(["networksetup", "-listallnetworkservices"])
        services = []
        for line in result.stdout.splitlines():
            line = line.strip()
            if not line or line.startswith("An asterisk") or line.startswith("*"):
                continue
            services.append(line)
        return services

    def _darwin_snapshot(self) -> Dict[str, dict]:
        out = {}
        for service in self._darwin_services():
            out[service] = {
                "web": _parse_proxy_info(self._run(["networksetup", "-getwebproxy", service]).stdout),
                "secure": _parse_proxy_info(
                    self._run(["networksetup", "-getsecurewebproxy", service]).stdout),
                "auto": _parse_auto_info(
                    self._run(["networksetup", "-getautoproxyurl", service]).stdout),
            }
        return out

    def _darwin_apply(self, pac_url: str) -> None:
        for service in self._darwin_services():
            self._run(["networksetup", "-setwebproxystate", service, "off"])
            self._run(["networksetup", "-setsecurewebproxystate", service, "off"])
            self._run(["networksetup", "-setautoproxyurl", service, pac_url])
            self._run(["networksetup", "-setautoproxystate", service, "on"])

    def _darwin_restore(self, services: Dict[str, dict]) -> None:
        current = set(self._darwin_services())
        for service, saved in services.items():
            if service not in current:
                continue
            web = saved.get("web") or {}
            secure = saved.get("secure") or {}
            auto = saved.get("auto") or {}
            if web.get("server"):
                self._run(["networksetup", "-setwebproxy", service,
                           web["server"], str(web.get("port") or 0)])
            self._run(["networksetup", "-setwebproxystate", service,
                       "on" if web.get("enabled") else "off"])
            if secure.get("server"):
                self._run(["networksetup", "-setsecurewebproxy", service,
                           secure["server"], str(secure.get("port") or 0)])
            self._run(["networksetup", "-setsecurewebproxystate", service,
                       "on" if secure.get("enabled") else "off"])
            url = auto.get("url") or ""
            if url and url != "(null)":
                self._run(["networksetup", "-setautoproxyurl", service, url])
            else:
                try:
                    self._run(["networksetup", "-setautoproxyurl", service, "(null)"])
                except SystemProxyError:
                    pass
            self._run(["networksetup", "-setautoproxystate", service,
                       "on" if auto.get("enabled") else "off"])

    # ----- Windows -----------------------------------------------------
    def _windows_key(self, write: bool = False):
        import winreg
        access = winreg.KEY_READ | (winreg.KEY_SET_VALUE if write else 0)
        return winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
            0, access)

    def _windows_snapshot(self) -> dict:
        import winreg
        with self._windows_key() as key:
            def read(name, default=None):
                try:
                    value, _ = winreg.QueryValueEx(key, name)
                    return value
                except OSError:
                    return default
            return {
                "AutoConfigURL": read("AutoConfigURL", ""),
                "ProxyEnable": int(read("ProxyEnable", 0) or 0),
                "ProxyServer": read("ProxyServer", ""),
            }

    def _windows_apply(self, pac_url: str) -> None:
        import winreg
        with self._windows_key(write=True) as key:
            winreg.SetValueEx(key, "AutoConfigURL", 0, winreg.REG_SZ, pac_url)
            winreg.SetValueEx(key, "ProxyEnable", 0, winreg.REG_DWORD, 0)
        _windows_refresh()

    def _windows_restore(self, settings: dict) -> None:
        import winreg
        with self._windows_key(write=True) as key:
            winreg.SetValueEx(key, "AutoConfigURL", 0, winreg.REG_SZ,
                              str(settings.get("AutoConfigURL") or ""))
            winreg.SetValueEx(key, "ProxyEnable", 0, winreg.REG_DWORD,
                              int(settings.get("ProxyEnable") or 0))
            server = settings.get("ProxyServer")
            if server:
                winreg.SetValueEx(key, "ProxyServer", 0, winreg.REG_SZ, str(server))
        _windows_refresh()

    # ----- Linux -------------------------------------------------------
    def _linux_snapshot(self) -> dict:
        return {
            "mode": self._gsettings_get("mode"),
            "autoconfig-url": self._gsettings_get("autoconfig-url"),
        }

    def _linux_apply(self, pac_url: str) -> None:
        self._gsettings_set("autoconfig-url", pac_url)
        self._gsettings_set("mode", "auto")

    def _linux_restore(self, settings: dict) -> None:
        url = settings.get("autoconfig-url") or ""
        mode = settings.get("mode") or "none"
        if url:
            self._gsettings_set("autoconfig-url", url)
        self._gsettings_set("mode", mode)

    def _gsettings_get(self, key: str) -> str:
        result = self._run(["gsettings", "get", "org.gnome.system.proxy", key])
        return result.stdout.strip().strip("'")

    def _gsettings_set(self, key: str, value: str) -> None:
        self._run(["gsettings", "set", "org.gnome.system.proxy", key, value])


def _parse_proxy_info(text: str) -> dict:
    info = {"enabled": False, "server": "", "port": 0}
    for line in text.splitlines():
        key, _, value = line.partition(":")
        key, value = key.strip().lower(), value.strip()
        if key == "enabled":
            info["enabled"] = value.lower() == "yes"
        elif key == "server":
            info["server"] = value
        elif key == "port":
            try:
                info["port"] = int(value or 0)
            except ValueError:
                info["port"] = 0
    return info


def _parse_auto_info(text: str) -> dict:
    info = {"enabled": False, "url": ""}
    for line in text.splitlines():
        key, _, value = line.partition(":")
        key, value = key.strip().lower(), value.strip()
        if key == "enabled":
            info["enabled"] = value.lower() == "yes"
        elif key == "url":
            info["url"] = "" if value in ("", "(null)") else value
    return info


def _windows_refresh() -> None:
    try:
        import ctypes
        internet_set_option = ctypes.windll.Wininet.InternetSetOptionW
        internet_set_option(0, 39, 0, 0)  # INTERNET_OPTION_SETTINGS_CHANGED
        internet_set_option(0, 37, 0, 0)  # INTERNET_OPTION_REFRESH
    except Exception:
        pass
