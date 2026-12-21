"""Desktop notifications with graceful fallbacks.

Order of attempts:
1. ``plyer`` (cross-platform, if installed and working),
2. the OS's own command (``osascript`` on macOS, ``notify-send`` on Linux,
   a PowerShell balloon on Windows),
3. the in-app alert callback, which the GUI always receives as well.
"""

from __future__ import annotations

import platform
import shutil
import subprocess
import threading
import time
from typing import Callable, Dict, Optional

APP_NAME = "Website Blocker"


def _applescript_quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _ps_quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


class Notifier:
    def __init__(self, in_app: Optional[Callable[[str, str], None]] = None,
                 use_desktop: bool = True, cooldown_seconds: float = 60.0):
        self.in_app = in_app
        self.use_desktop = use_desktop
        self.cooldown_seconds = cooldown_seconds
        self._last_sent: Dict[str, float] = {}
        self._lock = threading.Lock()
        self.last_backend: Optional[str] = None

    def notify(self, title: str, message: str, key: Optional[str] = None) -> bool:
        """Show a notification. ``key`` rate-limits repeats (browsers retry a
        blocked site many times a second). Returns False if suppressed."""
        if key is not None:
            with self._lock:
                now = time.monotonic()
                last = self._last_sent.get(key)
                if last is not None and now - last < self.cooldown_seconds:
                    return False
                self._last_sent[key] = now
        if self.use_desktop:
            self.last_backend = self._send_desktop(title, message)
        if self.in_app is not None:
            self.in_app(title, message)
        return True

    # ------------------------------------------------------------------
    def _send_desktop(self, title: str, message: str) -> Optional[str]:
        if self._try_plyer(title, message):
            return "plyer"
        if self._try_native(title, message):
            return "native"
        return None

    @staticmethod
    def _try_plyer(title: str, message: str) -> bool:
        if platform.system() == "Darwin":
            # plyer's macOS backend needs pyobjus, which is rarely installed;
            # osascript is built in, so prefer it there.
            return False
        try:
            from plyer import notification  # type: ignore

            notification.notify(title=title, message=message, app_name=APP_NAME, timeout=8)
            return True
        except Exception:  # plyer raises many backend-specific errors
            return False

    @staticmethod
    def _try_native(title: str, message: str) -> bool:
        system = platform.system()
        if system == "Darwin" and shutil.which("osascript"):
            script = (
                f"display notification {_applescript_quote(message)} "
                f"with title {_applescript_quote(title)}"
            )
            cmd = ["osascript", "-e", script]
        elif system == "Linux" and shutil.which("notify-send"):
            cmd = ["notify-send", "--app-name", APP_NAME, title, message]
        elif system == "Windows":
            script = (
                "Add-Type -AssemblyName System.Windows.Forms;"
                "$n=New-Object System.Windows.Forms.NotifyIcon;"
                "$n.Icon=[System.Drawing.SystemIcons]::Information;$n.Visible=$true;"
                f"$n.ShowBalloonTip(8000,{_ps_quote(title)},{_ps_quote(message)},'Info');"
                "Start-Sleep -Seconds 9;$n.Dispose()"
            )
            cmd = ["powershell", "-NoProfile", "-Command", script]
        else:
            return False
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except OSError:
            return False
