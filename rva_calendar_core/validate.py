"""Three-stage event validation: structure, per-event quarantine, regression guard."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .schema import (
    DANCE_STYLES, EVENT_TYPES, LEVELS, NY, REGISTRATION_STATUSES, RICHMOND_CITIES, SLUG_RE,
    Profile, extract_host, get_profile, host_allowed, is_active_at, is_safe_http_url,
    normalize_event, normalize_host, parse_date, resolve_effective_window,
)

_RICHMOND_ZIP_RE = re.compile(r"\b23[0-3]\d{2}\b")
_RICHMOND_CITY_RE = re.compile(
    r"(?:^|,)\s*(?:" + "|".join(RICHMOND_CITIES) + r")\s*(?=$|,\s*(?:va\b|virginia\b)|\s(?:va|virginia)\b)",
    re.IGNORECASE,
)


@dataclass
class ValidationResult:
    ok: bool
    events: list = field(default_factory=list)
    quarantined: list = field(default_factory=list)  # [{"event": ..., "errors": [...]}]
    errors: list = field(default_factory=list)


def build_source_allowed_domains(sources_config: list) -> dict:
    """Map source id to its own host plus the configured ``allowedDomains``."""
    domains = {}
    for source in sources_config:
        hosts = {extract_host(source.get("url") or source.get("startUrl") or "")}
        extra = source.get("allowedDomains") or source.get("allowed_domains") or []
        hosts.update(normalize_host(d) for d in extra)
        domains[source["id"]] = hosts - {""}
    return domains


def load_events_file(path, require_array: bool = False):
    """Stage 1: read a top-level list or ``{"events": [...]}`` document."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if require_array and not isinstance(data, list):
        raise ValueError("top-level value must be an array")
    return data


def _in_richmond(event: dict, profile: Profile) -> bool:
    address = event.get("address") or ""
    if _RICHMOND_ZIP_RE.search(address) or _RICHMOND_CITY_RE.search(address):
        return True
    haystack = f"{address} {event.get('location') or ''}".lower()
    return any(venue.lower() in haystack for venue in profile.known_venues)


def _is_text_list(value) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _event_errors(raw: dict, event: dict, profile: Profile, domains, now_utc) -> list:
    errors = []
    for name in profile.required_fields:
        if raw.get(name) is None or raw.get(name) == "":
            errors.append(f"missing required field '{name}'")

    source = event["source"]
    if not isinstance(source, str) or not SLUG_RE.fullmatch(source):
        errors.append(f"source {source!r} is not a valid slug")
    if not isinstance(event["title"], str) or not event["title"]:
        errors.append("title is empty")
    for name in ("location", "address", "instructor"):
        if event.get(name) is not None and not isinstance(event[name], str):
            errors.append(f"{name} must be a string or null")
    for name in ("cost", "description"):
        if not isinstance(event[name], str):
            errors.append(f"{name} must be a string")
    cost_value = event["costValue"]
    if cost_value is not None and not (
        isinstance(cost_value, (int, float)) and not isinstance(cost_value, bool)
        and math.isfinite(cost_value) and cost_value >= 0
    ):
        errors.append("costValue must be a non-negative number or null")

    if not is_safe_http_url(event["sourceUrl"]):
        errors.append(f"sourceUrl {event['sourceUrl']!r} is not an http(s) URL")
    url = event["url"]
    if url == "":
        if not profile.allow_empty_url:
            errors.append("url is required")
    elif not is_safe_http_url(url):
        errors.append(f"url {url!r} is not an http(s) URL")

    if event["status"] not in tuple(profile.statuses):
        errors.append(f"status {event['status']!r} is not allowed")
    if event["registrationStatus"] not in tuple(REGISTRATION_STATUSES):
        errors.append(f"registrationStatus {event['registrationStatus']!r} is not allowed")
    for name in ("tentative", "dateTBA", "recurring"):
        if event.get(name) is not None and not isinstance(event[name], bool):
            errors.append(f"{name} must be a boolean")

    if event["date"] is None:
        if event.get("dateTBA") is not True:
            errors.append("date is required unless dateTBA is true")
    else:
        try:
            day = parse_date(event["date"])
            today = now_utc.astimezone(NY).date()
            if (day.year, day.month, day.day) > (today.year + 2, today.month, today.day):
                errors.append("date is more than 2 years ahead")
        except ValueError as exc:
            errors.append(str(exc))
    try:
        resolve_effective_window(event)
    except (ValueError, TypeError, OverflowError) as exc:
        errors.append(str(exc))

    if profile.name == "dance":
        styles = event.get("danceStyles")
        if not _is_text_list(styles) or not set(styles) <= DANCE_STYLES:
            errors.append(f"danceStyles {styles!r} is not a list of known styles")
        if event.get("eventType") not in tuple(EVENT_TYPES):
            errors.append(f"eventType {event.get('eventType')!r} is not allowed")
        if event.get("level") not in tuple(LEVELS):
            errors.append(f"level {event.get('level')!r} is not allowed")
        schedule = event.get("recurringSchedule")
        if schedule is not None and not isinstance(schedule, str):
            errors.append("recurringSchedule must be a string or null")
        if isinstance(event.get("address"), str) and not _in_richmond(event, profile):
            errors.append(f"address {event['address']!r} is not in the Richmond area")
    if event.get("tags") is not None and not _is_text_list(event["tags"]):
        errors.append("tags must be a list of strings")
    if (
        profile.name != "dance"
        and event.get("danceStyles") is not None
        and not _is_text_list(event["danceStyles"])
    ):
        errors.append("danceStyles must be a list of strings")

    if domains is not None:
        allowed = domains.get(source) if isinstance(source, str) else None
        if allowed is None:
            errors.append(f"source {source!r} has no configured domain allowlist")
        else:
            for name in ("url", "sourceUrl"):
                if event[name] and is_safe_http_url(event[name]):
                    host = extract_host(event[name])
                    if not host_allowed(host, allowed):
                        errors.append(f"{name} host {host!r} is not allowed for source {source!r}")
    return errors


def _regression_errors(previous, events, now_utc, allow_empty, allow_regression,
                       compare_projected: bool | None = None,
                       accounted_sources: set[str] | None = None) -> list:
    if accounted_sources:
        def unaccounted(rows):
            return [
                row for row in rows if isinstance(row, dict)
                and (not isinstance(row.get("source"), str) or row["source"] not in accounted_sources)
            ]

        previous = unaccounted(previous)
        events = unaccounted(events)

    def active(rows, skip_projected):
        return sum(
            1 for row in rows
            if isinstance(row, dict) and is_active_at(row, now_utc)
            and not (skip_projected and row.get("status") == "projected")
        )

    if compare_projected is None:
        skip_projected = not any(row.get("status") == "projected" for row in events)
    else:
        skip_projected = not compare_projected
    before = active(previous, skip_projected)
    after = active(events, skip_projected)
    if before > 0 and after == 0 and not (allow_empty and allow_regression):
        return [f"active events dropped from {before} to 0"]
    if before >= 2 and after < before // 2 and not allow_regression:
        return [f"active events dropped by more than 50% ({before} -> {after})"]
    return []


def validate_events(
    events,
    profile,
    *,
    source_allowed_domains: dict | None = None,
    previous_events: list | None = None,
    now_utc: datetime | None = None,
    allow_empty: bool = False,
    allow_regression: bool = False,
    strict: bool = False,
    compare_projected: bool | None = None,
    accounted_sources: set[str] | None = None,
) -> ValidationResult:
    profile = get_profile(profile)
    now_utc = now_utc or datetime.now(timezone.utc)
    if isinstance(events, dict):
        events = events.get("events")
    if not isinstance(events, list):
        return ValidationResult(False, errors=["events must be a list"])

    result = ValidationResult(True)
    for raw in events:
        if not isinstance(raw, dict):
            result.quarantined.append({"event": raw, "errors": ["event must be an object"]})
            continue
        event = normalize_event(raw, profile)
        errors = _event_errors(raw, event, profile, source_allowed_domains, now_utc)
        if errors:
            result.quarantined.append({"event": raw, "errors": errors})
        else:
            result.events.append(event)

    if strict and result.quarantined:
        result.errors.append(f"strict mode: {len(result.quarantined)} invalid event(s)")
    elif len(result.quarantined) * 2 > len(events):
        result.errors.append(f"{len(result.quarantined)} of {len(events)} events are invalid")
    if not result.events and not allow_empty:
        result.errors.append("no valid events")
    if previous_events is not None:
        result.errors.extend(_regression_errors(
            previous_events, result.events, now_utc, allow_empty, allow_regression,
            compare_projected=compare_projected, accounted_sources=accounted_sources))
    result.ok = not result.errors
    return result
