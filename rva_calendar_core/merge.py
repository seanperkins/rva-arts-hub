"""Deterministic dedup, venue aliases, recurring projection and pruning."""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta

from urllib.parse import urlsplit

from .schema import (
    NY, extract_host, host_allowed, is_active_at, is_safe_http_url, is_tentative,
    normalize_text, normalize_venue_key, parse_date,
)

log = logging.getLogger(__name__)

PROJECTION_WEEKS = 4

BURLESQUE_VENUE_ALIASES = {
    "basic city beer co": "basic city beer co",
    "basic city beer co southside": "basic city beer co",
    "basic city rva": "basic city beer co",
    "strangeways brewing": "strangeways brewing",
    "strangeways brewing scotts addition": "strangeways brewing",
    "strangeways brewing rva scotts addition": "strangeways brewing",
    "the veil brewing co": "the veil brewing co",
    "the veil brewing co scotts addition": "the veil brewing co",
    "veil brewing": "the veil brewing co",
    "hardywood park craft brewery": "hardywood park craft brewery",
    "hardywood park craft brewery richmond": "hardywood park craft brewery",
    "reveler": "reveler experiences",
    "reveler experiences": "reveler experiences",
    "révéler": "reveler experiences",
    "révéler experiences": "reveler experiences",
}

AGGREGATOR_SOURCES = frozenset({
    "brm-linktree",
    "richmond-cultureworks",
    "cultureworks-comedy",
    "cultureworks-drag",
    "outrva",
    "visit-richmond-va",
    "styleweekly-calendar",
    "rva-burlesque-instagram",
    "eventbrite",
})

TICKETING_DOMAINS = frozenset({
    "eventbrite.com",
    "buytickets.at",
    "tickettailor.com",
    "ticketspice.com",
    "zeffy.com",
    "etix.com",
    "ludus.com",
    "square.site",
    "ovationtix.com",
    "showclix.com",
    "tixr.com",
    "eventeny.com",
    "dice.fm",
    "vivenu.com",
    "vivenushop.com",
    "humanitix.com",
    "sickening.events",
    "vbotickets.com",
    "seatengine.com",
    "our.show",
    "crowdwork.com",
    "ticketleap.com",
})

_CITY_ONLY_VENUES = frozenset({"", "richmond", "richmond va", "richmond virginia"})
_GENERIC_LISTING_PATHS = frozenset({
    "", "/", "/events", "/calendar", "/happenings", "/schedule", "/tickets",
})
_TITLE_STOPWORDS = frozenset({
    "the", "a", "an", "and", "of", "at", "in", "on", "for", "to", "with", "by",
    "presents", "present", "night", "show", "shows", "rva", "richmond", "18",
})
_GENERIC_SCENE_WORDS = frozenset({
    "burlesque", "cabaret", "variety", "dance", "figure", "drawing", "class",
    "social", "party", "holiday", "christmas", "halloween", "friday", "saturday",
    "sunday", "thursday", "monday", "tuesday", "wednesday", "first", "second",
    "third", "fourth", "annual", "monthly", "weekly", "event", "events", "music",
    "live", "drag", "comedy", "brunch", "bingo", "festival", "edition", "revue",
})
_MAX_TIME_DIFF_MINUTES = 90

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


def _venue_name(event: dict, venue_aliases: dict | None = None) -> str:
    location = normalize_text(event.get("location"))
    location = (venue_aliases or {}).get(location, location)
    return "" if location in _CITY_ONLY_VENUES else location


def _street_key(event: dict) -> str:
    key = normalize_venue_key(event.get("address"))
    return key if any(ch.isdigit() for ch in key) else ""


def _same_venue(a: dict, b: dict, venue_aliases: dict | None = None) -> bool:
    va, vb = _venue_name(a, venue_aliases), _venue_name(b, venue_aliases)
    if not (va and vb):
        return False
    if va == vb:
        return True
    sa, sb = _street_key(a), _street_key(b)
    return bool(sa and sb and sa == sb and _titles_match(a, b))


def _venues_conflict(a: dict, b: dict, venue_aliases: dict | None = None) -> bool:
    has_a = bool(_venue_name(a, venue_aliases) or _street_key(a))
    has_b = bool(_venue_name(b, venue_aliases) or _street_key(b))
    return has_a and has_b and not _same_venue(a, b, venue_aliases)


def _time_minutes(value) -> int | None:
    match = re.fullmatch(r"(\d{2}):(\d{2})", str(value or "").strip())
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    return hour * 60 + minute if 0 <= hour <= 23 and 0 <= minute <= 59 else None


def _url_tier(url) -> int:
    if not is_safe_http_url(url):
        return 0
    parts = urlsplit(url)
    host = extract_host(url)
    path = (parts.path or "").rstrip("/").lower()
    if path and host_allowed(host, TICKETING_DOMAINS):
        return 3
    if path and path not in _GENERIC_LISTING_PATHS:
        return 2
    return 1


def _canonical_event_url(url) -> str:
    if _url_tier(url) < 2:
        return ""
    parts = urlsplit(url)
    host = extract_host(url)
    path = (parts.path or "").rstrip("/").lower()
    return f"{host}{path}"


def _title_tokens(text: str) -> set[str]:
    return {
        tok for tok in normalize_text(text).split()
        if len(tok) >= 3 and tok not in _TITLE_STOPWORDS and not (len(tok) == 4 and tok.isdigit())
    }


def _titles_match(a: dict, b: dict) -> bool:
    ta, tb = normalize_text(a.get("title")), normalize_text(b.get("title"))
    if not ta or not tb:
        return False
    if ta == tb:
        return True
    if (len(ta) >= 6 and ta in tb) or (len(tb) >= 6 and tb in ta):
        return True
    sa, sb = _title_tokens(ta), _title_tokens(tb)
    if sa and sb:
        overlap = sa & sb
        if len(overlap) >= 2 and len(overlap) / min(len(sa), len(sb)) >= 0.5:
            return True
        if any(len(tok) >= 5 and tok not in _GENERIC_SCENE_WORDS for tok in overlap):
            return True
    da, db = normalize_text(a.get("description")), normalize_text(b.get("description"))
    if (len(ta) >= 6 and ta in db) or (len(tb) >= 6 and tb in da):
        return True
    return False


def _is_same_event(a: dict, b: dict, venue_aliases: dict | None = None) -> bool:
    day_a, day_b = a.get("date"), b.get("date")
    if not day_a or day_a != day_b:
        return False

    same_venue = _same_venue(a, b, venue_aliases)
    ta, tb = a.get("startTime") or "", b.get("startTime") or ""
    if same_venue and ta == tb:
        return True

    ma, mb = _time_minutes(ta), _time_minutes(tb)
    times_close = (ma is None or mb is None) or abs(ma - mb) <= _MAX_TIME_DIFF_MINUTES
    if not times_close:
        return False

    if same_venue and _titles_match(a, b):
        return True

    ua, ub = _canonical_event_url(a.get("url")), _canonical_event_url(b.get("url"))
    if ua and ua == ub and not _venues_conflict(a, b, venue_aliases) and _titles_match(a, b):
        return True
    return False


def _richness(event: dict, venue_aliases: dict | None = None) -> tuple:
    return (
        0 if is_tentative(event) else 1,
        0 if event.get("source") in AGGREGATOR_SOURCES else 1,
        1 if event.get("startTime") else 0,
        1 if (event.get("cost") or event.get("costValue") is not None) else 0,
        1 if _street_key(event) else 0,
        1 if _venue_name(event, venue_aliases) else 0,
        _url_tier(event.get("url")),
        len((event.get("description") or "").strip()),
    )


def _url_allowed_for_source(url: str, source_id: str | None,
                            source_allowed_domains: dict | None) -> bool:
    if not is_safe_http_url(url):
        return False
    if source_allowed_domains is None:
        return True
    return host_allowed(extract_host(url), source_allowed_domains.get(source_id or "", set()))


def _merge_pair(
    existing: dict,
    incoming: dict,
    *,
    venue_aliases: dict | None = None,
    source_allowed_domains: dict | None = None,
) -> dict:
    if is_tentative(existing) != is_tentative(incoming):
        primary, secondary = (incoming, existing) if is_tentative(existing) else (existing, incoming)
    elif existing.get("source") == incoming.get("source"):
        primary, secondary = incoming, existing
    elif _richness(incoming, venue_aliases) > _richness(existing, venue_aliases):
        primary, secondary = incoming, existing
    else:
        primary, secondary = existing, incoming

    merged = dict(primary)
    primary_source = merged.get("source")

    # Prefer a specific show title over a bare producer name when the venue only listed the producer.
    pt, st = normalize_text(merged.get("title")), normalize_text(secondary.get("title"))
    sd = normalize_text(secondary.get("description"))
    if (not pt and st) or (len(pt) >= 6 and st and pt not in st and pt in sd and len(st) > len(pt)):
        merged["title"] = secondary["title"]

    if not merged.get("startTime") and secondary.get("startTime"):
        merged["startTime"] = secondary["startTime"]
        if not merged.get("endTime") and secondary.get("endTime"):
            merged["endTime"] = secondary["endTime"]
    elif (
        not merged.get("endTime")
        and secondary.get("endTime")
        and merged.get("startTime") == secondary.get("startTime")
    ):
        merged["endTime"] = secondary["endTime"]

    if not merged.get("cost") and merged.get("costValue") is None:
        if secondary.get("cost"):
            merged["cost"] = secondary["cost"]
        if secondary.get("costValue") is not None:
            merged["costValue"] = secondary["costValue"]
    elif merged.get("costValue") is None and secondary.get("costValue") is not None:
        merged["costValue"] = secondary["costValue"]

    if not _street_key(merged) and _street_key(secondary):
        merged["address"] = secondary["address"]
    elif not (merged.get("address") or "").strip() and secondary.get("address"):
        merged["address"] = secondary["address"]

    if not _venue_name(merged, venue_aliases) and _venue_name(secondary, venue_aliases):
        merged["location"] = secondary["location"]

    pdesc = (merged.get("description") or "").strip()
    sdesc = (secondary.get("description") or "").strip()
    if not pdesc and sdesc:
        merged["description"] = secondary["description"]
    elif (
        sdesc
        and "listed on the" in pdesc.lower()
        and "listed on the" not in sdesc.lower()
        and len(sdesc) >= len(pdesc)
    ):
        merged["description"] = secondary["description"]

    if (merged.get("registrationStatus") or "unknown") == "unknown":
        sec_reg = secondary.get("registrationStatus")
        if sec_reg and sec_reg != "unknown":
            merged["registrationStatus"] = sec_reg

    if not merged.get("instructor") and secondary.get("instructor"):
        merged["instructor"] = secondary["instructor"]

    ptags = list(merged.get("tags") or [])
    stags = list(secondary.get("tags") or [])
    if stags:
        seen_tags = {str(t).lower() for t in ptags}
        for tag in stags:
            if str(tag).lower() not in seen_tags:
                ptags.append(tag)
                seen_tags.add(str(tag).lower())
        merged["tags"] = ptags

    purl, surl = merged.get("url") or "", secondary.get("url") or ""
    if (
        _url_tier(surl) > _url_tier(purl)
        and _url_allowed_for_source(surl, primary_source, source_allowed_domains)
    ):
        merged["url"] = surl

    return merged


def dedup_and_merge(
    events: list,
    venue_aliases: dict | None = None,
    *,
    source_allowed_domains: dict | None = None,
) -> list:
    """Deduplicate same-event rows across sources and merge their richest fields."""
    merged: list[dict] = []
    for event in events:
        match_idx = None
        for idx, existing in enumerate(merged):
            if _is_same_event(existing, event, venue_aliases):
                match_idx = idx
                break
        if match_idx is None:
            merged.append(dict(event))
        else:
            merged[match_idx] = _merge_pair(
                merged[match_idx],
                event,
                venue_aliases=venue_aliases,
                source_allowed_domains=source_allowed_domains,
            )
    return merged


def _dedup(events: list, venue_aliases, source_allowed_domains: dict | None = None) -> list:
    """Backwards-compatible alias for ``dedup_and_merge``."""
    return dedup_and_merge(
        events, venue_aliases, source_allowed_domains=source_allowed_domains
    )


def tentative_promote(
    existing: list,
    incoming: list,
    *,
    now_utc: datetime,
    covered_sources: set | None = None,
    venue_aliases: dict | None = None,
    source_allowed_domains: dict | None = None,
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
            if not event.get("dateTBA") and is_active_at(event, now_utc) and month in promoted:
                continue
        elif (
            event.get("status", "confirmed") == "confirmed"
            and event.get("source") in covered_sources
            and is_active_at(event, now_utc)
        ):
            continue
        survivors.append(event)
    return sorted(
        dedup_and_merge(
            survivors + list(incoming),
            venue_aliases,
            source_allowed_domains=source_allowed_domains,
        ),
        key=sort_key,
    )


def replace_dedup(
    events: list,
    *,
    now_utc: datetime,
    venue_aliases: dict | None = None,
    source_allowed_domains: dict | None = None,
) -> list:
    """Figure Drawing merge: clean replace, dedup, prune."""
    return sorted(
        prune_expired(
            dedup_and_merge(
                events, venue_aliases, source_allowed_domains=source_allowed_domains
            ),
            now_utc,
        ),
        key=sort_key,
    )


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
