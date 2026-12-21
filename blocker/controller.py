"""Glue between settings, the hosts file, time limits and notifications.

Kept free of Tkinter so the behaviour can be unit-tested with a fake clock.
"""

from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Optional, Set

from .config import ConfigStore, InvalidDomainError, Schedule, Settings, Site, normalize_domain
from .hosts import HostsManager
from .notifier import Notifier
from .scheduler import domains_to_block, remaining_minutes

WARN_BEFORE_MINUTES = 1.0


class Controller:
    def __init__(self, store: ConfigStore, hosts: HostsManager, notifier: Notifier):
        self.store = store
        self.hosts = hosts
        self.notifier = notifier
        self.settings: Settings = store.load()
        self.blocked: Set[str] = set()
        # domain -> time up to which usage has been counted
        self.allowances: Dict[str, datetime] = {}
        self._warned: Set[str] = set()

    # ----- persistence + hosts ----------------------------------------
    def save(self) -> None:
        self.store.save(self.settings)

    def sync(self, now: Optional[datetime] = None) -> bool:
        """Write the hosts file to match the current rules. Raises
        HostsPermissionError if the file is not writable."""
        now = now or datetime.now()
        domains = domains_to_block(self.settings, now, set(self.allowances))
        changed = self.hosts.apply(domains)
        self.blocked = set(domains)
        return changed

    # ----- block list editing -----------------------------------------
    def add_site(self, raw: str) -> Site:
        site = self.settings.add_site(raw)
        self.save()
        return site

    def remove_site(self, domain: str) -> None:
        self.settings.remove_site(domain)
        self.allowances.pop(domain, None)
        self.save()

    def set_enabled(self, domain: str, enabled: bool) -> None:
        self._site(domain).enabled = enabled
        self.save()

    def set_rules(self, domain: str, schedule: Optional[Schedule],
                  daily_limit_minutes: Optional[int]) -> None:
        site = self._site(domain)
        candidate = Site(site.domain, site.enabled, schedule, daily_limit_minutes)
        candidate.validate()  # raises ValueError with a readable message
        site.schedule = schedule
        site.daily_limit_minutes = daily_limit_minutes
        if daily_limit_minutes is None:
            self.allowances.pop(domain, None)
        self.save()

    def set_blocking_enabled(self, enabled: bool) -> None:
        self.settings.blocking_enabled = enabled
        self.save()

    def apply_preset(self, name: str) -> List[str]:
        added = self.settings.apply_preset(name)
        self.save()
        return added

    def _site(self, domain: str) -> Site:
        site = self.settings.find(domain)
        if site is None:
            raise KeyError(domain)
        return site

    # ----- daily time limits --------------------------------------------
    def used_today(self, domain: str, now: Optional[datetime] = None) -> float:
        now = now or datetime.now()
        return self.settings.usage.get(now.date().isoformat(), {}).get(domain, 0.0)

    def start_allowance(self, domain: str, now: Optional[datetime] = None) -> float:
        """Temporarily unblock a site that has a daily limit. Returns minutes left."""
        now = now or datetime.now()
        site = self._site(domain)
        if site.daily_limit_minutes is None:
            raise ValueError(f"{domain} has no daily time limit set")
        left = remaining_minutes(site, self.used_today(domain, now))
        if not left:
            raise ValueError(f"Today's {site.daily_limit_minutes} min for {domain} are used up")
        self.allowances[domain] = now
        self._warned.discard(domain)
        return left

    def end_allowance(self, domain: str, now: Optional[datetime] = None) -> None:
        now = now or datetime.now()
        if domain in self.allowances:
            self._count_usage(domain, now)
            del self.allowances[domain]
            self.save()

    def _count_usage(self, domain: str, now: datetime) -> float:
        since = self.allowances[domain]
        if since.date() != now.date():  # crossed midnight: count from midnight
            since = now.replace(hour=0, minute=0, second=0, microsecond=0)
        minutes = max(0.0, (now - since).total_seconds() / 60.0)
        self.allowances[domain] = now
        return self.settings.add_usage(domain, minutes, now.date())

    def tick(self, now: Optional[datetime] = None) -> List[str]:
        """Count allowance time, fire limit alerts and re-sync the hosts file.
        Returns the alert messages that were raised (useful for tests)."""
        now = now or datetime.now()
        self.settings.prune_usage(now.date())
        alerts = []
        for domain in list(self.allowances):
            site = self.settings.find(domain)
            if site is None or site.daily_limit_minutes is None:
                self.allowances.pop(domain, None)
                continue
            used = self._count_usage(domain, now)
            left = site.daily_limit_minutes - used
            if left <= 0:
                del self.allowances[domain]
                msg = (f"Time limit exceeded: you used your {site.daily_limit_minutes} "
                       f"min on {domain} today. It is blocked again.")
                self.notifier.notify("Time limit reached", msg)
                alerts.append(msg)
            elif left <= WARN_BEFORE_MINUTES and domain not in self._warned:
                self._warned.add(domain)
                msg = f"Less than a minute left on {domain} today."
                self.notifier.notify("Time almost up", msg)
                alerts.append(msg)
        if self.allowances or alerts:
            self.save()
        self.sync(now)
        return alerts

    # ----- blocked-visit alerts ----------------------------------------
    def match_blocked(self, host: str) -> Optional[str]:
        """Map a requested host (e.g. ``www.facebook.com``) to a currently
        blocked domain, or None."""
        try:
            host = normalize_domain(host)
        except InvalidDomainError:
            return None
        return host if host in self.blocked else None

    def handle_visit(self, domain: str) -> bool:
        return self.notifier.notify(
            "Blocked site",
            f"You tried to open {domain}, which is on your block list.",
            key=f"visit:{domain}",
        )

    def shutdown(self, unblock_all: bool = False) -> None:
        """End running allowances so their sites are blocked again."""
        now = datetime.now()
        for domain in list(self.allowances):
            self.end_allowance(domain, now)
        if unblock_all:
            self.hosts.clear()
            self.blocked = set()
        else:
            self.sync(now)
        self.save()
