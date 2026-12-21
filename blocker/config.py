"""Settings model and JSON persistence.

Everything the user configures (the block list, per-site rules, presets,
and today's time-limit usage) lives in a single JSON file.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Dict, List, Optional

# A hostname label: letters, digits, hyphens; may not start/end with a hyphen.
_LABEL = r"(?!-)[a-z0-9-]{1,63}(?<!-)"
_DOMAIN_RE = re.compile(rf"^(?:{_LABEL}\.)+[a-z]{{2,63}}$")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")

BUILTIN_PRESETS: Dict[str, List[str]] = {
    "Social media": [
        "facebook.com",
        "instagram.com",
        "twitter.com",
        "x.com",
        "tiktok.com",
        "reddit.com",
        "snapchat.com",
        "linkedin.com",
    ],
    "Video & streaming": [
        "youtube.com",
        "netflix.com",
        "twitch.tv",
        "primevideo.com",
        "hotstar.com",
    ],
    "News": [
        "news.google.com",
        "cnn.com",
        "bbc.com",
        "ndtv.com",
        "timesofindia.indiatimes.com",
    ],
    "Gaming": [
        "store.steampowered.com",
        "epicgames.com",
        "roblox.com",
        "miniclip.com",
    ],
}
# "Work focus" combines the distracting categories above.
BUILTIN_PRESETS["Work focus"] = sorted(
    set(
        BUILTIN_PRESETS["Social media"]
        + BUILTIN_PRESETS["Video & streaming"]
        + BUILTIN_PRESETS["News"]
        + BUILTIN_PRESETS["Gaming"]
    )
)


class InvalidDomainError(ValueError):
    """Raised when user input cannot be turned into a blockable hostname."""


def normalize_domain(raw: str) -> str:
    """Turn user input such as ``https://www.YouTube.com/watch?v=1`` into
    ``youtube.com``.

    The result is safe to write into a hosts file: it is validated against a
    strict hostname pattern, so it can never contain spaces, newlines or
    comment characters.
    """
    value = (raw or "").strip().lower()
    value = re.sub(r"^[a-z][a-z0-9+.-]*://", "", value)  # scheme
    value = value.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    value = value.rsplit("@", 1)[-1]  # user:pass@host
    value = value.split(":", 1)[0]  # port
    value = value.rstrip(".")
    if value.startswith("www."):
        value = value[4:]
    if not value or not _DOMAIN_RE.match(value):
        raise InvalidDomainError(f"'{raw.strip()}' is not a valid website domain")
    return value


def parse_time(value: str) -> int:
    """Parse ``HH:MM`` into minutes since midnight."""
    match = _TIME_RE.match(value.strip())
    if not match:
        raise ValueError(f"Time must be HH:MM (24h), got '{value}'")
    return int(match.group(1)) * 60 + int(match.group(2))


@dataclass
class Schedule:
    """Block only inside this window. ``days`` uses 0=Monday ... 6=Sunday.

    If ``start`` is later than ``end`` the window runs overnight
    (e.g. 22:00-06:00).
    """

    start: str = "09:00"
    end: str = "17:00"
    days: List[int] = field(default_factory=lambda: [0, 1, 2, 3, 4])

    def validate(self) -> None:
        parse_time(self.start)
        parse_time(self.end)
        if self.start == self.end:
            raise ValueError("Schedule start and end must differ")
        if not self.days or any(d not in range(7) for d in self.days):
            raise ValueError("Schedule needs at least one day between 0 and 6")


@dataclass
class Site:
    domain: str
    enabled: bool = True
    schedule: Optional[Schedule] = None
    daily_limit_minutes: Optional[int] = None

    def validate(self) -> None:
        if normalize_domain(self.domain) != self.domain:
            raise InvalidDomainError(f"Domain not normalised: {self.domain}")
        if self.schedule is not None:
            self.schedule.validate()
        if self.daily_limit_minutes is not None and not (
            1 <= self.daily_limit_minutes <= 24 * 60
        ):
            raise ValueError("Daily limit must be between 1 and 1440 minutes")

    @classmethod
    def from_dict(cls, data: dict) -> "Site":
        schedule = data.get("schedule")
        limit = data.get("daily_limit_minutes")
        site = cls(
            domain=normalize_domain(str(data["domain"])),
            enabled=bool(data.get("enabled", True)),
            schedule=Schedule(**schedule) if schedule else None,
            daily_limit_minutes=int(limit) if limit else None,
        )
        site.validate()
        return site


@dataclass
class Settings:
    blocking_enabled: bool = True
    sites: List[Site] = field(default_factory=list)
    custom_presets: Dict[str, List[str]] = field(default_factory=dict)
    # {"2026-12-21": {"youtube.com": 12.5}} - minutes used against limits.
    usage: Dict[str, Dict[str, float]] = field(default_factory=dict)

    # ----- block list -------------------------------------------------
    def find(self, domain: str) -> Optional[Site]:
        domain = normalize_domain(domain)
        return next((s for s in self.sites if s.domain == domain), None)

    def add_site(self, raw_domain: str) -> Site:
        domain = normalize_domain(raw_domain)
        existing = self.find(domain)
        if existing:
            return existing
        site = Site(domain=domain)
        self.sites.append(site)
        self.sites.sort(key=lambda s: s.domain)
        return site

    def remove_site(self, raw_domain: str) -> bool:
        domain = normalize_domain(raw_domain)
        before = len(self.sites)
        self.sites = [s for s in self.sites if s.domain != domain]
        self.usage_today().pop(domain, None)
        return len(self.sites) != before

    # ----- presets ----------------------------------------------------
    def all_presets(self) -> Dict[str, List[str]]:
        presets = dict(BUILTIN_PRESETS)
        presets.update(self.custom_presets)
        return presets

    def apply_preset(self, name: str) -> List[str]:
        """Add every site of a preset. Returns the domains that were new."""
        presets = self.all_presets()
        if name not in presets:
            raise KeyError(f"Unknown preset '{name}'")
        added = []
        for domain in presets[name]:
            if self.find(domain) is None:
                self.add_site(domain)
                added.append(normalize_domain(domain))
        return added

    def save_preset(self, name: str) -> None:
        name = name.strip()
        if not name:
            raise ValueError("Preset name cannot be empty")
        if name in BUILTIN_PRESETS:
            raise ValueError(f"'{name}' is a built-in preset")
        self.custom_presets[name] = [s.domain for s in self.sites]

    # ----- usage ------------------------------------------------------
    def usage_today(self, today: Optional[date] = None) -> Dict[str, float]:
        key = (today or date.today()).isoformat()
        return self.usage.setdefault(key, {})

    def add_usage(self, domain: str, minutes: float, today: Optional[date] = None) -> float:
        bucket = self.usage_today(today)
        bucket[domain] = round(bucket.get(domain, 0.0) + minutes, 3)
        return bucket[domain]

    def prune_usage(self, today: Optional[date] = None) -> None:
        """Keep only today's usage; limits reset every day."""
        key = (today or date.today()).isoformat()
        self.usage = {k: v for k, v in self.usage.items() if k == key}

    # ----- (de)serialisation -----------------------------------------
    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Settings":
        sites = []
        seen = set()
        for raw in data.get("sites", []):
            try:
                site = Site.from_dict(raw)
            except (InvalidDomainError, ValueError, KeyError, TypeError):
                continue  # skip a bad entry rather than lose the whole file
            if site.domain not in seen:
                seen.add(site.domain)
                sites.append(site)
        presets = {
            str(name): [d for d in domains if isinstance(d, str)]
            for name, domains in data.get("custom_presets", {}).items()
            if isinstance(domains, list)
        }
        usage = {
            str(day): {str(d): float(m) for d, m in per_day.items()}
            for day, per_day in data.get("usage", {}).items()
            if isinstance(per_day, dict)
        }
        return cls(
            blocking_enabled=bool(data.get("blocking_enabled", True)),
            sites=sorted(sites, key=lambda s: s.domain),
            custom_presets=presets,
            usage=usage,
        )


class ConfigStore:
    """Load and save :class:`Settings` as JSON."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def load(self) -> Settings:
        if not self.path.exists():
            return Settings()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("config root must be an object")
            return Settings.from_dict(data)
        except (ValueError, OSError):
            # Keep the unreadable file for inspection and start fresh.
            broken = self.path.with_suffix(self.path.suffix + ".corrupt")
            try:
                self.path.replace(broken)
            except OSError:
                pass
            return Settings()

    def save(self, settings: Settings) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(settings.to_dict(), indent=2, sort_keys=True)
        # Write to a temp file then rename, so a crash never leaves half a file.
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=".config-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload + "\n")
            os.replace(tmp, self.path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    # Organisation use: share a block list as a small JSON file.
    @staticmethod
    def export_sites(settings: Settings, path: Path) -> None:
        data = {"sites": [asdict(s) for s in settings.sites]}
        Path(path).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    @staticmethod
    def import_sites(settings: Settings, path: Path) -> List[str]:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        imported = Settings.from_dict({"sites": data.get("sites", [])})
        added = []
        for site in imported.sites:
            if settings.find(site.domain) is None:
                settings.sites.append(site)
                added.append(site.domain)
        settings.sites.sort(key=lambda s: s.domain)
        return added
