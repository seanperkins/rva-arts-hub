import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from rva_calendar_core.cache import atomic_write_json, format_utc, is_fallback_expired, read_json
from rva_calendar_core.drivers import ScrapeError
from rva_calendar_core.geocode import Geocoder
from rva_calendar_core.pipeline import VerticalConfig, run_pipeline
from rva_calendar_core.schema import Profile

NOW = datetime(2026, 12, 15, tzinfo=timezone.utc)
URL = "https://events.example/calendar"


def source(sid):
    return {"id": sid, "url": URL}


def event(sid, number):
    return {
        "source": sid,
        "sourceUrl": URL,
        "url": f"{URL}/{sid}-{number}",
        "title": f"Show {sid} {number}",
        "date": f"2026-12-{20 + number}",
        "startTime": "19:00",
        "address": "200 W Marshall St, Richmond, VA",
        "location": f"Venue {sid}",
    }


class CoreExtensionsTest(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(tmp)
        self.config = VerticalConfig(
            Profile("film", frozenset({"confirmed"}), True, True), root,
            "events.example", "-//Film//EN", "Film", "Richmond Film", URL, URL,
            data_subdir="data", sources_file="sources.json",
            cache_dir_override=root / "shared" / "film", write_feeds=False,
            merge_mode="replace", default_cache_ttl_hours=36,
        )

    def run_sources(self, ids, scrape, **kwargs):
        now = kwargs.pop("now_utc", NOW)
        return run_pipeline(self.config, [source(sid) for sid in ids], scrape,
                            now_utc=now, **kwargs)

    def seed(self, rows, recorded):
        atomic_write_json(self.config.data_dir / "events.json", {"events": rows})
        atomic_write_json(self.config.data_dir / "health.json", {"sources": [
            {"id": sid, "status": "ok", "lastSuccessAt": stamp}
            for sid, stamp in recorded.items()
        ]})

    def test_only_known_overage_expires_fallback(self):
        for stamp, expected in (
            (None, False), ("invalid", False),
            (format_utc(NOW - timedelta(days=14)), False),
            (format_utc(NOW - timedelta(days=14, seconds=1)), True),
        ):
            with self.subTest(stamp=stamp):
                self.assertEqual(is_fallback_expired(stamp, NOW), expected)

    def test_partial_accounted_expiry(self):
        self.seed([event("old", i) for i in range(3)] + [event("live", 0)],
                  {"old": format_utc(NOW - timedelta(days=15))})

        def scrape(src):
            if src["id"] == "old":
                raise ScrapeError("unavailable")
            return [event("live", 0)]

        result = self.run_sources(["old", "live"], scrape)
        self.assertTrue(result.ok, result.errors)
        self.assertEqual([row["source"] for row in result.events], ["live"])
        self.assertEqual([entry["status"] for entry in result.sources], ["failed", "ok"])

    def test_all_empty_with_clean_empty_expired_and_never_had_rows(self):
        self.seed([event("old", 1), event("empty", 0)],
                  {"old": format_utc(NOW - timedelta(days=15))})

        def scrape(src):
            if src["id"] != "empty":
                raise ScrapeError("unavailable")
            return []

        result = self.run_sources(["old", "empty", "new"], scrape)
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(result.events, [])
        self.assertEqual([entry["status"] for entry in result.sources], ["failed", "empty", "failed"])
        self.assertEqual(read_json(self.config.data_dir / "events.json")["events"], [])

    def test_unexplained_active_drop_leaves_data_untouched(self):
        seeded = [event("live", i) for i in range(4)]
        for stamp, scrapable in ((None, True), (None, False), (format_utc(NOW), False)):
            with self.subTest(stamp=stamp, scrapable=scrapable):
                self.seed(seeded, {"live": stamp})
                if stamp:
                    # Recent fallback whose last-good snapshot contains no active rows.
                    atomic_write_json(self.config.cache_dir / "scraper_cache.json", {"live": {
                        "events": [], "scraped_at": stamp, "last_good_events": [], "last_good_at": stamp,
                    }})
                scrape = Mock(return_value=seeded[:1]) if scrapable else Mock(side_effect=ScrapeError)
                result = self.run_sources(["live"], scrape, force=True)
                self.assertFalse(result.ok)
                self.assertIn("active events dropped", result.errors[0])
                self.assertEqual(read_json(self.config.data_dir / "events.json")["events"], seeded)

    def test_config_overrides_disable_feed_render_and_use_default_ttl(self):
        config = self.config
        default = replace(config, data_subdir="site/data", sources_file="scripts/sources.json",
                          cache_dir_override=None)
        self.assertEqual(default.data_dir, config.root / "site/data")
        self.assertEqual(default.sources_path, config.root / "scripts/sources.json")
        self.assertEqual(default.cache_dir, config.root / ".cache")
        self.assertEqual(config.data_dir, config.root / "data")
        self.assertEqual(config.sources_path, config.root / "sources.json")
        self.assertEqual(config.cache_dir, config.root / "shared/film")
        geocoder = Mock()
        geocoder.geocode.return_value = (37.55, -77.45)
        scrape = Mock(return_value=[event("live", 0)])
        for hours, calls in ((0, 1), (36, 1), (37, 2)):
            with patch("rva_calendar_core.pipeline.render_outputs", side_effect=AssertionError):
                result = self.run_sources(["live"], scrape, now_utc=NOW + timedelta(hours=hours),
                                          geocoder=geocoder)
            self.assertTrue(result.ok, result.errors)
            self.assertEqual(scrape.call_count, calls)
        self.assertEqual(sorted(p.name for p in config.data_dir.iterdir()),
                         ["events.json", "health.json", "venues.json"])
        self.assertTrue((config.cache_dir / "scraper_cache.json").is_file())
        self.assertFalse((config.cache_dir / "uid_registry.json").exists())

    def test_only_sources_preserves_active_ok_and_cached_fallback_with_health(self):
        ids = ["structured", "browser-ok", "browser-fallback"]
        initial = self.run_sources(ids, lambda src: [event(src["id"], 0)])
        self.assertTrue(initial.ok)
        self.assertEqual(len(initial.events), 3)

        def partial_failure(src):
            if src["id"] == "browser-fallback":
                raise ScrapeError("unavailable")
            return [event(src["id"], 0)]

        previous = self.run_sources(ids, partial_failure, force=True)
        self.assertTrue(previous.ok)
        self.assertEqual([entry["status"] for entry in previous.sources],
                         ["ok", "ok", "cached-fallback"])
        self.assertEqual([entry["eventCount"] for entry in previous.sources], [1, 1, 1])
        previous_health = (self.config.data_dir / "health.json").read_bytes()
        refresh = Mock(return_value=[event("structured", 0)])
        result = self.run_sources(ids, refresh, force=True, only_sources={"structured"})
        refresh.assert_called_once_with(source("structured"))
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(result.events, previous.events)
        self.assertEqual(result.sources, previous.sources)
        self.assertEqual((self.config.data_dir / "health.json").read_bytes(), previous_health)

    def test_geocoder_seeds_normalized_keys_and_writes_only_to_cache(self):
        seed_path = self.config.root / "venues.json"
        cache_path = self.config.cache_dir / "geocode.json"
        atomic_write_json(seed_path, {
            "200 W Marshall Street, Richmond, Virginia": {"lat": 37.55, "lng": -77.44},
            "1 Main Street": {"lat": 0, "lng": 0},
        })
        atomic_write_json(cache_path, {"1 MAIN ST": {"lat": 37.52, "lng": -77.43}})
        original = seed_path.read_bytes()
        fetcher = Mock(return_value=[{"lat": "37.58", "lon": "-77.48"}])
        geocoder = Geocoder(fetcher=fetcher, cache_path=cache_path, seed_venues_path=seed_path)
        self.assertEqual(geocoder.geocode("200 W Marshall St, Richmond VA"), (37.55, -77.44))
        self.assertEqual(geocoder.geocode("1 Main St"), (37.52, -77.43))
        fetcher.assert_not_called()
        self.assertEqual(geocoder.geocode("2 Main Street"), (37.58, -77.48))
        self.assertEqual(read_json(cache_path)["2 main st"], {"lat": 37.58, "lng": -77.48})
        restarted = Geocoder(fetcher=fetcher, cache_path=cache_path)
        self.assertEqual(restarted.geocode("2 MAIN ST"), (37.58, -77.48))
        self.assertEqual(seed_path.read_bytes(), original)
        fetcher.assert_called_once()

    def test_clean_empty_is_authoritative_for_replace_mode_fallback(self):
        t0 = NOW
        t1 = NOW + timedelta(hours=48)
        t2 = NOW + timedelta(hours=96)
        first = self.run_sources(["s1"], lambda _: [event("s1", 0)], now_utc=t0)
        self.assertTrue(first.ok)
        self.assertEqual(len(first.events), 1)
        second = self.run_sources(["s1"], lambda _: [], now_utc=t1)
        self.assertTrue(second.ok, second.errors)
        self.assertEqual(second.events, [])
        self.assertEqual(second.sources[0]["status"], "empty")

        def fail(_):
            raise ScrapeError("down")

        third = self.run_sources(["s1"], fail, now_utc=t2)
        self.assertTrue(third.ok, third.errors)
        self.assertEqual(third.events, [])
        self.assertEqual(third.sources[0]["status"], "failed")
