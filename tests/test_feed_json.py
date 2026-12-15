import http.client
import ipaddress
import json
import os
import socket
import ssl
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from rva_calendar_core.drivers import FeedJsonDriver, ScrapeError
from rva_calendar_core.drivers import feed_json
from rva_calendar_core.schema import NY

SOURCE = {
    "id": "gallery5",
    "driver": "squarespace_json",
    "url": "https://gallery5.example/calendar",
    "feedUrl": "https://gallery5-feed.example/calendar?format=json",
    "location": "Gallery5",
    "address": "200 W Marshall St",
    "allowedDomains": ["eventbrite.com"],
}
TRIBE = {**SOURCE, "driver": "tribe_events"}


def payload_bytes(**payload):
    return json.dumps(payload).encode()


def squarespace(title="Film", **fields):
    return {"title": title, "startDate": 1797379200000, **fields}


def tribe(title="Film", **fields):
    return {"title": title, "start_date": "2026-12-15 19:20:00", **fields}


class ParsingTest(unittest.TestCase):
    def test_tribe_pagination_provenance_and_event_windows(self):
        start = tribe("Cinema &amp; Film", end_date="2026-12-15 21:30:10",
                      venue=[], cost_details=[], url="/shows/cinema", description="<p>Doors at 7.</p>")
        multi_day = tribe("Overnight", end_date="2026-12-16 01:05:59",
                          venue={"venue": "Hall &amp; Annex", "address": "8 W Broad St",
                                 "city": "Richmond", "state": "VA", "zip": "23220"},
                          cost_details={"currency_symbol": "$", "values": ["20", "25"]})
        all_day = tribe("All day", end_date="2026-12-16 23:59:00", all_day=True)
        next_url = "https://www.gallery5-feed.example/calendar?page=2"
        driver = FeedJsonDriver()
        with patch.object(driver, "_fetch", side_effect=[
            payload_bytes(events=[start], next_rest_url=next_url),
            payload_bytes(events=[multi_day, all_day]),
        ]) as fetch:
            films, overnight, full_day = driver.scrape(TRIBE)
        first_url = fetch.call_args_list[0].args[0]
        self.assertEqual(parse_qs(urlsplit(first_url).query), {
            "format": ["json"], "start_date": [datetime.now(NY).date().isoformat()], "per_page": ["50"],
        })
        self.assertEqual(fetch.call_args_list[1].args[0], next_url)
        self.assertEqual((films["title"], films["description"]), ("Cinema & Film", "Doors at 7."))
        self.assertEqual((films["date"], films["startTime"], films["endTime"]),
                         ("2026-12-15", "19:20", "21:30"))
        self.assertNotIn("endDate", films)
        self.assertEqual(films["url"], "https://gallery5.example/shows/cinema")
        self.assertEqual((films["location"], films["address"]), ("Gallery5", "200 W Marshall St"))
        self.assertEqual((overnight["endDate"], overnight["endTime"]), ("2026-12-16", "01:05"))
        self.assertEqual(overnight["address"], "8 W Broad St, Richmond, VA, 23220")
        self.assertEqual(overnight["location"], "Hall & Annex")
        self.assertEqual((overnight["cost"], overnight["costValue"]), ("$20 / $25", 20))
        self.assertEqual(full_day["endDate"], "2026-12-16")
        self.assertNotIn("startTime", full_day)
        self.assertNotIn("endTime", full_day)
        for row in (films, overnight, full_day):
            for key, value in {"source": SOURCE["id"], "sourceUrl": SOURCE["url"],
                               "status": "confirmed", "registrationStatus": "unknown",
                               "instructor": None}.items():
                self.assertEqual(row[key], value)

    def test_off_host_and_downgraded_pagination_are_ignored(self):
        for next_url in ("https://eventbrite.com/page2", "http://gallery5-feed.example/page2",
                         "https://more.gallery5-feed.example/page2"):
            with self.subTest(url=next_url):
                driver = FeedJsonDriver()
                with patch.object(driver, "_fetch", return_value=payload_bytes(
                    events=[tribe()], next_rest_url=next_url,
                )) as fetch:
                    self.assertEqual(len(driver.scrape(TRIBE)), 1)
                    fetch.assert_called_once()

    def test_pagination_stops_after_five_pages(self):
        pages = [payload_bytes(events=[tribe(f"Film {i}")],
                               next_rest_url=f"https://gallery5-feed.example/{i}")
                 for i in range(1, feed_json.MAX_PAGES + 1)]
        driver = FeedJsonDriver()
        with patch.object(driver, "_fetch", side_effect=pages) as fetch:
            self.assertEqual(len(driver.scrape(TRIBE)), 5)
            self.assertEqual(fetch.call_count, 5)

    def test_squarespace_upcoming_precedence_and_shape(self):
        for payload, length in (({"upcoming": [], "items": [squarespace()]}, 0),
                                ({"items": [squarespace()]}, 1)):
            driver = FeedJsonDriver()
            with patch.object(driver, "_fetch", return_value=payload_bytes(**payload)):
                self.assertEqual(len(driver.scrape(SOURCE)), length)
        for source, raw in ((SOURCE, b"{}"), (SOURCE, b'{"upcoming":null,"items":[]}'),
                            (TRIBE, b'{"events":{}}'), (SOURCE, b"[]"),
                            (SOURCE, b"{not json"), (SOURCE, b"\xff"),
                            (SOURCE, b"[" * 3000 + b"]" * 3000)):
            with self.subTest(raw=raw[:24]):
                driver = FeedJsonDriver()
                with patch.object(driver, "_fetch", return_value=raw), self.assertRaises(ScrapeError):
                    driver.scrape(source)

    def test_squarespace_eastern_epoch_time_and_ticket_link_priority(self):
        rows = [
            squarespace("Overnight &amp; Film", endDate=1797400800000, fullUrl="/canonical",
                        body='<a href="//evil.example/x">Other</a> '
                             '<a href="https://eventbrite.com/tickets?a=1&amp;b=2">Tickets</a>',
                        location={"addressTitle": "The Hall", "addressLine1": "10 Main St",
                                  "addressLine2": "Richmond, VA"}),
            squarespace("Equal endpoints", endDate=1797379200000, fullUrl="//evil.example/x"),
            squarespace("Distinct feed host", fullUrl="https://gallery5-feed.example/show"),
            squarespace("Earlier end", endDate=1797379100000, fullUrl="/canonical"),
            squarespace("Missing epoch", startDate=None),
            squarespace("Text epoch", startDate="1797379200000"),
            squarespace("Boolean epoch", startDate=True),
        ]
        driver = FeedJsonDriver()
        with patch.object(driver, "_fetch", return_value=payload_bytes(upcoming=rows)):
            overnight, equal, feed_host, earlier = driver.scrape(SOURCE)
        self.assertEqual((overnight["date"], overnight["startTime"], overnight["endDate"],
                          overnight["endTime"]), ("2026-12-15", "19:00", "2026-12-16", "01:00"))
        self.assertEqual(overnight["url"], "https://eventbrite.com/tickets?a=1&b=2")
        self.assertEqual(overnight["address"], "10 Main St, Richmond, VA")
        self.assertEqual(overnight["location"], "The Hall")
        self.assertEqual(overnight["sourceUrl"], SOURCE["url"])
        self.assertEqual(equal["url"], SOURCE["url"])
        self.assertEqual(feed_host["url"], SOURCE["url"])
        self.assertEqual(earlier["url"], "https://gallery5.example/canonical")
        self.assertNotIn("endTime", equal)
        self.assertNotIn("endTime", earlier)

    def test_shared_keywords_and_cost(self):
        for source, key, factory in ((SOURCE, "upcoming", squarespace), (TRIBE, "events", tribe)):
            with self.subTest(driver=source["driver"]):
                rows = [
                    factory("Cinema Variety", description="Discount $5 off. <b>$20 adv / $25 door</b>"),
                    factory("CinemaScope", description="Context only"),
                    factory("Cinema Burlesque", cost="Free"),
                    factory("Tagged workshop", tags=["cinema"], cost="No cover"),
                    factory("Discount", description="CINEMA — $5 off"),
                    factory("Freewheel Cinema", description="Freewheel"),
                    factory("Cinema Plus", cost="$1,200 VIP ($20 off)"),
                ]
                driver = FeedJsonDriver()
                with patch.object(driver, "_fetch", return_value=payload_bytes(**{key: rows})):
                    films = driver.scrape({**source, "includeKeywords": ["cinema"],
                                           "defaultTags": ["cinema"],
                                           "excludeKeywords": ["burlesque"]})
                    variety = driver.scrape({**source, "includeKeywords": ["variety"],
                                             "excludeKeywords": ["cinema"]})
                self.assertEqual([row["title"] for row in films],
                                 ["Cinema Variety", "Tagged workshop", "Discount", "Freewheel Cinema", "Cinema Plus"])
                self.assertEqual([(row["cost"], row["costValue"]) for row in films], [
                    ("$20 / $25", 20.0), ("No cover", 0.0), ("", None), ("", None),
                    ("$1,200 VIP ($20 off)", 1200.0),
                ])
                self.assertEqual(variety, [])

    def test_immutable_raw_cache_and_isolated_parsing(self):
        raw = payload_bytes(upcoming=[squarespace(tags=["film"])])
        driver = FeedJsonDriver()
        with patch.object(driver, "_fetch", return_value=raw) as fetch:
            first = driver.scrape(SOURCE)
            first[0]["tags"].append("changed")
            second = driver.scrape({**SOURCE, "id": "gallery5-other"})
            fetch.assert_called_once()
        self.assertEqual(driver._url_cache, {SOURCE["feedUrl"]: raw})
        self.assertIsInstance(driver._url_cache[SOURCE["feedUrl"]], bytes)
        self.assertEqual(second[0]["tags"], ["film"])
        self.assertEqual(second[0]["source"], "gallery5-other")

    def test_shared_source_config_precedence(self):
        root = Path(__file__).resolve().parents[1] / "scenes"
        scenes = ["film", "comedy", "drag-circus", "lit", "makers"]
        if not root.exists():
            self.skipTest("native scene configs land in Track 3")
        configs = {}
        for scene in scenes:
            sources = json.loads((root / scene / "sources.json").read_text())
            if isinstance(sources, dict):
                sources = sources["sources"]
            configs[scene] = sources
        for host, order, excluded in (
            ("gallery5arts.org", scenes, {"burlesque"}),
            ("poemuseum.org", ["lit", "makers"], set()),
        ):
            shared = []
            for scene in order:
                (record,) = [
                    src for src in configs[scene] if urlsplit(src.get("feedUrl", "")).hostname == host
                ]
                with self.subTest(host=host, scene=scene):
                    self.assertLessEqual(excluded, set(record.get("excludeKeywords", [])))
                excluded.update(record["includeKeywords"])
                shared.append(record)
            if host == "gallery5arts.org":
                payload = payload_bytes(upcoming=[
                    squarespace("Cinema Variety"), squarespace("Comedy Night"), squarespace("Music Night"),
                ])
                driver = FeedJsonDriver()
                with patch.object(driver, "_fetch", return_value=payload) as fetch:
                    self.assertEqual([[row["title"] for row in driver.scrape(record)] for record in shared],
                                     [["Cinema Variety"], ["Comedy Night"], [], [], []])
                fetch.assert_called_once()


class TransportTest(unittest.TestCase):
    def wire_connection(self, fragments, *, pause=0, deadline=None):
        client, server = socket.socketpair()
        self.addCleanup(client.close)
        self.addCleanup(server.close)
        conn = http.client.HTTPConnection("gallery5-feed.example")
        expiry = deadline if deadline is not None else time.monotonic() + 2
        conn.sock = feed_json._DeadlineSocket(client, expiry)
        self.addCleanup(conn.close)
        server.settimeout(2)

        def send():
            with server:
                request = bytearray()
                try:
                    while not request.endswith(b"\r\n\r\n"):
                        data = server.recv(4096)
                        if not data:
                            return
                        request.extend(data)
                    for fragment in fragments:
                        server.sendall(fragment)
                        if pause:
                            time.sleep(pause)
                except OSError:
                    pass

        writer = threading.Thread(target=send, daemon=True)
        writer.start()
        self.addCleanup(writer.join, 2)
        return conn, client

    def test_connection_close_keeps_socket_alive_until_buffered_body_is_read(self):
        data = b"x" * 65537
        conn, raw = self.wire_connection([
            b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 65537\r\n\r\n", data,
        ])
        conn.request("GET", "/")
        resp = conn.getresponse()
        self.addCleanup(resp.close)
        self.assertIsNone(conn.sock)
        self.assertNotEqual(raw.fileno(), -1)
        self.assertEqual(resp.read(17_000), data[:17_000])
        self.assertNotEqual(raw.fileno(), -1)
        self.assertEqual(resp.read(), data[17_000:])
        resp.close()
        conn.close()
        self.assertEqual(raw.fileno(), -1)

    def test_redirect_closes_real_http_response_without_reading_body(self):
        redirect, redirect_sock = self.wire_connection([
            b"HTTP/1.1 302 Found\r\nLocation: /next\r\nConnection: close\r\nContent-Length: 99999999\r\n\r\n"
        ])
        final, final_sock = self.wire_connection([
            b'HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 15\r\n\r\n{"upcoming":[]}'
        ])
        original = redirect.getresponse

        def response():
            resp = original()
            self.addCleanup(resp.close)
            resp.read = Mock(side_effect=AssertionError("redirect body read"))
            return resp

        with patch.object(redirect, "getresponse", side_effect=response), \
                patch.object(redirect, "close", wraps=redirect.close) as close, \
                patch.object(feed_json, "_PinnedHTTPSConnection", side_effect=[redirect, final]) as connect:
            self.assertEqual(FeedJsonDriver().scrape(SOURCE), [])
        self.assertGreaterEqual(close.call_count, 2)
        self.assertEqual(redirect_sock.fileno(), -1)
        self.assertEqual(final_sock.fileno(), -1)
        self.assertEqual(connect.call_count, 2)

    def test_redirect_host_and_scheme_guards_and_limit(self):
        for location, calls in (("http://gallery5-feed.example/next", 1),
                                ("https://eventbrite.com/next", 1),
                                ("https://en.gallery5-feed.example/next", 1),
                                ("https://www.gallery5-feed.example/next", 6)):
            with self.subTest(location=location):
                resp = Mock(status=302)
                resp.getheader.return_value = location
                conn = Mock()
                conn.getresponse.return_value = resp
                with patch.object(feed_json, "_PinnedHTTPSConnection", return_value=conn) as connect:
                    with self.assertRaises(ScrapeError):
                        FeedJsonDriver().scrape(SOURCE)
                self.assertEqual(connect.call_count, calls)
                self.assertEqual(resp.close.call_count, calls)
                self.assertEqual(conn.close.call_count, calls)
                resp.read.assert_not_called()
        with patch.object(feed_json, "_PinnedHTTPSConnection") as connect, self.assertRaises(ScrapeError):
            FeedJsonDriver().scrape({**SOURCE, "feedUrl": "http://gallery5-feed.example/"})
        connect.assert_not_called()

    def test_body_cap_ignores_declared_length_and_uses_bounded_reads(self):
        response = Mock(status=200, length=1)
        response.read.side_effect = lambda amount: b"x" * amount
        conn = Mock()
        conn.getresponse.return_value = response
        with patch.object(feed_json, "_PinnedHTTPSConnection", return_value=conn):
            with self.assertRaisesRegex(ScrapeError, "exceeds 5 MiB"):
                FeedJsonDriver().scrape(SOURCE)
        amounts = [call.args[0] for call in response.read.call_args_list]
        self.assertLessEqual(max(amounts), 65536)
        self.assertEqual(sum(amounts), feed_json.MAX_RESPONSE_BYTES + 1)
        response.close.assert_called_once()
        conn.close.assert_called_once()

    def test_http_errors_are_scrape_failures_without_body_reads(self):
        response = Mock(status=503)
        conn = Mock()
        conn.getresponse.return_value = response
        with patch.object(feed_json, "_PinnedHTTPSConnection", return_value=conn):
            with self.assertRaisesRegex(ScrapeError, "HTTP 503"):
                FeedJsonDriver().scrape(SOURCE)
        response.read.assert_not_called()
        response.close.assert_called_once()
        conn.close.assert_called_once()

    def test_slow_drip_headers_and_chunked_body_hit_one_wall_clock_deadline(self):
        status = b"HTTP/1.1 200 OK\r\nConnection: close\r\n"
        for fragments in ([status, b"X-Slow: ", *[b"x"] * 30, b"\r\n\r\n"],
                          [status + b"Transfer-Encoding: chunked\r\n\r\n", *[b"1\r\nx\r\n"] * 30,
                           b"0\r\n\r\n"]):
            with self.subTest(first_fragment=fragments[0]):
                deadline = time.monotonic() + 0.18
                conn, raw = self.wire_connection(fragments, pause=0.025, deadline=deadline)
                with patch.object(feed_json, "_PinnedHTTPSConnection", return_value=conn):
                    with self.assertRaises(ScrapeError) as raised:
                        FeedJsonDriver().scrape(SOURCE)
                self.assertIsInstance(raised.exception.__cause__, TimeoutError)
                self.assertLess(time.monotonic() - deadline, 0.35)
                self.assertEqual(raw.fileno(), -1)

    def test_dns_workers_are_daemons_and_cap_recovers(self):
        driver = FeedJsonDriver()
        release = threading.Event()
        calls = []

        def dns(*args, **kwargs):
            calls.append(threading.current_thread())
            release.wait(2)
            return [IPv4]

        with patch.object(socket, "getaddrinfo", side_effect=dns):
            try:
                for _ in range(2):
                    with self.assertRaisesRegex(ScrapeError, "deadline exceeded"):
                        driver._resolve("test.example", 443, time.monotonic() + 0.04)
                with self.assertRaisesRegex(ScrapeError, "too many stuck DNS lookups"):
                    driver._resolve("test.example", 443, time.monotonic() + 1)
                self.assertEqual(len(calls), 2)
                self.assertTrue(all(thread.daemon for thread in calls))
            finally:
                release.set()
                for thread in list(calls):
                    thread.join(2)
            self.assertEqual(driver._resolve("test.example", 443, time.monotonic() + 1), [IPv4])
        self.assertEqual(driver._active_dns_threads, 0)

    def test_failed_thread_start_releases_dns_capacity(self):
        driver = FeedJsonDriver()
        with patch.object(threading.Thread, "start", side_effect=RuntimeError):
            with self.assertRaisesRegex(ScrapeError, "could not start DNS lookup"):
                driver._resolve("test.example", 443, time.monotonic() + 1)
        self.assertEqual(driver._active_dns_threads, 0)


def address(family, ip):
    sockaddr = (ip, 443) if family == socket.AF_INET else (ip, 443, 0, 0)
    return (family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sockaddr)


IPv4 = address(socket.AF_INET, "8.8.8.8")
IPv6 = address(socket.AF_INET6, "2606:4700::1111")


class PinnedConnectionTest(unittest.TestCase):
    def test_global_unicast_only_including_ipv4_mapped_validation(self):
        deadline = time.monotonic() + 5
        for rejected in (
            address(socket.AF_INET, "127.0.0.1"), address(socket.AF_INET6, "::ffff:127.0.0.1"),
            address(socket.AF_INET6, "64:ff9b::a9fe:a9fe"), address(socket.AF_INET6, "64:ff9b::7f00:1"),
            address(socket.AF_INET, "224.0.0.1"), address(socket.AF_INET6, "ff02::1"),
            address(socket.AF_INET, "100.64.0.1"), address(socket.AF_INET6, "fe80::1"),
        ):
            with self.subTest(ip=rejected[-1][0]), patch.object(socket, "socket") as create_socket:
                conn = feed_json._PinnedHTTPSConnection("test.example", 443, deadline=deadline,
                                                       resolve=lambda *_: [IPv4, IPv6, rejected])
                with self.assertRaisesRegex(ScrapeError, "non-global unicast"):
                    conn.connect()
                create_socket.assert_not_called()

    def test_ipv4_ipv6_and_dual_stack_connections_keep_host_header_and_tls_hostname(self):
        mapped = address(socket.AF_INET6, "::ffff:8.8.8.8")
        for addresses in ([IPv4], [IPv6], [IPv6, IPv4], [mapped]):
            with self.subTest(addresses=addresses):
                sockets = [Mock() for _ in addresses]
                if len(sockets) > 1:
                    sockets[0].connect.side_effect = OSError("first address unavailable")
                tls = Mock()
                context = Mock(wrap_socket=Mock(return_value=tls))
                verify_context = ssl.create_default_context()

                def make_context():
                    self.assertTrue(verify_context.check_hostname)
                    self.assertEqual(verify_context.verify_mode, ssl.CERT_REQUIRED)
                    return context

                with patch.object(ssl, "create_default_context", side_effect=make_context), \
                        patch.object(socket, "socket", side_effect=sockets) as create, \
                        patch.object(socket, "getaddrinfo", return_value=addresses) as resolve, \
                        patch.dict(os.environ, {"HTTPS_PROXY": "https://proxy.example:8443"}):
                    driver = FeedJsonDriver()
                    conn = feed_json._PinnedHTTPSConnection(
                        "test.example", 443, deadline=time.monotonic() + 1, resolve=driver._resolve)
                    self.addCleanup(conn.close)
                    conn.request("GET", "/", headers=feed_json._HEADERS)
                self.assertEqual(create.call_count, len(addresses))
                if len(sockets) > 1:
                    sockets[0].close.assert_called_once()
                sockets[-1].connect.assert_called_once_with(addresses[-1][-1])
                before_connect, before_tls = [call.args[0] for call in sockets[-1].settimeout.call_args_list]
                self.assertGreaterEqual(before_connect, before_tls)
                context.wrap_socket.assert_called_once_with(sockets[-1], server_hostname="test.example")
                resolve.assert_called_once_with("test.example", 443, type=socket.SOCK_STREAM)
                request = tls.sendall.call_args.args[0]
                for header in (b"Host: test.example", b"Connection: close", b"Accept: application/json",
                               b"Accept-Encoding: identity", b"User-Agent: "):
                    self.assertIn(header, request)

    def test_cost_ignores_incidental_free_in_prose_and_parses_explicit_admission(self):
        self.assertEqual(
            feed_json._cost("", "Feel free to bring a friend. Tickets $15 at the door."),
            ("$15", 15.0),
        )
        self.assertEqual(feed_json._cost("", "A smoke-free venue."), ("", None))
        self.assertEqual(feed_json._cost("", "Free admission, doors at 7."), ("Free admission", 0.0))
        self.assertEqual(feed_json._cost("", "Free admission. VIP upgrade available for $15.")[1], 0.0)
        self.assertEqual(feed_json._cost("", "No cover. $3 PBR specials")[1], 0.0)
        self.assertEqual(feed_json._cost("", "This event is free.")[1], 0.0)
        self.assertEqual(feed_json._cost("", "Free and open to the public.")[1], 0.0)
        self.assertEqual(feed_json._cost("Free", "Paid drinks available."), ("Free", 0.0))
        self.assertEqual(feed_json._cost("Smoke-free", ""), ("", None))

    def test_nat64_well_known_prefix_unwraps_to_embedded_ipv4(self):
        self.assertEqual(
            feed_json._unwrap_ip(ipaddress.ip_address("64:ff9b::a9fe:a9fe")),
            ipaddress.IPv4Address("169.254.169.254"),
        )
        self.assertEqual(
            feed_json._unwrap_ip(ipaddress.ip_address("64:ff9b::7f00:1")),
            ipaddress.IPv4Address("127.0.0.1"),
        )
        self.assertEqual(
            feed_json._unwrap_ip(ipaddress.ip_address("64:ff9b::808:808")),
            ipaddress.IPv4Address("8.8.8.8"),
        )

    def test_truthy_non_dict_venue_non_ticket_link_and_truncated_body(self):
        self.assertEqual(feed_json._object(["not", "a", "dict"]), {})
        src = {
            "id": "t",
            "url": "https://venue.example/events",
            "allowedDomains": ["other.example", "eventbrite.com"],
        }
        self.assertEqual(
            feed_json._event_url(
                src,
                "https://venue.example/events/show-1",
                ["https://other.example/not-tickets"],
            ),
            "https://venue.example/events/show-1",
        )
        truncated = Mock(length=10, read=Mock(side_effect=[b"12345", b""]))
        with self.assertRaisesRegex(ScrapeError, "incomplete"):
            feed_json._read_body(truncated)
