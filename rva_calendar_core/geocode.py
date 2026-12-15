"""Nominatim geocoding and venues.json maintenance."""

from __future__ import annotations

import json
import logging
import time
import urllib.parse
import urllib.request
from pathlib import Path

from .cache import atomic_write_json, read_json
from .schema import clean_text, normalize_address, normalize_venue_key

__all__ = [
    "Geocoder", "merge_venues", "normalize_address", "normalize_venue_key", "update_venues",
]

log = logging.getLogger(__name__)

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "RVACalendarCore/0.1 (https://github.com/seanperkins/rva-arts-hub)"
REQUEST_DELAY_SECONDS = 1.1


def _fetch_json(url: str, headers: dict):
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.loads(response.read().decode("utf-8"))


class Geocoder:
    def __init__(self, fetcher=_fetch_json, delay: float = REQUEST_DELAY_SECONDS,
                 sleep=time.sleep, user_agent: str = USER_AGENT,
                 cache_path: Path | None = None, seed_venues_path: Path | None = None):
        self.fetcher = fetcher
        self.delay = delay
        self.sleep = sleep
        self.headers = {"User-Agent": user_agent, "Accept": "application/json"}
        self._requested = False
        self.cache_path = cache_path
        self._coordinates: dict = {}
        if cache_path is not None:
            if seed_venues_path is not None and cache_path.resolve() == seed_venues_path.resolve():
                raise ValueError("geocode cache and seed venues must use separate paths")
            for path in (cache_path, seed_venues_path):
                if path is None:
                    continue
                entries = read_json(path, {})
                if isinstance(entries, dict):
                    for address, entry in entries.items():
                        if _has_coords(entry):
                            self._coordinates.setdefault(normalize_venue_key(address), entry)

    def _search(self, query: str):
        if self._requested:
            self.sleep(self.delay)
        self._requested = True
        params = urllib.parse.urlencode(
            {"q": query, "format": "json", "limit": 1, "countrycodes": "us"})
        data = self.fetcher(f"{NOMINATIM_URL}?{params}", self.headers)
        if not data:
            return None
        return float(data[0]["lat"]), float(data[0]["lon"])

    def geocode(self, address: str, location: str | None = None):
        """Return (lat, lng) or None, retrying with a Richmond-biased query."""
        address = normalize_address(address)
        if self.cache_path is None:
            return self._lookup(address, location)
        key = normalize_venue_key(address)
        if key in self._coordinates:
            entry = self._coordinates[key]
            return entry["lat"], entry["lng"]
        found = self._lookup(address, location)
        if found is not None:
            lat, lng = found
            updated = {**self._coordinates, key: {"lat": lat, "lng": lng}}
            atomic_write_json(self.cache_path, updated, sort_keys=True)
            self._coordinates = updated
        return found

    def _lookup(self, address: str, location: str | None):
        found = self._search(address)
        if found:
            return found
        if "richmond" not in address.lower():
            return self._search(f"{address}, Richmond, VA")
        if location:
            return self._search(f"{clean_text(location).strip()}, Richmond, VA")
        return None


def _has_coords(entry) -> bool:
    return (isinstance(entry, dict) and entry.get("lat") is not None
            and entry.get("lng") is not None)


def merge_venues(existing: dict, incoming: dict) -> dict:
    """Overlay incoming venues without ever replacing coordinates with nulls."""
    merged = {normalize_venue_key(k): v for k, v in existing.items()}
    for address, entry in incoming.items():
        name = normalize_venue_key(address)
        if _has_coords(entry) or name not in merged:
            merged[name] = entry
    return merged


def compute_venues(events: list, venues_path, geocoder: Geocoder) -> tuple[dict, bool]:
    """Geocode addresses missing from venues.json; return (venues, changed)."""
    stored = read_json(venues_path, {})
    venues = dict(stored) if isinstance(stored, dict) else {}
    for event in events:
        address = normalize_address(event.get("address"))
        if not address or address in venues:
            continue
        location = clean_text(event.get("location") or "").strip() or None
        try:
            found = geocoder.geocode(address, location)
        except Exception as exc:  # transient network or payload error: retry next run
            log.warning("geocoding %r failed: %s", address, exc)
            continue
        lat, lng = found or (None, None)
        venues[address] = {"location": location, "address": address, "lat": lat, "lng": lng}
    return venues, venues != stored


def update_venues(events: list, venues_path, geocoder: Geocoder) -> dict:
    """Geocode addresses missing from venues.json and write it if it changed."""
    venues, changed = compute_venues(events, venues_path, geocoder)
    if changed:
        atomic_write_json(venues_path, venues, sort_keys=True)
    return venues
