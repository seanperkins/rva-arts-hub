"""Vertical pipeline: lock, scrape or fall back, merge, validate, stage, write."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .cache import (
    DEFAULT_TTL_HOURS, MAX_FALLBACK_AGE_DAYS, ScraperCache, atomic_write_batch, dump_json,
    is_fallback_expired, load_uid_registry, parse_timestamp, prune_uid_registry, read_json, resolve_fallback,
    safe_path, validate_source_id,
)
from .geocode import Geocoder, compute_venues
from .health import (
    build_health, last_success_at, load_health, source_health,
)
from .ics import FeedSpec, assign_canonical_uids, render_feeds, required_timestamp
from .lock import PipelineLock
from .merge import dance_merge, dedup_and_merge, dedup_key, replace_dedup, sort_key, tentative_promote
from .rss import render_rss
from .schema import Profile, get_profile, is_active_at
from .validate import build_source_allowed_domains, validate_events

_FRESH = ("ok", "empty")


@dataclass(frozen=True)
class VerticalConfig:
    """Everything that differs between the vertical calendars."""

    profile: str | Profile
    root: Path
    uid_domain: str
    prodid: str
    calendar_name: str
    calendar_description: str
    site_url: str
    feed_url: str
    rss_file: str = "feed.xml"
    feeds: tuple = (FeedSpec(None, "All events", "calendar.ics"),)
    write_feeds_manifest: bool = False
    future_only: bool = False
    venue_aliases: dict = field(default_factory=dict)
    data_subdir: str = "site/data"
    sources_file: str = "scripts/sources.json"
    cache_dir_override: Path | None = None
    write_feeds: bool = True
    merge_mode: str | None = None
    default_cache_ttl_hours: int = DEFAULT_TTL_HOURS

    @property
    def data_dir(self) -> Path:
        return Path(self.root) / self.data_subdir

    @property
    def cache_dir(self) -> Path:
        return self.cache_dir_override or (Path(self.root) / ".cache")

    @property
    def sources_path(self) -> Path:
        return Path(self.root) / self.sources_file

    @property
    def uid_mode(self) -> str:
        name = self.profile.name if isinstance(self.profile, Profile) else self.profile
        return "dance" if name == "dance" else "simple"


@dataclass
class PipelineResult:
    ok: bool
    events: list
    sources: list
    errors: list = field(default_factory=list)


def render_outputs(config: VerticalConfig, events_data: dict, uid_registry: dict | None = None,
                   now_utc: datetime | None = None) -> tuple:
    """Return ({file: text}, updated_uid_registry) for every ICS and RSS output."""
    last_updated = events_data.get("lastUpdated")
    assigned = assign_canonical_uids(
        events_data.get("events", []), domain=config.uid_domain, mode=config.uid_mode,
        uid_registry=uid_registry, future_only=config.future_only,
        now_utc=now_utc or required_timestamp(last_updated))
    outputs = render_feeds(
        assigned.items, config.feeds, prodid=config.prodid,
        calendar_name=config.calendar_name,
        calendar_description=config.calendar_description, last_updated=last_updated)
    if not config.write_feeds_manifest:
        del outputs["feeds.json"]
    outputs[config.rss_file] = render_rss(
        assigned.items, title=config.calendar_name, site_url=config.site_url,
        feed_url=config.feed_url, description=config.calendar_description,
        last_updated=last_updated)
    return outputs, assigned.registry


def _rows(data) -> list:
    if isinstance(data, dict):
        data = data.get("events")
    return [row for row in data if isinstance(row, dict)] if isinstance(data, list) else []


def _snapshot_path(config: VerticalConfig, source_id: str) -> Path:
    return safe_path(config.data_dir, "sources", f"{source_id}.json")


class _Run:
    """State of one pipeline run. Nothing is persisted until the merge passes."""

    def __init__(self, config, sources, now_utc, allow_regression):
        self.config = config
        self.profile = get_profile(config.profile)
        self.dance_snapshots = self.profile.name == "dance" and config.merge_mode != "replace"
        self.now = now_utc
        self.allow_regression = allow_regression
        for source in sources:
            validate_source_id(source["id"])
        self.domains = build_source_allowed_domains(sources)
        self.previous = _rows(read_json(config.data_dir / "events.json"))
        self.health = load_health(config.data_dir / "health.json")
        self.cache = ScraperCache(
            config.cache_dir / "scraper_cache.json",
            ttls={s["id"]: s["cacheTtlHours"] for s in sources if "cacheTtlHours" in s},
            default_ttl=config.default_cache_ttl_hours,
            autosave=False)
        self.snapshots: dict = {}

    def prior(self, source_id: str) -> tuple:
        """Return (last good rows, recorded lastSuccessAt)."""
        entry = self.cache.cache.get(source_id)
        recorded = (entry and entry.last_good_at) or last_success_at(self.health, source_id)
        if self.dance_snapshots:
            rows = _rows(read_json(_snapshot_path(self.config, source_id)))
        elif entry:
            rows = entry.last_good_events or []
        else:  # fresh checkout: the committed feed is the only snapshot
            rows = [r for r in self.previous if r.get("source") == source_id]
        return rows, recorded

    def validate(self, source_id: str, rows, **kw):
        return validate_events(
            rows, self.profile,
            source_allowed_domains={source_id: self.domains[source_id]}, now_utc=self.now, **kw)

    def source(self, source: dict, scrape, force: bool) -> tuple:
        """Return (status, rows, lastSuccessAt, error, quarantined count)."""
        source_id = source["id"]
        allow_empty = self.profile.allow_empty or bool(source.get("bestEffort"))
        prior_rows, recorded = self.prior(source_id)
        dance = self.dance_snapshots
        cached = None if force or dance else self.cache.get(source_id, self.now)
        error, quarantined = None, 0
        try:
            raw = cached.events if cached else scrape(source)
            result = self.validate(
                source_id, raw, allow_empty=allow_empty,
                previous_events=prior_rows if dance else None,
                allow_regression=self.allow_regression,
                compare_projected=False)
            quarantined = len(result.quarantined)
            if not result.ok:
                error = "validation failed"
        except Exception as exc:  # any driver failure falls back for this source only
            error = f"scrape failed ({type(exc).__name__})"

        if error is None:
            rows = result.events
            status = "ok" if rows else "empty"
            if cached:
                return status, rows, cached.scraped_at, None, quarantined
            self.cache.set(source_id, rows, url=source.get("url") or source.get("startUrl"),
                           now_utc=self.now,
                           keep_active_last_good=(self.config.merge_mode != "replace"))
            if dance and (rows or not any(is_active_at(r, self.now) for r in prior_rows)):
                self.snapshots[source_id] = rows
            return status, rows, self.cache.cache[source_id].scraped_at, None, quarantined

        status, rows = resolve_fallback(prior_rows, recorded, self.now)
        if rows:
            rows = self.validate(source_id, rows, allow_empty=True).events
            status = status if rows else "failed"
        return status, rows, recorded, error, quarantined

    def skipped(self, source_id: str, prev_health: dict | None) -> tuple:
        """Return (status, rows, recorded, error, quarantined) for an unselected source.

        Enforces the 14-day fallback cap and never resurrects rows from a source
        whose prior published status was empty or failed.
        """
        entry = self.cache.cache.get(source_id)
        recorded = (prev_health and prev_health.get("lastSuccessAt")) or (
            entry and entry.last_good_at) or last_success_at(self.health, source_id)
        prev_status = prev_health.get("status") if prev_health else None
        prev_error = prev_health.get("error") if prev_health else None
        prev_quarantined = (prev_health.get("quarantined") or 0) if prev_health else 0

        if prev_status in ("empty", "failed"):
            return prev_status, [], recorded, prev_error, prev_quarantined

        if self.dance_snapshots:
            rows = _rows(read_json(_snapshot_path(self.config, source_id)))
            if prev_status == "ok":
                ts = parse_timestamp(recorded, timezone.utc)
                if ts is None or self.now - ts > timedelta(days=MAX_FALLBACK_AGE_DAYS) or not rows:
                    return "failed", [], recorded, prev_error, prev_quarantined
                valid = self.validate(source_id, rows, allow_empty=True).events
                if not valid:
                    return "failed", [], recorded, prev_error, prev_quarantined
                return "ok", valid, recorded, prev_error, prev_quarantined
            status, capped_rows = resolve_fallback(rows, recorded, self.now)
            if capped_rows:
                capped_rows = self.validate(source_id, capped_rows, allow_empty=True).events
                status = status if capped_rows else "failed"
            if status == "failed":
                return "failed", [], recorded, prev_error, prev_quarantined
            return prev_status or "cached-fallback", capped_rows, recorded, prev_error, prev_quarantined

        rows = [r for r in self.previous if r.get("source") == source_id]
        if prev_status == "ok":
            return "ok", rows, recorded, prev_error, prev_quarantined

        # Prior cached-fallback or unknown health: enforce the 14-day fallback age cap.
        status, capped_rows = resolve_fallback(rows, recorded, self.now)
        if capped_rows:
            capped_rows = self.validate(source_id, capped_rows, allow_empty=True).events
            status = status if capped_rows else "failed"
        if prev_status is None and status == "failed" and not rows:
            status = "empty"
        return status, capped_rows, recorded, prev_error, prev_quarantined

    def merge(self, outcomes: dict) -> list:
        fresh = [r for o in outcomes.values() if o[0] in _FRESH for r in o[1]]
        preserved = [r for o in outcomes.values() if o[0] == "skipped" for r in o[1]]
        fallback = [r for o in outcomes.values() if o[0] == "cached-fallback" for r in o[1]]
        if self.dance_snapshots:
            return dance_merge(fresh + preserved + fallback, now_utc=self.now)
        aliases = self.config.venue_aliases
        if self.config.merge_mode == "replace" or self.profile.name == "figure-drawing":
            return replace_dedup(
                fresh + preserved + fallback,
                now_utc=self.now,
                venue_aliases=aliases,
                source_allowed_domains=self.domains,
            )
        merged = tentative_promote(
            self.previous, fresh, now_utc=self.now, venue_aliases=aliases,
            covered_sources={s for s, o in outcomes.items() if o[0] in _FRESH},
            source_allowed_domains=self.domains)
        if fallback:
            merged = dedup_and_merge(
                merged + list(fallback),
                venue_aliases=aliases,
                source_allowed_domains=self.domains,
            )
        return sorted(merged, key=sort_key)


def clear_cache(config: VerticalConfig, source_ids: list[str] | set[str] | None = None,
                *, known_sources: list[dict] | None = None) -> None:
    """Clear all or named cache entries under PipelineLock with a fenced atomic write."""
    selected = None if source_ids is None else set(source_ids)
    if selected is not None:
        if not selected:
            raise ValueError("source_ids must not be empty")
        if known_sources is not None:
            unknown = sorted(selected - {s["id"] for s in known_sources})
            if unknown:
                raise ValueError(f"unknown source id(s): {', '.join(unknown)}")
    with PipelineLock(config.cache_dir / "pipeline.lock") as lock:
        cache = ScraperCache(config.cache_dir / "scraper_cache.json", autosave=False)
        if selected is None:
            cache.cache.clear()
        else:
            for source_id in selected:
                cache.cache.pop(source_id, None)
        lock.run_fenced(lambda: atomic_write_batch({cache.path: cache.dumps()}))


def run_pipeline(
    config: VerticalConfig,
    sources: list,
    scrape,
    *,
    now_utc: datetime | None = None,
    geocoder: Geocoder | None = None,
    force: bool = False,
    allow_regression: bool = False,
    only_sources: list[str] | set[str] | None = None,
) -> PipelineResult:
    """Run one atomic refresh. ``scrape(source)`` returns rows or raises.

    When ``only_sources`` is given, only those source IDs are scraped; all other
    sources keep their prior rows and cache entries untouched inside the lock.
    On a failed merged-feed validation nothing under the project is modified.
    """
    selected_ids = None if only_sources is None else set(only_sources)
    if selected_ids is not None:
        if not selected_ids:
            raise ValueError("only_sources must not be empty")
        unknown = sorted(selected_ids - {s["id"] for s in sources})
        if unknown:
            raise ValueError(f"unknown source id(s): {', '.join(unknown)}")

    now_utc = now_utc or datetime.now(timezone.utc)
    with PipelineLock(config.cache_dir / "pipeline.lock") as lock:
        run = _Run(config, sources, now_utc, allow_regression)
        prior_health_by_id = {
            e["id"]: e for e in (run.health or {}).get("sources", []) if isinstance(e, dict) and "id" in e
        }
        outcomes = {}
        health_status: dict[str, str] = {}
        for s in sources:
            sid = s["id"]
            if selected_ids is None or sid in selected_ids:
                outcome = run.source(s, scrape, force)
                outcomes[sid] = outcome
                health_status[sid] = outcome[0]
            else:
                st, rows, recorded, err, quarantined = run.skipped(sid, prior_health_by_id.get(sid))
                health_status[sid] = st
                outcomes[sid] = ("skipped", rows, recorded, err, quarantined)
        accounted_sources = None
        if config.merge_mode == "replace":
            accounted_sources = {
                sid for sid, (_, _, recorded, error, _) in outcomes.items()
                if (health_status[sid] == "empty" and error is None)
                or (health_status[sid] == "failed" and is_fallback_expired(recorded, now_utc))
            }
        result = validate_events(
            run.merge(outcomes), run.profile, source_allowed_domains=run.domains,
            previous_events=run.previous, now_utc=now_utc,
            allow_empty=run.profile.allow_empty, allow_regression=allow_regression,
            compare_projected=True, accounted_sources=accounted_sources)

        entries = [
            source_health(
                source_id,
                health_status[source_id],
                sum(1 for e in result.events if e["source"] == source_id),
                recorded,
                error,
                quarantined,
            )
            for source_id, (_, _, recorded, error, quarantined) in outcomes.items()
        ]
        if not result.ok:
            return PipelineResult(False, result.events, entries, result.errors)

        events_data = {
            "lastUpdated": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), "events": result.events}
        health = build_health(entries, now_utc, run.health)

        batch = {config.data_dir / "events.json": dump_json(events_data)}
        if config.write_feeds:
            registry_path = config.cache_dir / "uid_registry.json"
            outputs, registry = render_outputs(
                config, events_data, load_uid_registry(registry_path), now_utc)
            batch.update({config.data_dir / name: text for name, text in outputs.items()})
            batch[registry_path] = dump_json(prune_uid_registry(registry, now_utc), sort_keys=True)
        for source_id, rows in run.snapshots.items():
            batch[_snapshot_path(config, source_id)] = dump_json(rows)
        health_path = config.data_dir / "health.json"
        if read_json(health_path) != health:
            batch[health_path] = dump_json(health)
        if geocoder:
            venues_path = config.data_dir / "venues.json"
            venues, venues_changed = compute_venues(result.events, venues_path, geocoder)
            if venues_changed:
                batch[venues_path] = dump_json(venues, sort_keys=True)
        batch[run.cache.path] = run.cache.dumps()
        lock.run_fenced(lambda: atomic_write_batch(batch))

        warnings = [
            f"quarantined: {'; '.join(row['errors'])}" for row in result.quarantined]
        return PipelineResult(True, result.events, entries, warnings)


def merge_snapshots(config: VerticalConfig, sources: list, *,
                    now_utc: datetime | None = None) -> list:
    """Dance standalone merge with the same recorded-timestamp age cap."""
    if get_profile(config.profile).name != "dance" or config.merge_mode == "replace":
        raise ValueError("snapshot merge applies to the dance profile only")
    now_utc = now_utc or datetime.now(timezone.utc)
    run = _Run(config, sources, now_utc, False)
    rows = []
    for source in sources:
        prior_rows, recorded = run.prior(source["id"])
        active = resolve_fallback(prior_rows, recorded, now_utc)[1]
        rows += run.validate(source["id"], active, allow_empty=True).events
    return dance_merge(rows, now_utc=now_utc)
