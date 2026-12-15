"""Atomic IO, per-source TTL cache, last-good fallback and the UID registry."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .schema import NY, SLUG_RE, is_active_at

DEFAULT_TTL_HOURS = 168
MAX_FALLBACK_AGE_DAYS = 14
UID_REGISTRY_MAX_AGE_DAYS = 60


def atomic_write_text(target, text: str) -> None:
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, tmp = tempfile.mkstemp(dir=target.parent, prefix=".rva-tmp-", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="") as stream:
            stream.write(text)
            stream.flush()
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def atomic_write_batch(files: dict) -> None:
    """Stage every file in its target directory, then swap with rollback on error."""
    staged: list[tuple[Path, Path, bytes | None]] = []
    done = 0
    try:
        for raw_target, text in files.items():
            target = Path(raw_target)
            if target.is_dir():
                raise IsADirectoryError(f"target path is a directory: {target}")
            target.parent.mkdir(parents=True, exist_ok=True)
            previous = target.read_bytes() if target.exists() else None
            handle, tmp = tempfile.mkstemp(dir=target.parent, prefix=".rva-tmp-", suffix=".tmp")
            tmp_path = Path(tmp)
            staged.append((target, tmp_path, previous))
            with os.fdopen(handle, "w", encoding="utf-8", newline="") as stream:
                stream.write(text)
                stream.flush()
            os.chmod(tmp_path, 0o644)

        for target, tmp_path, _ in staged:
            os.replace(tmp_path, target)
            done += 1
    except BaseException:
        for _, tmp_path, _ in staged:
            tmp_path.unlink(missing_ok=True)
        for target, _, previous in reversed(staged[:done]):
            try:
                if previous is None:
                    target.unlink(missing_ok=True)
                else:
                    handle, rb_tmp = tempfile.mkstemp(
                        dir=target.parent, prefix=".rva-rb-", suffix=".tmp")
                    try:
                        with os.fdopen(handle, "wb") as stream:
                            stream.write(previous)
                            stream.flush()
                        os.chmod(rb_tmp, 0o644)
                        os.replace(rb_tmp, target)
                    except BaseException:
                        Path(rb_tmp).unlink(missing_ok=True)
            except OSError:
                pass
        raise


def dump_json(data, sort_keys: bool = False) -> str:
    return json.dumps(data, indent=2, sort_keys=sort_keys, ensure_ascii=False) + "\n"


def atomic_write_json(target, data, sort_keys: bool = False) -> None:
    atomic_write_text(target, dump_json(data, sort_keys))


def read_json(path, default=None):
    """Return the parsed file, or ``default`` when it is missing or corrupt."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def validate_source_id(source_id) -> str:
    if not isinstance(source_id, str) or not SLUG_RE.fullmatch(source_id):
        raise ValueError(f"invalid source id: {source_id!r}")
    return source_id


def safe_path(base_dir, *parts) -> Path:
    base = Path(base_dir).resolve()
    path = base.joinpath(*parts).resolve()
    if not path.is_relative_to(base):
        raise ValueError(f"path escapes {base}: {path}")
    return path


def parse_timestamp(value, naive_tz=NY) -> datetime | None:
    """Parse ISO8601 into aware UTC. Naive values are Richmond local time."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=naive_tz)
    return parsed.astimezone(timezone.utc)


def format_utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_fallback_expired(last_success_at, now_utc: datetime,
                        max_age_days: int = MAX_FALLBACK_AGE_DAYS) -> bool:
    recorded = parse_timestamp(last_success_at)
    return recorded is not None and now_utc - recorded > timedelta(days=max_age_days)


def resolve_fallback(events, last_success_at, now_utc: datetime,
                     max_age_days: int = MAX_FALLBACK_AGE_DAYS) -> tuple:
    """Return (status, rows). Freshness comes only from a recorded timestamp."""
    recorded = parse_timestamp(last_success_at)
    if recorded is None or now_utc - recorded > timedelta(days=max_age_days):
        return "failed", []
    active = [e for e in events or [] if isinstance(e, dict) and is_active_at(e, now_utc)]
    return ("cached-fallback", active) if active else ("failed", [])


@dataclass
class CacheEntry:
    source: str
    events: list
    scraped_at: str
    etag: str | None = None
    last_modified: str | None = None
    url: str | None = None
    last_good_events: list | None = None
    last_good_at: str | None = None

    def is_expired(self, ttl_hours: float, now_utc: datetime | None = None) -> bool:
        scraped = parse_timestamp(self.scraped_at)
        now_utc = now_utc or datetime.now(timezone.utc)
        return scraped is None or now_utc > scraped + timedelta(hours=ttl_hours)

    def age_minutes(self, now_utc: datetime | None = None) -> int:
        scraped = parse_timestamp(self.scraped_at)
        now_utc = now_utc or datetime.now(timezone.utc)
        return int((now_utc - scraped).total_seconds() / 60) if scraped else 0


def _load_entry(source: str, data) -> CacheEntry | None:
    """Load a current or legacy (naive local ``scraped_at``) cache entry."""
    if not isinstance(data, dict) or not isinstance(data.get("events"), list):
        return None
    known = {f.name for f in fields(CacheEntry)}
    values = {k: v for k, v in data.items() if k in known}
    scraped = parse_timestamp(data.get("scraped_at"))
    values["source"] = source
    values["scraped_at"] = format_utc(scraped) if scraped else ""
    if "last_good_events" not in data:
        values["last_good_events"] = data["events"]
        values["last_good_at"] = values["scraped_at"] or None
    return CacheEntry(**values)


class ScraperCache:
    """``.cache/scraper_cache.json``. Writes are deferred when ``autosave`` is False."""

    def __init__(self, path, ttls: dict | None = None, default_ttl: float = DEFAULT_TTL_HOURS,
                 autosave: bool = True):
        self.path = Path(path)
        self.ttls = dict(ttls or {})
        self.default_ttl = default_ttl
        self.autosave = autosave
        data = read_json(self.path, {})
        loaded = {s: _load_entry(s, d) for s, d in (data if isinstance(data, dict) else {}).items()}
        self.cache: dict[str, CacheEntry] = {s: e for s, e in loaded.items() if e}

    def dumps(self) -> str:
        return dump_json({s: asdict(e) for s, e in self.cache.items()})

    def save(self) -> None:
        atomic_write_text(self.path, self.dumps())

    def _ttl(self, source: str) -> float:
        return self.ttls.get(source, self.default_ttl)

    def get(self, source: str, now_utc: datetime | None = None) -> CacheEntry | None:
        entry = self.cache.get(source)
        if entry and not entry.is_expired(self._ttl(source), now_utc):
            return entry
        return None

    def get_http_headers(self, source: str) -> dict:
        entry = self.cache.get(source)
        headers = {}
        if entry and entry.etag:
            headers["If-None-Match"] = entry.etag
        if entry and entry.last_modified:
            headers["If-Modified-Since"] = entry.last_modified
        return headers

    def set(self, source: str, events: list, url: str | None = None, etag: str | None = None,
            last_modified: str | None = None, now_utc: datetime | None = None,
            keep_active_last_good: bool = True) -> None:
        """Record a successful scrape.

        Call only with validated events. When ``keep_active_last_good`` is True
        (the default for legacy verticals), an empty result replaces the last
        good snapshot only once that snapshot has no active events left.
        """
        now_utc = now_utc or datetime.now(timezone.utc)
        stamp = format_utc(now_utc)
        previous = self.cache.get(source)
        entry = CacheEntry(source, events, stamp, etag, last_modified, url, events, stamp)
        if keep_active_last_good and not events and previous and any(
            is_active_at(e, now_utc) for e in previous.last_good_events or []
        ):
            entry.last_good_events = previous.last_good_events
            entry.last_good_at = previous.last_good_at
        self.cache[source] = entry
        if self.autosave:
            self.save()

    def invalidate_all(self) -> None:
        self.cache = {}
        if self.autosave:
            self.save()

    def get_stats(self) -> dict:
        return {
            "total_sources": len(self.cache),
            "sources": {
                source: {
                    "event_count": len(entry.events),
                    "age_minutes": entry.age_minutes(),
                    "expired": entry.is_expired(self._ttl(source)),
                    "has_etag": entry.etag is not None,
                }
                for source, entry in self.cache.items()
            },
        }


_default_cache: ScraperCache | None = None


def configure_default_cache(path, ttls: dict | None = None) -> ScraperCache:
    global _default_cache
    _default_cache = ScraperCache(path, ttls)
    return _default_cache


def get_cache() -> ScraperCache:
    return _default_cache or configure_default_cache(Path.cwd() / ".cache" / "scraper_cache.json")


def load_uid_registry(path) -> dict:
    data = read_json(path, {})
    return data if isinstance(data, dict) else {}


def prune_uid_registry(registry: dict, now_utc: datetime) -> dict:
    cutoff = (now_utc - timedelta(days=UID_REGISTRY_MAX_AGE_DAYS)).date().isoformat()
    return {
        key: entry for key, entry in registry.items()
        if isinstance(entry, dict) and str(entry.get("lastSeen", "")) >= cutoff
    }


def save_uid_registry(path, registry: dict, now_utc: datetime) -> None:
    atomic_write_json(path, prune_uid_registry(registry, now_utc), sort_keys=True)
