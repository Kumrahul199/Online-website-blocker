from datetime import datetime

import pytest

from blocker.config import Schedule, Settings, Site
from blocker.scheduler import domains_to_block, in_schedule, should_block

MON_10 = datetime(2026, 12, 21, 10, 0)  # a Monday
SAT_10 = datetime(2026, 12, 26, 10, 0)


@pytest.mark.parametrize("now,expected", [
    (MON_10, True),
    (datetime(2026, 12, 21, 8, 59), False),
    (datetime(2026, 12, 21, 17, 0), False),  # end is exclusive
    (SAT_10, False),
])
def test_daytime_window(now, expected):
    assert in_schedule(Schedule("09:00", "17:00", [0, 1, 2, 3, 4]), now) is expected


@pytest.mark.parametrize("now,expected", [
    (datetime(2026, 12, 21, 23, 0), True),   # Mon night
    (datetime(2026, 12, 22, 5, 59), True),   # Tue early = Mon's window
    (datetime(2026, 12, 22, 6, 0), False),
    (datetime(2026, 12, 22, 12, 0), False),
    (datetime(2026, 12, 21, 3, 0), False),   # Mon early = Sun's window, Sun not selected
])
def test_overnight_window(now, expected):
    assert in_schedule(Schedule("22:00", "06:00", [0]), now) is expected


def test_disabled_site_never_blocked():
    assert should_block(Site("a.com", enabled=False), MON_10) is False


def test_limit_site_blocked_until_allowance_then_until_used_up():
    site = Site("a.com", daily_limit_minutes=30)
    assert should_block(site, MON_10, used_minutes=0) is True
    assert should_block(site, MON_10, used_minutes=10, allowance_active=True) is False
    assert should_block(site, MON_10, used_minutes=30, allowance_active=True) is True


def test_global_switch_and_mixed_rules():
    s = Settings()
    s.add_site("always.com")
    s.add_site("work.com").schedule = Schedule("09:00", "17:00", [0, 1, 2, 3, 4])
    s.add_site("off.com").enabled = False
    s.add_site("limited.com").daily_limit_minutes = 20
    assert domains_to_block(s, MON_10) == ["always.com", "limited.com", "work.com"]
    assert domains_to_block(s, SAT_10, {"limited.com"}) == ["always.com"]
    s.blocking_enabled = False
    assert domains_to_block(s, MON_10) == []
