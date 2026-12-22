"""Entry point: ``python -m blocker [--demo]``."""

from __future__ import annotations

import argparse
import atexit
import queue
import signal
import sys
from pathlib import Path

from .config import ConfigStore
from .controller import Controller
from .hosts import HostsManager, default_hosts_path
from .notifier import Notifier
from .proxy import FilterProxy, ProxyBackend
from .system_proxy import SystemProxy, SystemProxyError
from .visit_monitor import VisitMonitor

DEMO_DIR = Path.cwd() / "demo_data"
HOSTS_LIVE_PORTS = [(80, "http"), (443, "tls")]
HOSTS_DEMO_PORTS = [(18080, "http"), (18443, "tls")]


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="website-blocker",
                                description="Block distracting websites. Paste a URL or domain in the window.")
    p.add_argument("--demo", action="store_true",
                   help="do not change system proxy settings; only run the local blocker")
    p.add_argument("--hosts", type=Path, nargs="?", const=default_hosts_path(),
                   help="block by editing a hosts file instead of using the local proxy "
                        "(needs admin rights for the system hosts file)")
    p.add_argument("--config", type=Path, help="path of the settings JSON file")
    p.add_argument("--no-monitor", action="store_true",
                   help="do not listen for visits to blocked sites")
    p.add_argument("--no-desktop-notifications", action="store_true",
                   help="only show alerts inside the app")
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    try:
        import tkinter as tk
        from tkinter import messagebox
    except ImportError:
        print("Tkinter is not available. Install python3-tk (Linux) or use the "
              "python.org installer (macOS/Windows).", file=sys.stderr)
        return 1

    if tk.TkVersion < 8.6:
        print("This Python is using Apple's old Tk 8.5, which cannot draw the "
              "Website Blocker window on modern macOS.\n"
              "Run the app with the project virtual environment:\n"
              "  source .venv/bin/activate\n"
              "  python -m blocker", file=sys.stderr)
        return 1

    demo = args.demo
    use_hosts = args.hosts is not None
    root = tk.Tk()
    root.title("Online Website Blocker")
    # Keep the window on screen. Withdrawing it before the widgets exist
    # leaves a blank window on macOS system Tk 8.5.

    alerts: "queue.Queue" = queue.Queue()
    notifier = Notifier(use_desktop=not args.no_desktop_notifications)
    notifier.in_app = lambda title, msg: alerts.put(
        ("alert", (title, msg, notifier.use_desktop is False or notifier.last_backend is None)))

    monitor = None
    proxy = None
    system_proxy = None
    visit_text = "Visit alerts off"

    if use_hosts:
        hosts_path = args.hosts
        if not demo and hosts_path == default_hosts_path() and not HostsManager(hosts_path).can_write():
            messagebox.showerror(
                "Admin rights needed",
                f"Editing {hosts_path} needs administrator rights.\n\n"
                "Start the app without --hosts to block sites with no password.")
            root.destroy()
            return 2
        if demo:
            DEMO_DIR.mkdir(exist_ok=True)
            if not hosts_path.exists():
                hosts_path.write_text("127.0.0.1 localhost\n::1 localhost\n", encoding="utf-8")
        config_path = args.config or (DEMO_DIR / "config.json" if demo
                                      else Path.home() / ".website_blocker" / "config.json")
        backend = HostsManager(hosts_path, flush_dns=not demo)
        controller = Controller(ConfigStore(config_path), backend, notifier)
        if not args.no_monitor:
            ports = HOSTS_DEMO_PORTS if demo or not backend.can_write() else HOSTS_LIVE_PORTS
            monitor = VisitMonitor(ports,
                                   is_blocked=controller.match_blocked,
                                   on_visit=lambda d: alerts.put(("visit", d)))
            monitor.start()
            bound = sorted({p for _, p, _ in monitor.bound})
            visit_text = (f"Visit alerts on port(s) {', '.join(map(str, bound))}" if bound
                          else "Visit alerts unavailable (ports in use or no permission)")
        mode_text = (f"HOSTS MODE - writing {hosts_path}")
    else:
        config_path = args.config or (DEMO_DIR / "config.json" if demo
                                      else Path.home() / ".website_blocker" / "config.json")
        if demo:
            DEMO_DIR.mkdir(exist_ok=True)

        proxy = FilterProxy(
            is_blocked=lambda host: None,
            on_visit=lambda d: alerts.put(("visit", d)),
        )
        proxy.start()

        def refresh_system_proxy():
            if system_proxy is not None:
                system_proxy.refresh(proxy.pac_url())

        backend = ProxyBackend(proxy, on_change=refresh_system_proxy if not demo else None)
        controller = Controller(ConfigStore(config_path), backend, notifier)
        proxy.is_blocked = controller.match_blocked

        if not demo:
            system_proxy = SystemProxy()
            try:
                system_proxy.recover_if_needed()
            except SystemProxyError:
                pass

        try:
            controller.sync()
        except Exception as exc:
            messagebox.showerror("Could not start blocking", str(exc))
            proxy.stop()
            root.destroy()
            return 2

        if not demo:
            try:
                system_proxy.enable(proxy.pac_url())
            except SystemProxyError as exc:
                messagebox.showerror(
                    "Could not turn on blocking",
                    "The app could not update this computer's proxy settings.\n\n"
                    f"{exc}")
                proxy.stop()
                root.destroy()
                return 2

            def _restore_proxy(*_args):
                try:
                    system_proxy.restore()
                except SystemProxyError:
                    pass

            def _stop_from_signal(*_args):
                _restore_proxy()
                try:
                    root.quit()
                except Exception:
                    pass
                sys.exit(0)

            atexit.register(_restore_proxy)
            for sig in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGHUP", None)):
                if sig is not None:
                    signal.signal(sig, _stop_from_signal)

        visit_text = f"Blocking through local proxy on 127.0.0.1:{proxy.port}"
        mode_text = ("DEMO MODE - system proxy unchanged" if demo
                     else "LIVE - paste a URL or domain to block it (no password)")

    from .gui import run  # imported late so --help works without a display

    try:
        run(controller, alerts, mode_text, visit_text, root=root)
    finally:
        if monitor:
            monitor.stop()
        if proxy:
            proxy.stop()
        if system_proxy:
            try:
                system_proxy.restore()
            except SystemProxyError:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
