"""Decide which sites should be blocked right now.

Pure functions with an injectable clock, so the rules are easy to test.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Dict, List, Optional, Set

from .config import Schedule, Settings, Site, parse_time


def in_schedule(schedule: Schedule, now: datetime) -> bool:
    start = parse_time(schedule.start)
    end = parse_time(schedule.end)
    minute = now.hour * 60 + now.minute
    if start < end:
        return now.weekday() in schedule.days and start <= minute < end
    # Overnight window: the part after midnight belongs to the previous day.
    if minute >= start:
        return now.weekday() in schedule.days
    if minute < end:
        return (now - timedelta(days=1)).weekday() in schedule.days
    return False


def remaining_minutes(site: Site, used: float) -> Optional[float]:
    if site.daily_limit_minutes is None:
        return None
    return max(0.0, site.daily_limit_minutes - used)


def should_block(site: Site, now: datetime, used_minutes: float = 0.0,
                 allowance_active: bool = False) -> bool:
    """Rules, in order:

    1. A disabled site is never blocked.
    2. Outside its schedule window a site is not blocked.
    3. A site with a daily limit is blocked unless the user has started an
       allowance session and still has minutes left today.
    4. Otherwise the site is blocked.
    """
    if not site.enabled:
        return False
    if site.schedule is not None and not in_schedule(site.schedule, now):
        return False
    if site.daily_limit_minutes is not None and allowance_active:
        return used_minutes >= site.daily_limit_minutes
    return True


def domains_to_block(settings: Settings, now: datetime,
                     active_allowances: Optional[Set[str]] = None) -> List[str]:
    if not settings.blocking_enabled:
        return []
    active_allowances = active_allowances or set()
    usage: Dict[str, float] = settings.usage.get(now.date().isoformat(), {})
    return sorted(
        site.domain
        for site in settings.sites
        if should_block(site, now, usage.get(site.domain, 0.0),
                        site.domain in active_allowances)
    )


def describe(site: Site) -> str:
    """Human readable summary of a site's rules for the list view."""
    parts = []
    if site.schedule:
        days = "".join("MTWTFSS"[d] if d in site.schedule.days else "-" for d in range(7))
        parts.append(f"{site.schedule.start}-{site.schedule.end} {days}")
    else:
        parts.append("Always")
    return ", ".join(parts)
