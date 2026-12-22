"""Review queue between untrusted extractors and ``scenes/manual-events.json``.

Nothing here publishes: ``stage`` only writes ``data/inbox/pending_events.json``,
and a person promotes entries with ``approve``.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

from ..cache import atomic_write_batch, dump_json, format_utc
from ..merge import dance_key, dedup_and_merge
from ..schema import (
    NY, clean_text, extract_host, host_allowed, is_safe_http_url, normalize_event, normalize_text,
    resolve_effective_window,
)
from ..validate import validate_events

HIGH_CONFIDENCE = 0.8
# Sources whose fields are parsed by code. Anything a model read is approved one at a time.
BULK_APPROVABLE = frozenset({"biolink", "newsletter"})
SHORTENERS = frozenset({
    "bit.ly", "bitly.com", "buff.ly", "cutt.ly", "goo.gl", "is.gd", "lnkd.in", "ow.ly",
    "rebrand.ly", "t.co", "tiny.cc", "tinyurl.com",
})
_TRACKING_PARAMS = frozenset({"fbclid", "gclid", "igshid", "mc_cid", "mc_eid"})
_TEXT_LIMITS = {"title": 200, "location": 200, "address": 200, "cost": 80, "description": 1000}
_DANCE_FIELDS = ("danceStyles", "eventType", "level", "status")
EDITABLE_FIELDS = (
    "scene", "title", "date", "startTime", "endDate", "endTime", "location", "address",
    "cost", "costValue", "url", "description", *_DANCE_FIELDS,
)
_FIELD_WEIGHTS = (
    ("title", 0.2), ("date", 0.25), ("location", 0.2), ("address", 0.15),
    ("startTime", 0.1), ("url", 0.1),
)


class QueueError(ValueError):
    """A queue operation was refused; no file was changed."""


def printable(text: str) -> str:
    """Drop control and direction-override characters (a zero-width joiner is kept)."""
    return "".join(char for char in text if char.isprintable() or char == "\u200d")


def private_dir(path) -> Path:
    """Create ``path`` if needed and restrict it to its owner."""
    path = Path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def write_private(target, data: bytes) -> None:
    """Atomically replace ``target`` with a file only its owner can read."""
    target = Path(target)
    handle, tmp = tempfile.mkstemp(dir=target.parent, prefix=".rva-tmp-", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_private_json(target, data) -> None:
    write_private(target, dump_json(data).encode("utf-8"))


def read_regular_file(path, limit: int) -> bytes:
    """Read up to ``limit + 1`` bytes, refusing symlinks, pipes and devices."""
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ValueError(f"{Path(path).name} is not a regular file")
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            return stream.read(limit + 1)
    finally:
        os.close(descriptor)


@contextmanager
def file_lock(path: Path):
    """Hold an exclusive advisory lock on ``path`` across processes and threads."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def clean_url(url) -> str:
    """Return a publishable http(s) URL without tracking parameters, or ``""``.

    Shorteners, IP addresses and non-public hosts are dropped rather than followed.
    """
    if (not isinstance(url, str) or not is_safe_http_url(url.strip())
            or printable(url.strip()) != url.strip()):
        return ""
    parts = urlsplit(url.strip())
    host = extract_host(url.strip())
    if parts.username or parts.password or "." not in host or host_allowed(host, SHORTENERS):
        return ""
    if host.endswith((".local", ".internal", ".localhost", ".ts.net")):
        return ""
    # A top-level name starts with a letter; every IPv4 spelling and IPv6 literal fails this.
    top = host.rsplit(".", 1)[-1]
    if ":" in host or not (top[:1].isascii() and top[:1].isalpha()):
        return ""
    query = [
        (key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key.lower() not in _TRACKING_PARAMS and not key.lower().startswith("utm_")
    ]
    return parts._replace(query=urlencode(query)).geturl()


def infer_year(month: int, day: int, anchor: date, weekday: int | None = None):
    """Resolve a yearless date relative to ``anchor``; return ``(date, weekday_matches)``.

    Raises ValueError when the month and day never form a date near ``anchor``.
    """
    options = []
    for year in (anchor.year, anchor.year + 1):
        try:
            options.append(date(year, month, day))
        except ValueError:
            continue
    upcoming = [option for option in options if option >= anchor - timedelta(days=30)]
    if not upcoming:
        raise ValueError(f"no upcoming date for month {month} day {day}")
    if weekday is None:
        return upcoming[0], True
    for option in upcoming:
        if option.weekday() == weekday:
            return option, True
    return upcoming[0], False


def _plain(value, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    # The tag pattern is quadratic on runs of "<", so cut the input before running it.
    text = re.sub(r"<[^>]*>", " ", clean_text(value[:limit * 10]))
    return printable(re.sub(r"\s+", " ", text)).strip()[:limit]


def sanitize_event(raw: dict) -> dict:
    """Keep only whitelisted canonical fields, as plain bounded text."""
    event = {"scene": _plain(raw.get("scene"), 40)}
    for name, limit in _TEXT_LIMITS.items():
        event[name] = _plain(raw.get(name), limit)
    for name in ("date", "startTime", "endDate", "endTime"):
        event[name] = _plain(raw.get(name), 10) or None
    cost_value = raw.get("costValue")
    if isinstance(cost_value, str):
        try:
            cost_value = float(cost_value)
        except ValueError:
            cost_value = None
    valid = type(cost_value) in (int, float) and 0 <= cost_value < 100000
    event["costValue"] = cost_value if valid else None
    event["url"] = clean_url(raw.get("url"))
    if event["scene"] == "dance":
        styles = raw.get("danceStyles")
        if isinstance(styles, str):
            styles = [part.strip() for part in styles.split(",")]
        event["danceStyles"] = [_plain(s, 30) for s in styles or [] if s] or ["other"]
        event["eventType"] = _plain(raw.get("eventType"), 20) or "social"
        event["level"] = _plain(raw.get("level"), 20) or "all-levels"
        event["status"] = _plain(raw.get("status"), 20) or "confirmed"
    return event


def _confidence(event: dict, warnings: list) -> float:
    score = sum(weight for name, weight in _FIELD_WEIGHTS if event.get(name))
    return round(max(0.0, score - 0.1 * len(warnings)), 2)


def _is_duplicate(event: dict, other: dict) -> bool:
    a, b = normalize_event(event), normalize_event(other)
    if not a["date"] or a["date"] != b["date"]:
        return False
    if a.get("scene") != b.get("scene"):
        if normalize_text(a["title"]) != normalize_text(b["title"]):
            return False
    elif a.get("scene") == "dance" and dance_key(a) != dance_key(b):
        return False
    return len(dedup_and_merge([a, b])) == 1


class InboxQueue:
    def __init__(self, root, *, profiles: dict, site_url: str, now_utc: datetime | None = None):
        root = Path(root)
        self.profiles = profiles
        self.site_url = site_url
        self._now_utc = now_utc
        self.pending_path = root / "data" / "inbox" / "pending_events.json"
        self.manual_path = root / "scenes" / "manual-events.json"
        self.events_path = root / "site" / "data" / "events.json"

    def now(self) -> datetime:
        return self._now_utc or datetime.now(timezone.utc)

    # ── Files ───────────────────────────────────────────────────────────────

    def _locked(self):
        return file_lock(private_dir(self.pending_path.parent) / ".lock")

    @staticmethod
    def _load(path: Path, keys: tuple) -> dict:
        """Read a JSON document. A corrupt file raises so it is never overwritten."""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {key: [] for key in keys}
        except ValueError as exc:
            raise QueueError(f"{path} is not valid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise QueueError(f"{path} must hold a JSON object")
        for key in keys:
            if not isinstance(data.setdefault(key, []), list):
                raise QueueError(f"{path}: {key!r} must be a list")
        return data

    def _queue_doc(self) -> dict:
        return self._load(self.pending_path, ("pending", "rejected", "approved"))

    def _manual_doc(self) -> dict:
        return self._load(self.manual_path, ("events",))

    def _published(self) -> list:
        rows = self._load(self.events_path, ("events",))["events"]
        return [row for row in rows if isinstance(row, dict)]

    # ── Checks ──────────────────────────────────────────────────────────────

    def _manual_row(self, event: dict, source_url: str) -> dict:
        row = {key: value for key, value in event.items() if value not in (None, "", [])}
        row["source"] = "manual"
        row["sourceUrl"] = clean_url(source_url) or self.site_url
        if row.get("scene") == "dance":
            row.setdefault("url", row["sourceUrl"])
            row.setdefault("description", row.get("title", ""))
        return row

    def issues(self, event: dict) -> list:
        """Reasons ``scripts/aggregate.py`` would not publish this event."""
        profile = self.profiles.get(event.get("scene"))
        if profile is None:
            return [f"unknown scene {event.get('scene')!r}"]
        found = [
            f"{name} is required" for name in ("title", "date", "location", "address")
            if not event.get(name)
        ]
        if found:
            return found
        result = validate_events(
            [self._manual_row(event, "")], profile, allow_empty=True, allow_regression=True,
            now_utc=self.now())
        found = [error for item in result.quarantined for error in item["errors"]]
        if not found and self._is_past(event):
            found.append("event has already ended")
        return found

    def _is_past(self, event: dict) -> bool:
        """Only a well-formed window can be past; a malformed one is kept for review."""
        if not event.get("date"):
            return False
        day_start = datetime.combine(self.now().astimezone(NY).date(), time.min, NY)
        try:
            window = resolve_effective_window(normalize_event(event))
        except (ValueError, OverflowError):
            return False
        return window is not None and window[3] < day_start

    def _known_address(self, location: str, published: list) -> str:
        wanted = normalize_text(location)
        if not wanted:
            return ""
        found = {
            row["address"] for row in published
            if normalize_text(row.get("location")) == wanted
            and any(ch.isdigit() for ch in str(row.get("address") or ""))
        }
        return found.pop() if len(found) == 1 else ""

    def _duplicate_of(self, event: dict, groups: tuple) -> str:
        for label, rows in groups:
            if any(_is_duplicate(event, row) for row in rows):
                return label
        return ""

    # ── Operations ──────────────────────────────────────────────────────────

    def stage(self, raw: dict, *, warnings: list | None = None, **source) -> dict:
        """Queue one extracted event; see ``stage_batch``."""
        return self.stage_batch([(raw, warnings)], **source)[0]

    def stage_batch(self, candidates: list, *, source_type: str, source_ref: str,
                    source_url: str = "", source_digest: str = "",
                    dry_run: bool = False) -> list:
        """Queue ``(raw, warnings)`` pairs from one source in a single locked write.

        Each result has a ``status`` of staged, duplicate, past or invalid. Pending
        entries sharing ``source_digest`` are replaced, and only if something new is staged.
        """
        source = {
            "sourceType": source_type,
            "sourceRef": printable(" ".join(clean_text(str(source_ref)).split())).strip()[:300],
            "sourceUrl": clean_url(source_url),
            "sourceDigest": source_digest,
        }
        with self._locked():
            doc = self._queue_doc()
            if source_digest:
                doc["pending"] = [
                    entry for entry in doc["pending"]
                    if entry.get("sourceDigest") != source_digest]
            published = self._published()
            manual = self._manual_doc()["events"]
            results = [
                self._add(doc, published, manual, raw, warnings, source)
                for raw, warnings in candidates
            ]
            if not dry_run and any(result["status"] == "staged" for result in results):
                write_private_json(self.pending_path, doc)
        return results

    def _add(self, doc: dict, published: list, manual: list, raw: dict,
             warnings: list | None, source: dict) -> dict:
        """Append one candidate to ``doc["pending"]`` unless it should be skipped."""
        event = sanitize_event(raw)
        warnings = list(warnings or [])
        if not event["address"]:
            known = self._known_address(event["location"], published)
            if known:
                event["address"] = known
                warnings.append("address filled from a known venue")
        if not event["title"]:
            return {"status": "invalid", "reason": "no title"}
        if self._is_past(event):
            return {"status": "past", "title": event["title"]}
        duplicate = self._duplicate_of(event, (
            ("events.json", published),
            ("manual-events.json", manual),
            ("pending queue", [entry["event"] for entry in doc["pending"]]),
        ))
        # A venue and time slot is not enough here: rejecting a misread must not hide
        # the real event in that slot.
        if not duplicate and any(
                normalize_text(row["event"]["title"]) == normalize_text(event["title"])
                and _is_duplicate(event, row["event"]) for row in doc["rejected"]):
            duplicate = "rejected"
        key = "|".join((
            event["scene"], event["date"] or "", event["startTime"] or "",
            normalize_text(event["title"]), normalize_text(event["location"]), event["url"],
        ))
        entry_id = hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
        if entry_id in doc["approved"]:
            duplicate = duplicate or "approved"
        elif not duplicate and any(row["id"] == entry_id for row in doc["rejected"]):
            duplicate = "rejected"
        elif not duplicate and any(row["id"] == entry_id for row in doc["pending"]):
            duplicate = "pending queue"
        if duplicate:
            return {"status": "duplicate", "of": duplicate, "title": event["title"]}
        entry = {
            "id": entry_id,
            "event": event,
            "confidence": _confidence(event, warnings),
            "warnings": warnings,
            "issues": self.issues(event),
            **source,
            "extractedAt": format_utc(self.now()),
        }
        doc["pending"].append(entry)
        return {"status": "staged", "id": entry_id, "title": event["title"], "entry": entry}

    def entries(self) -> list:
        with self._locked():
            return self._queue_doc()["pending"]

    @staticmethod
    def _find(doc: dict, entry_id: str) -> dict:
        for entry in doc["pending"]:
            if entry["id"] == entry_id:
                return entry
        raise QueueError(f"no pending entry {entry_id!r}")

    def approve(self, entry_id: str, overrides: dict | None = None) -> dict:
        """Move one entry into ``manual-events.json`` after revalidating it."""
        unknown = set(overrides or {}) - set(EDITABLE_FIELDS)
        if unknown:
            raise QueueError(f"cannot set {', '.join(sorted(unknown))}")
        with self._locked():
            doc = self._queue_doc()
            entry = self._find(doc, entry_id)
            merged = {**entry["event"], **(overrides or {})}
            event = sanitize_event(merged)
            for name, value in (overrides or {}).items():
                if value != "" and event.get(name) in (None, "", []):
                    raise QueueError(f"{name} value {value!r} is not usable")
            found = self.issues(event)
            if found:
                raise QueueError(f"{entry_id}: {'; '.join(found)}")
            manual = self._manual_doc()
            duplicate = self._duplicate_of(event, (
                ("events.json", self._published()), ("manual-events.json", manual["events"])))
            if duplicate:
                raise QueueError(f"{entry_id}: already listed in {duplicate}; reject it instead")
            row = self._manual_row(event, entry.get("sourceUrl", ""))
            manual["events"].append(row)
            doc["pending"].remove(entry)
            doc["approved"].append(entry["id"])
            atomic_write_batch({
                self.manual_path: json.dumps(manual, indent=2, ensure_ascii=False) + "\n",
                self.pending_path: dump_json(doc),
            })
            os.chmod(self.pending_path, 0o600)
            return row

    def approve_all_high(self) -> tuple[list, list]:
        """Approve confident, code-parsed entries; return ``(rows, refusals)``."""
        rows, refusals = [], []
        for entry in self.entries():
            if (entry["sourceType"] not in BULK_APPROVABLE
                    or entry["confidence"] < HIGH_CONFIDENCE or entry["warnings"]):
                continue
            try:
                rows.append(self.approve(entry["id"]))
            except QueueError as exc:
                refusals.append(str(exc))
        return rows, refusals

    def reject(self, entry_id: str) -> dict:
        with self._locked():
            doc = self._queue_doc()
            entry = self._find(doc, entry_id)
            doc["pending"].remove(entry)
            doc["rejected"].append({"id": entry["id"], "event": entry["event"]})
            write_private_json(self.pending_path, doc)
            return entry
