import json
from datetime import date

import pytest

from blocker.config import (
    BUILTIN_PRESETS,
    ConfigStore,
    InvalidDomainError,
    Schedule,
    Settings,
    normalize_domain,
)


@pytest.mark.parametrize("raw,expected", [
    ("facebook.com", "facebook.com"),
    ("  YouTube.COM ", "youtube.com"),
    ("https://www.youtube.com/watch?v=abc", "youtube.com"),
    ("http://user:pw@news.ycombinator.com:8080/item", "news.ycombinator.com"),
    ("www.bbc.co.uk.", "bbc.co.uk"),
    ("twitch.tv#x", "twitch.tv"),
])
def test_normalize_domain(raw, expected):
    assert normalize_domain(raw) == expected


@pytest.mark.parametrize("raw", [
    "", "   ", "localhost", "127.0.0.1", "not a domain", "-bad.com", "a..com",
    "evil.com\n127.0.0.1 bank.com", "foo.com #comment", "exa_mple.com",
])
def test_normalize_domain_rejects_unsafe_input(raw):
    with pytest.raises(InvalidDomainError):
        normalize_domain(raw)


def test_add_and_remove_sites_dedupes_and_sorts():
    s = Settings()
    s.add_site("https://www.zoom.us")
    s.add_site("apple.com")
    s.add_site("zoom.us")
    assert [x.domain for x in s.sites] == ["apple.com", "zoom.us"]
    assert s.remove_site("www.zoom.us") is True
    assert s.remove_site("zoom.us") is False
    assert [x.domain for x in s.sites] == ["apple.com"]


def test_presets_add_only_new_sites():
    s = Settings()
    s.add_site("facebook.com")
    added = s.apply_preset("Social media")
    assert "facebook.com" not in added
    assert len(s.sites) == len(BUILTIN_PRESETS["Social media"])
    assert set(BUILTIN_PRESETS["Social media"]) <= set(BUILTIN_PRESETS["Work focus"])


def test_custom_preset_cannot_shadow_builtin():
    s = Settings()
    s.add_site("example.com")
    s.save_preset("Exam week")
    assert s.all_presets()["Exam week"] == ["example.com"]
    with pytest.raises(ValueError):
        s.save_preset("Social media")


def test_roundtrip(tmp_path):
    store = ConfigStore(tmp_path / "cfg" / "config.json")
    s = Settings(blocking_enabled=False)
    site = s.add_site("youtube.com")
    site.schedule = Schedule("22:00", "06:00", [0, 1, 2])
    site.daily_limit_minutes = 30
    s.add_site("reddit.com").enabled = False
    s.add_usage("youtube.com", 12.5, date(2026, 12, 21))
    store.save(s)

    loaded = store.load()
    assert loaded == s


def test_missing_file_gives_defaults(tmp_path):
    assert ConfigStore(tmp_path / "nope.json").load() == Settings()


def test_corrupt_file_is_kept_aside(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{ not json")
    loaded = ConfigStore(path).load()
    assert loaded == Settings()
    assert (tmp_path / "config.json.corrupt").read_text() == "{ not json"


def test_bad_entries_are_skipped_not_fatal(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"sites": [
        {"domain": "good.com"},
        {"domain": "bad domain"},
        {"domain": "x.com", "daily_limit_minutes": 99999},
        {"domain": "y.com", "schedule": {"start": "25:00", "end": "01:00", "days": [0]}},
        {"nodomain": True},
        {"domain": "GOOD.com"},
    ]}))
    assert [s.domain for s in ConfigStore(path).load().sites] == ["good.com"]


def test_usage_prune_keeps_only_today():
    s = Settings()
    s.add_usage("a.com", 5, date(2026, 12, 20))
    s.add_usage("a.com", 3, date(2026, 12, 21))
    s.prune_usage(date(2026, 12, 21))
    assert s.usage == {"2026-12-21": {"a.com": 3.0}}


def test_export_import(tmp_path):
    a = Settings()
    a.add_site("facebook.com").daily_limit_minutes = 15
    ConfigStore.export_sites(a, tmp_path / "list.json")
    b = Settings()
    b.add_site("facebook.com")
    b.add_site("cnn.com")
    assert ConfigStore.import_sites(b, tmp_path / "list.json") == []
    c = Settings()
    assert ConfigStore.import_sites(c, tmp_path / "list.json") == ["facebook.com"]
    assert c.sites[0].daily_limit_minutes == 15


@pytest.mark.parametrize("sched", [
    Schedule("9:00", "17:00"), Schedule("09:00", "09:00"), Schedule("09:00", "17:00", []),
    Schedule("09:00", "17:00", [7]),
])
def test_schedule_validation(sched):
    with pytest.raises(ValueError):
        sched.validate()
