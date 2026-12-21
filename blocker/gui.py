"""Tkinter user interface."""

from __future__ import annotations

import queue
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Optional

from .config import ConfigStore, InvalidDomainError, Schedule
from .controller import Controller
from .hosts import HostsPermissionError
from .scheduler import describe, remaining_minutes

TICK_MS = 15_000  # re-evaluate schedules and count allowance time
POLL_MS = 200  # drain alerts coming from background threads
DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


class RulesDialog(simpledialog.Dialog):
    """Edit the schedule and daily time limit of one site."""

    def __init__(self, parent, site):
        self.site = site
        self.result_rules = None
        super().__init__(parent, title=f"Rules for {site.domain}")

    def body(self, master):
        sched = self.site.schedule or Schedule()
        self.use_schedule = tk.BooleanVar(value=self.site.schedule is not None)
        self.start = tk.StringVar(value=sched.start)
        self.end = tk.StringVar(value=sched.end)
        self.days = [tk.BooleanVar(value=d in sched.days) for d in range(7)]
        self.use_limit = tk.BooleanVar(value=self.site.daily_limit_minutes is not None)
        self.limit = tk.StringVar(value=str(self.site.daily_limit_minutes or 30))

        box = ttk.LabelFrame(master, text="Schedule", padding=8)
        box.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        ttk.Checkbutton(box, text="Only block during these hours",
                        variable=self.use_schedule).grid(row=0, column=0, columnspan=7, sticky="w")
        ttk.Label(box, text="From").grid(row=1, column=0, sticky="w")
        ttk.Entry(box, textvariable=self.start, width=6).grid(row=1, column=1, sticky="w")
        ttk.Label(box, text="to").grid(row=1, column=2)
        ttk.Entry(box, textvariable=self.end, width=6).grid(row=1, column=3, sticky="w")
        ttk.Label(box, text="(24h HH:MM, overnight allowed)").grid(row=1, column=4, columnspan=3, sticky="w")
        for i, name in enumerate(DAY_NAMES):
            ttk.Checkbutton(box, text=name, variable=self.days[i]).grid(row=2, column=i, sticky="w")

        box2 = ttk.LabelFrame(master, text="Daily time limit", padding=8)
        box2.grid(row=1, column=0, sticky="ew")
        ttk.Checkbutton(box2, text="Allow this site for up to",
                        variable=self.use_limit).grid(row=0, column=0, sticky="w")
        ttk.Spinbox(box2, from_=1, to=1440, textvariable=self.limit, width=6).grid(row=0, column=1)
        ttk.Label(box2, text="minutes per day").grid(row=0, column=2, sticky="w")
        ttk.Label(box2, foreground="#666", wraplength=380, text=(
            "The site stays blocked until you press 'Start allowance'. Time counts "
            "while the allowance runs; when it is used up the site is blocked again "
            "and you get an alert.")).grid(row=1, column=0, columnspan=3, sticky="w", pady=(6, 0))
        return None

    def validate(self):
        try:
            schedule = None
            if self.use_schedule.get():
                schedule = Schedule(self.start.get().strip(), self.end.get().strip(),
                                    [d for d in range(7) if self.days[d].get()])
                schedule.validate()
            limit = None
            if self.use_limit.get():
                limit = int(self.limit.get())
                if not 1 <= limit <= 1440:
                    raise ValueError("Daily limit must be between 1 and 1440 minutes")
        except ValueError as exc:
            messagebox.showerror("Invalid rule", str(exc), parent=self)
            return False
        self.result_rules = (schedule, limit)
        return True


class BlockerApp:
    def __init__(self, root: tk.Tk, controller: Controller, alerts: "queue.Queue",
                 mode_text: str, visit_text: str):
        self.root = root
        self.c = controller
        self.alerts = alerts
        root.title("Online Website Blocker")
        root.geometry("860x600")
        root.minsize(720, 480)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._build(mode_text, visit_text)
        self.refresh()
        self.root.after(100, self.tick)
        self.root.after(POLL_MS, self.poll_alerts)

    # ----- layout ------------------------------------------------------
    def _build(self, mode_text: str, visit_text: str):
        style = ttk.Style(self.root)
        style.configure("Treeview", rowheight=24)
        outer = ttk.Frame(self.root, padding=10)
        outer.pack(fill="both", expand=True)

        top = ttk.Frame(outer)
        top.pack(fill="x")
        ttk.Label(top, text="Website:").pack(side="left")
        self.entry = ttk.Entry(top, width=32)
        self.entry.pack(side="left", padx=4)
        self.entry.bind("<Return>", lambda _e: self.add_site())
        ttk.Button(top, text="Add", command=self.add_site).pack(side="left")

        ttk.Label(top, text="   Preset:").pack(side="left")
        self.preset = tk.StringVar()
        self.preset_box = ttk.Combobox(top, textvariable=self.preset, state="readonly", width=18)
        self.preset_box.pack(side="left", padx=4)
        ttk.Button(top, text="Add preset", command=self.apply_preset).pack(side="left")

        self.enabled_var = tk.BooleanVar(value=self.c.settings.blocking_enabled)
        ttk.Checkbutton(top, text="Blocking enabled", variable=self.enabled_var,
                        command=self.toggle_blocking).pack(side="right")

        cols = ("site", "enabled", "schedule", "limit", "status")
        self.tree = ttk.Treeview(outer, columns=cols, show="headings", selectmode="extended")
        for col, title, width in [("site", "Website", 220), ("enabled", "On", 50),
                                  ("schedule", "Schedule", 200), ("limit", "Daily limit", 150),
                                  ("status", "Status", 160)]:
            self.tree.heading(col, text=title)
            self.tree.column(col, width=width, anchor="w")
        self.tree.pack(fill="both", expand=True, pady=8)
        self.tree.bind("<Double-1>", lambda _e: self.edit_rules())
        self.tree.bind("<Delete>", lambda _e: self.remove_selected())
        self.tree.bind("<BackSpace>", lambda _e: self.remove_selected())

        actions = ttk.Frame(outer)
        actions.pack(fill="x")
        for text, cmd in [("Remove", self.remove_selected), ("Enable / disable", self.toggle_selected),
                          ("Edit rules...", self.edit_rules), ("Start allowance", self.start_allowance),
                          ("End allowance", self.end_allowance)]:
            ttk.Button(actions, text=text, command=cmd).pack(side="left", padx=(0, 4))
        for text, cmd in [("Import...", self.import_list), ("Export...", self.export_list),
                          ("Save as preset...", self.save_preset)]:
            ttk.Button(actions, text=text, command=cmd).pack(side="right", padx=(4, 0))

        log_frame = ttk.LabelFrame(outer, text="Alerts", padding=4)
        log_frame.pack(fill="x", pady=(8, 0))
        self.log = tk.Listbox(log_frame, height=5, activestyle="none")
        self.log.pack(fill="x")

        self.status = tk.StringVar(value=f"{mode_text}  |  {visit_text}")
        ttk.Label(outer, textvariable=self.status, foreground="#555").pack(fill="x", pady=(6, 0))

    # ----- helpers -----------------------------------------------------
    def selected(self):
        return list(self.tree.selection())

    def log_alert(self, title: str, message: str):
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log.insert(0, f"[{stamp}] {title}: {message}")
        self.log.delete(200, "end")

    def refresh(self):
        presets = sorted(self.c.settings.all_presets())
        self.preset_box["values"] = presets
        if not self.preset.get() and presets:
            self.preset.set(presets[0])
        keep = set(self.selected())
        self.tree.delete(*self.tree.get_children())
        for site in self.c.settings.sites:
            used = self.c.used_today(site.domain)
            if site.daily_limit_minutes:
                left = remaining_minutes(site, used)
                limit = f"{used:.0f}/{site.daily_limit_minutes} min used"
            else:
                left, limit = None, "-"
            if site.domain in self.c.allowances:
                status = f"Allowed ({left:.0f} min left)"
            elif site.domain in self.c.blocked:
                status = "Blocked"
            elif not self.c.settings.blocking_enabled:
                status = "Paused"
            elif not site.enabled:
                status = "Disabled"
            else:
                status = "Outside schedule"
            self.tree.insert("", "end", iid=site.domain, values=(
                site.domain, "Yes" if site.enabled else "No", describe(site), limit, status))
        for iid in keep & set(self.tree.get_children()):
            self.tree.selection_add(iid)

    def sync(self):
        try:
            self.c.sync()
        except HostsPermissionError:
            self.permission_error()
        self.refresh()

    def permission_error(self):
        messagebox.showerror(
            "Admin rights needed",
            f"Website Blocker cannot write {self.c.hosts.path}.\n\n"
            "Run it with sudo (macOS/Linux) or 'Run as administrator' (Windows), "
            "or start it with --demo to try it without admin rights.")

    # ----- actions -----------------------------------------------------
    def add_site(self):
        raw = self.entry.get()
        try:
            site = self.c.add_site(raw)
        except InvalidDomainError as exc:
            messagebox.showwarning("Invalid website", str(exc))
            return
        self.entry.delete(0, "end")
        self.sync()
        self.tree.selection_set(site.domain)
        self.tree.see(site.domain)

    def remove_selected(self):
        domains = self.selected()
        if not domains:
            return
        if not messagebox.askyesno("Remove", f"Remove {len(domains)} site(s) from the block list?"):
            return
        for domain in domains:
            self.c.remove_site(domain)
        self.sync()

    def toggle_selected(self):
        for domain in self.selected():
            site = self.c.settings.find(domain)
            self.c.set_enabled(domain, not site.enabled)
        self.sync()

    def edit_rules(self):
        domains = self.selected()
        if len(domains) != 1:
            messagebox.showinfo("Edit rules", "Select one website first.")
            return
        dialog = RulesDialog(self.root, self.c.settings.find(domains[0]))
        if dialog.result_rules is not None:
            try:
                self.c.set_rules(domains[0], *dialog.result_rules)
            except ValueError as exc:
                messagebox.showerror("Invalid rule", str(exc))
            self.sync()

    def start_allowance(self):
        for domain in self.selected():
            try:
                left = self.c.start_allowance(domain)
                self.log_alert("Allowance", f"{domain} unblocked, {left:.0f} min left today")
            except ValueError as exc:
                messagebox.showinfo("Allowance", str(exc))
        self.sync()

    def end_allowance(self):
        for domain in self.selected():
            self.c.end_allowance(domain)
        self.sync()

    def toggle_blocking(self):
        self.c.set_blocking_enabled(self.enabled_var.get())
        self.sync()

    def apply_preset(self):
        name = self.preset.get()
        if not name:
            return
        added = self.c.apply_preset(name)
        self.log_alert("Preset", f"'{name}' added {len(added)} new site(s)")
        self.sync()

    def save_preset(self):
        name = simpledialog.askstring("Save preset", "Name for the current block list:",
                                      parent=self.root)
        if not name:
            return
        try:
            self.c.settings.save_preset(name)
            self.c.save()
        except ValueError as exc:
            messagebox.showerror("Save preset", str(exc))
        self.refresh()

    def export_list(self):
        path = filedialog.asksaveasfilename(defaultextension=".json",
                                            filetypes=[("JSON", "*.json")],
                                            initialfile="blocklist.json")
        if path:
            ConfigStore.export_sites(self.c.settings, Path(path))
            self.log_alert("Export", f"Saved {len(self.c.settings.sites)} site(s) to {path}")

    def import_list(self):
        path = filedialog.askopenfilename(filetypes=[("JSON", "*.json")])
        if not path:
            return
        try:
            added = ConfigStore.import_sites(self.c.settings, Path(path))
        except (OSError, ValueError, AttributeError) as exc:
            messagebox.showerror("Import", f"Could not read {path}: {exc}")
            return
        self.c.save()
        self.log_alert("Import", f"Added {len(added)} site(s) from {path}")
        self.sync()

    # ----- timers --------------------------------------------------------
    def tick(self):
        try:
            self.c.tick()
        except HostsPermissionError:
            self.permission_error()
        self.refresh()
        self.root.after(TICK_MS, self.tick)

    def poll_alerts(self):
        while True:
            try:
                kind, payload = self.alerts.get_nowait()
            except queue.Empty:
                break
            if kind == "alert":
                title, message, popup = payload
                self.log_alert(title, message)
                if popup:  # no desktop notification was possible: alert in-app
                    self.root.bell()
                    messagebox.showwarning(title, message, parent=self.root)
            elif kind == "visit":
                self.c.handle_visit(payload)
        self.root.after(POLL_MS, self.poll_alerts)

    def on_close(self):
        answer = messagebox.askyesnocancel(
            "Quit", "Keep blocking sites after closing?\n\n"
            "Yes: blocked sites stay blocked.\nNo: remove all blocks and quit.")
        if answer is None:
            return
        try:
            self.c.shutdown(unblock_all=not answer)
        except HostsPermissionError:
            pass
        self.root.destroy()


def run(controller: Controller, alerts: "queue.Queue", mode_text: str, visit_text: str,
        root: Optional[tk.Tk] = None) -> None:
    root = root or tk.Tk()
    BlockerApp(root, controller, alerts, mode_text, visit_text)
    root.mainloop()
