import contextlib
import io
import json
import os
import stat
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from rva_calendar_core.cache import (
    ScraperCache, atomic_write_text, load_uid_registry, resolve_fallback, safe_path,
    save_uid_registry, validate_source_id,
)
from rva_calendar_core.geocode import Geocoder, merge_venues, update_venues
from rva_calendar_core.health import build_health, source_health
from rva_calendar_core.cli import main
from rva_calendar_core.lock import LockHeldError, PipelineLock, pid_alive
from rva_calendar_core.pipeline import VerticalConfig, merge_snapshots, run_pipeline

NOW = datetime(2026, 12, 14, 17, 0, tzinfo=timezone.utc)
FUTURE = {"source": "a", "title": "T", "date": "2026-12-20", "startTime": "20:00"}
PAST = {"source": "a", "title": "Old", "date": "2026-05-20", "startTime": "20:00"}


class TempDirTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)


class AtomicTests(TempDirTest):
    def test_write_mode_newlines_and_cleanup(self):
        target = self.dir / "a" / "out.ics"
        atomic_write_text(target, "A\r\nB\r\n")
        self.assertEqual(target.read_bytes(), b"A\r\nB\r\n")
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
        with mock.patch("os.replace", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                atomic_write_text(target, "C")
        self.assertEqual(os.listdir(target.parent), ["out.ics"])
        self.assertEqual(target.read_bytes(), b"A\r\nB\r\n")

    def test_path_safety(self):
        self.assertEqual(validate_source_id("a_b-1"), "a_b-1")
        for bad in ("../x", "A", "", "-a", "a/b", "a\n", None):
            with self.assertRaises(ValueError):
                validate_source_id(bad)
        with self.assertRaises(ValueError):
            safe_path(self.dir, "..", "x")
        os.symlink("/", self.dir / "link")
        with self.assertRaises(ValueError):
            safe_path(self.dir, "link", "etc")


class CacheTests(TempDirTest):
    def test_legacy_naive_local_time_is_converted(self):
        path = self.dir / "scraper_cache.json"
        path.write_text(json.dumps({"a": {
            "source": "a", "events": [FUTURE], "scraped_at": "2026-12-10T12:00:00.123456",
            "etag": "e1", "last_modified": "lm", "url": "https://a.test/",
        }, "junk": []}))
        entry = ScraperCache(path).cache["a"]
        self.assertEqual(entry.scraped_at, "2026-12-10T17:00:00Z")
        self.assertEqual(entry.last_good_at, "2026-12-10T17:00:00Z")
        self.assertEqual(entry.last_good_events, [FUTURE])
        cache = ScraperCache(path)
        self.assertEqual(cache.get_http_headers("a"),
                         {"If-None-Match": "e1", "If-Modified-Since": "lm"})
        self.assertIsNotNone(cache.get("a", NOW))
        self.assertIsNone(cache.get("a", NOW + timedelta(days=30)))

    def test_empty_result_does_not_poison_last_good(self):
        cache = ScraperCache(self.dir / "c.json")
        cache.set("a", [FUTURE], now_utc=NOW)
        cache.set("a", [], now_utc=NOW + timedelta(days=1))
        entry = ScraperCache(self.dir / "c.json").cache["a"]
        self.assertEqual((entry.events, entry.last_good_events), ([], [FUTURE]))
        self.assertEqual(entry.last_good_at, "2026-12-14T17:00:00Z")
        cache.set("a", [], now_utc=NOW + timedelta(days=30))
        self.assertEqual(cache.cache["a"].last_good_events, [])

    def test_fallback_age_cap(self):
        ok = resolve_fallback([FUTURE, PAST], "2026-12-01T17:00:00Z", NOW)
        self.assertEqual(ok, ("cached-fallback", [FUTURE]))
        # Exact 14-day boundary (<= 14 days) succeeds; 1 second over fails
        exact = resolve_fallback([FUTURE], "2026-11-30T17:00:00Z", NOW)
        self.assertEqual(exact, ("cached-fallback", [FUTURE]))
        for stamp in (None, "", "garbage", "2026-11-30T16:59:59Z"):
            self.assertEqual(resolve_fallback([FUTURE], stamp, NOW), ("failed", []), stamp)
        self.assertEqual(resolve_fallback([PAST], "2026-12-13T00:00:00Z", NOW), ("failed", []))

    def test_uid_registry_round_trip_prunes_old_entries(self):
        path = self.dir / "uid.json"
        save_uid_registry(path, {"new": {"uid": "1", "lastSeen": "2026-12-01"},
                                 "old": {"uid": "2", "lastSeen": "2026-09-01"}}, NOW)
        self.assertEqual(list(load_uid_registry(path)), ["new"])


class HealthTests(TempDirTest):
    def test_timestamps_only_and_stable(self):
        sources = [source_health("b", "ok", 2, "2026-12-14T17:00:00Z"),
                   source_health("a", "failed", 0, None, "boom")]
        first = build_health(sources, NOW)
        self.assertEqual([s["id"] for s in first["sources"]], ["a", "b"])
        again = build_health(sources, NOW + timedelta(days=3), first)
        self.assertEqual(again, first)
        self.assertNotIn("ageHours", json.dumps(first))


class LockTests(TempDirTest):
    def lock(self, **kw):
        return PipelineLock(self.dir / "run.lock", **kw)

    def test_exclusive_then_released(self):
        with self.lock():
            meta = json.loads((self.dir / "run.lock" / "meta.json").read_text())
            self.assertEqual(meta["pid"], os.getpid())
            with self.assertRaises(LockHeldError):
                self.lock().acquire()
        self.assertFalse((self.dir / "run.lock").exists())

    def test_dead_pid_or_expired_ttl_is_recovered(self):
        self.lock(clock=lambda: 1000.0).acquire()
        with self.assertRaises(LockHeldError):
            self.lock(clock=lambda: 1001.0, is_alive=lambda pid: True).acquire()
        self.lock(clock=lambda: 1001.0, is_alive=lambda pid: False).acquire()
        self.lock(clock=lambda: 9000.0, is_alive=lambda pid: True).acquire()

    def test_permission_error_means_alive(self):
        with mock.patch("os.kill", side_effect=PermissionError):
            self.assertTrue(pid_alive(1))
        with mock.patch("os.kill", side_effect=ProcessLookupError):
            self.assertFalse(pid_alive(1))

    def test_stale_takeover_and_old_owner_release_cannot_break_replacement(self):
        # Owner A acquires at t=100; B takes over stale lock at t=3701; A cannot fenced-publish or release B
        owner_a = self.lock(clock=lambda: 100.0, is_alive=lambda pid: True)
        owner_b = self.lock(clock=lambda: 3701.0, is_alive=lambda pid: True)
        owner_c = self.lock(clock=lambda: 3702.0, is_alive=lambda pid: True)
        owner_a.acquire()
        owner_b.acquire()
        ran = []
        with self.assertRaises(LockHeldError):
            owner_a.run_fenced(lambda: ran.append("stale-write"))
        self.assertEqual(ran, [])
        owner_a.release()
        with self.assertRaises(LockHeldError):
            owner_c.acquire()
        owner_b.run_fenced(lambda: ran.append("live-write"))
        self.assertEqual(ran, ["live-write"])
        owner_b.release()
        owner_c.acquire()
        owner_c.release()


class PipelineTests(TempDirTest):
    SOURCE = {"id": "a", "url": "https://a.test/", "startUrl": "https://a.test/"}

    def config(self, profile="figure-drawing"):
        return VerticalConfig(
            profile=profile, root=self.dir, uid_domain="rvafiguredrawing", prodid="p",
            calendar_name="C", calendar_description="D", site_url="https://s.test/",
            feed_url="https://s.test/feed.xml")

    def row(self, **over):
        return {"source": "a", "sourceUrl": "https://a.test/", "title": "T",
                "date": "2026-12-20", "startTime": "18:00", "location": "Studio",
                "address": "1 Main St, Richmond, VA 23220", "url": "https://a.test/e", **over}

    def run_with(self, scrape, when=NOW, profile="figure-drawing", sources=None, **kw):
        return run_pipeline(self.config(profile), sources or [self.SOURCE], scrape,
                            now_utc=when, **kw)

    def data(self, name):
        return self.dir / "site" / "data" / name

    def snapshot(self):
        return {p.name: p.read_bytes() for p in self.data("").iterdir() if p.is_file()}

    def test_publishes_every_output_and_is_idempotent(self):
        result = self.run_with(lambda s: [self.row()])
        self.assertTrue(result.ok, result.errors)
        first = self.snapshot()
        self.assertEqual(sorted(first),
                         ["calendar.ics", "events.json", "feed.xml", "health.json"])
        self.assertTrue((self.dir / ".cache" / "uid_registry.json").exists())
        self.assertFalse((self.dir / ".cache" / "pipeline.lock").exists())
        self.run_with(lambda s: self.fail("fresh cache must be used"))
        self.assertEqual(self.snapshot(), first)

    def test_fallback_keeps_original_success_time_then_fails(self):
        self.run_with(lambda s: [self.row()])

        def boom(source):
            raise OSError("down")

        for days in (1, 2):
            result = self.run_with(boom, NOW + timedelta(days=days), force=True)
            [entry] = result.sources
            self.assertEqual((entry["status"], entry["eventCount"], entry["lastSuccessAt"]),
                             ("cached-fallback", 1, "2026-12-14T17:00:00Z"))
        late = self.run_with(boom, NOW + timedelta(days=15), force=True)
        self.assertEqual((late.ok, late.sources[0]["status"], late.events), (True, "failed", []))
        self.assertEqual(late.sources[0]["lastSuccessAt"], "2026-12-14T17:00:00Z")

    def test_missing_metadata_rejects_fresh_files(self):
        self.data("sources").mkdir(parents=True)
        (self.data("sources") / "a.json").write_text(json.dumps([self.row()]))
        self.assertEqual(merge_snapshots(self.config("dance"), [self.SOURCE], now_utc=NOW), [])

        def boom(source):
            raise OSError("down")

        result = self.run_with(boom, profile="dance")
        self.assertEqual((result.ok, result.sources[0]["status"], result.events),
                         (False, "failed", []))
        self.assertFalse(self.data("events.json").exists())

    def test_snapshot_merge_drops_expired_seeds_and_is_dance_only(self):
        dance = {"danceStyles": ["contra"], "eventType": "social", "level": "all-levels",
                 "status": "confirmed", "description": "d", "recurring": True}
        expired = self.row(title="Old", date="2026-12-09", recurringSchedule="every-wednesday",
                           **dance)
        upcoming = self.row(title="New", recurring=False, **{
            k: v for k, v in dance.items() if k != "recurring"})
        self.data("sources").mkdir(parents=True)
        (self.data("sources") / "a.json").write_text(json.dumps([expired, upcoming]))
        self.data("health.json").write_text(json.dumps(
            {"sources": [{"id": "a", "lastSuccessAt": "2026-12-13T00:00:00Z"}]}))
        merged = merge_snapshots(self.config("dance"), [self.SOURCE], now_utc=NOW)
        self.assertEqual([e["title"] for e in merged], ["New"])
        with self.assertRaises(ValueError):
            merge_snapshots(self.config(), [self.SOURCE], now_utc=NOW)

    def test_regression_leaves_published_files_untouched(self):
        self.run_with(lambda s: [self.row()])
        before = self.snapshot()
        result = self.run_with(lambda s: [], force=True)
        self.assertFalse(result.ok)
        self.assertEqual(self.snapshot(), before)

    def test_dance_losing_all_projections_fails_merged_regression_guard(self):
        dance_base = self.row(
            description="d", danceStyles=["contra"], eventType="social", level="all-levels",
            status="confirmed", recurring=True, recurringSchedule="every-sunday")
        first = self.run_with(lambda s: [dance_base], profile="dance")
        self.assertTrue(first.ok)
        self.assertGreaterEqual(len(first.events), 4)
        no_recur = {**dance_base, "recurring": False, "recurringSchedule": None}
        second = self.run_with(lambda s: [no_recur], profile="dance",
                               when=NOW + timedelta(minutes=5))
        self.assertFalse(second.ok)

    def test_burlesque_bad_tba_and_cross_profile_fields_do_not_crash_pipeline(self):
        bad_tba = self.row(date=None, dateTBA=True, startTime=["20:00"])
        bad_styles = self.row(danceStyles=1)
        good_rows = [
            self.row(title="Show 1", startTime="19:00"),
            self.row(title="Show 2", startTime="20:00"),
            self.row(title="Show 3", startTime="21:00"),
        ]
        result = self.run_with(lambda s: good_rows + [bad_tba, bad_styles], profile="burlesque")
        self.assertTrue(result.ok)
        self.assertEqual(len(result.events), 3)
        self.assertEqual(result.sources[0]["quarantined"], 2)

    def test_dance_bad_tags_and_falsey_endpoints_quarantined_in_mixed_batch(self):
        dance_ok = lambda title, start="19:00": self.row(
            title=title, startTime=start, description="d", danceStyles=["contra"],
            eventType="social", level="all-levels", status="confirmed")
        batch = [
            dance_ok("Good 1", "18:00"),
            dance_ok("Good 2", "19:00"),
            dance_ok("Good 3", "20:00"),
            {**dance_ok("Bad tags", "21:00"), "tags": 1},
            {**dance_ok("Bad end", "22:00"), "endTime": {}},
        ]
        result = self.run_with(lambda s: batch, profile="dance")
        self.assertTrue(result.ok)
        self.assertEqual(len(result.events), 3)
        self.assertEqual(result.sources[0]["quarantined"], 2)

    def test_mid_batch_publish_error_rolls_back_previous_generation(self):
        self.run_with(lambda s: [self.row(title="Old")])
        before = self.snapshot()
        real_replace = os.replace
        swaps = [0]

        def fail_second_swap(src, dst):
            if swaps[0] == 1:
                swaps[0] += 1
                raise OSError("injected failure after first real swap")
            swaps[0] += 1
            return real_replace(src, dst)

        with mock.patch("rva_calendar_core.cache.os.replace", side_effect=fail_second_swap):
            with self.assertRaises(OSError):
                self.run_with(lambda s: [self.row(title="New")], force=True,
                              when=NOW + timedelta(minutes=5))
        self.assertGreaterEqual(swaps[0], 2)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual([p for p in (self.dir / "site" / "data").iterdir() if p.name.startswith(".rva-")], [])

        # Venues directory collision also rolls back cleanly without writing events.json or cache
        geocoder = Geocoder(lambda url, headers: [{"lat": "37.5", "lon": "-77.4"}], sleep=lambda _: None)
        self.data("venues.json").mkdir()
        with self.assertRaises(IsADirectoryError):
            self.run_with(lambda s: [self.row(title="New")], force=True, geocoder=geocoder,
                          when=NOW + timedelta(minutes=10))
        self.assertEqual(self.data("events.json").read_bytes(), before["events.json"])

    def test_source_cannot_claim_another_source(self):
        other = {"id": "b", "url": "https://b.test/"}
        result = self.run_with(
            lambda s: [self.row(source="b", sourceUrl="https://b.test/",
                                url="https://b.test/x")] if s["id"] == "a" else [],
            sources=[self.SOURCE, other])
        self.assertEqual((result.events, result.sources[0]["status"],
                          result.sources[0]["quarantined"]), ([], "failed", 1))

    def test_only_sources_skips_unselected_and_rejects_unknown(self):
        from rva_calendar_core import clear_cache
        other = {"id": "b", "url": "https://b.test/"}
        sources = [self.SOURCE, other]
        row_b = self.row(source="b", sourceUrl="https://b.test/", url="https://b.test/e",
                         title="B1", location="Studio B")
        initial = self.run_with(
            lambda s: [self.row(title="A1")] if s["id"] == "a" else [row_b],
            sources=sources)
        self.assertTrue(initial.ok)

        visited = []
        updated = run_pipeline(
            self.config(), sources,
            lambda s: visited.append(s["id"]) or [self.row(title="A2")],
            now_utc=NOW + timedelta(days=2), force=True, only_sources={"a"})
        self.assertTrue(updated.ok)
        self.assertEqual(visited, ["a"])
        self.assertEqual(sorted(e["title"] for e in updated.events), ["A2", "B1"])

        with self.assertRaises(ValueError):
            run_pipeline(self.config(), sources, lambda s: [], now_utc=NOW, only_sources={"nope"})
        clear_cache(self.config(), ["a"], known_sources=sources)
        cache_data = json.loads((self.dir / ".cache" / "scraper_cache.json").read_text())
        self.assertNotIn("a", cache_data)
        self.assertIn("b", cache_data)

    def test_only_sources_does_not_resurrect_authoritatively_emptied_source(self):
        other = {"id": "b", "url": "https://b.test/"}
        sources = [self.SOURCE, other]
        dance_extra = {
            "description": "Social", "danceStyles": ["salsa"], "eventType": "social",
            "level": "all-levels", "status": "confirmed",
        }
        for profile in ("figure-drawing", "burlesque", "dance"):
            with self.subTest(profile=profile):
                extra = dance_extra if profile == "dance" else {}
                row_a = self.row(title="A1", date="2027-02-01", **extra)
                row_b = self.row(source="b", sourceUrl="https://b.test/", url="https://b.test/e",
                                 title="B1", location="Studio B", date="2027-02-02", **extra)
                row_b2 = self.row(source="b", sourceUrl="https://b.test/", url="https://b.test/e2",
                                  title="B2", location="Studio B2", date="2027-02-03", **extra)
                with tempfile.TemporaryDirectory() as td:
                    cfg = self.config(profile=profile)
                    cfg = VerticalConfig(**{**cfg.__dict__, "root": Path(td)})
                    cfg.data_dir.mkdir(parents=True, exist_ok=True)
                    src_a = {**self.SOURCE, "bestEffort": True} if profile == "dance" else self.SOURCE
                    prof_sources = [src_a, other]
                    r1 = run_pipeline(
                        cfg, prof_sources,
                        lambda s: [row_a] if s["id"] == "a" else [row_b, row_b2],
                        now_utc=NOW, force=True,
                    )
                    self.assertTrue(r1.ok)
                    r2 = run_pipeline(
                        cfg, prof_sources,
                        lambda s: [] if s["id"] == "a" else [row_b, row_b2],
                        now_utc=NOW + timedelta(days=2), force=True, allow_regression=True,
                    )
                    self.assertTrue(r2.ok)
                    self.assertEqual(sorted(e["title"] for e in r2.events), ["B1", "B2"])
                    r3 = run_pipeline(
                        cfg, prof_sources,
                        lambda s: [row_b, {**row_b2, "title": "B3"}],
                        now_utc=NOW + timedelta(days=3), force=True, only_sources={"b"},
                    )
                    self.assertTrue(r3.ok)
                    self.assertEqual(sorted(e["title"] for e in r3.events), ["B1", "B3"])
                    a_health = next(s for s in r3.sources if s["id"] == "a")
                    self.assertEqual((a_health["status"], a_health["eventCount"]), ("empty", 0))

                    # Fallback age cap: source a fails with cached-fallback at day 10 (keeps error+quarantined),
                    # then targeted refresh of b at day 20 must expire a past the 14-day cap!
                    r4 = run_pipeline(
                        cfg, prof_sources,
                        lambda s: [row_a] if s["id"] == "a" else [row_b, row_b2],
                        now_utc=NOW + timedelta(days=4), force=True,
                    )
                    self.assertTrue(r4.ok)
                    r5 = run_pipeline(
                        cfg, prof_sources,
                        lambda s: (_ for _ in ()).throw(RuntimeError("down")) if s["id"] == "a" else [row_b, row_b2],
                        now_utc=NOW + timedelta(days=10), force=True,
                    )
                    self.assertTrue(r5.ok)
                    a_h5 = next(s for s in r5.sources if s["id"] == "a")
                    self.assertEqual(a_h5["status"], "cached-fallback")
                    self.assertIsNotNone(a_h5["error"])

                    r6 = run_pipeline(
                        cfg, prof_sources,
                        lambda s: [row_b, {**row_b2, "title": "B4"}],
                        now_utc=NOW + timedelta(days=12), force=True, only_sources={"b"},
                    )
                    self.assertTrue(r6.ok)
                    a_h6 = next(s for s in r6.sources if s["id"] == "a")
                    self.assertEqual((a_h6["status"], a_h6["error"]), ("cached-fallback", a_h5["error"]))

                    r7 = run_pipeline(
                        cfg, prof_sources,
                        lambda s: [row_b, {**row_b2, "title": "B5"}],
                        now_utc=NOW + timedelta(days=25), force=True, only_sources={"b"},
                    )
                    self.assertTrue(r7.ok)
                    a_h7 = next(s for s in r7.sources if s["id"] == "a")
                    if profile == "burlesque":
                        # Burlesque preserves untouched sources' prior published rows even when failed.
                        self.assertEqual((a_h7["status"], a_h7["eventCount"]), ("failed", 1))
                        self.assertEqual(sorted(e["title"] for e in r7.events), ["A1", "B1", "B5"])
                    else:
                        self.assertEqual((a_h7["status"], a_h7["eventCount"]), ("failed", 0))
                        self.assertEqual(sorted(e["title"] for e in r7.events), ["B1", "B5"])

    def test_dance_skipped_ok_snapshot_enforces_14_day_projection_cap(self):
        other = {"id": "b", "url": "https://b.test/"}
        sources = [self.SOURCE, other]
        dance_extra = {
            "description": "Social", "danceStyles": ["salsa"], "eventType": "social",
            "level": "all-levels", "status": "confirmed",
        }
        recurring_b = self.row(
            source="b", sourceUrl="https://b.test/", url="https://b.test/e",
            title="Weekly B", location="Studio B", date="2026-12-16",
            recurring=True, recurringSchedule="every-wednesday", **dance_extra,
        )
        row_a = self.row(title="A1", date="2027-01-20", **dance_extra)
        with tempfile.TemporaryDirectory() as td:
            cfg = VerticalConfig(**{**self.config(profile="dance").__dict__, "root": Path(td)})
            cfg.data_dir.mkdir(parents=True, exist_ok=True)
            r0 = run_pipeline(
                cfg, sources,
                lambda s: [row_a] if s["id"] == "a" else [recurring_b],
                now_utc=NOW, force=True,
            )
            self.assertTrue(r0.ok)

            # At day 3 (seed date 2026-12-16 already passed), skipped ok snapshot STILL projects weekly occurrences
            r3 = run_pipeline(
                cfg, sources,
                lambda s: [{**row_a, "title": "A3"}],
                now_utc=NOW + timedelta(days=3), force=True, only_sources={"a"},
            )
            self.assertTrue(r3.ok)
            b_dates_3 = [e["date"] for e in r3.events if e["source"] == "b"]
            self.assertIn("2026-12-23", b_dates_3)

            # At exactly 14 days, skipped ok snapshot of B is still fresh and seeds future projections
            r14 = run_pipeline(
                cfg, sources,
                lambda s: [{**row_a, "title": "A14"}],
                now_utc=NOW + timedelta(days=14), force=True, only_sources={"a"},
            )
            self.assertTrue(r14.ok)
            self.assertTrue(any(e["source"] == "b" for e in r14.events))

            # At 15 days, skipped ok snapshot of B exceeds the 14-day cap and must not project
            r15 = run_pipeline(
                cfg, sources,
                lambda s: [{**row_a, "title": "A15"}],
                now_utc=NOW + timedelta(days=15), force=True, only_sources={"a"},
                allow_regression=True,
            )
            self.assertTrue(r15.ok)
            self.assertFalse(any(e["source"] == "b" for e in r15.events))
            b_h15 = next(s for s in r15.sources if s["id"] == "b")
            self.assertEqual((b_h15["status"], b_h15["eventCount"]), ("failed", 0))

    @contextlib.contextmanager
    def quiet(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            yield

    def test_cli_validate_and_positional_ics(self):
        with self.quiet():
            self.check_cli()

    def check_cli(self):
        events = self.dir / "events.json"
        events.write_text(json.dumps({"lastUpdated": "2026-12-14T17:00:00Z",
                                      "events": [self.row()]}))
        self.assertEqual(main(["validate", str(events), "--profile", "figure-drawing"]), 0)
        self.assertEqual(main(["validate", str(events), "--require-array", "--profile", "dance"]),
                         1)
        out = self.dir / "out.ics"
        self.assertEqual(main(["ics", str(events), str(out)], config=self.config()), 0)
        self.assertIn(b"@rvafiguredrawing\r\n", out.read_bytes())
        self.assertEqual(main(["rss", str(events)]), 1)


class GeocodeTests(TempDirTest):
    def geocoder(self, answers):
        self.queries, self.slept = [], []

        def fetch(url, headers):
            from urllib.parse import parse_qs, urlsplit
            query = parse_qs(urlsplit(url).query)["q"][0]
            self.queries.append(query)
            answer = answers.get(query)
            if isinstance(answer, Exception):
                raise answer
            return [{"lat": answer[0], "lon": answer[1]}] if answer else []

        return Geocoder(fetch, sleep=self.slept.append)

    def test_richmond_fallback_rate_limit_and_unescape(self):
        geocoder = self.geocoder({"1 Tom & Jerry Way, Richmond, VA": ("37.5", "-77.4")})
        events = [{"address": "1 Tom &amp; Jerry  Way", "location": "A &#8217; B"}]
        venues = update_venues(events, self.dir / "venues.json", geocoder)
        entry = venues["1 Tom & Jerry Way"]
        self.assertEqual((entry["lat"], entry["lng"], entry["location"]), (37.5, -77.4, "A ’ B"))
        self.assertEqual(self.queries, ["1 Tom & Jerry Way", "1 Tom & Jerry Way, Richmond, VA"])
        self.assertEqual(self.slept, [1.1])

    def test_errors_are_skipped_and_known_coords_kept(self):
        path = self.dir / "venues.json"
        path.write_text(json.dumps({"z": {"lat": 1, "lng": 2}}))
        geocoder = self.geocoder({"b": OSError("down"), "a": ("1", "2")})
        with self.assertLogs("rva_calendar_core.geocode", "WARNING"):
            venues = update_venues([{"address": "b"}, {"address": "a"}, {"address": "z"}],
                                   path, geocoder)
        self.assertEqual(sorted(venues), ["a", "z"])
        self.assertEqual(list(json.loads(path.read_text())), ["a", "z"])
        self.assertNotIn("z", self.queries)

    def test_merge_never_overwrites_coords_with_none(self):
        merged = merge_venues({"1 Main Street": {"lat": 1, "lng": 2}},
                              {"1 Main St": {"lat": None, "lng": None},
                               "2 Main St": {"lat": None, "lng": None}})
        self.assertEqual(merged["1 main st"], {"lat": 1, "lng": 2})
        self.assertIn("2 main st", merged)


if __name__ == "__main__":
    unittest.main()
