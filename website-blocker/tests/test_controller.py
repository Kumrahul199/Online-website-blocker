from datetime import datetime, timedelta

import pytest

from blocker.config import ConfigStore
from blocker.controller import Controller
from blocker.hosts import HostsManager
from blocker.notifier import Notifier

T0 = datetime(2026, 12, 21, 10, 0)


@pytest.fixture
def setup(tmp_path):
    received = []
    notifier = Notifier(in_app=lambda t, m: received.append((t, m)), use_desktop=False)
    hosts = HostsManager(tmp_path / "hosts")
    c = Controller(ConfigStore(tmp_path / "config.json"), hosts, notifier)
    return c, hosts, received


def test_add_site_blocks_and_persists(setup, tmp_path):
    c, hosts, _ = setup
    c.add_site("https://www.instagram.com/")
    c.sync(T0)
    assert hosts.blocked_domains() == ["instagram.com"]
    reloaded = ConfigStore(tmp_path / "config.json").load()
    assert [s.domain for s in reloaded.sites] == ["instagram.com"]


def test_allowance_unblocks_then_reblocks_with_alert(setup):
    c, hosts, received = setup
    c.add_site("youtube.com")
    c.set_rules("youtube.com", None, 5)
    c.sync(T0)
    assert hosts.blocked_domains() == ["youtube.com"]

    c.start_allowance("youtube.com", T0)
    c.tick(T0)
    assert hosts.blocked_domains() == []

    alerts = c.tick(T0 + timedelta(minutes=4, seconds=30))
    assert alerts and "Less than a minute" in alerts[0]
    assert hosts.blocked_domains() == []

    alerts = c.tick(T0 + timedelta(minutes=5, seconds=15))
    assert "Time limit exceeded" in alerts[0]
    assert hosts.blocked_domains() == ["youtube.com"]
    assert received[-1][0] == "Time limit reached"
    with pytest.raises(ValueError, match="used up"):
        c.start_allowance("youtube.com", T0 + timedelta(minutes=6))


def test_allowance_requires_limit(setup):
    c, _, _ = setup
    c.add_site("a.com")
    with pytest.raises(ValueError, match="no daily time limit"):
        c.start_allowance("a.com", T0)


def test_end_allowance_counts_time(setup):
    c, _, _ = setup
    c.add_site("a.com")
    c.set_rules("a.com", None, 30)
    c.start_allowance("a.com", T0)
    c.end_allowance("a.com", T0 + timedelta(minutes=7))
    assert c.used_today("a.com", T0) == pytest.approx(7)
    assert "a.com" not in c.allowances


def test_visit_alerts_are_rate_limited(setup):
    c, _, received = setup
    c.add_site("facebook.com")
    c.sync(T0)
    assert c.match_blocked("www.facebook.com") == "facebook.com"
    assert c.match_blocked("m.facebook.com") == "facebook.com"
    assert c.match_blocked("google.com") is None
    assert c.handle_visit("facebook.com") is True
    assert c.handle_visit("facebook.com") is False  # within cooldown
    assert len(received) == 1 and "facebook.com" in received[0][1]


def test_shutdown_unblock_all(setup):
    c, hosts, _ = setup
    c.add_site("a.com")
    c.sync(T0)
    c.shutdown(unblock_all=True)
    assert hosts.blocked_domains() == []
