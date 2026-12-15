"""Scrape structured event feeds over direct, deadline-bound HTTPS."""

from __future__ import annotations

import http.client
import io
import ipaddress
import json
import math
import queue
import re
import socket
import ssl
import threading
import time
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import urlencode, urljoin, urlsplit

from ..merge import TICKETING_DOMAINS
from ..schema import NY, clean_text, extract_host, host_allowed, normalize_host
from .base import ScrapeError

DEADLINE_SECONDS = 45
MAX_REDIRECTS = 5
MAX_PAGES = 5
MAX_STUCK_DNS_THREADS = 2
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
_REDIRECTS = {301, 302, 303, 307, 308}
_HEADERS = {
    "Accept-Encoding": "identity",
    "Connection": "close",
    "Accept": "application/json",
    "User-Agent": "RVACalendarCore/0.1 (https://github.com/seanperkins/rva-arts-hub)",
}


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("fetch deadline exceeded")
    return remaining


class _DeadlineRawIO(io.RawIOBase):
    def __init__(self, dsock):
        self._dsock = dsock

    def readable(self) -> bool:
        return True

    def readinto(self, buffer):
        return self._dsock.recv_into(buffer)

    def close(self):
        if not self.closed:
            try:
                super().close()
            finally:
                self._dsock._release()


class _DeadlineSocket:
    def __init__(self, sock, deadline: float):
        self._sock = sock
        self._deadline = deadline
        self._refs = 1
        self._conn_closed = False
        self._underlying_closed = False

    def recv(self, *args):
        self._sock.settimeout(_remaining(self._deadline))
        return self._sock.recv(*args)

    def recv_into(self, *args):
        self._sock.settimeout(_remaining(self._deadline))
        return self._sock.recv_into(*args)

    def send(self, *args):
        self._sock.settimeout(_remaining(self._deadline))
        return self._sock.send(*args)

    def sendall(self, *args):
        self._sock.settimeout(_remaining(self._deadline))
        return self._sock.sendall(*args)

    def makefile(self, mode="rb", buffering=-1):
        if mode != "rb":
            raise ValueError("only binary reads are supported")
        self._refs += 1
        raw = _DeadlineRawIO(self)
        try:
            return io.BufferedReader(raw, buffering if buffering > 0 else io.DEFAULT_BUFFER_SIZE)
        except BaseException:
            raw.close()
            raise

    def _release(self):
        self._refs -= 1
        if self._refs == 0 and not self._underlying_closed:
            self._underlying_closed = True
            self._sock.close()

    def close(self):
        if not self._conn_closed:
            self._conn_closed = True
            self._release()


_NAT64_PREFIX = ipaddress.IPv6Network("64:ff9b::/96")


def _unwrap_ip(ip):
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return ip.ipv4_mapped
        if ip in _NAT64_PREFIX:
            return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return ip


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, port, *, deadline, resolve):
        super().__init__(host, port=port, context=ssl.create_default_context())
        self._deadline = deadline
        self._resolve = resolve

    def connect(self):
        addresses = self._resolve(self.host, self.port, self._deadline)
        for _, _, _, _, sockaddr in addresses:
            ip = _unwrap_ip(ipaddress.ip_address(sockaddr[0]))
            if not ip.is_global or (
                ip.is_multicast or ip.is_private or ip.is_loopback
                or ip.is_link_local or ip.is_reserved or ip.is_unspecified
            ):
                raise ScrapeError("feed resolved to a non-global unicast address")

        last_error = None
        for family, socktype, protocol, _, sockaddr in addresses:
            raw = None
            try:
                raw = socket.socket(family, socktype, protocol)
                raw.settimeout(_remaining(self._deadline))
                raw.connect(sockaddr)
                raw.settimeout(_remaining(self._deadline))
                tls = self._context.wrap_socket(raw, server_hostname=self.host)
                raw = None
            except OSError as exc:
                last_error = exc
            else:
                self.sock = _DeadlineSocket(tls, self._deadline)
                return
            finally:
                if raw is not None:
                    raw.close()
        _remaining(self._deadline)
        raise ScrapeError("could not connect to feed") from last_error


def _allowed_feed_url(url, host) -> bool:
    return bool(host and extract_host(url) == host and urlsplit(url).scheme == "https")


class FeedJsonDriver:
    def __init__(self):
        self._url_cache: dict[str, bytes] = {}
        self._dns_lock = threading.Lock()
        self._active_dns_threads = 0

    def _resolve(self, host, port, deadline):
        if deadline <= time.monotonic():
            raise ScrapeError("fetch deadline exceeded")
        result = queue.Queue(maxsize=1)

        def lookup():
            try:
                addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            except Exception as exc:
                addresses = exc
            finally:
                with self._dns_lock:
                    self._active_dns_threads -= 1
            result.put(addresses)

        worker = threading.Thread(target=lookup, daemon=True)
        with self._dns_lock:
            if self._active_dns_threads >= MAX_STUCK_DNS_THREADS:
                raise ScrapeError("too many stuck DNS lookups")
            self._active_dns_threads += 1
        try:
            worker.start()
        except Exception as exc:
            with self._dns_lock:
                self._active_dns_threads -= 1
            raise ScrapeError("could not start DNS lookup") from exc
        try:
            addresses = result.get(timeout=_remaining(deadline))
        except (TimeoutError, queue.Empty) as exc:
            raise ScrapeError("fetch deadline exceeded") from exc
        if isinstance(addresses, Exception):
            raise addresses
        return addresses

    def _fetch(self, url, host, deadline) -> bytes:
        redirects_left = MAX_REDIRECTS
        while True:
            if not _allowed_feed_url(url, host):
                raise ScrapeError("feed URL must use HTTPS on the configured host")
            _remaining(deadline)
            parts = urlsplit(url)
            target = parts.path or "/"
            if parts.query:
                target += "?" + parts.query
            conn = _PinnedHTTPSConnection(
                parts.hostname, parts.port if parts.port is not None else 443,
                deadline=deadline, resolve=self._resolve)
            resp = None
            try:
                conn.request("GET", target, headers=_HEADERS)
                resp = conn.getresponse()
                if resp.status == 200:
                    return _read_body(resp)
                if resp.status not in _REDIRECTS:
                    raise ScrapeError(f"feed returned HTTP {resp.status}")
                location = resp.getheader("Location")
            finally:
                try:
                    if resp is not None:
                        resp.close()
                finally:
                    conn.close()
            if not location or not redirects_left:
                raise ScrapeError("feed redirect has no destination or exceeds the redirect limit")
            redirects_left -= 1
            url = urljoin(url, location)

    def _payload(self, url, host, deadline) -> dict:
        raw = self._url_cache.get(url)
        if raw is None:
            raw = self._fetch(url, host, deadline)
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ScrapeError("feed payload must be an object")
        self._url_cache[url] = raw
        return payload

    def scrape(self, source: dict) -> list:
        deadline = time.monotonic() + DEADLINE_SECONDS
        try:
            url = source.get("feedUrl") or source["url"]
            host = extract_host(url)
            if not _allowed_feed_url(url, host):
                raise ScrapeError("feed URL must use HTTPS on the configured host")
            driver = source.get("driver")
            if driver == "tribe_events":
                return self._tribe_events(source, url, host, deadline)
            if driver == "squarespace_json":
                payload = self._payload(url, host, deadline)
                rows = payload.get("upcoming", payload.get("items"))
                return _parse_rows(rows, source, _squarespace_fields)
            raise ScrapeError(f"unknown JSON feed driver: {driver!r}")
        except (OSError, ValueError, TypeError, OverflowError, RecursionError,
                http.client.HTTPException) as exc:
            raise ScrapeError(f"could not scrape JSON feed: {exc}") from exc

    def _tribe_events(self, source, url, host, deadline) -> list:
        parts = urlsplit(url)
        filters = urlencode({"start_date": datetime.now(NY).date(), "per_page": 50})
        query = f"{parts.query}&{filters}" if parts.query else filters
        url = parts._replace(query=query).geturl()
        events = []
        seen = set()
        for _ in range(MAX_PAGES):
            seen.add(url)
            payload = self._payload(url, host, deadline)
            events.extend(_parse_rows(payload.get("events"), source, _tribe_fields))
            url = payload.get("next_rest_url")
            if not _allowed_feed_url(url, host) or url in seen:
                break
        return events


def _read_body(resp) -> bytes:
    body = bytearray()
    while chunk := resp.read(min(65536, MAX_RESPONSE_BYTES + 1 - len(body))):
        body.extend(chunk)
        if len(body) > MAX_RESPONSE_BYTES:
            raise ScrapeError("feed response exceeds 5 MiB")
    if resp.length:
        raise ScrapeError("incomplete feed response")
    return bytes(body)


class _EventHTML(HTMLParser):
    def __init__(self, value):
        super().__init__(convert_charrefs=False)
        self.links = []
        self._text = []
        if isinstance(value, str):
            self.feed(value)
            self.close()

    @property
    def text(self):
        return " ".join(clean_text("".join(self._text)).split())

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.links.extend(value for name, value in attrs if name == "href" and value)
        if tag in ("br", "p", "div", "li"):
            self._text.append(" ")

    def handle_endtag(self, tag):
        if tag in ("p", "div", "li"):
            self._text.append(" ")

    def handle_data(self, data):
        self._text.append(data)

    def handle_entityref(self, name):
        self._text.append(f"&{name};")

    def handle_charref(self, name):
        self._text.append(f"&#{name};")


def _text(value) -> str:
    return _EventHTML(value).text


def _object(value) -> dict:
    return value if isinstance(value, dict) else {}


def _address(*parts) -> str:
    return ", ".join(text for value in parts if (text := _text(value)))


def _tags(item) -> list:
    tags = item.get("tags")
    if not isinstance(tags, list):
        return []
    return [
        text for tag in tags
        if (text := _text(tag.get("name") if isinstance(tag, dict) else tag))
    ]


def _matches(keywords, text) -> bool:
    return any(re.search(rf"\b{re.escape(kw)}\b", text, re.I) for kw in keywords)


def _event_url(source, canonical, links) -> str:
    base = source["url"]
    allowed = {extract_host(base)} | {
        normalize_host(domain) for domain in source.get("allowedDomains") or []
    }
    for raw, ticket_only in [*((link, True) for link in links), (canonical, False)]:
        if not isinstance(raw, str) or not raw:
            continue
        try:
            url = urljoin(base, raw)
        except ValueError:
            continue
        host = extract_host(url)
        if host_allowed(host, allowed) and (
            not ticket_only or host_allowed(host, TICKETING_DOMAINS)
        ):
            return url
    return base


_PRICE = re.compile(r"(?<![\w$-])\$\s*((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)(?!\d|[.,]\d)")
_FREE_FIELD = re.compile(r"(?<!-)\b(?:free|no\s+cover)\b(?!-)", re.I)
_FREE_PROSE = re.compile(
    r"(?<!-)\b(?:free\s+(?:admission|entry|event|show|to\s+attend|tickets?|and\s+open\s+to\s+the\s+public)|"
    r"(?:admission|entry|this\s+event)\s+is\s+free|no\s+cover)\b(?!-)",
    re.I,
)
_DISCOUNT = re.compile(r"\s*(?:off\b|discount\b|(?:processing|service)\s+fee\b|fee\b)", re.I)


def _cost(cost, description) -> tuple[str, float | None]:
    for is_explicit_field, text in ((True, cost), (False, description)):
        prices = []
        for match in _PRICE.finditer(text):
            if not _DISCOUNT.match(text, match.end()):
                value = float(match[1].replace(",", ""))
                if math.isfinite(value):
                    prices.append((match.group(), value))
        free_re = _FREE_FIELD if is_explicit_field else _FREE_PROSE
        free = free_re.search(text)
        if free:
            prices.append((free.group(), 0.0))
        if prices:
            label = cost if is_explicit_field else " / ".join(dict.fromkeys(label for label, _ in prices))
            return label, min(value for _, value in prices)
    return "", None


def _date_fields(start, end, *, all_day=False) -> dict:
    fields = {"date": start.date().isoformat()}
    if not all_day:
        fields["startTime"] = start.strftime("%H:%M")
    if end is not None and end.date() > start.date():
        fields["endDate"] = end.date().isoformat()
    if end is not None and not all_day:
        fields["endTime"] = end.strftime("%H:%M")
    return fields


def _tribe_fields(item) -> dict:
    start = item.get("start_date")
    if not start:
        return {}
    fmt = "%Y-%m-%d %H:%M:%S"
    end = item.get("end_date")
    venue = _object(item.get("venue"))
    location = _text(venue.get("venue"))
    address = _address(venue.get("address"), venue.get("city"),
                       venue.get("stateprovince") or venue.get("state"), venue.get("zip"))
    details = _object(item.get("cost_details"))
    cost = _text(item.get("cost"))
    if not cost and details.get("currency_symbol") == "$":
        prices = details.get("values")
        if isinstance(prices, list):
            cost = " / ".join(f"${price}" for price in prices
                              if re.fullmatch(r"\d+(?:\.\d+)?", str(price)))
    return {
        **_date_fields(datetime.strptime(start, fmt), datetime.strptime(end, fmt) if end else None,
                       all_day=item.get("all_day")),
        "location": location,
        "address": address,
        "url": item.get("url"),
        "cost": cost,
    }


def _epoch(value):
    if type(value) in (int, float):
        return datetime.fromtimestamp(value / 1000, NY)
    return None


def _squarespace_fields(item) -> dict:
    start_ms = item.get("startDate")
    start = _epoch(start_ms)
    if start is None:
        return {}
    end_ms = item.get("endDate")
    end = _epoch(end_ms)
    if end is not None and end_ms <= start_ms:
        end = None
    location = _object(item.get("location"))
    return {
        **_date_fields(start, end),
        "location": _text(location.get("addressTitle") or location.get("name")),
        "address": _address(location.get("addressLine1") or location.get("address"),
                            location.get("addressLine2"), location.get("city"),
                            location.get("state"), location.get("postalCode")),
        "url": item.get("fullUrl"),
        "cost": _text(item.get("cost")),
    }


def _parse_rows(rows, source, fields_for) -> list:
    if not isinstance(rows, list):
        raise ScrapeError("feed event collection must be a list")
    found = []
    for item in rows:
        if not isinstance(item, dict) or not (fields := fields_for(item)):
            continue
        title = _text(item.get("title"))
        body = _EventHTML(item.get("description") or item.get("body") or item.get("excerpt"))
        tags = _tags(item)
        description = body.text
        haystack = " ".join([title, description, *tags])
        include = source.get("includeKeywords") or []
        exclude = source.get("excludeKeywords") or []
        if (include and not _matches(include, haystack)) or _matches(exclude, haystack):
            continue
        cost, cost_value = _cost(fields["cost"], description)
        found.append({
            **fields,
            "source": source["id"],
            "sourceUrl": source["url"],
            "title": title,
            "location": fields["location"] or _text(source.get("location")),
            "address": fields["address"] or _text(source.get("address")),
            "cost": cost,
            "costValue": cost_value,
            "url": _event_url(source, fields["url"], body.links),
            "description": description,
            "tags": list(dict.fromkeys([*tags, *(source.get("defaultTags") or [])])),
            "status": "confirmed",
            "registrationStatus": "unknown",
            "instructor": None,
        })
    return found
