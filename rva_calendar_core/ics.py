"""Canonical UID assignment and idempotent RFC 5545 generation."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .cache import dump_json, parse_timestamp
from .schema import (
    NY, is_active_at, is_safe_http_url, is_tentative, normalize_event,
    occurrence_discriminator, resolve_effective_window,
)

HUB_DOMAIN = "rva-arts-hub"
MAX_LINE_OCTETS = 75

_C0_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\u0085\u2028\u2029]")
_UID_UNSAFE_RE = re.compile(r"[\x00-\x20\x7f\u0085\u2028\u2029]")

_VTIMEZONE = (
    "BEGIN:VTIMEZONE",
    "TZID:America/New_York",
    "BEGIN:DAYLIGHT",
    "TZOFFSETFROM:-0500",
    "TZOFFSETTO:-0400",
    "TZNAME:EDT",
    "DTSTART:20070311T020000",
    "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU",
    "END:DAYLIGHT",
    "BEGIN:STANDARD",
    "TZOFFSETFROM:-0400",
    "TZOFFSETTO:-0500",
    "TZNAME:EST",
    "DTSTART:20071104T020000",
    "RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU",
    "END:STANDARD",
    "END:VTIMEZONE",
)


@dataclass(frozen=True)
class FeedSpec:
    """One ICS file. ``styles``/``scene`` slice the master list."""

    slug: str | None
    name: str
    file: str
    styles: tuple | None = None
    scene: str | None = None

    def includes(self, event: dict) -> bool:
        if self.scene is not None and event.get("scene") != self.scene:
            return False
        styles = event.get("danceStyles")
        if self.styles is None:
            return True
        return isinstance(styles, list) and bool(set(self.styles) & set(styles))


@dataclass
class UidAssignment:
    items: list  # [(normalized event, uid)] in input order
    registry: dict


def _sha1(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def bounded_slug(value: str) -> str:
    """Shorten over-long identifier segments deterministically while keeping normal values intact."""
    return f"{value[:48]}-{_sha1(value)[:8]}" if len(value) > 64 else value


def feed_eligible(event: dict, now_utc: datetime | None, future_only: bool) -> bool:
    if event.get("dateTBA") or is_tentative(event) or not event.get("date"):
        return False
    try:
        resolve_effective_window(event)
    except ValueError:
        return False
    return not future_only or is_active_at(event, now_utc)


def _base_uid(event: dict, mode: str, domain: str, scene: str | None) -> str:
    day = event["date"]
    uid_time = (event.get("startTime") or "0000").replace(":", "")
    source = _UID_UNSAFE_RE.sub("", str(event.get("source") or "unknown"))
    if mode == "hub":
        scene = _UID_UNSAFE_RE.sub("", str(event.get("scene") or scene or ""))
        digest = _sha1("|".join(
            (scene, source, day, uid_time, occurrence_discriminator(event))))[:8]
        return f"{scene}-{day}-{uid_time}-{bounded_slug(source)}-{digest}@{HUB_DOMAIN}"
    if mode == "dance":
        title = event.get("title") or ""
        slug = re.sub(r"[^a-z0-9]+", "", title.lower())[:24]
        return f"{day}-{uid_time}-{source}-{slug}-{_sha1(title)[:6]}@{domain}"
    if mode != "simple":
        raise ValueError(f"unknown uid mode: {mode!r}")
    return f"{day}-{uid_time}-{source}@{domain}"


def _suffixed(uid: str, suffix: str) -> str:
    local, _, host = uid.rpartition("@")
    return f"{local}-{suffix}@{host}"


def assign_canonical_uids(
    events: list,
    *,
    domain: str,
    mode: str,
    scene: str | None = None,
    uid_registry: dict | None = None,
    now_utc: datetime | None = None,
    future_only: bool = False,
) -> UidAssignment:
    """Assign one UID per feed-eligible event. Run on the master list before slicing.

    A registered occurrence keeps its UID. A new one gets the plain base UID
    unless another current event shares or holds that base. The input registry is
    not modified.
    """
    if future_only and now_utc is None:
        raise ValueError("future_only requires now_utc")
    eligible = [e for e in (normalize_event(raw) for raw in events)
                if feed_eligible(e, now_utc, future_only)]
    registry = dict(uid_registry or {})
    bases = [_base_uid(e, mode, domain, scene) for e in eligible]
    keys = [f"{base}|{occurrence_discriminator(e)}" for base, e in zip(bases, eligible)]
    seen_counts: dict[str, int] = {}
    for index, key in enumerate(keys):
        count = seen_counts.get(key, 0) + 1
        seen_counts[key] = count
        if count > 1:
            keys[index] = f"{key}|{count}"

    current_keys = set(keys)
    # Reserve retained registry UIDs for their owners even when an owner is absent
    # on a refresh, so a peer cannot claim its base UID and mutate on reappearance.
    used = {
        entry["uid"]
        for reg_key, entry in registry.items()
        if reg_key not in current_keys and isinstance(entry, dict) and entry.get("uid")
    }
    uids = []
    for key in keys:
        uid = (registry.get(key) or {}).get("uid")
        uids.append(None if uid in used else uid)
        if uid:
            used.add(uid)
    for index, event in enumerate(eligible):
        if uids[index]:
            continue
        uid = bases[index]
        if bases.count(uid) > 1 or uid in used:
            uid = _suffixed(uid, _sha1(occurrence_discriminator(event))[:6])
        counter = 2
        candidate = uid
        while candidate in used:
            candidate = _suffixed(uid, str(counter))
            counter += 1
        uids[index] = candidate
        used.add(candidate)

    for key, uid, event in zip(keys, uids, eligible):
        seen = now_utc.date().isoformat() if now_utc else event["date"]
        registry[key] = {"uid": uid, "lastSeen": seen}
    return UidAssignment(list(zip(eligible, uids)), registry)


def escape_text(value) -> str:
    text = str(value or "").replace("\r\n", "\n")
    text = _C0_RE.sub("", text)
    for raw, escaped in (("\\", "\\\\"), (";", "\\;"), (",", "\\,"), ("\n", "\\n")):
        text = text.replace(raw, escaped)
    return text


def fold_line(line: str) -> str:
    """Fold to 75 UTF-8 octets per physical line without splitting code points."""
    chunks, current, size = [], [], 0
    for char in line:
        width = len(char.encode("utf-8"))
        limit = MAX_LINE_OCTETS if not chunks else MAX_LINE_OCTETS - 1
        if size + width > limit:
            chunks.append("".join(current))
            current, size = [], 0
        current.append(char)
        size += width
    chunks.append("".join(current))
    return "\r\n ".join(chunks)


def required_timestamp(last_updated: str) -> datetime:
    moment = parse_timestamp(last_updated, timezone.utc)
    if moment is None:
        raise ValueError(f"events data needs a valid lastUpdated, got {last_updated!r}")
    return moment


def _time_property(name: str, local: datetime) -> str:
    # The second occurrence of an ambiguous fall-back time can only be written in UTC.
    if local.fold:
        return f"{name}:{local.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}"
    return f"{name};TZID={NY.key}:{local:%Y%m%dT%H%M%S}"


def _description(event: dict) -> str:
    parts = [event.get("description")]
    meta = []
    if event.get("eventType"):
        meta.append(str(event["eventType"]).title())
    styles = event.get("danceStyles")
    if isinstance(styles, list) and styles:
        meta.append(", ".join(str(s).replace("-", " ").title() for s in styles))
    if event.get("level") and event["level"] != "all-levels":
        meta.append(str(event["level"]).title())
    parts.append(" • ".join(meta))
    if event.get("cost"):
        parts.append(f"Cost: {event['cost']}")
    if is_safe_http_url(event.get("url")):
        parts.append(f"More info: {event['url']}")
    return "\n\n".join(str(p) for p in parts if p)


def _vevent(event: dict, uid: str, stamp: str) -> list:
    start_local, end_local, _, _ = resolve_effective_window(event)
    lines = ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{stamp}"]
    if event.get("startTime"):
        lines.append(_time_property("DTSTART", start_local))
        lines.append(_time_property("DTEND", end_local))
    else:
        lines.append(f"DTSTART;VALUE=DATE:{start_local:%Y%m%d}")
        lines.append(f"DTEND;VALUE=DATE:{end_local.date() + timedelta(days=1):%Y%m%d}")

    cancelled = event.get("status") == "cancelled"
    title = f"[CANCELLED] {event['title']}" if cancelled else event["title"]
    lines.append(f"SUMMARY:{escape_text(title)}")
    location = ", ".join(str(p) for p in (event.get("location"), event.get("address")) if p)
    if location:
        lines.append(f"LOCATION:{escape_text(location)}")
    description = _description(event)
    if description:
        lines.append(f"DESCRIPTION:{escape_text(description)}")
    if is_safe_http_url(event.get("url")):
        lines.append(f"URL:{event['url']}")
    if cancelled:
        lines.append("STATUS:CANCELLED")
    elif event.get("status") == "projected":
        lines.append("STATUS:TENTATIVE")
    lines.append("END:VEVENT")
    return lines


def render_ics(items: list, *, prodid: str, calendar_name: str, calendar_description: str,
               last_updated: str) -> str:
    """Render ``(event, uid)`` pairs. DTSTAMP comes only from ``last_updated``."""
    stamp = f"{required_timestamp(last_updated):%Y%m%dT%H%M%SZ}"
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:{prodid}",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{escape_text(calendar_name)}",
        f"X-WR-CALDESC:{escape_text(calendar_description)}",
        f"X-WR-TIMEZONE:{NY.key}",
        *_VTIMEZONE,
    ]
    for event, uid in items:
        lines.extend(_vevent(event, uid, stamp))
    lines.append("END:VCALENDAR")
    return "".join(fold_line(line) + "\r\n" for line in lines)


def render_feeds(items: list, feeds: tuple, *, prodid: str, calendar_name: str,
                 calendar_description: str, last_updated: str) -> dict:
    """Return ``{file: text}`` for every feed plus ``feeds.json``."""
    outputs, manifest = {}, []
    for feed in feeds:
        selected = [(event, uid) for event, uid in items if feed.includes(event)]
        name = calendar_name if feed.slug is None else f"{calendar_name} — {feed.name}"
        outputs[feed.file] = render_ics(
            selected, prodid=prodid, calendar_name=name,
            calendar_description=calendar_description, last_updated=last_updated)
        manifest.append(
            {"slug": feed.slug, "name": feed.name, "file": feed.file, "count": len(selected)})
    outputs["feeds.json"] = dump_json(manifest)
    return outputs
