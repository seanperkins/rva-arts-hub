"""Canonical event schema: normalization, profiles, URL safety and time resolution."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\u0085\u2028\u2029]")
_URL_FORBIDDEN_RE = re.compile(r"[\x00-\x20\x7f\\\u0085\u2028\u2029]")

REGISTRATION_STATUSES = frozenset({"available", "waitlist", "closed", "sold-out", "unknown"})

DANCE_STYLES = frozenset({
    "salsa", "bachata", "kizomba", "west-coast-swing", "lindy-hop", "east-coast-swing",
    "ballroom", "contra", "two-step", "tango", "zouk", "hustle", "line-dancing",
    "hip-hop", "blues", "fusion", "carolina-shag", "other",
})
EVENT_TYPES = frozenset({"class", "social", "workshop", "performance"})
LEVELS = frozenset({"beginner", "intermediate", "advanced", "all-levels"})

RICHMOND_CITIES = (
    "richmond", "henrico", "glen allen", "midlothian", "chesterfield", "mechanicsville",
    "ashland", "chester", "colonial heights", "petersburg", "hopewell", "sandston",
    "bon air", "short pump", "lakeside",
)
DANCE_KNOWN_VENUES = (
    "The Dance Space", "RVA Dance Studio", "Lewis Ginter Recreation Center", "Ginter Hall",
    "Arthur Murray Richmond", "West End Ballroom", "Rigby's Jig", "The Park", "ALOFT",
)


@dataclass(frozen=True)
class Profile:
    name: str
    statuses: frozenset
    allow_empty: bool
    allow_empty_url: bool
    required_fields: tuple = ()
    known_venues: tuple = ()


_ARTS_STATUSES = frozenset({"confirmed", "tentative", "cancelled"})

PROFILES = {
    "burlesque": Profile("burlesque", _ARTS_STATUSES, True, True),
    "figure-drawing": Profile("figure-drawing", _ARTS_STATUSES, True, True),
    "dance": Profile(
        "dance",
        frozenset({"confirmed", "projected", "cancelled"}),
        False,
        False,
        required_fields=(
            "source", "sourceUrl", "title", "date", "startTime", "location", "address",
            "url", "description", "danceStyles", "eventType", "level", "status",
        ),
        known_venues=DANCE_KNOWN_VENUES,
    ),
}


def get_profile(profile: str | Profile) -> Profile:
    if isinstance(profile, Profile):
        return profile
    try:
        return PROFILES[profile]
    except KeyError:
        raise ValueError(f"unknown profile: {profile!r}") from None


# ── Text and address normalization ──────────────────────────────────────────

_ORDINALS = {"1st": "first", "2nd": "second", "3rd": "third", "4th": "fourth"}
_ADDRESS_WORDS = {
    "street": "st", "avenue": "ave", "road": "rd", "boulevard": "blvd", "drive": "dr",
    "lane": "ln", "parkway": "pkwy", "court": "ct", "place": "pl", "highway": "hwy",
    "suite": "ste", "virginia": "va", "north": "n", "south": "s", "east": "e", "west": "w",
}


def clean_text(value: str) -> str:
    """Unescape HTML entities and drop control characters (keeps tab and newline)."""
    text = html.unescape(value).replace("\r\n", "\n").replace("\r", "\n")
    return _CONTROL_RE.sub("", text)


def _collapse(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def normalize_text(value) -> str:
    """Comparison form: unescaped, lowercase, word ordinals, no punctuation."""
    text = html.unescape(str(value or "")).lower()
    text = re.sub(r"\b(1st|2nd|3rd|4th)\b", lambda m: _ORDINALS[m.group(1)], text)
    text = re.sub(r"[^\w\s]|_", "", text)
    return _collapse(text)


def normalize_address(address) -> str:
    """Display form used as the key of vertical venues.json files."""
    return _collapse(clean_text(str(address or "")))


def normalize_venue_key(address) -> str:
    """Aggressive form used for Hub venue keys and UID discriminators."""
    text = normalize_address(address).lower()
    words = re.sub(r"[^\w\s]|_", " ", text).split()
    return " ".join(_ADDRESS_WORDS.get(word, word) for word in words)


def occurrence_discriminator(event: dict) -> str:
    return "|".join((
        normalize_venue_key(event.get("address")),
        normalize_text(event.get("location")),
        normalize_text(event.get("title")),
    ))


# ── URLs ────────────────────────────────────────────────────────────────────

def is_safe_http_url(url) -> bool:
    if not isinstance(url, str) or not url or _URL_FORBIDDEN_RE.search(url):
        return False
    try:
        parts = urlsplit(url)
        parts.port  # raises on a malformed port
        return parts.scheme.lower() in ("http", "https") and bool(parts.netloc and parts.hostname)
    except ValueError:
        return False


def normalize_host(domain: str) -> str:
    host = str(domain or "").strip().lower()
    if "://" in host:
        host = urlsplit(host).hostname or ""
    return host.split("/")[0].rstrip(".").removeprefix("www.")


def extract_host(url: str) -> str:
    if not is_safe_http_url(url):
        return ""
    return normalize_host(urlsplit(url).hostname or "")


def host_allowed(host: str, allowed: set) -> bool:
    return bool(host) and any(host == d or host.endswith("." + d) for d in allowed if d)


# ── Normalization ───────────────────────────────────────────────────────────

def is_tentative(event: dict) -> bool:
    return event.get("status") == "tentative" or event.get("tentative") is True


def normalize_event(event: dict, profile: str | Profile | None = None) -> dict:
    """Return a normalized copy. Unknown keys and wrongly typed values pass through."""
    out = dict(event)
    for key in ("title", "location", "address", "description"):
        if isinstance(out.get(key), str):
            text = clean_text(out[key])
            out[key] = text.strip() if key == "description" else _collapse(text)
    for key in ("date", "endDate", "startTime", "endTime", "location", "address"):
        if out.get(key) == "":
            out[key] = None
        else:
            out.setdefault(key, None)
    for key, default in (("cost", ""), ("url", ""), ("description", "")):
        if out.get(key) is None:
            out[key] = default
    out.setdefault("costValue", None)
    out["status"] = out.get("status") or "confirmed"
    out["registrationStatus"] = out.get("registrationStatus") or "unknown"
    out.setdefault("title", "")
    out.setdefault("source", "")
    out.setdefault("sourceUrl", "")
    name = get_profile(profile).name if profile else None
    if name in ("burlesque", "figure-drawing"):
        if out.get("tags") is None:
            out["tags"] = []
        out.setdefault("instructor", None)
    if out["status"] == "tentative":
        out["tentative"] = True
    elif out.get("tentative") is True and out["status"] == "confirmed":
        out["status"] = "tentative"
    return out


# ── Effective time window ───────────────────────────────────────────────────

def parse_date(value) -> date:
    if not isinstance(value, str) or not DATE_RE.match(value):
        raise ValueError(f"date {value!r} is not YYYY-MM-DD")
    return date.fromisoformat(value)


def _parse_time(value) -> time:
    if not isinstance(value, str) or not TIME_RE.match(value):
        raise ValueError(f"time {value!r} is not HH:MM")
    return time.fromisoformat(value)


def resolve_effective_window(event: dict, tz: ZoneInfo = NY, default_duration_hours: float = 2):
    """Return (start_local, end_local, start_utc, end_utc), or None for date-TBA events.

    Raises ValueError for malformed or contradictory endpoints. Compare instants
    with the UTC values only: same-zone datetimes ignore ``fold``.
    """
    if event.get("dateTBA") or not event.get("date"):
        for field_name, parser in (("endDate", parse_date), ("startTime", _parse_time), ("endTime", _parse_time)):
            if event.get(field_name) is not None:
                parser(event[field_name])
        return None
    start_date = parse_date(event["date"])
    end_date = parse_date(event["endDate"]) if event.get("endDate") else None
    if end_date and end_date < start_date:
        raise ValueError("endDate is before date")

    def instant(day: date, clock: time, fold: int = 0) -> datetime:
        return datetime.combine(day, clock, tz).replace(fold=fold).astimezone(timezone.utc)

    if not event.get("startTime"):
        if event.get("endTime") is not None:
            _parse_time(event["endTime"])
        start_utc = instant(start_date, time(0, 0))
        end_utc = instant(end_date or start_date, time(23, 59, 59))
    else:
        start_clock = _parse_time(event["startTime"])
        start_utc = instant(start_date, start_clock)
        if event.get("endTime"):
            end_clock = _parse_time(event["endTime"])
            if end_clock <= start_clock:
                if end_date == start_date:
                    raise ValueError("endTime is not after startTime on the same endDate")
                end_date = end_date or start_date + timedelta(days=1)
            end_utc = instant(end_date or start_date, end_clock)
            if end_utc <= start_utc:
                end_utc = instant(end_date or start_date, end_clock, fold=1)
            if end_utc <= start_utc:
                raise ValueError("effective end is not after start")
        elif end_date and end_date > start_date:
            end_utc = instant(end_date, time(23, 59, 59))
        else:
            end_utc = start_utc + timedelta(hours=default_duration_hours)
    if end_utc <= start_utc:
        raise ValueError("effective end is not after start")
    return start_utc.astimezone(tz), end_utc.astimezone(tz), start_utc, end_utc


def is_active_at(event: dict, now_utc: datetime) -> bool:
    """True for date-TBA events and events whose effective end has not passed."""
    if event.get("dateTBA"):
        return True
    try:
        window = resolve_effective_window(event)
    except ValueError:
        return False
    return window is not None and window[3] >= now_utc
