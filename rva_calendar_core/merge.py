"""Deterministic dedup, venue aliases, recurring projection and pruning."""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta

from .schema import NY, is_active_at, is_tentative, normalize_text, parse_date

log = logging.getLogger(__name__)

PROJECTION_WEEKS = 4

BURLESQUE_VENUE_ALIASES = {
    "basic city beer co": "basic city beer co",
    "basic city beer co southside": "basic city beer co",
    "basic city rva": "basic city beer co",
}

SOURCE_PRIORITY = (
    "dancespace", "rvaswing", "rvadance", "tadams", "westendballroom",
    "arthurmurray", "rigbysjig", "eventbrite",
)

_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_ORDINALS = {
    "1st": 1, "first": 1, "2nd": 2, "second": 2, "3rd": 3, "third": 3,
    "4th": 4, "fourth": 4, "last": -1,
}
_ORDINAL_PAIRS = {
    "1st-and-3rd": (1, 3), "first-and-third": (1, 3),
    "2nd-and-4th": (2, 4), "second-and-fourth": (2, 4),
}
_STATUS_RANK = {"cancelled": 0, "confirmed": 1, "projected": 2}


def sort_key(event: dict) -> tuple:
    return (
        event.get("date") or "9999-12-31",
        event.get("startTime") or "",
        (event.get("location") or "").lower(),
        (event.get("address") or "").lower(),
        (event.get("title") or "").lower(),
        event.get("source") or "",
    )


def prune_expired(events: list, now_utc: datetime) -> list:
    """Keep date-TBA events and events whose effective end has not passed."""
    return [event for event in events if is_active_at(event, now_utc)]


def dedup_key(event: dict, venue_aliases: dict | None = None) -> tuple:
    location = normalize_text(event.get("location"))
    location = (venue_aliases or {}).get(location, location)
    day = event.get("date")
    key = (day or "", location, event.get("startTime") or "")
    if not day or not location:
        key += (event.get("source") or "", normalize_text(event.get("title")))
    return key


def _dedup(events: list, venue_aliases) -> list:
    """Later rows win, except a tentative row never replaces a confirmed one."""
    seen: dict = {}
    for event in events:
        key = dedup_key(event, venue_aliases)
        if key not in seen or not is_tentative(event) or is_tentative(seen[key]):
            seen[key] = event
    return list(seen.values())


def tentative_promote(
    existing: list,
    incoming: list,
    *,
    now_utc: datetime,
    covered_sources: set | None = None,
    venue_aliases: dict | None = None,
) -> list:
    """Burlesque merge: replace not-yet-ended rows of covered sources, keep history."""
    if covered_sources is None:
        covered_sources = {event.get("source") for event in incoming}
    promoted = {
        (event.get("source"), event["date"][:7])
        for event in incoming
        if event.get("date")
        and not is_tentative(event)
        and event.get("source") in covered_sources
        and is_active_at(event, now_utc)
    }
    survivors = []
    for event in existing:
        if is_tentative(event):
            month = (event.get("source"), (event.get("date") or "")[:7])
            if (
                not event.get("dateTBA")
                and event.get("source") in covered_sources
                and is_active_at(event, now_utc)
                and month in promoted
            ):
                continue
        elif (
            event.get("status", "confirmed") == "confirmed"
            and event.get("source") in covered_sources
            and is_active_at(event, now_utc)
        ):
            continue
        survivors.append(event)
    return sorted(_dedup(survivors + list(incoming), venue_aliases), key=sort_key)


def replace_dedup(events: list, *, now_utc: datetime, venue_aliases: dict | None = None) -> list:
    """Figure Drawing merge: clean replace, dedup, prune."""
    return sorted(prune_expired(_dedup(events, venue_aliases), now_utc), key=sort_key)


# ── Dance ───────────────────────────────────────────────────────────────────

def _title_key(event: dict) -> str:
    words = normalize_text(event.get("title")).split()
    return " ".join(w for w in words if w not in ("cancelled", "canceled"))


def dance_key(event: dict) -> tuple:
    number = re.search(r"\d+", event.get("address") or "")
    place = number.group(0) if number else normalize_text(event.get("location"))
    return (event.get("date") or "", event.get("startTime") or "", place, _title_key(event))


def parse_schedule(schedule) -> tuple | None:
    """Return (kind, ordinals, weekday) or None for unsupported schedules."""
    text = str(schedule or "").strip().lower()
    head, _, day = text.rpartition("-")
    if day not in _WEEKDAYS:
        return None
    weekday = _WEEKDAYS.index(day)
    if head in ("every", "every-other"):
        return head, (), weekday
    if head in _ORDINALS:
        return "nth", (_ORDINALS[head],), weekday
    if head in _ORDINAL_PAIRS:
        return "nth", _ORDINAL_PAIRS[head], weekday
    return None


def _matches(day: date, kind: str, ordinals: tuple, seed: date) -> bool:
    if kind == "every":
        return True
    if kind == "every-other":
        return (day - seed).days % 14 == 0
    nth = (day.day - 1) // 7 + 1
    is_last = (day + timedelta(days=7)).month != day.month
    return nth in ordinals or (-1 in ordinals and is_last)


def _project(seed: dict, start: date, end: date):
    parsed = parse_schedule(seed.get("recurringSchedule"))
    if parsed is None:
        log.warning("unsupported recurringSchedule %r for %r; no projection",
                    seed.get("recurringSchedule"), seed.get("title"))
        return
    kind, ordinals, weekday = parsed
    seed_date = parse_date(seed["date"])
    day = start + timedelta(days=(weekday - start.weekday()) % 7)
    while day <= end:
        if day != seed_date and _matches(day, kind, ordinals, seed_date):
            copy = {**seed, "date": day.isoformat(), "status": "projected"}
            if seed.get("endDate"):
                copy["endDate"] = (parse_date(seed["endDate"]) + (day - seed_date)).isoformat()
            yield copy
        day += timedelta(days=7)


def dance_merge(
    rows: list,
    *,
    now_utc: datetime,
    reference_date: date | None = None,
    projection_weeks: int = PROJECTION_WEEKS,
    source_priority: tuple = SOURCE_PRIORITY,
) -> list:
    """Dedup accepted per-run rows, project recurring events and prune.

    ``rows`` must hold only rows accepted this run (fresh or fallback within the
    age cap). Every confirmed row with ``recurring`` seeds projections.
    """
    reference_date = reference_date or now_utc.astimezone(NY).date()

    def rank(event):
        source = event.get("source")
        priority = (source_priority.index(source) if source in source_priority
                    else len(source_priority))
        filled = sum(1 for value in event.values() if value is not None)
        return (_STATUS_RANK.get(event.get("status"), 1), priority, -filled)

    best: dict = {}
    for event in rows:
        key = dance_key(event)
        if key not in best or rank(event) < rank(best[key]):
            best[key] = event

    reserved = {k for k, e in best.items() if e.get("status") in ("confirmed", "cancelled")}
    seeds = [e for e in best.values()
             if e.get("recurring") is True and e.get("status") == "confirmed" and e.get("date")]
    end = reference_date + timedelta(weeks=projection_weeks)
    for seed in sorted(seeds, key=rank):
        for copy in _project(seed, reference_date, end):
            key = dance_key(copy)
            if key not in reserved:
                reserved.add(key)
                best[key] = copy
    return sorted(prune_expired(list(best.values()), now_utc), key=sort_key)
