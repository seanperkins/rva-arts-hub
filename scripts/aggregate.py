#!/usr/bin/env python3
"""Aggregate the three vertical calendars into the Hub's data and feed files."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import urllib.request
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from rva_calendar_core.cache import (  # noqa: E402
    atomic_write_batch, dump_json, format_utc, parse_timestamp, read_json,
)
from rva_calendar_core.geocode import merge_venues  # noqa: E402
from rva_calendar_core.ics import (  # noqa: E402
    HUB_DOMAIN, FeedSpec, assign_canonical_uids, render_feeds,
)
from rva_calendar_core.lock import PipelineLock  # noqa: E402
from rva_calendar_core.merge import sort_key  # noqa: E402
from rva_calendar_core.rss import render_rss  # noqa: E402
from rva_calendar_core.schema import (  # noqa: E402
    NY, SLUG_RE, clean_text, is_active_at, normalize_address, normalize_venue_key,
    occurrence_discriminator, parse_date,
)
from rva_calendar_core.validate import validate_events  # noqa: E402

PAGES_HOST = "seanperkins.github.io"
HUB_NAME = "RVA Indie Arts Hub"
HUB_SITE_URL = "https://rva-arts-hub.netlify.app/"
HUB_DESCRIPTION = "Burlesque, social dance and figure drawing events in Richmond, VA."
PRODID = "-//RVA Indie Arts Hub//Calendar//EN"
USER_AGENT = "RVAArtsHub/1.0 (+https://github.com/seanperkins/rva-arts-hub)"
TIMEOUT_SECONDS = 15
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
MAX_ERROR_CHARS = 500
SOURCE_STATUSES = frozenset({"ok", "empty", "cached-fallback", "failed"})
FAILED_INGEST = ("cached-fallback", "failed")
# Allowance for a vertical's clock running ahead before its timestamp is ignored.
CLOCK_SKEW = timedelta(days=1)


@dataclass(frozen=True)
class Vertical:
    """One source calendar. ``scene`` is also its validation profile."""

    scene: str
    label: str
    repo_dir: str
    site_url: str

    def data_url(self, name: str) -> str:
        return f"{self.site_url}data/{name}.json"


VERTICALS = {
    v.scene: v for v in (
        Vertical("burlesque", "Burlesque", "rva-burlesque-calendar",
                 f"https://{PAGES_HOST}/rva-burlesque-calendar/"),
        Vertical("dance", "Social Dance", "rva-dance-calendar",
                 f"https://{PAGES_HOST}/rva-dance-calendar/"),
        Vertical("figure-drawing", "Figure Drawing", "rva-figure-drawing-calendar",
                 f"https://{PAGES_HOST}/rva-figure-drawing/"),
    )
}


@dataclass
class SceneResult:
    status: str
    events: list
    last_updated: str | None
    sources: list
    quarantined: int = 0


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


def make_reader(vertical: Vertical, mode: str, sites_root: Path, fetcher):
    """Return ``read(name)`` for one vertical's ``<name>.json``."""
    data_dir = sites_root / vertical.repo_dir / "site" / "data"
    if mode == "auto":
        mode = "local" if (data_dir / "events.json").is_file() else "remote"
    if mode == "local":
        return lambda name: parse_payload((data_dir / f"{name}.json").read_bytes())
    return lambda name: parse_payload(fetcher(vertical.data_url(name)))


# ── Sanitizing ingested data ────────────────────────────────────────────────

def _timestamp(value, now_utc: datetime) -> str | None:
    moment = parse_timestamp(value)
    if moment is None or moment > now_utc + CLOCK_SKEW:
        return None
    return format_utc(moment)


def hub_event(event: dict, vertical: Vertical) -> dict:
    """Apply Hub-owned metadata to a validated event."""
    out = dict(event)
    scene, source = vertical.scene, out["source"]
    digest = hashlib.sha1("|".join((
        scene, source, str(out["date"]), str(out["startTime"]), occurrence_discriminator(out),
    )).encode("utf-8")).hexdigest()[:8]
    start = (out["startTime"] or "0000").replace(":", "")
    id_source = (
        f"{source[:48]}-{hashlib.sha1(source.encode('utf-8')).hexdigest()[:8]}"
        if len(source) > 64 else source
    )
    out.update(
        scene=scene,
        sceneLabel=vertical.label,
        verticalUrl=vertical.site_url,
        venueKey=normalize_venue_key(out["address"]),
        id=f"{scene}:{id_source}:{out['date'] or 'tba'}:{start}:{digest}",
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
    """Return each scene's last published events, timestamp and source list."""
    events_doc = _dict(read_json(output_dir / "events.json"))
    health = _dict(_dict(read_json(output_dir / "health.json")).get("scenes"))
    meta = _dict(events_doc.get("scenes"))
    rows = events_doc.get("events")
    rows = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    previous = {}
    for scene in VERTICALS:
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


# ── Ingest ──────────────────────────────────────────────────────────────────

def ingest_scene(vertical: Vertical, read, previous: SceneResult, now_utc: datetime,
                 include_past: bool) -> SceneResult:
    """Read and re-validate one scene, keeping its previous data when that fails."""
    scene = vertical.scene
    quarantined, failed = 0, False
    try:
        payload = read("events")
        if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
            raise ValueError('events.json needs an object with an "events" list')
        result = validate_events(
            payload["events"], scene, source_allowed_domains=None, now_utc=now_utc,
            allow_empty=True, strict=False)
        quarantined = len(result.quarantined)
        if not result.ok:
            raise ValueError("; ".join(result.errors))
        events = [hub_event(event, vertical) for event in result.events]
        last_updated = _timestamp(payload.get("lastUpdated"), now_utc) or previous.last_updated
    except Exception as exc:  # any bad scene falls back without affecting the others
        warn(f"{scene}: events unavailable ({type(exc).__name__}: {exc})")
        failed = True
        events, last_updated = previous.events, previous.last_updated

    sources = previous.sources
    if not failed:
        try:
            sources = clean_sources(read("health"), scene, now_utc)
        except Exception as exc:
            warn(f"{scene}: health.json unavailable ({type(exc).__name__}: {exc})")

    day_start = datetime.combine(now_utc.astimezone(NY).date(), time.min, NY)
    retained = [event for event in events if is_active_at(event, day_start)]
    if failed:
        status = "cached-fallback" if retained else "failed"
    else:
        status = "ok" if retained else "empty"
    return SceneResult(
        status, events if include_past else retained, last_updated, sources, quarantined)


def ingest_venues(readers: dict, existing: dict) -> dict:
    venues = merge_venues(existing, {})
    for scene, read in readers.items():
        try:
            venues = merge_venues(venues, clean_venues(read("venues")))
        except Exception as exc:
            warn(f"{scene}: venues.json unavailable ({type(exc).__name__}: {exc})")
    return venues


# ── Outputs ─────────────────────────────────────────────────────────────────

def assign_event_uids(events: list, now_utc: datetime) -> list:
    reserved_ids = {event["id"] for event in events}
    occurrences = {}
    for event in events:
        event.pop("uid", None)
        base = event["id"]
        occurrence = occurrences.get(base, 0) + 1
        if occurrence > 1:
            while f"{base}:{occurrence}" in reserved_ids:
                occurrence += 1
            event["id"] = f"{base}:{occurrence}"
        occurrences[base] = occurrence

    assigned = assign_canonical_uids(
        events, domain=HUB_DOMAIN, mode="hub", now_utc=now_utc, future_only=False)
    uid_by_id = {norm["id"]: uid for norm, uid in assigned.items}
    assert len(uid_by_id) == len(assigned.items)
    for event in events:
        if event["id"] in uid_by_id:
            event["uid"] = uid_by_id[event["id"]]
    return [(event, uid) for event, uid in assigned.items if is_active_at(event, now_utc)]


def build_feeds(active_assigned: list, last_updated: str) -> dict:
    """Return the ICS files, RSS files and ``feeds.json``."""
    feeds = (
        FeedSpec(None, "All RVA Indie Arts", "calendar.ics"),
        *(FeedSpec(v.scene, v.label, f"calendar-{v.scene}.ics", scene=v.scene)
          for v in VERTICALS.values()),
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


def aggregate(*, mode: str, sites_root: Path, output_dir: Path, now_utc: datetime,
              include_past: bool = False, fetcher=fetch_https) -> int:
    """Run one refresh. Returns non-zero, writing nothing, when no scene has any data."""
    with PipelineLock(output_dir.parent / f".{output_dir.name}.lock") as lock:
        previous = load_previous(output_dir)
        readers = {
            scene: make_reader(vertical, mode, sites_root, fetcher)
            for scene, vertical in VERTICALS.items()
        }
        scenes = {
            scene: ingest_scene(vertical, readers[scene], previous[scene], now_utc, include_past)
            for scene, vertical in VERTICALS.items()
        }
        events = sorted(
            (event for result in scenes.values() for event in result.events),
            key=lambda e: (*sort_key(e), e["scene"], e["id"]))
        if not events and all(r.status in FAILED_INGEST for r in scenes.values()):
            print("error: every scene failed and no events remain; nothing written", file=sys.stderr)
            return 1

        last_updated = max(
            (r.last_updated for r in scenes.values() if r.last_updated), default=None)
        if last_updated is None:
            old = _dict(read_json(output_dir / "events.json")).get("lastUpdated")
            last_updated = _timestamp(old, now_utc) or format_utc(now_utc)

        summaries = {
            scene: {
                "label": VERTICALS[scene].label,
                "siteUrl": VERTICALS[scene].site_url,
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
        venues = ingest_venues(readers, _dict(read_json(output_dir / "venues.json")))

        active_assigned = assign_event_uids(events, now_utc)
        outputs = build_feeds(active_assigned, last_updated)
        outputs["events.json"] = dump_json(
            {"lastUpdated": last_updated, "scenes": summaries, "events": events})
        outputs["venues.json"] = dump_json(venues, sort_keys=True)
        batch = {output_dir / name: text for name, text in outputs.items()}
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
    clock = parser.add_mutually_exclusive_group()
    clock.add_argument("--now", type=_instant, help="pin the clock to an ISO8601 time")
    clock.add_argument("--today", type=_day_start, dest="now", help="pin the clock to a date")
    parser.add_argument("--include-past", action="store_true", help="keep ended events")
    args = parser.parse_args(argv)
    return aggregate(
        mode=args.mode, sites_root=args.sites_root, output_dir=args.output_dir,
        now_utc=args.now or datetime.now(timezone.utc), include_past=args.include_past,
        fetcher=fetcher)


if __name__ == "__main__":
    sys.exit(main())
