"""Deterministic source health report. Persists timestamps, never ages."""

from __future__ import annotations

from datetime import datetime

from .cache import atomic_write_json, format_utc, read_json


def source_health(source_id: str, status: str, event_count: int,
                  last_success_at: str | None = None, error: str | None = None,
                  quarantined: int = 0) -> dict:
    entry = {
        "id": source_id,
        "status": status,
        "eventCount": event_count,
        "lastSuccessAt": last_success_at,
        "quarantined": quarantined,
    }
    if error:
        entry["error"] = error[:500]
    return entry


def build_health(sources: list, now_utc: datetime, previous: dict | None = None) -> dict:
    """Keep the previous ``lastUpdated`` when nothing else changed."""
    ordered = sorted(sources, key=lambda s: s["id"])
    if previous and previous.get("sources") == ordered and previous.get("lastUpdated"):
        return {"lastUpdated": previous["lastUpdated"], "sources": ordered}
    return {"lastUpdated": format_utc(now_utc), "sources": ordered}


def load_health(path) -> dict:
    data = read_json(path, {})
    return data if isinstance(data, dict) else {}


def last_success_at(health: dict, source_id: str) -> str | None:
    for entry in health.get("sources") or []:
        if isinstance(entry, dict) and entry.get("id") == source_id:
            return entry.get("lastSuccessAt")
    return None


def write_health(path, report: dict) -> bool:
    """Write only when the content differs from what is on disk."""
    if read_json(path) == report:
        return False
    atomic_write_json(path, report)
    return True
