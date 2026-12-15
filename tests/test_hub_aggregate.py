"""Offline tests for scripts/aggregate.py. No test touches the network."""

import contextlib
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location("hub_aggregate", ROOT / "scripts" / "aggregate.py")
agg = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = agg
_SPEC.loader.exec_module(agg)

NOW = "2026-12-14T12:00:00Z"
SCENES = ("burlesque", "dance", "figure-drawing")
NATIVE_SCENES = ("film", "comedy", "makers", "drag-circus", "lit")
ALL_SCENES = SCENES + NATIVE_SCENES
STAMPS = {
    "burlesque": "2026-12-11T13:00:03Z",
    "dance": "2026-12-14T09:00:00Z",
    "figure-drawing": "2026-12-13T13:06:14Z",
}
ADDRESS = "200 W Marshall Street, Richmond, VA 23220"
OUTPUTS = sorted(
    ["events.json", "scraped-events.json", "archive.json", "venues.json", "health.json",
     "feeds.json", "calendar.ics", "feed.xml"]
    + [f"calendar-{s}.ics" for s in ALL_SCENES] + [f"feed-{s}.xml" for s in ALL_SCENES])


def make_event(source="gallery5", title="Night Show", date="2026-12-20", **extra):
    event = {
        "source": source, "sourceUrl": "https://example.org/calendar", "title": title,
        "date": date, "startTime": "20:00", "endTime": "22:00", "location": "Gallery5",
        "address": ADDRESS, "cost": "$10", "costValue": 10,
        "url": "https://example.org/show", "description": "A show.", "status": "confirmed",
    }
    event.update(extra)
    return event


def dance_event(**extra):
    fields = {"source": "eventbrite", "danceStyles": ["salsa"], "eventType": "social",
              "level": "all-levels"}
    fields.update(extra)
    return make_event(**fields)


def default_events():
    return {
        "burlesque": [make_event()],
        "dance": [dance_event()],
        "figure-drawing": [make_event(), make_event(source="eventbrite")],
    }


def venue(lat=37.5, lng=-77.4, address=ADDRESS, location="Gallery5"):
    return {address: {"location": location, "address": address, "lat": lat, "lng": lng}}


class HubTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sites = Path(tmp.name) / "sites"
        self.out = Path(tmp.name) / "out"
        self.native = Path(tmp.name) / "scenes"
        self.native.mkdir()
        self.manual = self.native / "manual-events.json"
        self.manual.write_text('{"events": []}', encoding="utf-8")
        self.stderr = ""

    def write_vertical(self, scene, events=None, stamp=None, venues=None, health=None):
        data = self.sites / agg.VERTICALS[scene].repo_dir / "site" / "data"
        data.mkdir(parents=True, exist_ok=True)
        payload = {"lastUpdated": stamp or STAMPS[scene],
                   "events": default_events()[scene] if events is None else events}
        (data / "events.json").write_text(json.dumps(payload), encoding="utf-8")
        for name, value in (("venues", venues), ("health", health)):
            if value is not None:
                (data / f"{name}.json").write_text(json.dumps(value), encoding="utf-8")

    def write_all(self):
        for scene in SCENES:
            self.write_vertical(scene)

    def write_native(self, scene, events, health=None):
        data = self.native / scene / "data"
        data.mkdir(parents=True, exist_ok=True)
        documents = {"events": {"lastUpdated": NOW, "events": events}}
        if health is not None:
            documents["health"] = {"sources": health}
        for name, document in documents.items():
            (data / f"{name}.json").write_text(json.dumps(document), encoding="utf-8")

    def run_hub(self, *extra, now=NOW, mode="local", fetcher=None):
        argv = ["--mode", mode, "--sites-root", str(self.sites), "--output-dir", str(self.out),
                "--scenes-root", str(self.native), "--now", now, *extra]
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = agg.main(argv, fetcher=fetcher or self.no_network)
        self.stderr = err.getvalue()
        return code

    def no_network(self, url):
        raise AssertionError(f"unexpected fetch of {url}")

    def load(self, name):
        return json.loads((self.out / name).read_text(encoding="utf-8"))

    def snapshot(self):
        return {p.name: p.read_bytes() for p in sorted(self.out.iterdir())}

    def scene_events(self, scene):
        return [e for e in self.load("events.json")["events"] if e["scene"] == scene]


class LocalAggregationTests(HubTest):
    def test_merges_external_calendars_and_emits_empty_native_feeds_at_bootstrap(self):
        self.write_all()
        self.assertEqual(self.run_hub(), 0)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), OUTPUTS)

        data = self.load("events.json")
        self.assertEqual(data["lastUpdated"], STAMPS["dance"])
        self.assertEqual(len(data["events"]), 4)
        self.assertEqual(data["scenes"]["figure-drawing"], {
            "label": "Figure Drawing",
            "siteUrl": "https://seanperkins.github.io/rva-figure-drawing/",
            "lastUpdated": STAMPS["figure-drawing"], "eventCount": 2, "status": "ok",
        })
        event = self.scene_events("dance")[0]
        self.assertEqual(event["sceneLabel"], "Social Dance")
        self.assertEqual(event["venueKey"], "200 w marshall st richmond va 23220")
        self.assertRegex(event["id"], r"^dance:eventbrite:2026-12-20:2000:[0-9a-f]{8}$")

        feeds = self.load("feeds.json")
        self.assertEqual(feeds[:4], [
            {"slug": None, "name": "All RVA Indie Arts", "file": "calendar.ics", "count": 4},
            {"slug": "burlesque", "name": "Burlesque",
             "file": "calendar-burlesque.ics", "count": 1},
            {"slug": "dance", "name": "Social Dance", "file": "calendar-dance.ics", "count": 1},
            {"slug": "figure-drawing", "name": "Figure Drawing",
             "file": "calendar-figure-drawing.ics", "count": 2},
        ])
        self.assertEqual([f["slug"] for f in feeds[4:]], list(NATIVE_SCENES))
        health = self.load("health.json")["scenes"]
        for scene in NATIVE_SCENES:
            self.assertEqual(
                (health[scene]["status"], health[scene]["eventCount"], health[scene]["sources"]),
                ("empty", 0, []))
            ics = (self.out / f"calendar-{scene}.ics").read_text(encoding="utf-8")
            self.assertTrue(ics.startswith("BEGIN:VCALENDAR\n"))
            self.assertTrue(ics.endswith("END:VCALENDAR\n"))
            self.assertNotIn("BEGIN:VEVENT", ics)
            rss = ET.parse(self.out / f"feed-{scene}.xml")
            self.assertEqual(rss.findtext("channel/description"),
                             "Indie arts events across Richmond, VA.")
            self.assertEqual(rss.findall("channel/item"), [])
        self.assertEqual(self.load("archive.json"), {"lastUpdated": STAMPS["dance"], "events": []})

    def test_all_eight_scenes_are_aggregated_and_classified(self):
        self.write_all()
        for scene in NATIVE_SCENES:
            self.write_native(scene, [make_event(title=f"Show in {scene}", url="")])
        with mock.patch.object(agg, "validate_events", wraps=agg.validate_events) as validate:
            self.assertEqual(self.run_hub(), 0)
        for scene in NATIVE_SCENES:
            self.assertTrue(any(call.args[1] is agg.NATIVE_PROFILES[scene]
                                for call in validate.call_args_list))
        events = self.load("events.json")["events"]
        self.assertEqual({event["scene"] for event in events}, set(ALL_SCENES))
        self.assertEqual({event["neighborhood"] for event in events}, {"arts-district"})
        feeds = {entry["slug"]: entry["count"] for entry in self.load("feeds.json")}
        for scene in ALL_SCENES:
            with self.subTest(scene=scene):
                ics = (self.out / f"calendar-{scene}.ics").read_text(encoding="utf-8")
                rss = ET.parse(self.out / f"feed-{scene}.xml")
                self.assertIn(r"X-WR-CALDESC:Indie arts events across Richmond\, VA.", ics)
                self.assertEqual(ics.count("BEGIN:VEVENT"), feeds[scene])
                self.assertEqual(len(rss.findall("channel/item")), feeds[scene])

    def test_second_run_is_byte_identical(self):
        self.write_all()
        self.write_vertical("burlesque", venues=venue())
        self.run_hub()
        first = self.snapshot()
        self.run_hub()
        self.assertEqual(self.snapshot(), first)

    def test_shared_source_slugs_never_collide_across_scenes(self):
        self.write_all()
        self.run_hub()
        ids = [e["id"] for e in self.load("events.json")["events"]]
        self.assertEqual(len(set(ids)), 4)
        ics = (self.out / "calendar.ics").read_text(encoding="utf-8").replace("\r\n ", "")
        uids = re.findall(r"^UID:(.+?)\r?$", ics, re.M)
        rss = (self.out / "feed.xml").read_text(encoding="utf-8")
        guids = re.findall(r'<guid isPermaLink="false">(.+?)</guid>', rss)
        self.assertEqual(len(set(uids)), 4)
        self.assertEqual(sorted(guids), sorted(uids))
        self.assertTrue(all(uid.endswith("@rva-arts-hub") for uid in uids))

    def test_ended_events_are_pruned_unless_requested(self):
        self.write_all()
        self.write_vertical("burlesque", events=[
            make_event(title="Old", date="2026-12-01"),
            make_event(title="Someday", date=None, dateTBA=True),
        ])
        self.run_hub()
        self.assertEqual([e["title"] for e in self.scene_events("burlesque")], ["Someday"])
        self.run_hub("--include-past")
        self.assertEqual(
            [e["title"] for e in self.scene_events("burlesque")], ["Old", "Someday"])
        feed = (self.out / "calendar-burlesque.ics").read_text(encoding="utf-8")
        self.assertNotIn("BEGIN:VEVENT", feed)

    def test_uids_match_active_feeds_and_retain_same_day_history(self):
        self.write_all()
        duplicate = make_event(title="Three occurrences", uid="forged-duplicate")
        self.write_vertical("burlesque", events=[
            make_event(title="Date TBA", date="2026-12-14", dateTBA=True, uid="forged-tba"),
            make_event(title="Tentative", date="2026-12-15", status="tentative", uid="forged"),
            make_event(title="Ended this morning", date="2026-12-14",
                       startTime="01:00", endTime="05:00", uid="forged-ended"),
            make_event(title="At Richmond midnight", date="2026-12-13",
                       startTime="22:00", endTime="00:00"),
            make_event(title="Before Richmond midnight", date="2026-12-13",
                       startTime="21:00", endTime="23:59"),
            duplicate, duplicate, duplicate,
        ])
        self.assertEqual(self.run_hub(), 0)
        events = self.scene_events("burlesque")
        by_title = {event["title"]: event for event in events}
        self.assertNotIn("Before Richmond midnight", by_title)
        self.assertNotIn("uid", by_title["Date TBA"])
        self.assertNotIn("uid", by_title["Tentative"])
        for title in ("At Richmond midnight", "Ended this morning"):
            self.assertTrue(by_title[title]["uid"].endswith("@rva-arts-hub"))
        duplicates = [event for event in events if event["title"] == "Three occurrences"]
        first_id = duplicates[0]["id"]
        self.assertEqual([event["id"] for event in duplicates],
                         [first_id, f"{first_id}:2", f"{first_id}:3"])
        self.assertEqual(len({event["uid"] for event in duplicates}), 3)
        ics = (self.out / "calendar-burlesque.ics").read_text().replace("\n ", "")
        self.assertEqual(re.findall(r"^UID:(.+)$", ics, re.M),
                         [event["uid"] for event in duplicates])
        rss = (self.out / "feed-burlesque.xml").read_text()
        self.assertIn("https://rva-arts-hub.netlify.app/data/feed-burlesque.xml", rss)

        self.write_vertical("burlesque", events="unavailable")
        cached = self.load("events.json")
        cached_tba = next(event for event in cached["events"] if event.get("dateTBA"))
        cached_tba["uid"] = "forged-cache"
        (self.out / "events.json").write_text(json.dumps(cached))
        self.assertEqual(self.run_hub(), 0)
        self.assertEqual(self.scene_events("burlesque"), events)

    def test_long_source_slug_stays_within_200_char_event_lookup_limit(self):
        long_source = "a" * 180
        self.write_vertical("figure-drawing", events=[make_event(
            source=long_source, date="2026-12-20", title="Long slug studio")])
        for scene in ("burlesque", "dance"):
            self.write_vertical(scene, events=[])
        self.assertEqual(self.run_hub(), 0)
        event = self.scene_events("figure-drawing")[0]
        self.assertLessEqual(len(event["id"]), 200)
        self.assertLessEqual(len(event["uid"]), 200)

    def test_today_pins_the_clock(self):
        self.write_vertical("burlesque", events=[make_event(date="2026-12-20")])
        for scene in SCENES[1:]:
            self.write_vertical(scene, events=[])
        argv = ["--mode", "local", "--sites-root", str(self.sites), "--output-dir",
                str(self.out), "--scenes-root", str(self.native), "--today", "2026-12-21"]
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(agg.main(argv, fetcher=self.no_network), 0)
        self.assertEqual(self.load("events.json")["events"], [])
        self.assertEqual(self.load("events.json")["scenes"]["burlesque"]["status"], "empty")

    def test_auto_mode_fetches_only_the_missing_sibling(self):
        self.write_vertical("burlesque")
        self.write_vertical("dance")
        fetched = []

        def fetcher(url):
            fetched.append(url)
            if url.endswith("events.json"):
                return json.dumps({"lastUpdated": NOW, "events": [make_event()]}).encode()
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

        self.assertEqual(self.run_hub(mode="auto", fetcher=fetcher), 0)
        base = "https://seanperkins.github.io/rva-figure-drawing/data/"
        self.assertEqual(
            sorted(set(fetched)),
            [f"{base}{n}.json" for n in ("events", "health", "venues")])


class UntrustedInputTests(HubTest):
    def test_hub_metadata_overrides_the_payload_and_bad_events_are_quarantined(self):
        self.write_all()
        spoofed = make_event(
            title="Spoof", scene="dance", sceneLabel="Fake", venueKey="x", id="evil",
            verticalUrl="https://evil.example/")
        self.write_vertical("burlesque", events=[
            spoofed, make_event(title="Bad link", url="javascript:alert(1)")])
        self.assertEqual(self.run_hub(), 0)

        event = self.scene_events("burlesque")[0]
        self.assertEqual(event["title"], "Spoof")
        self.assertEqual(event["sceneLabel"], "Burlesque")
        self.assertEqual(
            event["verticalUrl"], "https://seanperkins.github.io/rva-burlesque-calendar/")
        self.assertTrue(event["id"].startswith("burlesque:gallery5:"))
        self.assertNotEqual(event["venueKey"], "x")
        health = self.load("health.json")["scenes"]["burlesque"]
        self.assertEqual((health["status"], health["quarantined"]), ("ok", 1))
        self.assertNotIn("javascript:", (self.out / "events.json").read_text(encoding="utf-8"))

    def test_values_that_would_break_rendering_are_neutralised(self):
        self.write_all()
        self.write_vertical("figure-drawing", events=[
            make_event(title="Odd \ud800", extra=float("nan")),
            make_event(title="Good 2", startTime="21:00"),
            make_event(title="Bad styles", danceStyles=5),
            make_event(title="Bad tba", date=None, dateTBA=True, startTime=7, endDate=3),
        ])
        self.write_vertical("dance", events=[
            dance_event(title="Good Dance"),
            dance_event(title="Bad Tags Dance", tags="nope"),
        ])
        self.assertEqual(self.run_hub(), 0)
        text = (self.out / "events.json").read_text(encoding="utf-8")
        self.assertNotIn("NaN", text)
        events = self.scene_events("figure-drawing")
        self.assertEqual(len(events), 2)
        self.assertEqual(self.load("health.json")["scenes"]["figure-drawing"]["quarantined"], 2)
        self.assertEqual([e["title"] for e in self.scene_events("dance")], ["Good Dance"])
        self.assertEqual(self.load("health.json")["scenes"]["dance"]["quarantined"], 1)

    def test_source_health_is_whitelisted_and_has_no_ages(self):
        self.write_all()
        self.write_vertical("burlesque", health={"lastUpdated": NOW, "sources": [
            {"id": "gallery5", "status": "ok", "eventCount": 1, "lastSuccessAt": NOW,
             "ageHours": 3, "quarantined": 0},
            {"id": "zz", "status": "<b>", "eventCount": -1, "lastSuccessAt": "soon",
             "error": "x" * 900},
            {"id": "Bad Slug"}, "junk",
        ]})
        self.run_hub()
        first, second = self.load("health.json")["scenes"]["burlesque"]["sources"]
        self.assertEqual(first, {
            "id": "gallery5", "source": "gallery5", "scene": "burlesque", "status": "ok",
            "eventCount": 1, "lastSuccessAt": NOW})
        self.assertEqual(
            (second["status"], second["eventCount"], second["lastSuccessAt"],
             len(second["error"])),
            ("unknown", 0, None, 500))
        self.assertNotIn("ageHours", (self.out / "health.json").read_text(encoding="utf-8"))

    def test_far_future_timestamp_is_ignored(self):
        self.write_all()
        self.write_vertical("burlesque", stamp="2099-01-01T00:00:00Z")
        self.run_hub()
        self.assertEqual(self.load("events.json")["lastUpdated"], STAMPS["dance"])


class DegradationTests(HubTest):
    def test_empty_native_snapshot_with_all_sources_failed(self):
        self.write_all()
        self.write_native("film", [], health=[
            {"id": "byrd", "status": "failed"},
            {"id": "gallery5", "status": "failed"},
        ])
        self.write_native("lit", [], health=[
            {"id": "poe", "status": "failed"},
            {"id": "books", "status": "empty"},
        ])
        self.assertEqual(self.run_hub(), 0)
        health = self.load("health.json")["scenes"]
        self.assertEqual(health["film"]["status"], "failed")
        self.assertEqual(health["lit"]["status"], "empty")

    def test_published_empty_native_snapshot_counts_as_healthy(self):
        self.write_native("film", [])
        self.assertEqual(self.run_hub(), 0)
        self.assertEqual(self.load("events.json")["events"], [])

    def test_missing_ancillary_files_keep_events_coordinates_and_sources(self):
        self.write_all()
        sources = {"sources": [{"id": "gallery5", "status": "ok", "eventCount": 1,
                                "lastSuccessAt": STAMPS["burlesque"]}]}
        self.write_vertical("burlesque", venues=venue(), health=sources)
        self.run_hub()

        data = self.sites / agg.VERTICALS["burlesque"].repo_dir / "site" / "data"
        (data / "venues.json").unlink()
        (data / "health.json").unlink()
        self.write_vertical("burlesque", events=[make_event(title="Fresh")])
        self.assertEqual(self.run_hub(), 0)

        self.assertEqual(self.scene_events("burlesque")[0]["title"], "Fresh")
        self.assertEqual(self.load("venues.json")["200 w marshall st richmond va 23220"]["lat"],
                         37.5)
        health = self.load("health.json")["scenes"]["burlesque"]
        self.assertEqual(health["status"], "ok")
        self.assertEqual([s["id"] for s in health["sources"]], ["gallery5"])

    def test_null_coordinates_never_replace_known_ones(self):
        self.write_all()
        self.write_vertical("burlesque", venues=venue(location="Our Saviour&#8217;s"))
        self.write_vertical("dance", venues=venue(lat=None, lng=None))
        self.run_hub()
        entry = self.load("venues.json")["200 w marshall st richmond va 23220"]
        self.assertEqual((entry["lat"], entry["lng"], entry["location"]),
                         (37.5, -77.4, "Our Saviour’s"))

    def test_failed_scene_keeps_its_data_until_it_expires(self):
        self.write_all()
        self.run_hub()
        original = self.scene_events("burlesque")
        self.write_vertical("burlesque", events="not-a-list", stamp=NOW)

        for later in ("2026-12-15T12:00:00Z", "2026-12-16T12:00:00Z"):
            self.assertEqual(self.run_hub(now=later), 0)
            health = self.load("health.json")["scenes"]["burlesque"]
            self.assertEqual(health["status"], "cached-fallback")
            self.assertEqual(health["lastSuccessAt"], STAMPS["burlesque"])
            self.assertEqual(health["lastUpdated"], STAMPS["burlesque"])
            self.assertEqual(self.scene_events("burlesque"), original)

        self.assertEqual(self.run_hub(now="2026-12-22T12:00:00Z"), 0)
        health = self.load("health.json")["scenes"]["burlesque"]
        self.assertEqual((health["status"], health["eventCount"]), ("failed", 0))
        self.assertEqual(health["lastSuccessAt"], STAMPS["burlesque"])

    def test_mostly_invalid_payload_falls_back(self):
        self.write_all()
        self.run_hub()
        self.write_vertical("burlesque", events=[
            make_event(url="javascript:1"), make_event(url="data:x"), make_event()])
        self.run_hub()
        health = self.load("health.json")["scenes"]["burlesque"]
        self.assertEqual((health["status"], health["quarantined"], health["eventCount"]),
                         ("cached-fallback", 2, 1))

    def test_missing_native_bootstrap_does_not_bypass_all_failed_guard(self):
        def fetcher(url):
            raise urllib.error.URLError("offline")

        self.assertEqual(self.run_hub(mode="remote", fetcher=fetcher), 1)
        self.assertFalse(self.out.exists())
        self.assertIn("every scene failed", self.stderr)
        self.write_native("film", [], health=[{"id": "byrd", "status": "failed"}])
        self.assertEqual(self.run_hub(mode="remote", fetcher=fetcher), 1)
        self.assertFalse(self.out.exists())

    def test_every_scene_failing_with_cached_events_still_publishes(self):
        self.write_all()
        self.run_hub()

        def fetcher(url):
            raise urllib.error.URLError("offline")

        self.assertEqual(self.run_hub(mode="remote", fetcher=fetcher), 0)
        self.assertEqual(len(self.load("events.json")["events"]), 4)

    def test_hub_mid_batch_publish_error_rolls_back_previous_generation(self):
        self.write_all()
        self.assertEqual(self.run_hub(), 0)
        before = {p.name: p.read_bytes() for p in self.out.iterdir() if p.is_file()}
        self.write_vertical("burlesque", events=[make_event(title="New Show")], stamp=NOW)
        real_replace = os.replace
        swaps = [0]
        changed_first = [False]

        def fail_second_swap(src, dst):
            swaps[0] += 1
            if swaps[0] == 2:
                raise OSError("injected failure after first real swap")
            new_bytes = Path(src).read_bytes()
            if swaps[0] == 1:
                changed_first[0] = new_bytes != before.get(Path(dst).name)
            return real_replace(src, dst)

        with mock.patch("rva_calendar_core.cache.os.replace", side_effect=fail_second_swap):
            with self.assertRaises(OSError):
                self.run_hub()
        self.assertGreaterEqual(swaps[0], 2)
        self.assertTrue(changed_first[0], "first swap must mutate bytes so rollback is exercised")
        after = {p.name: p.read_bytes() for p in self.out.iterdir() if p.is_file()}
        self.assertEqual(after, before)
        self.assertEqual([p for p in self.out.iterdir() if p.name.startswith(".rva-")], [])

    def test_overlapping_hub_refresh_is_rejected_while_first_holds_lock(self):
        from rva_calendar_core.lock import LockHeldError

        self.write_all()
        self.assertEqual(self.run_hub(), 0)
        original_load = agg.load_previous
        inner_errors = []

        def interleaved_load(output_dir):
            prev = original_load(output_dir)
            if not inner_errors:
                try:
                    self.run_hub()
                except LockHeldError as exc:
                    inner_errors.append(exc)
            return prev

        with mock.patch.object(agg, "load_previous", side_effect=interleaved_load):
            self.assertEqual(self.run_hub(), 0)
        self.assertEqual(len(inner_errors), 1)


class ManualEventTests(HubTest):
    def setUp(self):
        super().setUp()
        self.write_all()

    def manual_row(self, **overrides):
        return {
            "scene": "film", "title": "Community Screening", "date": "2026-12-22",
            "location": "Community Hall", "address": "1 New St, Richmond, VA",
            **overrides,
        }

    def write_manual(self, *rows):
        self.manual.write_text(json.dumps({"events": rows}), encoding="utf-8")

    def test_missing_unreadable_or_malformed_manual_file_degrades(self):
        for contents in (None, "[bad json", '{"events": {}}'):
            with self.subTest(contents=contents):
                if contents is None:
                    self.manual.unlink()
                else:
                    self.manual.write_text(contents, encoding="utf-8")
                self.assertEqual(self.run_hub(), 0)
                self.assertIn("manual-events.json unavailable", self.stderr)
                self.assertEqual(len(self.load("events.json")["events"]), 4)
        self.manual.unlink()
        self.manual.mkdir()
        self.assertEqual(self.run_hub(), 0)
        self.assertIn("manual-events.json unavailable", self.stderr)

    def test_dance_enrichment_invalid_rows_and_expiry_are_isolated(self):
        self.write_manual(
            self.manual_row(scene="dance", startTime="19:00"),
            self.manual_row(scene="dance"),
            self.manual_row(date="2026-12-12", lat=37.55, lng=-77.45),
            self.manual_row(scene=["film"]),
        )
        self.assertEqual(self.run_hub("--include-past"), 0)
        self.assertIn("row 2: missing required field 'startTime'", self.stderr)
        self.assertNotIn("manual-events.json row 3", self.stderr)
        self.assertIn("row 4: unknown scene", self.stderr)
        manual, = [e for e in self.scene_events("dance") if e["source"] == "manual"]
        self.assertEqual(manual["sourceUrl"], agg.HUB_SITE_URL)
        self.assertEqual(manual["url"], agg.HUB_SITE_URL)
        self.assertEqual(manual["description"], "Community Screening")
        self.assertEqual(manual["danceStyles"], ["other"])
        self.assertEqual((manual["eventType"], manual["level"], manual["status"], manual["startTime"]),
                         ("social", "all-levels", "confirmed", "19:00"))
        self.assertEqual(self.scene_events("film"), [])
        self.assertNotIn(manual["venueKey"], self.load("venues.json"))

    def test_unsafe_manual_links_are_rejected_before_validation_or_venue_merge(self):
        self.write_manual(
            self.manual_row(url="javascript:alert(1)", lat=37.6, lng=-77.5),
            self.manual_row(sourceUrl="file:///etc/hosts", lat=37.6, lng=-77.5),
            self.manual_row(title="", lat=37.6, lng=-77.5),
            self.manual_row(address="2 New St, Richmond, VA"),
        )
        with mock.patch.object(agg, "validate_events", wraps=agg.validate_events) as validate:
            self.assertEqual(self.run_hub(), 0)
        submitted = [row for call in validate.call_args_list for row in call.args[0]]
        self.assertTrue(all(row.get("url") != "javascript:alert(1)" and
                            row.get("sourceUrl") != "file:///etc/hosts" for row in submitted))
        self.assertEqual(self.stderr.count("unsafe sourceUrl or url"), 2)
        self.assertNotIn("1 new st richmond va", self.load("venues.json"))
        self.assertEqual([e["address"] for e in self.scene_events("film")],
                         ["2 New St, Richmond, VA"])

    def test_manual_venues_obey_bounds_and_keep_existing_coordinates(self):
        self.write_vertical("burlesque", venues=venue())
        self.write_manual(
            self.manual_row(lat=37.75, lng=-77.45),
            self.manual_row(date="2026-12-23", address=ADDRESS, lat=37.6, lng=-77.5,
                            neighborhood="manchester"),
            self.manual_row(date="2026-12-24", address="2 New St, Richmond, VA", lat=38, lng=-77.45),
            self.manual_row(date="2026-12-25", address="3 New St, Richmond, VA", lat=True, lng=-77.45),
            self.manual_row(date="2026-12-26", address="4 New St, Richmond, VA",
                            lat=float("inf"), lng=-77.45),
        )
        self.assertEqual(self.run_hub(), 0)
        venues = self.load("venues.json")
        self.assertEqual(set(venues), {"1 new st richmond va", "200 w marshall st richmond va 23220"})
        self.assertEqual((venues["1 new st richmond va"]["lat"], venues["1 new st richmond va"]["lng"]),
                         (37.75, -77.45))
        self.assertEqual(venues["200 w marshall st richmond va 23220"]["lat"], 37.5)
        neighborhoods = {event["address"]: event["neighborhood"] for event in self.scene_events("film")}
        self.assertEqual(neighborhoods["1 New St, Richmond, VA"], "greater-rva")
        self.assertEqual(neighborhoods[ADDRESS], "manchester")
        self.assertEqual(neighborhoods["2 New St, Richmond, VA"], "")

    def test_manual_and_scraped_duplicates_merge_within_each_scene(self):
        event = make_event()
        self.write_native("film", [event])
        self.write_manual(
            {**event, "scene": "film", "source": "manual"},
            {**event, "scene": "comedy", "source": "manual"},
            {**event, "scene": "comedy", "source": "manual"},
        )
        self.assertEqual(self.run_hub(), 0)
        for scene in ("film", "comedy"):
            occurrence, = self.scene_events(scene)
            self.assertTrue(occurrence["uid"].startswith(f"{scene}-"))

    def test_manual_dance_row_does_not_collapse_parallel_dance_classes(self):
        class_a = make_event(
            source="dance-space", title="Beginner Salsa", date="2026-12-20", startTime="18:00",
            location="The Dance Space", address="6004 W Broad St, Richmond, VA 23230",
            url="https://thedancespace.com/salsa", description="Beginner salsa class.",
            cost="", costValue=None, danceStyles=["salsa"], eventType="class", level="beginner",
        )
        class_b = make_event(
            source="dance-space", title="Intermediate Bachata", date="2026-12-20", startTime="18:00",
            location="The Dance Space", address="6004 W Broad St, Richmond, VA 23230",
            url="https://thedancespace.com/bachata", description="Intermediate bachata class.",
            danceStyles=["bachata"], eventType="class", level="intermediate",
        )
        self.write_vertical("dance", [class_a, class_b])
        self.write_manual(
            self.manual_row(
                scene="dance", title="Pop-up Swing Social", date="2026-12-27", startTime="20:00",
                location="Hardywood", address="2410 Ownby Ln, Richmond, VA 23220",
            ),
            self.manual_row(
                scene="dance", title="Beginner Salsa", date="2026-12-20", startTime="18:00",
                location="The Dance Space", address="6004 W Broad St, Richmond, VA 23230",
                cost="$15", costValue=15,
            ),
        )
        self.assertEqual(self.run_hub(), 0)
        titles = sorted(e["title"] for e in self.scene_events("dance"))
        self.assertEqual(titles, ["Beginner Salsa", "Intermediate Bachata", "Pop-up Swing Social"])
        salsa = next(e for e in self.scene_events("dance") if e["title"] == "Beginner Salsa")
        self.assertEqual(salsa["cost"], "$15")

        self.write_manual(
            self.manual_row(
                scene="dance", title="Beginner Salsa", date="2026-12-20", startTime="18:00",
                location="Studio B", address="6004 E Broad St, Richmond, VA 23219",
            ),
            self.manual_row(
                scene="dance", title="Beginner Salsa", date="2026-12-20", startTime="18:00",
                location="Studio C", address="6004 Hull St, Richmond, VA 23224",
            ),
        )
        self.assertEqual(self.run_hub(), 0)
        salsa_rows = [e for e in self.scene_events("dance") if e["title"] == "Beginner Salsa"]
        self.assertEqual(sorted(e["location"] for e in salsa_rows),
                         ["Studio B", "Studio C", "The Dance Space"])

    def test_manual_only_deletion_clears_published_event_even_when_all_feeds_fail(self):
        for scene in SCENES:
            self.write_vertical(scene, [])
        self.write_manual(
            self.manual_row(
                scene="film", source="local-organizer",
                title="One-Off Screening", date="2026-12-28",
            )
        )
        self.assertEqual(self.run_hub(), 0)
        self.assertEqual([e["title"] for e in self.scene_events("film")], ["One-Off Screening"])

        # Malformed manual-events.json during an all-feed outage must not wipe published manual rows.
        for vertical in agg.VERTICALS.values():
            (self.sites / vertical.repo_dir / "site/data/events.json").unlink()
        self.manual.write_text("{bad", encoding="utf-8")
        self.assertEqual(self.run_hub(), 1)
        self.assertEqual([e["title"] for e in self.scene_events("film")], ["One-Off Screening"])

        # Valid empty manual-events.json clears the deleted custom-source listing even during outage.
        self.write_manual()
        self.assertEqual(self.run_hub(), 0)
        self.assertEqual(self.scene_events("film"), [])

    def test_load_previous_filters_manual_rows_when_scraped_snapshot_absent(self):
        self.write_vertical("burlesque", [make_event(source="gallery5", title="Scraped Show")])
        self.write_manual(self.manual_row(scene="burlesque", title="Manual Only", date="2026-12-29"))
        self.assertEqual(self.run_hub(), 0)
        (self.out / "scraped-events.json").unlink()
        previous = agg.load_previous(self.out)
        self.assertEqual([e["title"] for e in previous["burlesque"].events], ["Scraped Show"])

    def test_removing_manual_listing_takes_effect_during_scene_outage(self):
        scraped = make_event(source="gallery5", title="Gallery5 Burlesque", cost="", costValue=None)
        self.write_vertical("burlesque", [scraped])
        self.write_vertical("figure-drawing", [make_event(source="visarts", title="Figure Night")])
        self.write_manual(
            self.manual_row(scene="burlesque", title="Pop-up Burlesque", date="2026-12-28"),
            {**scraped, "scene": "burlesque", "source": "manual", "cost": "$20", "costValue": 20},
        )
        self.assertEqual(self.run_hub(), 0)
        self.assertEqual(
            sorted(e["title"] for e in self.scene_events("burlesque")),
            ["Gallery5 Burlesque", "Pop-up Burlesque"],
        )
        self.assertEqual(
            next(e for e in self.scene_events("burlesque") if e["title"] == "Gallery5 Burlesque")["cost"],
            "$20",
        )

        # Clear manual listings and simulate a Burlesque source outage.
        self.write_manual()
        (self.sites / "rva-burlesque-calendar/site/data/events.json").unlink()
        self.assertEqual(self.run_hub(), 0)
        burl = self.scene_events("burlesque")
        self.assertEqual([e["title"] for e in burl], ["Gallery5 Burlesque"])
        self.assertEqual(burl[0]["cost"], "")
        self.assertIsNone(burl[0]["costValue"])

    def test_manual_rows_require_date_location_address_and_strip_coords(self):
        self.write_vertical("burlesque", [make_event(source="gallery5", title="Base")])
        self.write_manual(
            self.manual_row(scene="film", title="Valid Manual", lat=37.55, lng=-77.45),
            self.manual_row(scene="film", title="No Date", date=""),
            self.manual_row(scene="burlesque", title="No Location", location=""),
            self.manual_row(scene="figure-drawing", title="Null Address", address=None),
        )
        self.assertEqual(self.run_hub(), 0)
        film = self.scene_events("film")
        self.assertEqual([e["title"] for e in film], ["Valid Manual"])
        self.assertNotIn("lat", film[0])
        self.assertNotIn("lng", film[0])
        self.assertEqual([e["title"] for e in self.scene_events("burlesque")], ["Base"])
        self.assertNotIn("Null Address", [e["title"] for e in self.scene_events("figure-drawing")])


class FakeResponse(io.BytesIO):
    def __init__(self, body, headers=None):
        super().__init__(body)
        self.headers = headers or {}


class RemoteSecurityTests(unittest.TestCase):
    URL = "https://seanperkins.github.io/rva-dance-calendar/data/events.json"

    def fetch(self, response):
        opener = mock.Mock()
        opener.open.return_value = response
        with mock.patch.object(urllib.request, "build_opener", return_value=opener) as build:
            body = agg.fetch_https(self.URL)
        build.assert_called_once_with(agg.PinnedRedirectHandler)
        return body, opener.open.call_args

    def test_request_carries_the_user_agent_and_timeout(self):
        body, call = self.fetch(FakeResponse(b"{}"))
        self.assertEqual(body, b"{}")
        self.assertEqual(call.kwargs["timeout"], 15)
        self.assertEqual(call.args[0].get_header("User-agent"), agg.USER_AGENT)

    def test_only_https_is_fetched(self):
        with mock.patch.object(urllib.request, "build_opener") as build:
            for url in ("http://seanperkins.github.io/x.json", "file:///etc/hosts", "ftp://x/y"):
                with self.assertRaises(ValueError):
                    agg.fetch_https(url)
        build.assert_not_called()

    def test_declared_and_actual_oversize_bodies_are_rejected(self):
        over = agg.MAX_RESPONSE_BYTES + 1
        declared = FakeResponse(b"{}", {"Content-Length": str(over)})
        with mock.patch.object(declared, "read") as read, self.assertRaises(ValueError):
            self.fetch(declared)
        read.assert_not_called()
        with self.assertRaises(ValueError):
            self.fetch(FakeResponse(b" " * over))

    def test_redirects_stay_on_the_pages_host_over_https(self):
        handler = agg.PinnedRedirectHandler()
        request = urllib.request.Request(self.URL)

        def redirect(url):
            return handler.redirect_request(request, None, 302, "Found", {}, url)

        self.assertIsNotNone(redirect("https://SeanPerkins.github.io/other.json"))
        for url in ("https://evil.example/events.json",
                    "http://seanperkins.github.io/events.json",
                    "https://seanperkins.github.io@evil.example/events.json",
                    "https://evil.example\\@seanperkins.github.io/events.json"):
            with self.assertRaises(ValueError):
                redirect(url)


class ArchiveTests(HubTest):
    def write_manual(self, *rows):
        self.manual.write_text(json.dumps({"events": list(rows)}), encoding="utf-8")

    def archive_events(self):
        return self.load("archive.json")["events"]

    def test_three_refreshes_with_unchanged_expired_scraped_event_and_zero_churn(self):
        show = make_event(source="studio-two-three", title="Letterpress 101", date="2026-12-15",
                          startTime="18:00", endTime="21:00")
        future = make_event(source="gallery5", title="Future Show", date="2026-12-28")
        self.write_vertical("burlesque", [future])
        self.write_native("makers", [show])
        self.assertEqual(self.run_hub(now="2026-12-15T15:00:00Z"), 0)
        published = self.scene_events("makers")[0]
        self.assertEqual(self.archive_events(), [])

        # Refresh 2: next day, unchanged snapshot still carries expired show.
        self.assertEqual(self.run_hub(now="2026-12-16T15:00:00Z"), 0)
        self.assertEqual(self.scene_events("makers"), [])
        archived = self.archive_events()
        self.assertEqual(len(archived), 1)
        self.assertEqual(archived[0]["id"], published["id"])
        self.assertEqual(archived[0]["uid"], published["uid"])
        archive_bytes_r2 = (self.out / "archive.json").read_bytes()

        # Refresh 3: another day with newer stamp on another vertical; archive stays byte-identical.
        self.write_vertical("burlesque", [future], stamp="2026-12-17T10:00:00Z")
        self.assertEqual(self.run_hub(now="2026-12-17T15:00:00Z"), 0)
        self.assertEqual(len(self.archive_events()), 1)
        self.assertEqual((self.out / "archive.json").read_bytes(), archive_bytes_r2)

    def test_same_day_overnight_event_pruned_upstream_is_archived_immediately(self):
        overnight = dance_event(title="Line Dancing", date="2026-12-14",
                                startTime="23:00", endTime="01:00")
        future = dance_event(title="Future Dance", date="2026-12-20")
        self.write_vertical("dance", [overnight, future], stamp="2026-12-14T22:00:00Z")
        self.assertEqual(self.run_hub(now="2026-12-14T23:00:00Z"), 0)
        published = next(e for e in self.scene_events("dance") if e["title"] == "Line Dancing")

        # Next morning at 9 AM NY (14:00Z), upstream dance scraper pruned the 1 AM ended event.
        self.write_vertical("dance", [future], stamp="2026-12-15T13:00:00Z")
        self.assertEqual(self.run_hub(now="2026-12-15T14:00:00Z"), 0)
        archived = self.archive_events()
        self.assertEqual([(e["title"], e["id"], e["uid"]) for e in archived],
                         [("Line Dancing", published["id"], published["uid"])])

    def test_four_to_three_staggered_expiration_preserves_survivor_identities(self):
        shows = [
            make_event(source="gallery5", title="Multi", date="2026-12-20",
                       startTime="20:00", endTime="21:00", endDate=f"2026-12-{day}")
            for day in (20, 21, 22, 23)
        ]
        self.write_native("film", shows)
        self.assertEqual(self.run_hub(now="2026-12-20T15:00:00Z"), 0)
        r1 = sorted(self.scene_events("film"), key=lambda e: e["endDate"])
        self.assertEqual(len({e["id"] for e in r1}), 4)
        self.assertEqual(len({e["uid"] for e in r1}), 4)

        # Dec 21: occurrence 1 (ending Dec 20) expired; 2, 3, 4 remain active.
        self.write_native("film", shows[1:])
        self.assertEqual(self.run_hub(now="2026-12-21T15:00:00Z"), 0)
        r2 = sorted(self.scene_events("film"), key=lambda e: e["endDate"])
        self.assertEqual([(e["id"], e["uid"]) for e in r2],
                         [(e["id"], e["uid"]) for e in r1[1:]])
        archived = self.archive_events()
        self.assertEqual([(e["id"], e["uid"]) for e in archived],
                         [(r1[0]["id"], r1[0]["uid"])])

    def test_newly_ended_strips_forged_uid_and_disambiguates_duplicates(self):
        future = make_event(title="Upcoming", date="2026-12-28")
        ended_a = make_event(title="Same", date="2026-12-10", uid="forged-ended")
        ended_b = make_event(title="Same", date="2026-12-10", endTime="23:00")
        self.write_vertical("burlesque", [future, ended_a, ended_b])
        self.assertEqual(self.run_hub(now="2026-12-15T15:00:00Z"), 0)
        archived = self.archive_events()
        self.assertEqual(len(archived), 2)
        self.assertNotIn("forged-ended", [e.get("uid") for e in archived])
        self.assertEqual(len({e["id"] for e in archived}), 2)
        self.assertEqual(len({e["uid"] for e in archived}), 2)

    def test_manual_and_scraped_expiration_reconciles_all_directions(self):
        base = make_event(source="gallery5", title="Indie Night", date="2026-12-15",
                          cost="", costValue=None)
        future = make_event(title="Future", date="2026-12-28")
        self.write_vertical("burlesque", [future])

        # Case A: scraped wins over default manual; then scraped disappears upstream.
        self.write_native("film", [make_event(source="gallery5", title="Indie Night",
                                              date="2026-12-15", cost="$10", costValue=10)])
        self.write_manual({**base, "scene": "film", "source": "manual"})
        self.assertEqual(self.run_hub(now="2026-12-15T15:00:00Z"), 0)
        pub_a = self.scene_events("film")[0]
        self.assertEqual(pub_a["source"], "gallery5")

        self.write_native("film", [])
        self.assertEqual(self.run_hub(now="2026-12-16T15:00:00Z"), 0)
        archived = self.archive_events()
        self.assertEqual(len(archived), 1)
        self.assertEqual((archived[0]["source"], archived[0]["id"], archived[0]["uid"]),
                         (pub_a["source"], pub_a["id"], pub_a["uid"]))

        # Case B: custom manual source (local-organizer) when scraped disappears upstream.
        self.write_native("makers", [make_event(source="studio-two-three", title="Print Night",
                                                date="2026-12-16", cost="$15", costValue=15)])
        self.write_manual({**base, "scene": "makers", "source": "local-organizer",
                           "title": "Print Night", "date": "2026-12-16"})
        self.assertEqual(self.run_hub(now="2026-12-16T15:00:00Z"), 0)
        pub_b = self.scene_events("makers")[0]
        self.assertEqual(pub_b["source"], "studio-two-three")

        self.write_native("makers", [])
        self.assertEqual(self.run_hub(now="2026-12-17T15:00:00Z"), 0)
        makers_arch = [e for e in self.archive_events() if e["scene"] == "makers"]
        self.assertEqual(len(makers_arch), 1)
        self.assertEqual((makers_arch[0]["source"], makers_arch[0]["id"], makers_arch[0]["uid"]),
                         (pub_b["source"], pub_b["id"], pub_b["uid"]))

        # Case C: manual row wins richness (adds price), then manual is removed while scraped stays.
        self.write_native("comedy", [make_event(source="csz", title="Late Improv",
                                                date="2026-12-17", cost="", costValue=None)])
        self.write_manual({**base, "scene": "comedy", "source": "manual",
                           "title": "Late Improv", "date": "2026-12-17",
                           "cost": "$20", "costValue": 20})
        self.assertEqual(self.run_hub(now="2026-12-17T15:00:00Z"), 0)
        pub_c = self.scene_events("comedy")[0]
        self.assertEqual(pub_c["source"], "manual")

        self.write_manual()
        self.assertEqual(self.run_hub(now="2026-12-18T15:00:00Z"), 0)
        comedy_arch = [e for e in self.archive_events() if e["scene"] == "comedy"]
        self.assertEqual(len(comedy_arch), 1)
        self.assertEqual((comedy_arch[0]["id"], comedy_arch[0]["uid"]),
                         (pub_c["id"], pub_c["uid"]))

    def test_implicit_end_time_correction_and_tentative_promotion_deduplicate(self):
        future = make_event(title="Future", date="2026-12-28")
        self.write_vertical("burlesque", [future])
        # Tentative event with implicit 2h end time (20:00 -> 22:00).
        tent = make_event(source="gallery5", title="Workshop", date="2026-12-15",
                          startTime="20:00", endTime=None, status="tentative")
        self.write_native("film", [tent])
        self.assertEqual(self.run_hub(now="2026-12-15T15:00:00Z"), 0)
        pub_tent = self.scene_events("film")[0]
        self.assertNotIn("uid", pub_tent)
        self.assertTrue(pub_tent.get("tentative"))

        # Next day: confirmed with explicit endTime="22:00" and omitting "tentative" key.
        confirmed = make_event(source="gallery5", title="Workshop", date="2026-12-15",
                               startTime="20:00", endTime="22:00", status="confirmed")
        self.write_native("film", [confirmed])
        self.assertEqual(self.run_hub(now="2026-12-16T15:00:00Z"), 0)
        archived = self.archive_events()
        self.assertEqual(len(archived), 1)
        self.assertEqual(archived[0]["id"], pub_tent["id"])
        self.assertEqual(archived[0]["status"], "confirmed")
        self.assertFalse(archived[0].get("tentative"))
        self.assertTrue(archived[0].get("uid"))

    def test_retention_365_days_and_tba_exclusion_and_outage_preservation(self):
        future = make_event(title="Future", date="2026-12-28")
        within = make_event(title="Within Year", date="2025-12-16")
        too_old = make_event(title="Too Old", date="2025-12-14")
        tba = make_event(title="Date TBA Show", date=None, dateTBA=True, startTime=None, endTime=None)
        self.write_vertical("burlesque", [future, within, too_old, tba])
        self.assertEqual(self.run_hub(now="2026-12-15T15:00:00Z"), 0)
        self.assertEqual([e["title"] for e in self.archive_events()], ["Within Year"])

        # Scene outage preserves both cached fallback active events and existing archive.
        (self.sites / "rva-burlesque-calendar/site/data/events.json").unlink()
        self.assertEqual(self.run_hub(now="2026-12-15T16:00:00Z"), 0)
        self.assertEqual([e["title"] for e in self.archive_events()], ["Within Year"])

    def test_malformed_archive_rows_and_json_never_abort_publication(self):
        future = make_event(title="Future", date="2026-12-28")
        self.write_vertical("burlesque", [future])
        self.out.mkdir(parents=True, exist_ok=True)
        # 1. Invalid JSON recovers cleanly.
        (self.out / "archive.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(self.run_hub(now="2026-12-15T15:00:00Z"), 0)
        self.assertEqual(self.archive_events(), [])

        # 2. Malformed rows (types, overflow date, lone surrogate, bad uid) are filtered/repaired.
        valid_bad_uid = {
            **make_event(title="Valid Row", date="2026-12-10"),
            "scene": "film", "id": "film:gallery5:2026-12-10:2000:11111111", "uid": 7,
        }
        malformed_rows = [
            valid_bad_uid,
            {**valid_bad_uid, "id": "bad-scene", "scene": ["film"]},
            {**valid_bad_uid, "id": "bad-title", "title": 7},
            {**valid_bad_uid, "id": "bad-addr", "address": 7},
            {**valid_bad_uid, "id": "bad-source", "source": 7},
            {**valid_bad_uid, "id": "bad-desc", "description": 7},
            {**valid_bad_uid, "id": "bad-tags", "tags": 7},
            {**valid_bad_uid, "id": "overflow-date", "date": "9999-12-31", "startTime": None, "endTime": None},
            {"scene": "film", "title": "No ID", "date": "2026-12-10"},
        ]
        # Include an escaped lone surrogate in a valid archived row's description.
        surrogate_row = {
            **make_event(title="Surrogate Row", date="2026-12-11"),
            "scene": "film", "id": "film:gallery5:2026-12-11:2000:22222222",
            "description": "ok",
        }
        raw_text = json.dumps({"lastUpdated": NOW, "events": [*malformed_rows, surrogate_row]})
        raw_text = raw_text.replace('"description": "ok"', '"description": "hi\\ud800there"')
        (self.out / "archive.json").write_text(raw_text, encoding="utf-8")
        # Also test manual row matching against the archive without crashing on malformed neighbors.
        self.write_manual({**make_event(title="Surrogate Row", date="2026-12-11"), "scene": "film"})
        self.assertEqual(self.run_hub(now="2026-12-15T15:00:00Z"), 0)
        archived = self.archive_events()
        self.assertEqual([e["title"] for e in archived], ["Valid Row", "Surrogate Row"])
        self.assertNotIn("uid", archived[0])  # invalid numeric uid stripped & persisted to disk
        self.assertNotIn("\ud800", archived[1]["description"])

    def test_exact_match_beats_cross_source_and_preserves_cancellation_and_same_day_correction(self):
        future = make_event(title="Future", date="2026-12-28")
        self.write_vertical("burlesque", [future])

        # 1. Publish Zoology; after expiration supply [Aquarium, Zoology] at same venue/date/time.
        zoo = make_event(source="gallery5", title="Zoology", date="2026-12-15")
        aqua = make_event(source="other", title="Aquarium", date="2026-12-15")
        self.write_native("film", [zoo])
        self.assertEqual(self.run_hub(now="2026-12-15T15:00:00Z"), 0)
        pub_zoo = self.scene_events("film")[0]

        self.write_native("film", [aqua, zoo])
        self.assertEqual(self.run_hub(now="2026-12-16T15:00:00Z"), 0)
        by_title = {e["title"]: e for e in self.archive_events()}
        self.assertEqual(by_title["Zoology"]["id"], pub_zoo["id"])
        self.assertEqual(by_title["Zoology"]["uid"], pub_zoo["uid"])
        self.assertNotEqual(by_title["Aquarium"]["id"], pub_zoo["id"])

        # 2. Cross-source cancellation beats richer confirmed prior.
        paid = make_event(source="gallery5", title="Paid Show", date="2026-12-16",
                          cost="$10", costValue=10, status="confirmed")
        self.write_native("makers", [paid])
        self.assertEqual(self.run_hub(now="2026-12-16T15:00:00Z"), 0)
        self.write_native("makers", [])
        self.write_manual({**paid, "scene": "makers", "source": "manual",
                           "cost": "", "costValue": None, "status": "cancelled"})
        self.assertEqual(self.run_hub(now="2026-12-17T15:00:00Z"), 0)
        makers_arch = [e for e in self.archive_events() if e["scene"] == "makers"]
        self.assertEqual(len(makers_arch), 1)
        self.assertEqual(makers_arch[0]["status"], "cancelled")

        # 3. Same-day implicit->explicit endTime correction keeps original ID/UID across rollover.
        self.write_manual()
        overnight_imp = dance_event(title="Late Dance", date="2026-12-14",
                                    startTime="23:00", endTime=None)
        overnight_exp = dance_event(title="Late Dance", date="2026-12-14",
                                    startTime="23:00", endTime="01:00")
        self.write_vertical("dance", [overnight_imp], stamp="2026-12-14T22:00:00Z")
        self.assertEqual(self.run_hub(now="2026-12-14T23:00:00Z"), 0)
        pub_dance = self.scene_events("dance")[0]

        self.write_vertical("dance", [overnight_exp], stamp="2026-12-15T13:00:00Z")
        self.assertEqual(self.run_hub(now="2026-12-15T14:00:00Z"), 0)
        self.assertEqual(self.scene_events("dance")[0]["id"], pub_dance["id"])
        self.assertEqual(self.scene_events("dance")[0]["uid"], pub_dance["uid"])
        self.assertEqual([e for e in self.archive_events() if e["scene"] == "dance"], [])

        self.assertEqual(self.run_hub(now="2026-12-16T14:00:00Z"), 0)
        dance_arch = [e for e in self.archive_events() if e["scene"] == "dance"]
        self.assertEqual(len(dance_arch), 1)
        self.assertEqual((dance_arch[0]["id"], dance_arch[0]["uid"]),
                         (pub_dance["id"], pub_dance["uid"]))

    def test_include_past_reuses_archive_identities_and_malformed_prior_fields_do_not_crash(self):
        future = make_event(title="Future", date="2026-12-28")
        show = make_event(source="gallery5", title="Past Film", date="2026-12-15")
        self.write_vertical("burlesque", [future])
        self.write_native("film", [show])
        self.assertEqual(self.run_hub(now="2026-12-15T15:00:00Z"), 0)
        pub = self.scene_events("film")[0]

        # Normal run archives it.
        self.assertEqual(self.run_hub(now="2026-12-16T15:00:00Z"), 0)
        self.assertEqual(len(self.archive_events()), 1)

        # --include-past followed by normal run keeps exactly 1 archive entry with original ID/UID.
        self.assertEqual(self.run_hub("--include-past", now="2026-12-16T16:00:00Z"), 0)
        self.assertEqual(self.scene_events("film")[0]["id"], pub["id"])
        self.assertEqual(self.scene_events("film")[0]["uid"], pub["uid"])
        self.assertEqual(self.run_hub(now="2026-12-16T17:00:00Z"), 0)
        self.assertEqual([(e["id"], e["uid"]) for e in self.archive_events()],
                         [(pub["id"], pub["uid"])])

        # Unhashable neighborhood & missing source in archive.json + unhashable scene in events.json.
        bad_arch = {
            **make_event(title="Past Film", date="2026-12-15"),
            "scene": "film", "id": pub["id"], "neighborhood": ["arts-district"],
        }
        bad_arch.pop("source", None)
        (self.out / "archive.json").write_text(
            json.dumps({"lastUpdated": NOW, "events": [bad_arch]}), encoding="utf-8")
        ev_doc = self.load("events.json")
        ev_doc["events"].append({"scene": ["film"], "id": "bad-prior", "title": "Bad"})
        (self.out / "events.json").write_text(json.dumps(ev_doc), encoding="utf-8")
        self.assertEqual(self.run_hub(now="2026-12-16T18:00:00Z"), 0)
        self.assertEqual(len(self.archive_events()), 1)
        self.assertEqual(self.archive_events()[0]["neighborhood"], "arts-district")


class WrapperTests(unittest.TestCase):
    def test_update_script_is_executable(self):
        self.assertTrue(os.access(ROOT / "scripts" / "update_hub.sh", os.X_OK))


if __name__ == "__main__":
    unittest.main()
