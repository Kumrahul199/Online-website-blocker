"""Entry point: ``python -m blocker [--demo]``."""

from __future__ import annotations

import argparse
import queue
import sys
from pathlib import Path

from .config import ConfigStore
from .controller import Controller
from .hosts import HostsManager, default_hosts_path
from .notifier import Notifier
from .visit_monitor import VisitMonitor

DEMO_DIR = Path.cwd() / "demo_data"
DEMO_PORTS = [(18080, "http"), (18443, "tls")]
LIVE_PORTS = [(80, "http"), (443, "tls")]


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="website-blocker",
                                description="Block distracting websites via the hosts file.")
    p.add_argument("--demo", action="store_true",
                   help="dry run: use ./demo_data/hosts instead of the system hosts file "
                        "(no admin rights needed)")
    p.add_argument("--hosts", type=Path, help="path of the hosts file to manage")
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

    demo = args.demo
    root = tk.Tk()
    root.withdraw()

    hosts_path = args.hosts or (DEMO_DIR / "hosts" if demo else default_hosts_path())
    if not demo and not args.hosts:
        if not HostsManager(hosts_path).can_write():
            use_demo = messagebox.askyesno(
                "Admin rights needed",
                f"Website Blocker needs permission to edit {hosts_path}.\n\n"
                "macOS/Linux: run  sudo python3 -m blocker\n"
                "Windows: open the terminal with 'Run as administrator'.\n\n"
                "Start in demo mode instead? (uses a local test hosts file)")
            if not use_demo:
                root.destroy()
                return 2
            demo = True
            hosts_path = DEMO_DIR / "hosts"

    if demo:
        DEMO_DIR.mkdir(exist_ok=True)
        if not hosts_path.exists():
            hosts_path.write_text("127.0.0.1 localhost\n::1 localhost\n", encoding="utf-8")
    config_path = args.config or (DEMO_DIR / "config.json" if demo
                                  else Path.home() / ".website_blocker" / "config.json")

    alerts: "queue.Queue" = queue.Queue()
    notifier = Notifier(use_desktop=not args.no_desktop_notifications)
    notifier.in_app = lambda title, msg: alerts.put(
        ("alert", (title, msg, notifier.use_desktop is False or notifier.last_backend is None)))
    controller = Controller(ConfigStore(config_path),
                            HostsManager(hosts_path, flush_dns=not demo), notifier)

    visit_text = "Visit alerts off"
    monitor = None
    if not args.no_monitor:
        monitor = VisitMonitor(DEMO_PORTS if demo else LIVE_PORTS,
                               is_blocked=controller.match_blocked,
                               on_visit=lambda d: alerts.put(("visit", d)))
        monitor.start()
        ports = sorted({p for _, p, _ in monitor.bound})
        visit_text = (f"Visit alerts on port(s) {', '.join(map(str, ports))}" if ports
                      else "Visit alerts unavailable (ports in use or no permission)")

    mode_text = (f"DEMO MODE - writing {hosts_path}" if demo
                 else f"LIVE - managing {hosts_path}")
    from .gui import run  # imported late so --help works without a display

    root.deiconify()
    try:
        run(controller, alerts, mode_text, visit_text, root=root)
    finally:
        if monitor:
            monitor.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
