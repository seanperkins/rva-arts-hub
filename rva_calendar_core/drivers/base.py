"""Driver contracts plus the BaseScraper/Event and JSON-LD helpers of the vertical repos."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any, Callable, Optional
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from ..cache import get_cache, resolve_fallback
from ..schema import is_active_at

USER_AGENT = "RVA-Calendar-Core/0.1"


class ScrapeError(RuntimeError):
    """A source could not be scraped; the caller decides about fallback."""


@dataclass
class SourceRunResult:
    source_id: str
    events: list = field(default_factory=list)
    error: Optional[str] = None


def run_sources(sources: list, scrape: Callable[[dict], list]) -> list:
    """Scrape each source in turn; one failure never stops the rest."""
    results = []
    for source in sources:
        try:
            results.append(SourceRunResult(source["id"], scrape(source)))
        except Exception as exc:  # any driver failure is per source
            results.append(SourceRunResult(source["id"], error=f"{type(exc).__name__}: {exc}"))
    return results


@dataclass
class Event:
    """Normalized event structure."""

    source: str
    source_url: str
    title: str
    date: str  # YYYY-MM-DD
    start_time: Optional[str] = None  # HH:MM
    end_time: Optional[str] = None  # HH:MM
    location: str = ""
    address: str = ""
    cost: str = ""
    cost_value: Optional[float] = None
    url: str = ""
    description: str = ""
    tags: list = field(default_factory=list)
    status: str = "confirmed"
    registration_status: str = "unknown"
    instructor: Optional[str] = None
    end_date: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        data = {
            "source": self.source,
            "sourceUrl": self.source_url,
            "title": self.title,
            "date": self.date,
            "startTime": self.start_time,
            "endTime": self.end_time,
            "location": self.location,
            "address": self.address,
            "cost": self.cost,
            "costValue": self.cost_value,
            "url": self.url,
            "description": self.description,
            "tags": self.tags,
            "status": self.status,
            "registrationStatus": self.registration_status,
            "instructor": self.instructor,
        }
        if self.end_date:
            data["endDate"] = self.end_date
        return data

    def is_future(self, now_utc: Optional[datetime] = None) -> bool:
        """True while the effective end has not passed."""
        return is_active_at(self.to_dict(), now_utc or datetime.now(timezone.utc))


class JsonLdExtractor(HTMLParser):
    """Extract JSON-LD structured data from HTML."""

    def __init__(self):
        super().__init__()
        self.json_ld_blocks: list = []
        self._in_json_ld = False
        self._current_data = ""

    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("type") == "application/ld+json":
            self._in_json_ld = True
            self._current_data = ""

    def handle_endtag(self, tag):
        if tag == "script" and self._in_json_ld:
            self._in_json_ld = False
            try:
                data = json.loads(self._current_data)
            except json.JSONDecodeError:
                return
            self.json_ld_blocks.extend(data if isinstance(data, list) else [data])

    def handle_data(self, data):
        if self._in_json_ld:
            self._current_data += data


def extract_json_ld(html: str) -> list:
    parser = JsonLdExtractor()
    parser.feed(html)
    return parser.json_ld_blocks


def find_events_in_json_ld(json_ld_blocks: list) -> list:
    """Find Event objects anywhere in JSON-LD data."""
    events = []

    def search(obj):
        if isinstance(obj, dict):
            kind = obj.get("@type", "")
            if kind == "Event" or (isinstance(kind, list) and "Event" in kind):
                events.append(obj)
            for value in obj.values():
                search(value)
        elif isinstance(obj, list):
            for item in obj:
                search(item)

    search(json_ld_blocks)
    return events


def _split_iso(value) -> tuple:
    text = value if isinstance(value, str) else ""
    day, _, clock = text.partition("T")
    return day[:10], clock[:5] or None


def parse_json_ld_event(event_data: dict, source: str, source_url: str) -> Optional[Event]:
    """Parse a JSON-LD Event; return None when it is malformed."""
    try:
        date, start_time = _split_iso(event_data.get("startDate"))
        end_date, end_time = _split_iso(event_data.get("endDate"))

        place = event_data.get("location", {})
        location, address = "", ""
        if isinstance(place, dict):
            location = place.get("name", "")
            raw = place.get("address", {})
            if isinstance(raw, dict):
                keys = ("streetAddress", "addressLocality", "addressRegion", "postalCode")
                address = ", ".join(raw[k] for k in keys if raw.get(k))
            elif isinstance(raw, str):
                address = raw
        elif isinstance(place, str):
            location = place

        offers = event_data.get("offers") or {}
        if isinstance(offers, list):
            offers = offers[0]
        cost, cost_value = "", None
        if offers.get("price"):
            cost_value = float(offers["price"])
            currency = offers.get("priceCurrency", "USD")
            cost = f"${cost_value:.2f}" if currency == "USD" else f"{cost_value} {currency}"

        return Event(
            source=source,
            source_url=source_url,
            title=event_data.get("name", ""),
            date=date,
            start_time=start_time,
            end_time=end_time,
            location=location,
            address=address,
            cost=cost,
            cost_value=cost_value,
            url=event_data.get("url", source_url),
            description=event_data.get("description", ""),
            tags=["open-session"],
            end_date=end_date if end_date > date else None,
        )
    except (AttributeError, TypeError, ValueError, IndexError, KeyError):
        return None


@dataclass
class FetchResult:
    html: str
    status_code: int
    etag: Optional[str] = None
    last_modified: Optional[str] = None
    from_cache: bool = False
    not_modified: bool = False


class BaseScraper(ABC):
    """Base class for hand-written scrapers."""

    source_id: str = ""
    source_url: str = ""
    default_location: str = ""
    default_address: str = ""
    default_tags: list = []

    def __init__(self, cache=None):
        self.cache = cache or get_cache()
        self.default_tags = list(type(self).default_tags)

    def fetch(self, url: str, use_cache_headers: bool = True) -> FetchResult:
        headers = {"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"}
        if use_cache_headers:
            headers.update(self.cache.get_http_headers(self.source_id))
        try:
            with urlopen(Request(url, headers=headers), timeout=30) as response:
                return FetchResult(
                    html=response.read().decode("utf-8"),
                    status_code=response.status,
                    etag=response.headers.get("ETag"),
                    last_modified=response.headers.get("Last-Modified"),
                )
        except HTTPError as exc:
            if exc.code == 304:
                return FetchResult(html="", status_code=304, not_modified=True)
            raise
        except URLError as exc:
            raise ScrapeError(f"Failed to fetch {url}: {exc}") from exc

    def get_cached_events(self) -> Optional[list]:
        entry = self.cache.get(self.source_id)
        return entry.events if entry else None

    def save_to_cache(self, events: list, etag: Optional[str] = None,
                      last_modified: Optional[str] = None):
        self.cache.set(
            source=self.source_id,
            events=[e.to_dict() for e in events],
            url=self.source_url,
            etag=etag,
            last_modified=last_modified,
        )

    def extract_json_ld_events(self, html: str) -> list:
        parsed = (
            parse_json_ld_event(data, self.source_id, self.source_url)
            for data in find_events_in_json_ld(extract_json_ld(html))
        )
        return [event for event in parsed if event and event.is_future()]

    @abstractmethod
    def scrape(self) -> list:
        """Return Event objects. Override in subclasses."""

    def run(self) -> list:
        """Scrape with caching; on error return last good rows within the age cap."""
        cached = self.get_cached_events()
        if cached is not None:
            return cached
        try:
            events = [e for e in self.scrape() if e.is_future()]
        except Exception as exc:  # third-party pages fail in many ways
            print(f"  [{self.source_id}] Error: {exc}")
            entry = self.cache.cache.get(self.source_id)
            if not entry:
                return []
            return resolve_fallback(
                entry.last_good_events, entry.last_good_at, datetime.now(timezone.utc))[1]
        self.save_to_cache(events)
        return [e.to_dict() for e in events]
