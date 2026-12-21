"""Follow public bio-link hubs to ticketing pages and read their event metadata.

Only HTTPS URLs on an allowlist are fetched, on every redirect hop, and the
connection is pinned to a checked global IP. Instagram itself is never fetched.
"""

from __future__ import annotations

import http.client
import re
import time
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from ..ingest.queue import clean_url
from ..merge import TICKETING_DOMAINS
from ..schema import NY, clean_text, extract_host, host_allowed
from .base import USER_AGENT, ScrapeError, extract_json_ld
from .feed_json import FeedJsonDriver, _PinnedHTTPSConnection, _read_body

HUB_HOSTS = frozenset({"linktr.ee", "beacons.ai", "campsite.bio", "bio.site"})
EVENT_HOSTS = TICKETING_DOMAINS | {"shotgun.live"}
DEADLINE_SECONDS = 30
MAX_REDIRECTS = 5
MAX_LINKS = 25
MAX_EVENTS_PER_PAGE = 20
_REDIRECTS = {301, 302, 303, 307, 308}
_HEADERS = {
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Encoding": "identity",
    "Connection": "close",
    "User-Agent": USER_AGENT,
}
_EMBEDDED_URL = re.compile(r"""https?://[^\s"'<>\\]+""")


class SafeFetcher:
    def __init__(self):
        self._resolver = FeedJsonDriver()

    def __call__(self, url: str, allowed: frozenset) -> tuple[str, str]:
        """Return ``(final_url, text)`` or raise ScrapeError."""
        deadline = time.monotonic() + DEADLINE_SECONDS
        for _ in range(MAX_REDIRECTS + 1):
            parts = urlsplit(url)
            if parts.scheme == "http":
                parts = parts._replace(scheme="https")
                url = parts.geturl()
            if (parts.scheme != "https" or not host_allowed(extract_host(url), allowed)
                    or parts.port not in (None, 443)):
                raise ScrapeError(f"refusing to fetch {url!r}: not an allowed HTTPS host")
            conn = _PinnedHTTPSConnection(
                parts.hostname, 443, deadline=deadline, resolve=self._resolver._resolve)
            try:
                conn.request("GET", (parts.path or "/") + (f"?{parts.query}" if parts.query else ""),
                             headers=_HEADERS)
                response = conn.getresponse()
                if response.status == 200:
                    return url, _read_body(response).decode("utf-8", errors="replace")
                location = response.getheader("Location")
                if response.status not in _REDIRECTS or not location:
                    raise ScrapeError(f"{url} returned HTTP {response.status}")
                url = urljoin(url, location)
            except (OSError, ValueError, http.client.HTTPException) as exc:
                raise ScrapeError(f"could not fetch {url}: {exc}") from exc
            finally:
                conn.close()
        raise ScrapeError("too many redirects")


class _Page(HTMLParser):
    def __init__(self, text: str):
        super().__init__()
        self.links: list = []
        self.meta: dict = {}
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "a" and values.get("href"):
            self.links.append(values["href"])
        elif tag == "meta":
            name = values.get("property") or values.get("name")
            if name and values.get("content"):
                self.meta.setdefault(name.lower(), values["content"])


def extract_event_links(text: str, page_url: str) -> list:
    """Ticketing URLs from anchors and from JSON embedded by client-rendered hubs."""
    unescaped = text.replace("\\/", "/").replace("\\u002F", "/").replace("\\u0026", "&")
    found = {}
    for raw in [*_Page(text).links, *_EMBEDDED_URL.findall(unescaped)]:
        try:
            url = clean_url(urljoin(page_url, raw.replace("&amp;", "&")))
        except ValueError:
            continue
        path = urlsplit(url).path.strip("/") if url else ""
        host = extract_host(url) if url else ""
        is_listing = path or host.count(".") > 1
        if url and is_listing and host_allowed(host, EVENT_HOSTS):
            found.setdefault(url.rstrip("/"), url)
    return list(found.values())[:MAX_LINKS]


def _event_objects(node):
    if isinstance(node, dict):
        kinds = node.get("@type")
        kinds = kinds if isinstance(kinds, list) else [kinds]
        if any(isinstance(k, str) and (k.endswith("Event") or k == "Festival") for k in kinds):
            yield node
        else:
            for value in node.values():
                yield from _event_objects(value)
    elif isinstance(node, list):
        for item in node:
            yield from _event_objects(item)


def _local_parts(value) -> tuple[str, str | None]:
    """Split an ISO timestamp into Richmond date and time."""
    text = value.strip() if isinstance(value, str) else ""
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return "", None
    if len(text) <= 10:
        return moment.date().isoformat(), None
    if moment.tzinfo is not None:
        moment = moment.astimezone(NY)
    return moment.date().isoformat(), moment.strftime("%H:%M")


def _text(value) -> str:
    return clean_text(value).strip() if isinstance(value, str) else ""


def _first(value) -> dict:
    if isinstance(value, list):
        value = value[0] if value else None
    return value if isinstance(value, dict) else {}


def _venue(node) -> tuple[str, str]:
    place = node.get("location")
    if isinstance(place, str):
        return _text(place), ""
    place = _first(place)
    address = place.get("address")
    if isinstance(address, dict):
        keys = ("streetAddress", "addressLocality", "addressRegion", "postalCode")
        address = ", ".join(_text(address.get(key)) for key in keys if address.get(key))
    return _text(place.get("name")), _text(address)


def _price(node) -> tuple[str, float | None]:
    offers = _first(node.get("offers"))
    try:
        value = float(offers.get("price", offers.get("lowPrice")))
    except (TypeError, ValueError):
        return "", None
    if value == 0:
        return "Free", 0.0
    return f"${value:.2f}", value


def parse_event_page(text: str, page_url: str) -> list:
    """Events from JSON-LD, falling back to one OpenGraph record."""
    events = []
    for node in _event_objects(extract_json_ld(text)):
        date, start = _local_parts(node.get("startDate"))
        end_date, end = _local_parts(node.get("endDate"))
        location, address = _venue(node)
        cost, cost_value = _price(node)
        url = clean_url(node.get("url"))
        events.append({
            "title": _text(node.get("name")),
            "date": date,
            "startTime": start,
            "endDate": end_date if end_date > date else None,
            "endTime": end,
            "location": location,
            "address": address,
            "cost": cost,
            "costValue": cost_value,
            "url": url if host_allowed(extract_host(url), EVENT_HOSTS) else page_url,
            "description": _text(node.get("description")),
        })
        if len(events) == MAX_EVENTS_PER_PAGE:
            break
    if events:
        return events
    meta = _Page(text).meta
    if not meta.get("og:title"):
        return []
    date, start = _local_parts(meta.get("event:start_time") or meta.get("og:start_time"))
    return [{
        "title": _text(meta["og:title"]),
        "date": date,
        "startTime": start,
        "description": _text(meta.get("og:description")),
        "url": page_url,
    }]


class BioLinkDriver:
    def __init__(self, fetch=None):
        self.fetch = fetch or SafeFetcher()

    def scrape(self, entry: dict) -> tuple[list, list]:
        """Return ``(candidates, errors)``; raise when every ticket page failed."""
        hub_url = entry.get("hubUrl") or ""
        final_url, text = self.fetch(hub_url, HUB_HOSTS)
        candidates, errors = [], []
        links = extract_event_links(text, final_url)
        for link in links:
            try:
                page_url, page = self.fetch(link, EVENT_HOSTS)
                events = parse_event_page(page, clean_url(page_url))
            except (ScrapeError, ValueError, OverflowError, RecursionError) as exc:
                errors.append(f"{link}: {exc}")
                continue
            for event in events:
                event["scene"] = entry.get("scene", "")
                for name in ("location", "address"):
                    event[name] = event.get(name) or entry.get(name) or ""
                candidates.append(event)
        if links and len(errors) == len(links):
            raise ScrapeError(f"all {len(links)} ticket pages failed: {'; '.join(errors[:3])}")
        return candidates, errors
