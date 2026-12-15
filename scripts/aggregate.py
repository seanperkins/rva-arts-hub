#!/usr/bin/env python3
"""Aggregate external calendars and native scenes into Hub data and feeds."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from rva_calendar_core.cache import (  # noqa: E402
    atomic_write_batch, dump_json, format_utc, parse_timestamp, read_json,
)
from hub_lib.neighborhoods import NEIGHBORHOOD_IDS, classify_neighborhood  # noqa: E402
from rva_calendar_core.geocode import merge_venues  # noqa: E402
from rva_calendar_core.ics import (  # noqa: E402
    HUB_DOMAIN, FeedSpec, assign_canonical_uids, bounded_slug, render_feeds,
)
from rva_calendar_core.lock import PipelineLock  # noqa: E402
from rva_calendar_core.merge import dance_key, dedup_and_merge, sort_key  # noqa: E402
from rva_calendar_core.rss import render_rss  # noqa: E402
from rva_calendar_core.schema import (  # noqa: E402
    NY, PROFILES, SLUG_RE, clean_text, is_active_at, is_safe_http_url, is_tentative,
    normalize_address, normalize_event, normalize_venue_key, occurrence_discriminator,
    parse_date, resolve_effective_window,
)
from rva_calendar_core.validate import validate_events  # noqa: E402
from scenes.registry import ALL_SCENES, NATIVE_PROFILES, NATIVE_SCENE_IDS, SCENE_IDS  # noqa: E402

PAGES_HOST = "seanperkins.github.io"
HUB_NAME = "RVA Indie Arts Hub"
HUB_SITE_URL = "https://rva-arts-hub.netlify.app/"
HUB_DESCRIPTION = "Indie arts events across Richmond, VA."
PRODID = "-//RVA Indie Arts Hub//Calendar//EN"
USER_AGENT = "RVAArtsHub/1.0 (+https://github.com/seanperkins/rva-arts-hub)"
TIMEOUT_SECONDS = 15
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
MAX_ERROR_CHARS = 500
SOURCE_STATUSES = frozenset({"ok", "empty", "cached-fallback", "failed"})
FAILED_INGEST = ("cached-fallback", "failed")
# Allowance for a vertical's clock running ahead before its timestamp is ignored.
CLOCK_SKEW = timedelta(days=1)
ARCHIVE_RETENTION_DAYS = 365
_ARCHIVE_STR_FIELDS = (
    "startTime", "endTime", "location", "address", "source",
    "description", "cost", "url", "instructor", "eventType", "level", "status",
)
_ARCHIVE_LIST_FIELDS = ("tags", "danceStyles")


@dataclass(frozen=True)
class Scene:
    scene: str
    label: str
    site_url: str


@dataclass(frozen=True)
class Vertical(Scene):
    """An independently published source calendar."""

    repo_dir: str

    def data_url(self, name: str) -> str:
        return f"{self.site_url}data/{name}.json"


VERTICALS = {
    v.scene: v for v in (
        Vertical("burlesque", "Burlesque", f"https://{PAGES_HOST}/rva-burlesque-calendar/",
                 "rva-burlesque-calendar"),
        Vertical("dance", "Social Dance", f"https://{PAGES_HOST}/rva-dance-calendar/",
                 "rva-dance-calendar"),
        Vertical("figure-drawing", "Figure Drawing", f"https://{PAGES_HOST}/rva-figure-drawing/",
                 "rva-figure-drawing-calendar"),
    )
}
SCENES = {
    row["id"]: VERTICALS.get(row["id"], Scene(row["id"], row["label"], HUB_SITE_URL))
    for row in ALL_SCENES
}
SCENE_PROFILES = {**PROFILES, **NATIVE_PROFILES}


@dataclass
class SceneResult:
    status: str
    events: list
    last_updated: str | None
    sources: list
    quarantined: int = 0
    ended_events: list = field(default_factory=list)


def warn(message: str) -> None:
    print(f"warning: {message}", file=sys.stderr)


# ── Remote and local reads ──────────────────────────────────────────────────

def _require_https(url: str) -> None:
    if urlsplit(url).scheme.lower() != "https":
        raise ValueError(f"refusing non-https URL: {url!r}")


class PinnedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follow redirects only to https URLs on the Pages host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _require_https(newurl)
        if urlsplit(newurl).netloc.lower() != PAGES_HOST:
            raise ValueError(f"refusing off-host redirect to {newurl!r}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _read_capped(response) -> bytes:
    declared = response.headers.get("Content-Length")
    if declared and declared.isdigit() and int(declared) > MAX_RESPONSE_BYTES:
        raise ValueError(f"response declares {declared} bytes, over the size cap")
    body = response.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise ValueError("response is over the size cap")
    return body


def fetch_https(url: str) -> bytes:
    _require_https(url)
    opener = urllib.request.build_opener(PinnedRedirectHandler)
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
        return _read_capped(response)


def _finite(text: str) -> float | None:
    number = float(text)
    return number if math.isfinite(number) else None


def _scrub(value):
    """Replace lone surrogates, which cannot be written back out as UTF-8."""
    if isinstance(value, str):
        return value.encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, list):
        return [_scrub(item) for item in value]
    if isinstance(value, dict):
        return {_scrub(k): _scrub(v) for k, v in value.items()}
    return value


def parse_payload(raw: bytes):
    """Parse untrusted JSON, nulling NaN and Infinity so browsers can read the output."""
    return _scrub(json.loads(
        raw.decode("utf-8"), parse_constant=lambda _: None, parse_float=_finite))


def local_reader(data_dir: Path):
    return lambda name: parse_payload((data_dir / f"{name}.json").read_bytes())


def make_reader(vertical: Vertical, mode: str, sites_root: Path, fetcher):
    """Return ``read(name)`` for one vertical's ``<name>.json``."""
    data_dir = sites_root / vertical.repo_dir / "site" / "data"
    if mode == "auto":
        mode = "local" if (data_dir / "events.json").is_file() else "remote"
    if mode == "local":
        return local_reader(data_dir)
    return lambda name: parse_payload(fetcher(vertical.data_url(name)))


# ── Sanitizing ingested data ────────────────────────────────────────────────

def _timestamp(value, now_utc: datetime) -> str | None:
    moment = parse_timestamp(value)
    if moment is None or moment > now_utc + CLOCK_SKEW:
        return None
    return format_utc(moment)


def hub_event(event: dict, metadata: Scene) -> dict:
    """Apply Hub-owned metadata to a validated event."""
    out = dict(event)
    scene, source = metadata.scene, out["source"]
    digest = hashlib.sha1("|".join((
        scene, source, str(out["date"]), str(out["startTime"]), occurrence_discriminator(out),
    )).encode("utf-8")).hexdigest()[:8]
    start = (out["startTime"] or "0000").replace(":", "")
    out.update(
        scene=scene,
        sceneLabel=metadata.label,
        verticalUrl=metadata.site_url,
        venueKey=normalize_venue_key(out["address"]),
        id=f"{scene}:{bounded_slug(source)}:{out['date'] or 'tba'}:{start}:{digest}",
    )
    return out


def clean_sources(payload, scene: str, now_utc: datetime) -> list:
    """Whitelist the fields of a vertical's ``health.json`` source list."""
    rows = payload.get("sources") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise ValueError('health.json needs a "sources" list')
    sources = []
    for row in rows:
        source_id = row.get("id") if isinstance(row, dict) else None
        if not isinstance(source_id, str) or not SLUG_RE.fullmatch(source_id):
            continue
        status, count, error = row.get("status"), row.get("eventCount"), row.get("error")
        entry = {
            "id": source_id,
            "source": source_id,
            "scene": scene,
            "status": status if status in tuple(SOURCE_STATUSES) else "unknown",
            "eventCount": count if type(count) is int and count >= 0 else 0,
            "lastSuccessAt": _timestamp(row.get("lastSuccessAt"), now_utc),
        }
        if isinstance(error, str) and error:
            entry["error"] = clean_text(error)[:MAX_ERROR_CHARS]
        sources.append(entry)
    return sorted(sources, key=lambda s: s["id"])


def _is_coordinate(value, limit: int) -> bool:
    return type(value) in (int, float) and -limit <= value <= limit


def clean_venues(payload) -> dict:
    """Return ``{address: venue}`` for the entries with usable coordinates."""
    if not isinstance(payload, dict):
        raise ValueError("venues.json must be an object")
    venues = {}
    for key, entry in payload.items():
        if not isinstance(entry, dict):
            continue
        lat, lng = entry.get("lat"), entry.get("lng")
        address = entry.get("address")
        address = normalize_address(address if isinstance(address, str) and address else key)
        if not (_is_coordinate(lat, 90) and _is_coordinate(lng, 180)
                and normalize_venue_key(address)):
            continue
        location = entry.get("location")
        venues[address] = {
            "location": clean_text(location).strip() if isinstance(location, str) else None,
            "address": address,
            "lat": lat,
            "lng": lng,
        }
    return venues


# ── Previous Hub output ─────────────────────────────────────────────────────

def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def load_previous(output_dir: Path) -> dict:
    """Return each scene's last scraped events, timestamp and source list.

    Prefers ``scraped-events.json`` (pre-manual snapshot) so manual deletions
    and edits still take effect during a scene outage; falls back to
    ``events.json`` excluding standalone ``manual`` rows on older checkouts.
    """
    scraped_doc = _dict(read_json(output_dir / "scraped-events.json"))
    events_doc = _dict(read_json(output_dir / "events.json"))
    health = _dict(_dict(read_json(output_dir / "health.json")).get("scenes"))
    meta = _dict(events_doc.get("scenes"))
    scraped_rows = scraped_doc.get("events")
    if isinstance(scraped_rows, list):
        rows = [r for r in scraped_rows if isinstance(r, dict)]
    else:
        raw_rows = events_doc.get("events")
        rows = [
            r for r in raw_rows
            if isinstance(r, dict) and r.get("source") != "manual"
        ] if isinstance(raw_rows, list) else []
    previous = {}
    for scene in SCENES:
        scene_health = _dict(health.get(scene))
        sources = scene_health.get("sources")
        previous[scene] = SceneResult(
            status="",
            events=[r for r in rows if r.get("scene") == scene],
            last_updated=(scene_health.get("lastSuccessAt")
                          or _dict(meta.get(scene)).get("lastUpdated")),
            sources=sources if isinstance(sources, list) else [],
        )
    return previous


def load_previous_archive(output_dir: Path) -> tuple[list[dict], dict | None]:
    """Return ``(scrubbed_events, raw_doc)`` from ``archive.json`` or ``([], None)``."""
    raw = read_json(output_dir / "archive.json")
    if not isinstance(raw, dict) or not isinstance(raw.get("events"), list):
        return [], None
    return [_scrub(r) for r in raw["events"] if isinstance(r, dict)], raw


def load_previous_published_events(output_dir: Path) -> list[dict]:
    """Return previously published events from ``events.json`` (including manual rows)."""
    raw = _dict(read_json(output_dir / "events.json")).get("events")
    if not isinstance(raw, list):
        return []
    return [_scrub(r) for r in raw if isinstance(r, dict)]


# ── Ingest ──────────────────────────────────────────────────────────────────

def ingest_scene(metadata: Scene, read, previous: SceneResult, now_utc: datetime,
                 include_past: bool) -> SceneResult:
    """Read and re-validate one scene, keeping its previous data when that fails."""
    scene = metadata.scene
    quarantined, failed = 0, False
    try:
        payload = read("events")
        if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
            raise ValueError('events.json needs an object with an "events" list')
        result = validate_events(
            payload["events"], SCENE_PROFILES[scene], source_allowed_domains=None, now_utc=now_utc,
            allow_empty=True, strict=False)
        quarantined = len(result.quarantined)
        if not result.ok:
            raise ValueError("; ".join(result.errors))
        events = [hub_event(event, metadata) for event in result.events]
        last_updated = _timestamp(payload.get("lastUpdated"), now_utc) or previous.last_updated
    except Exception as exc:  # any bad scene falls back without affecting the others
        warn(f"{scene}: events unavailable ({type(exc).__name__}: {exc})")
        failed = True
        events, last_updated = previous.events, previous.last_updated

    sources = previous.sources
    all_sources_failed = False
    if not failed:
        try:
            sources = clean_sources(read("health"), scene, now_utc)
            all_sources_failed = scene in NATIVE_PROFILES and bool(sources) and all(
                source["status"] == "failed" for source in sources)
        except Exception as exc:
            warn(f"{scene}: health.json unavailable ({type(exc).__name__}: {exc})")

    day_start = datetime.combine(now_utc.astimezone(NY).date(), time.min, NY)
    retained = [event for event in events if is_active_at(event, day_start)]
    ended = [event for event in events if not is_active_at(event, day_start)]
    if failed or (all_sources_failed and not retained):
        status = "cached-fallback" if retained else "failed"
    else:
        status = "ok" if retained else "empty"
    return SceneResult(
        status, events if include_past else retained, last_updated, sources, quarantined,
        ended_events=[] if include_past else ended)


def ingest_venues(readers: dict, existing: dict) -> dict:
    venues = merge_venues(existing, {})
    for scene, read in readers.items():
        try:
            venues = merge_venues(venues, clean_venues(read("venues")))
        except Exception as exc:
            warn(f"{scene}: venues.json unavailable ({type(exc).__name__}: {exc})")
    return venues


def _load_manual_events_split(
    path: Path, venues: dict, now_utc: datetime,
) -> tuple[dict, dict, bool]:
    """Validate manual rows individually; return ``(active_by_scene, ended_by_scene, parsed_ok)``."""
    try:
        payload = parse_payload(path.read_bytes())
        rows = _dict(payload).get("events")
        if not isinstance(rows, list):
            raise ValueError('manual-events.json needs an "events" list')
    except (OSError, ValueError, RecursionError) as exc:
        warn(f"{path.name} unavailable ({exc})")
        return {}, {}, False

    day_start = datetime.combine(now_utc.astimezone(NY).date(), time.min, NY)
    active_events: dict[str, list] = {}
    ended_events: dict[str, list] = {}
    for index, row in enumerate(rows, start=1):
        scene = _dict(row).get("scene")
        if scene not in SCENE_IDS:
            warn(f"{path.name} row {index}: unknown scene {scene!r}")
            continue
        row = dict(row)
        row.setdefault("source", "manual")
        row.setdefault("sourceUrl", HUB_SITE_URL)
        url = row.get("url")
        if not is_safe_http_url(row["sourceUrl"]) or (
                url not in (None, "") and not is_safe_http_url(url)):
            warn(f"{path.name} row {index}: unsafe sourceUrl or url")
            continue
        if scene == "dance":
            row.update(
                url=url or row["sourceUrl"],
                description=row.get("description") or row.get("title"),
                danceStyles=row.get("danceStyles") or ["other"],
                eventType=row.get("eventType") or "social",
                level=row.get("level") or "all-levels",
                status=row.get("status") or "confirmed",
            )
        required = ("date", "location", "address")
        if any(not isinstance(row.get(key), str) or not row[key].strip() for key in required):
            warn(f"{path.name} row {index}: date, location and address are required")
            continue
        try:
            result = validate_events(
                [row], SCENE_PROFILES[scene], source_allowed_domains=None, allow_empty=True,
                allow_regression=True, now_utc=now_utc)
        except (ValueError, TypeError, OverflowError) as exc:
            warn(f"{path.name} row {index}: {exc}")
            continue
        if not result.ok:
            errors = result.quarantined[0]["errors"] if result.quarantined else result.errors
            warn(f"{path.name} row {index}: {', '.join(errors)}")
            continue
        event, = result.events
        lat, lng = event.pop("lat", None), event.pop("lng", None)
        if event.get("neighborhood") not in NEIGHBORHOOD_IDS:
            event.pop("neighborhood", None)
        if is_active_at(event, day_start):
            venue_key = normalize_venue_key(event["address"])
            if (venue_key and type(lat) in (int, float) and type(lng) in (int, float)
                    and 37.25 <= lat <= 37.80 and -77.75 <= lng <= -77.15):
                venues.setdefault(venue_key, {
                    "address": event["address"], "location": event["location"], "lat": lat, "lng": lng,
                })
            active_events.setdefault(scene, []).append(event)
        else:
            ended_events.setdefault(scene, []).append(event)
    return active_events, ended_events, True


def _load_manual_events(path: Path, venues: dict, now_utc: datetime) -> tuple[dict, bool]:
    """Validate manual rows individually; return ``(by_scene, parsed_ok)``."""
    active, _, ok = _load_manual_events_split(path, venues, now_utc)
    return active, ok


def ingest_manual_events(path: Path, venues: dict, now_utc: datetime) -> dict:
    """Validate manual rows individually before using any of their data."""
    return _load_manual_events(path, venues, now_utc)[0]


# ── Outputs ─────────────────────────────────────────────────────────────────

def _occurrence_sig(event: dict) -> tuple:
    return (
        event.get("scene"),
        event.get("source") or "",
        event.get("date"),
        event.get("endDate"),
        event.get("startTime"),
        event.get("endTime"),
        occurrence_discriminator(event),
    )


def _window_utc(event: dict) -> tuple[datetime, datetime] | None:
    if event.get("dateTBA"):
        return None
    try:
        window = resolve_effective_window(event)
    except (ValueError, TypeError, OverflowError):
        return None
    if window is None:
        return None
    return window[2], window[3]


def _valid_archive_candidate(
    raw, now_utc_cmp: datetime, cutoff_utc: datetime, venues: dict,
) -> dict | None:
    if not isinstance(raw, dict):
        return None
    event = dict(_scrub(raw))
    scene = event.get("scene")
    if not isinstance(scene, str) or scene not in SCENES:
        return None
    event_id = event.get("id")
    if not isinstance(event_id, str) or not event_id:
        return None
    if not isinstance(event.get("title"), str):
        return None
    if any(event.get(k) is not None and not isinstance(event.get(k), str)
           for k in _ARCHIVE_STR_FIELDS):
        return None
    if any(event.get(k) is not None and (
            not isinstance(event.get(k), list)
            or any(not isinstance(v, str) for v in event[k]))
           for k in _ARCHIVE_LIST_FIELDS):
        return None
    uid = event.get("uid")
    if not isinstance(uid, str) or not uid:
        event.pop("uid", None)
    bounds = _window_utc(event)
    if bounds is None:
        return None
    _, end_utc = bounds
    if not (cutoff_utc <= end_utc < now_utc_cmp):
        return None
    neighborhood = event.get("neighborhood")
    if not isinstance(neighborhood, str) or neighborhood not in NEIGHBORHOOD_IDS:
        event["neighborhood"] = classify_neighborhood(event, venues)
    return event


def assign_event_uids(
    events: list,
    now_utc: datetime,
    *,
    reserved_ids: set[str] | None = None,
    reserved_uids: set[str] | None = None,
    prior_published: list[dict] | None = None,
) -> list:
    for event in events:
        event.pop("uid", None)

    claimed_ids: set[str] = set(reserved_ids or ())
    claimed_uids: set[str] = set(reserved_uids or ())
    batch_claimed_ids: set[str] = set()
    batch_claimed_uids: set[str] = set()
    locked_id_idx: set[int] = set()
    locked_uid_idx: set[int] = set()

    if prior_published:
        prior_by_sig: dict[tuple, list[dict]] = {}
        valid_priors: list[dict] = []
        for prior in prior_published:
            if not isinstance(prior, dict):
                continue
            pid = prior.get("id")
            if not isinstance(pid, str) or not pid or not isinstance(prior.get("scene"), str):
                continue
            try:
                sig = _occurrence_sig(prior)
                hash(sig)
            except (TypeError, AttributeError):
                continue
            prior_by_sig.setdefault(sig, []).append(prior)
            valid_priors.append(prior)

        used_priors: set[int] = set()
        prior_ids_by_obj = {id(p): i for i, p in enumerate(valid_priors)}

        def _lock_prior(idx: int, event: dict, chosen: dict) -> None:
            event["id"] = chosen["id"]
            claimed_ids.add(chosen["id"])
            batch_claimed_ids.add(chosen["id"])
            locked_id_idx.add(idx)
            used_priors.add(prior_ids_by_obj[id(chosen)])
            puid = chosen.get("uid")
            if (isinstance(puid, str) and puid and puid not in batch_claimed_uids
                    and not event.get("dateTBA") and not is_tentative(event)
                    and event.get("date")):
                event["uid"] = puid
                claimed_uids.add(puid)
                batch_claimed_uids.add(puid)
                locked_uid_idx.add(idx)

        # Phase A1: exact occurrence signature rebinding across the full batch.
        for idx, event in enumerate(events):
            bucket = prior_by_sig.get(_occurrence_sig(event))
            if not bucket:
                continue
            chosen = None
            for pos, prior in enumerate(bucket):
                if prior["id"] not in batch_claimed_ids:
                    chosen = bucket.pop(pos)
                    break
            if chosen is not None:
                _lock_prior(idx, event, chosen)

        # Phase A2: unambiguous effective-UTC-window rebinding (e.g. implicit -> explicit endTime).
        for idx, event in enumerate(events):
            if idx in locked_id_idx:
                continue
            ev_win = _window_utc(event)
            if ev_win is None:
                continue
            ev_base = (
                event.get("scene"), event.get("source") or "", event.get("date"),
                event.get("startTime"), occurrence_discriminator(event),
            )
            matches = [
                prior for p_idx, prior in enumerate(valid_priors)
                if p_idx not in used_priors
                and prior["id"] not in batch_claimed_ids
                and (
                    prior.get("scene"), prior.get("source") or "", prior.get("date"),
                    prior.get("startTime"), occurrence_discriminator(prior),
                ) == ev_base
                and _window_utc(prior) == ev_win
            ]
            if len(matches) == 1:
                _lock_prior(idx, event, matches[0])

    unlocked_base_ids = {events[i]["id"] for i in range(len(events)) if i not in locked_id_idx}
    all_taken_ids = claimed_ids | unlocked_base_ids
    occurrences: dict[str, int] = {}
    for idx, event in enumerate(events):
        if idx in locked_id_idx:
            continue
        base = event["id"]
        occurrence = occurrences.get(base, 0) + 1
        if occurrence == 1 and base not in claimed_ids:
            chosen_id = base
        else:
            counter = max(occurrence, 2)
            while f"{base}:{counter}" in all_taken_ids:
                counter += 1
            chosen_id = f"{base}:{counter}"
            occurrence = counter
        event["id"] = chosen_id
        claimed_ids.add(chosen_id)
        all_taken_ids.add(chosen_id)
        occurrences[base] = occurrence

    unlocked_for_uid = [events[i] for i in range(len(events)) if i not in locked_uid_idx]
    uid_registry = {f"reserved|{i}": {"uid": uid} for i, uid in enumerate(sorted(claimed_uids))}
    assigned = assign_canonical_uids(
        unlocked_for_uid, domain=HUB_DOMAIN, mode="hub", now_utc=now_utc, future_only=False,
        uid_registry=uid_registry or None)
    norm_by_id = {norm["id"]: (norm, uid) for norm, uid in assigned.items}
    assert len(norm_by_id) == len(assigned.items)
    for event in unlocked_for_uid:
        if event["id"] in norm_by_id:
            event["uid"] = norm_by_id[event["id"]][1]

    active_assigned = []
    for idx, event in enumerate(events):
        if "uid" not in event:
            continue
        norm = norm_by_id[event["id"]][0] if idx not in locked_uid_idx else normalize_event(event)
        if is_active_at(norm, now_utc):
            active_assigned.append((norm, event["uid"]))
    return active_assigned


def _reconcile_ended_events(
    ended_by_scene: dict[str, list],
    ended_manual_by_scene: dict[str, list],
    prior_ended_pool: list[dict],
    active_events: list[dict],
    venues: dict,
    now_utc: datetime,
) -> list[dict]:
    today_ny = now_utc.astimezone(NY).date()
    now_utc_cmp = now_utc.astimezone(timezone.utc)
    cutoff_utc = datetime.combine(
        today_ny - timedelta(days=ARCHIVE_RETENTION_DAYS), time.min, NY,
    ).astimezone(timezone.utc)

    incoming: list[dict] = []
    for scene in SCENES:
        scraped = ended_by_scene.get(scene, [])
        manual = ended_manual_by_scene.get(scene, [])
        if not scraped and not manual:
            continue
        merged = _merge_manual_rows(scene, scraped, manual)
        for row in merged:
            wrapped = hub_event(row, SCENES[scene])
            wrapped["neighborhood"] = classify_neighborhood(wrapped, venues)
            candidate = _valid_archive_candidate(wrapped, now_utc_cmp, cutoff_utc, venues)
            if candidate is not None:
                incoming.append(candidate)

    used_prior: set[int] = set()
    matched_rows: dict[int, tuple[int, str]] = {}

    # Pass 1: reserve exact signature matches across the entire incoming batch first.
    for row_idx, row in enumerate(incoming):
        row_sig = _occurrence_sig(row)
        for idx, prior in enumerate(prior_ended_pool):
            if idx not in used_prior and _occurrence_sig(prior) == row_sig:
                used_prior.add(idx)
                matched_rows[row_idx] = (idx, "exact")
                break

    # Pass 2: unambiguous effective-UTC-window + base identity match.
    for row_idx, row in enumerate(incoming):
        if row_idx in matched_rows:
            continue
        row_win = _window_utc(row)
        row_base = (
            row["scene"], row.get("source") or "", row.get("date"),
            row.get("startTime"), occurrence_discriminator(row),
        )
        window_matches = [
            idx for idx, prior in enumerate(prior_ended_pool)
            if idx not in used_prior
            and (
                prior["scene"], prior.get("source") or "", prior.get("date"),
                prior.get("startTime"), occurrence_discriminator(prior),
            ) == row_base
            and _window_utc(prior) == row_win
        ]
        if len(window_matches) == 1:
            used_prior.add(window_matches[0])
            matched_rows[row_idx] = (window_matches[0], "window")

    # Pass 3: unambiguous cross-source dedup match (both directions).
    for row_idx, row in enumerate(incoming):
        if row_idx in matched_rows:
            continue
        cross_matches = [
            idx for idx, prior in enumerate(prior_ended_pool)
            if idx not in used_prior
            and prior["scene"] == row["scene"]
            and (row["scene"] != "dance" or dance_key(prior) == dance_key(row))
            and len(dedup_and_merge([prior, row])) == 1
        ]
        if len(cross_matches) == 1:
            used_prior.add(cross_matches[0])
            matched_rows[row_idx] = (cross_matches[0], "cross")

    reconciled_ended: list[dict] = []
    promoted_needing_uid: list[dict] = []
    truly_new_ended: list[dict] = []

    for row_idx, row in enumerate(incoming):
        match = matched_rows.get(row_idx)
        if match is not None:
            match_idx, match_kind = match
            prior = prior_ended_pool[match_idx]
            if match_kind == "cross":
                reconciled = dict(dedup_and_merge([prior, row])[0])
            else:
                reconciled = dict(row)
            reconciled["id"] = prior["id"]
            reconciled["source"] = prior.get("source") or row.get("source") or ""
            if row.get("status") == "cancelled":
                reconciled["status"] = "cancelled"
            if not is_tentative(row):
                reconciled.pop("tentative", None)
                if reconciled.get("status") == "tentative":
                    reconciled["status"] = row.get("status") or "confirmed"
            if not is_tentative(reconciled):
                puid = prior.get("uid")
                if isinstance(puid, str) and puid:
                    reconciled["uid"] = puid
                    reconciled_ended.append(reconciled)
                else:
                    reconciled.pop("uid", None)
                    promoted_needing_uid.append(reconciled)
            else:
                reconciled.pop("uid", None)
                reconciled_ended.append(reconciled)
        else:
            truly_new_ended.append(row)

    taken_ids = (
        {e["id"] for e in active_events if isinstance(e.get("id"), str)}
        | {e["id"] for e in prior_ended_pool if isinstance(e.get("id"), str)}
        | {e["id"] for e in reconciled_ended if isinstance(e.get("id"), str)}
        | {e["id"] for e in promoted_needing_uid if isinstance(e.get("id"), str)}
    )
    taken_uids = (
        {e["uid"] for e in active_events if isinstance(e.get("uid"), str) and e["uid"]}
        | {e["uid"] for e in prior_ended_pool if isinstance(e.get("uid"), str) and e["uid"]}
        | {e["uid"] for e in reconciled_ended if isinstance(e.get("uid"), str) and e["uid"]}
    )

    if promoted_needing_uid:
        promoted_needing_uid.sort(key=lambda e: (*sort_key(e), e["scene"], e["id"]))
        uid_registry = {f"reserved|{i}": {"uid": uid} for i, uid in enumerate(sorted(taken_uids))}
        assigned = assign_canonical_uids(
            promoted_needing_uid, domain=HUB_DOMAIN, mode="hub", now_utc=now_utc,
            future_only=False, uid_registry=uid_registry or None)
        uid_by_id = {norm["id"]: uid for norm, uid in assigned.items}
        for event in promoted_needing_uid:
            if event["id"] in uid_by_id:
                event["uid"] = uid_by_id[event["id"]]
                taken_uids.add(event["uid"])

    if truly_new_ended:
        truly_new_ended.sort(key=lambda e: (*sort_key(e), e["scene"], e["id"]))
        # Ignore active-only return value; keep mutated newly-ended rows with canonical IDs/UIDs.
        assign_event_uids(
            truly_new_ended, now_utc, reserved_ids=taken_ids, reserved_uids=taken_uids)

    return reconciled_ended + promoted_needing_uid + truly_new_ended


def build_archive(
    previous_archive: list[dict],
    previous_events: list[dict],
    newly_ended: list[dict],
    active_events: list[dict],
    venues: dict,
    now_utc: datetime,
) -> list[dict]:
    """Assemble the rolling 365-day archive with dual-key deduplication."""
    today_ny = now_utc.astimezone(NY).date()
    now_utc_cmp = now_utc.astimezone(timezone.utc)
    cutoff_utc = datetime.combine(
        today_ny - timedelta(days=ARCHIVE_RETENTION_DAYS), time.min, NY,
    ).astimezone(timezone.utc)

    active_uids = {e["uid"] for e in active_events if isinstance(e.get("uid"), str) and e["uid"]}
    active_ids = {e["id"] for e in active_events if isinstance(e.get("id"), str) and e["id"]}

    slots: dict[int, dict] = {}
    by_id: dict[str, int] = {}
    by_uid: dict[str, int] = {}
    next_slot = 0

    for source_list in (previous_archive, previous_events, newly_ended):
        for raw in source_list:
            candidate = _valid_archive_candidate(raw, now_utc_cmp, cutoff_utc, venues)
            if candidate is None:
                continue
            cid = candidate["id"]
            cuid = candidate.get("uid")
            if cid in active_ids or (cuid and cuid in active_uids):
                continue
            evict: set[int] = set()
            if cid in by_id:
                evict.add(by_id[cid])
            if cuid and cuid in by_uid:
                evict.add(by_uid[cuid])
            for old_slot in evict:
                old = slots.pop(old_slot)
                by_id.pop(old["id"], None)
                if old.get("uid"):
                    by_uid.pop(old["uid"], None)
            slots[next_slot] = candidate
            by_id[cid] = next_slot
            if cuid:
                by_uid[cuid] = next_slot
            next_slot += 1

    return sorted(slots.values(), key=lambda e: (*sort_key(e), e["scene"], e["id"]))


def build_feeds(active_assigned: list, last_updated: str) -> dict:
    """Return the ICS files, RSS files and ``feeds.json``."""
    feeds = (
        FeedSpec(None, "All RVA Indie Arts", "calendar.ics"),
        *(FeedSpec(v.scene, v.label, f"calendar-{v.scene}.ics", scene=v.scene)
          for v in SCENES.values()),
    )
    outputs = render_feeds(
        active_assigned, feeds, prodid=PRODID, calendar_name=HUB_NAME,
        calendar_description=HUB_DESCRIPTION, last_updated=last_updated)
    for feed in feeds:
        name = "feed.xml" if feed.slug is None else f"feed-{feed.slug}.xml"
        title = HUB_NAME if feed.slug is None else f"{HUB_NAME} — {feed.name}"
        outputs[name] = render_rss(
            [(event, uid) for event, uid in active_assigned if feed.includes(event)],
            title=title, site_url=HUB_SITE_URL, feed_url=f"{HUB_SITE_URL}data/{name}",
            description=HUB_DESCRIPTION, last_updated=last_updated)
    return outputs


def _merge_manual_rows(scene: str, existing: list, manual_rows: list) -> list:
    """Merge manual rows into one scene without re-deduping distinct scraped rows."""
    merged = list(existing)
    if scene == "dance":
        deduped_manual: list[dict] = []
        for row in manual_rows:
            key = dance_key(row)
            for idx, candidate in enumerate(deduped_manual):
                if dance_key(candidate) == key:
                    pair = dedup_and_merge([candidate, row])
                    if len(pair) == 1:
                        deduped_manual[idx] = pair[0]
                        break
            else:
                deduped_manual.append(row)
        for row in deduped_manual:
            key = dance_key(row)
            for idx, candidate in enumerate(merged):
                if dance_key(candidate) == key:
                    pair = dedup_and_merge([candidate, row])
                    if len(pair) == 1:
                        merged[idx] = pair[0]
                        break
            else:
                merged.append(row)
        return merged

    deduped_manual = dedup_and_merge(manual_rows)
    for row in deduped_manual:
        for idx, candidate in enumerate(merged):
            pair = dedup_and_merge([candidate, row])
            if len(pair) == 1:
                merged[idx] = pair[0]
                break
        else:
            merged.append(row)
    return merged


def _had_published_manual(output_dir: Path) -> bool:
    scraped_doc = _dict(read_json(output_dir / "scraped-events.json"))
    if "hasManual" in scraped_doc:
        return bool(scraped_doc["hasManual"])
    raw_rows = _dict(read_json(output_dir / "events.json")).get("events")
    return isinstance(raw_rows, list) and any(
        isinstance(r, dict) and r.get("source") == "manual" for r in raw_rows
    )


def aggregate(*, mode: str, sites_root: Path, output_dir: Path, now_utc: datetime,
              include_past: bool = False, fetcher=fetch_https,
              scenes_root: Path = REPO_ROOT / "scenes", manual_events_path: Path | None = None) -> int:
    """Run one refresh. Returns non-zero, writing nothing, when no scene has any data."""
    with PipelineLock(output_dir.parent / f".{output_dir.name}.lock") as lock:
        previous = load_previous(output_dir)
        previous_archive, existing_archive_doc = load_previous_archive(output_dir)
        previous_published = load_previous_published_events(output_dir)
        readers = {
            scene: make_reader(vertical, mode, sites_root, fetcher)
            for scene, vertical in VERTICALS.items()
        }
        for scene in NATIVE_SCENE_IDS:
            data_dir = scenes_root / scene / "data"
            if (data_dir / "events.json").exists():
                readers[scene] = local_reader(data_dir)
        scenes = {
            scene: ingest_scene(metadata, readers[scene], previous[scene], now_utc, include_past)
            if scene in readers else SceneResult("empty", [], None, [])
            for scene, metadata in SCENES.items()
        }
        venues = ingest_venues(readers, _dict(read_json(output_dir / "venues.json")))
        manual, ended_manual, manual_parsed_ok = _load_manual_events_split(
            manual_events_path or scenes_root / "manual-events.json", venues, now_utc)
        if (not any(result.events for result in scenes.values())
                and not any(manual.values())
                and not (manual_parsed_ok and _had_published_manual(output_dir))
                and all(scenes[scene].status in FAILED_INGEST for scene in readers)):
            print("error: every scene failed and no events remain; nothing written", file=sys.stderr)
            return 1

        scraped_events = sorted(
            (dict(event) for result in scenes.values() for event in result.events),
            key=lambda e: (*sort_key(e), e["scene"], e["id"]),
        )
        for scene, rows in manual.items():
            result = scenes[scene]
            result.events = [
                hub_event(event, SCENES[scene])
                for event in _merge_manual_rows(scene, result.events, rows)
            ]
            if result.status == "empty":
                result.status = "ok"
        events = sorted(
            (event for result in scenes.values() for event in result.events),
            key=lambda e: (*sort_key(e), e["scene"], e["id"]))
        for event in events:
            event["neighborhood"] = classify_neighborhood(event, venues)

        prior_ended_pool = build_archive(
            previous_archive, previous_published, [], [], venues, now_utc)
        prior_ended_ids = {e["id"] for e in prior_ended_pool}
        prior_ended_uids = {e["uid"] for e in prior_ended_pool if e.get("uid")}

        last_updated = max(
            (r.last_updated for r in scenes.values() if r.last_updated), default=None)
        if last_updated is None:
            old = _dict(read_json(output_dir / "events.json")).get("lastUpdated")
            last_updated = _timestamp(old, now_utc) or format_utc(now_utc)

        summaries = {
            scene: {
                "label": SCENES[scene].label,
                "siteUrl": SCENES[scene].site_url,
                "lastUpdated": result.last_updated,
                "eventCount": len(result.events),
                "status": result.status,
            }
            for scene, result in scenes.items()
        }
        health = {
            "lastUpdated": last_updated,
            "scenes": {
                scene: {
                    **summaries[scene],
                    "lastSuccessAt": result.last_updated,
                    "quarantined": result.quarantined,
                    "sources": result.sources,
                }
                for scene, result in scenes.items()
            },
        }
        active_assigned = assign_event_uids(
            events, now_utc,
            reserved_ids=prior_ended_ids,
            reserved_uids=prior_ended_uids,
            prior_published=(previous_published + previous_archive) if include_past else previous_published,
        )
        ended_by_scene = {scene: result.ended_events for scene, result in scenes.items()}
        newly_ended = _reconcile_ended_events(
            ended_by_scene, ended_manual, prior_ended_pool, events, venues, now_utc)
        archive_events = build_archive(
            previous_archive, previous_published, newly_ended, events, venues, now_utc)
        outputs = build_feeds(active_assigned, last_updated)
        outputs["events.json"] = dump_json(
            {"lastUpdated": last_updated, "scenes": summaries, "events": events})
        outputs["scraped-events.json"] = dump_json(
            {"lastUpdated": last_updated, "hasManual": any(manual.values()), "events": scraped_events})
        outputs["venues.json"] = dump_json(venues, sort_keys=True)
        batch = {output_dir / name: text for name, text in outputs.items()}
        if existing_archive_doc is None or existing_archive_doc.get("events") != archive_events:
            batch[output_dir / "archive.json"] = dump_json(
                {"lastUpdated": last_updated, "events": archive_events})
        health_path = output_dir / "health.json"
        if read_json(health_path) != health:
            batch[health_path] = dump_json(health)
        lock.run_fenced(lambda: atomic_write_batch(batch))

    for scene, result in scenes.items():
        print(f"{scene}: {result.status}, {len(result.events)} events, "
              f"{result.quarantined} quarantined")
    return 0


# ── CLI ─────────────────────────────────────────────────────────────────────

def _instant(text: str) -> datetime:
    moment = parse_timestamp(text)
    if moment is None:
        raise argparse.ArgumentTypeError(f"not an ISO8601 time: {text!r}")
    return moment


def _day_start(text: str) -> datetime:
    try:
        day = parse_date(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None
    return datetime.combine(day, time(0, 0), NY).astimezone(timezone.utc)


def main(argv: list | None = None, fetcher=fetch_https) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("local", "remote", "auto"), default="auto")
    parser.add_argument("--sites-root", type=Path, default=REPO_ROOT.parent,
                        help="directory holding the vertical checkouts")
    parser.add_argument("--output-dir", type=Path, default=REPO_ROOT / "site" / "data")
    parser.add_argument("--scenes-root", type=Path, default=REPO_ROOT / "scenes")
    parser.add_argument("--manual-events", type=Path, help="override the manual events JSON path")
    clock = parser.add_mutually_exclusive_group()
    clock.add_argument("--now", type=_instant, help="pin the clock to an ISO8601 time")
    clock.add_argument("--today", type=_day_start, dest="now", help="pin the clock to a date")
    parser.add_argument("--include-past", action="store_true", help="keep ended events")
    args = parser.parse_args(argv)
    return aggregate(
        mode=args.mode, sites_root=args.sites_root, output_dir=args.output_dir,
        now_utc=args.now or datetime.now(timezone.utc), include_past=args.include_past,
        fetcher=fetcher, scenes_root=args.scenes_root, manual_events_path=args.manual_events)


if __name__ == "__main__":
    sys.exit(main())
