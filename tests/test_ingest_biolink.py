"""Offline tests for the bio-link driver and its fetch guards."""

import contextlib
import io
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from rva_calendar_core.drivers import biolink
from rva_calendar_core.drivers.base import ScrapeError
from scripts import ingest_biolinks
from tests.test_ingest_queue import make_queue

HUB = "https://linktr.ee/example"
HUB_PAGE = """
<a href="https://www.zeffy.com/ticketing/spring-revue?utm_source=ig">Tickets</a>
<a href="https://instagram.com/example">IG</a>
<a href="https://bit.ly/3xyz">short</a>
<a href="https://evil.example/zeffy.com/x">no</a>
<script id="__NEXT_DATA__" type="application/json">
{"links":[{"url":"https:\\/\\/buytickets.at\\/example\\/99"},{"url":"https://eventbrite.com/"}]}
</script>
"""
EVENT_PAGE = """<script type="application/ld+json">
{"@graph": [{"@type": "ComedyEvent", "name": "Spring Revue &amp; Raffle",
 "startDate": "2027-03-07T01:00:00Z", "endDate": "2027-03-07T03:00:00Z",
 "location": {"name": "Gallery5", "address": {"streetAddress": "200 W Marshall St",
   "addressLocality": "Richmond", "addressRegion": "VA"}},
 "offers": [{"price": "15"}]}]}
</script>"""
OG_PAGE = '<meta property="og:title" content="Mystery Show">'


class LinkExtractionTest(unittest.TestCase):
    def test_only_event_hosts_are_kept_from_anchors_and_embedded_json(self):
        self.assertEqual(biolink.extract_event_links(HUB_PAGE, HUB), [
            "https://www.zeffy.com/ticketing/spring-revue",
            "https://buytickets.at/example/99",
        ])

    def test_json_ld_subtypes_are_converted_to_richmond_time(self):
        event, = biolink.parse_event_page(EVENT_PAGE, "https://www.zeffy.com/t/1")
        self.assertEqual(event["title"], "Spring Revue & Raffle")
        self.assertEqual((event["date"], event["startTime"], event["endTime"]),
                         ("2027-03-06", "20:00", "22:00"))
        self.assertEqual(event["address"], "200 W Marshall St, Richmond, VA")
        self.assertEqual((event["cost"], event["costValue"]), ("$15.00", 15.0))
        self.assertEqual(event["url"], "https://www.zeffy.com/t/1")

    def test_opengraph_fallback_keeps_the_link_for_review(self):
        event, = biolink.parse_event_page(OG_PAGE, "https://dice.fm/event/x")
        self.assertEqual((event["title"], event["date"]), ("Mystery Show", ""))


class SafeFetcherTest(unittest.TestCase):
    def test_disallowed_urls_never_open_a_connection(self):
        with patch.object(biolink, "_PinnedHTTPSConnection") as connect:
            for url in ("https://evil.example/", "file:///etc/passwd", "https://127.0.0.1/",
                        "https://bit.ly/x", "https://linktr.ee:8443/x"):
                with self.subTest(url=url), self.assertRaises(ScrapeError):
                    biolink.SafeFetcher()(url, biolink.HUB_HOSTS)
        connect.assert_not_called()

    def test_redirect_off_the_allowlist_is_refused(self):
        response = MagicMock(status=302)
        response.getheader.return_value = "https://169.254.169.254/latest/meta-data"
        with patch.object(biolink, "_PinnedHTTPSConnection") as connect:
            connect.return_value.getresponse.return_value = response
            with self.assertRaisesRegex(ScrapeError, "not an allowed"):
                biolink.SafeFetcher()(HUB, biolink.HUB_HOSTS)
        self.assertEqual(connect.call_count, 1)

    def test_allowed_host_resolving_to_a_private_address_is_refused(self):
        for address in ("127.0.0.1", "10.1.2.3", "169.254.169.254", "100.64.0.1"):
            answer = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))]
            with self.subTest(address=address), \
                    patch("socket.getaddrinfo", return_value=answer), \
                    patch("socket.socket") as sock, \
                    self.assertRaisesRegex(ScrapeError, "non-global"):
                biolink.SafeFetcher()(HUB, biolink.HUB_HOSTS)
            sock.assert_not_called()


class CliTest(unittest.TestCase):
    def test_hub_events_are_staged_with_provenance(self):
        def fetch(url, allowed):
            if url == HUB:
                return url, HUB_PAGE
            if "zeffy" in url:
                return url, EVENT_PAGE
            raise ScrapeError("boom")

        with tempfile.TemporaryDirectory() as tmp:
            queue = make_queue(Path(tmp))
            watchlist = Path(tmp) / "watch.json"
            watchlist.write_text(json.dumps({"entries": [
                {"id": "example", "hubUrl": HUB, "scene": "burlesque"},
                {"id": "no-hub", "hubUrl": None, "scene": "burlesque"},
            ]}), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                code = ingest_biolinks.main(
                    ["--watchlist", str(watchlist)], queue, biolink.BioLinkDriver(fetch))
            self.assertEqual(code, 0)
            self.assertIn("boom", err.getvalue())
            entry, = queue.entries()
            self.assertEqual((entry["sourceType"], entry["sourceUrl"]), ("biolink", HUB))
            self.assertEqual(entry["issues"], [])
            self.assertEqual(queue.approve(entry["id"])["sourceUrl"], HUB)

    def test_one_unparseable_page_does_not_abort_the_entry(self):
        overflow = EVENT_PAGE.replace("2027-03-07T01:00:00Z", "0001-01-01T00:00:00Z")

        def fetch(url, allowed):
            if url == HUB:
                return url, HUB_PAGE
            return url, overflow if "zeffy" in url else EVENT_PAGE

        candidates, errors = biolink.BioLinkDriver(fetch).scrape({"hubUrl": HUB})
        self.assertEqual((len(candidates), len(errors)), (1, 1))

    def test_entry_whose_ticket_pages_all_fail_is_a_failed_run(self):
        def fetch(url, allowed):
            if url == HUB:
                return url, HUB_PAGE
            raise ScrapeError("boom")

        with tempfile.TemporaryDirectory() as tmp:
            watchlist = Path(tmp) / "watch.json"
            watchlist.write_text(json.dumps(
                {"entries": [{"id": "example", "hubUrl": HUB, "scene": "burlesque"}]}),
                encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()) as err:
                code = ingest_biolinks.main(
                    ["--watchlist", str(watchlist)], make_queue(Path(tmp)),
                    biolink.BioLinkDriver(fetch))
        self.assertEqual(code, 1)
        self.assertIn("boom", err.getvalue())

    def test_committed_watchlist_is_well_formed(self):
        entries = json.loads(ingest_biolinks.WATCHLIST.read_text(encoding="utf-8"))["entries"]
        self.assertEqual(len({entry["id"] for entry in entries}), len(entries))
        for entry in entries:
            if entry["hubUrl"]:
                self.assertIn(biolink.extract_host(entry["hubUrl"]), biolink.HUB_HOSTS)


class PoisonCandidateTest(unittest.TestCase):
    def test_one_unstorable_candidate_does_not_abort_the_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            queue = make_queue(Path(tmp))
            watchlist = Path(tmp) / "watch.json"
            watchlist.write_text(json.dumps({"entries": [
                {"id": name, "hubUrl": HUB, "scene": "burlesque"} for name in ("bad-hub", "a", "b")
            ]}), encoding="utf-8")
            driver = MagicMock()
            driver.scrape.side_effect = [
                ValueError("unreadable hub page"),
                ([{"title": "Poison"}], []),
                ([{"title": "Fine Show", "date": "2027-03-07", "scene": "burlesque"}], []),
            ]
            real = queue.stage

            def stage(candidate, **source):
                if candidate["title"] == "Poison":
                    raise OverflowError("date value out of range")
                return real(candidate, **source)

            queue.stage = stage
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                code = ingest_biolinks.main(["--watchlist", str(watchlist)], queue, driver)
            self.assertEqual(code, 1)
            self.assertIn("unreadable hub page", err.getvalue())
            self.assertIn("out of range", err.getvalue())
            self.assertEqual([entry["event"]["title"] for entry in queue.entries()], ["Fine Show"])


if __name__ == "__main__":
    unittest.main()
