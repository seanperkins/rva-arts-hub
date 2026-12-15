"""Offline integration tests for native scene configuration, scraping and publishing."""

import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, call, patch
from urllib.parse import urlsplit

from rva_calendar_core.cache import atomic_write_json, read_json
from rva_calendar_core.drivers import ScrapeError
from rva_calendar_core.drivers.feed_json import FeedJsonDriver
from rva_calendar_core.lock import LockHeldError, PipelineLock
from rva_calendar_core.pipeline import run_pipeline
from rva_calendar_core.schema import extract_host, is_safe_http_url
from rva_calendar_core.validate import build_source_allowed_domains
from scenes.registry import NATIVE_PROFILES, NATIVE_SCENE_IDS, SCENE_IDS, make_native_config
from scripts import aggregate, scrape_native, update_native

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 15, tzinfo=timezone.utc)
NATIVE_SCENES = ("film", "comedy", "makers", "drag-circus", "lit")
BROWSER_SESSION = "rva-native-worker_1"


def committed_sources():
    return {
        slug: scrape_native._read_sources(make_native_config(slug).sources_path)
        for slug in NATIVE_SCENES
    }


def source(sid, driver="claude_browser"):
    return {"id": sid, "driver": driver, "url": f"https://calendar.example/{sid}"}


def event(src):
    return {
        "source": src["id"], "sourceUrl": src["url"], "title": f"Show {src['id']}",
        "date": "2026-12-20", "startTime": "19:00", "location": f"Venue {src['id']}",
        "address": "200 W Marshall St, Richmond, VA",
    }


def pinned_pipeline(*args, **kwargs):
    return run_pipeline(*args, now_utc=NOW, **kwargs)


class NativeConfigTests(unittest.TestCase):
    def test_scene_registry_and_source_schema(self):
        self.assertEqual(NATIVE_SCENE_IDS, NATIVE_SCENES)
        self.assertEqual(SCENE_IDS, ("burlesque", "dance", "figure-drawing", *NATIVE_SCENES))
        for slug, sources in committed_sources().items():
            with self.subTest(scene=slug):
                config = make_native_config(slug)
                self.assertIs(config.profile, NATIVE_PROFILES[slug])
                self.assertEqual(config.profile.name, slug)
                self.assertTrue(config.profile.allow_empty_url and config.profile.allow_empty)
                self.assertEqual(config.profile.statuses, {"confirmed", "tentative", "cancelled"})
                self.assertEqual(config.data_dir, ROOT / "scenes" / slug / "data")
                self.assertEqual(config.cache_dir, ROOT / ".cache" / "native" / slug)
                self.assertEqual(config.merge_mode, "replace")
                self.assertEqual(config.default_cache_ttl_hours, 36)
                self.assertFalse(config.write_feeds)
                self.assertTrue(sources)
            for row in sources:
                with self.subTest(scene=slug, source=row["id"]):
                    self.assertEqual(row["cacheTtlHours"], 36)
                    self.assertTrue(is_safe_http_url(row["url"]))
                    self.assertEqual(urlsplit(row["url"]).scheme, "https")
                    for field in ("location", "address"):
                        self.assertIsInstance(row[field], str)
                        self.assertTrue(row[field].strip())
                    for field in ("defaultTags", "includeKeywords", "excludeKeywords", "allowedDomains"):
                        values = row.get(field, [])
                        self.assertIsInstance(values, list)
                        self.assertTrue(all(isinstance(v, str) and v.strip() for v in values))
                    allowed = row.get("allowedDomains", [])
                    for domain in allowed:
                        self.assertRegex(domain, r"^(?:[a-z0-9-]+\.)+[a-z0-9-]+$")
                    host = extract_host(row["url"])
                    self.assertEqual(build_source_allowed_domains([row])[row["id"]], {host, *allowed})
                    if row["driver"] in scrape_native.STRUCTURED_DRIVERS:
                        feed = row["feedUrl"]
                        self.assertTrue(is_safe_http_url(feed))
                        self.assertEqual(urlsplit(feed).scheme, "https")
                        self.assertEqual(extract_host(feed), host)

    def shared_venue(self, host, precedence):
        by_scene = {}
        for slug, sources in committed_sources().items():
            for row in sources:
                if host in (extract_host(row["url"]), extract_host(row.get("feedUrl"))):
                    self.assertNotIn(slug, by_scene)
                    by_scene[slug] = row
        self.assertEqual(set(by_scene), set(precedence))
        self.assertEqual(len({row["feedUrl"] for row in by_scene.values()}), 1)
        higher_priority = set()
        for slug in precedence:
            row = by_scene[slug]
            include = {word.casefold() for word in row["includeKeywords"]}
            exclude = {word.casefold() for word in row.get("excludeKeywords", [])}
            self.assertTrue(include)
            self.assertTrue(higher_priority <= exclude, (slug, higher_priority - exclude))
            self.assertTrue(include - exclude, slug)
            higher_priority.update(include)
        return by_scene

    def test_gallery5_precedence_and_cinema_variety_routing(self):
        sources = self.shared_venue(
            "gallery5arts.org", ("film", "comedy", "drag-circus", "lit", "makers"))
        payload = {"upcoming": [{"title": "Cinema Variety", "startDate": 1797796800000}]}
        with patch.object(FeedJsonDriver, "_payload", return_value=payload):
            driver = FeedJsonDriver()
            routed = {slug: [row["title"] for row in driver.scrape(source)]
                      for slug, source in sources.items()}
        self.assertEqual({slug: rows for slug, rows in routed.items() if rows},
                         {"film": ["Cinema Variety"]})

    def test_poe_museum_precedence(self):
        self.shared_venue("poemuseum.org", ("lit", "makers"))

    def test_committed_manual_events_validate_strictly(self):
        path = ROOT / "scenes" / "manual-events.json"
        rows = json.loads(path.read_text(encoding="utf-8"))["events"]
        self.assertIsInstance(rows, list)
        for row in rows:
            with self.subTest(row=row):
                self.assertIn(row["scene"], SCENE_IDS)
                if "neighborhood" in row:
                    self.assertIn(row["neighborhood"], aggregate.NEIGHBORHOOD_IDS)
                if "lat" in row or "lng" in row:
                    self.assertIn(type(row["lat"]), (int, float))
                    self.assertIn(type(row["lng"]), (int, float))
                    self.assertTrue(37.25 <= row["lat"] <= 37.80)
                    self.assertTrue(-77.75 <= row["lng"] <= -77.15)
                if row.get("url"):
                    self.assertTrue(is_safe_http_url(row["url"]))
                if "sourceUrl" in row:
                    self.assertTrue(is_safe_http_url(row["sourceUrl"]))
                # Validate historical rows at their event date so expiry cannot mask a bad row.
                day = datetime.fromisoformat(row["date"]).replace(tzinfo=timezone.utc)
                with tempfile.TemporaryDirectory() as tmp:
                    fixture = Path(tmp) / path.name
                    atomic_write_json(fixture, {"events": [row]})
                    events = aggregate.ingest_manual_events(fixture, {}, day)
                self.assertEqual(len(events.get(row["scene"], [])), 1)


class NativeScrapeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(scrape_native, "REPO_ROOT", self.root))
        self.close = self.enterContext(patch.object(scrape_native, "_close_browser_session"))
        self.stderr = self.enterContext(redirect_stderr(io.StringIO()))
        self.enterContext(redirect_stdout(io.StringIO()))
        for slug in NATIVE_SCENES:
            self.write_sources(slug, [source(f"{slug}-browser")])

    def write_sources(self, slug, sources):
        config = make_native_config(slug, self.root)
        atomic_write_json(config.sources_path, sources)
        return config

    def run_cli(self, *args):
        return scrape_native.main(["--browser-session", BROWSER_SESSION, *args])

    def test_browser_session_cli_rejects_invalid_names_and_accepts_isolated_name(self):
        for name in ("default", "rva-native", "unrelated", "rva-native-a/b", "rva-native-" + "x" * 53):
            with self.subTest(name=name), self.assertRaises(SystemExit) as failure:
                scrape_native.main(["--browser-session", name])
            self.assertEqual(failure.exception.code, 2)
        self.close.assert_not_called()
        with patch.object(scrape_native, "_scrape_scene", return_value=True) as scrape:
            self.assertEqual(self.run_cli("--scene", "film", "--dry-run"), 0)
        self.assertEqual(scrape.call_args.args[-1], BROWSER_SESSION)
        self.close.assert_called_once_with(BROWSER_SESSION)


    def test_dry_run_uses_temporary_pipeline_without_touching_data_or_cache(self):
        structured = source("film-feed", "squarespace_json")
        config = self.write_sources("film", [structured])
        atomic_write_json(config.data_dir / "events.json", {"events": [event(structured)]})
        atomic_write_json(config.cache_dir / "sentinel.json", {"keep": True})

        def snapshot():
            return {path.relative_to(self.root): path.read_bytes()
                    for path in self.root.rglob("*") if path.is_file()}

        before = snapshot()
        with (
            patch.object(FeedJsonDriver, "scrape", return_value=[event(structured)]) as scrape,
            patch.object(scrape_native, "Geocoder") as geocoder,
            patch.object(scrape_native, "run_pipeline", side_effect=pinned_pipeline) as pipeline,
        ):
            self.assertEqual(self.run_cli("--scene", "film", "--dry-run", "--force"), 0)
        scrape.assert_called_once_with(structured)
        geocoder.assert_not_called()
        self.assertIsNone(pipeline.call_args.kwargs["geocoder"])
        self.assertFalse(pipeline.call_args.args[0].root.is_relative_to(self.root))
        self.assertEqual(snapshot(), before)
        self.close.assert_called_once_with(BROWSER_SESSION)

    def test_structured_only_preserves_browser_events_health_and_skips_browser_only_scenes(self):
        structured = source("film-feed", "squarespace_json")
        browser_ok, browser_fallback = source("browser-ok"), source("browser-fallback")
        sources = [structured, browser_ok, browser_fallback]
        config = self.write_sources("film", sources)
        self.assertTrue(run_pipeline(config, sources, lambda src: [event(src)], now_utc=NOW).ok)

        def failing_browser(src):
            if src == browser_fallback:
                raise ScrapeError("offline")
            return [event(src)]

        self.assertTrue(run_pipeline(config, sources, failing_browser, force=True, now_utc=NOW).ok)
        health = config.data_dir / "health.json"
        saved_events = read_json(config.data_dir / "events.json")
        saved_health = health.read_bytes()
        self.assertEqual({s["id"]: s["status"] for s in read_json(health)["sources"]},
                         {"film-feed": "ok", "browser-ok": "ok", "browser-fallback": "cached-fallback"})

        with (
            patch.object(FeedJsonDriver, "scrape", return_value=[event(structured)]) as scrape,
            patch.object(scrape_native.ClaudeBrowserDriver, "scrape") as browser,
            patch.object(scrape_native, "Geocoder") as geocoder,
            patch.object(scrape_native, "run_pipeline", side_effect=pinned_pipeline) as pipeline,
        ):
            geocoder.return_value.geocode.return_value = None
            self.assertEqual(self.run_cli("--scene", "all", "--structured-only", "--force"),
                             0, self.stderr.getvalue())
        pipeline.assert_called_once()
        self.assertEqual(pipeline.call_args.kwargs["only_sources"], {"film-feed"})
        scrape.assert_called_once_with(structured)
        browser.assert_not_called()
        self.assertEqual(read_json(config.data_dir / "events.json"), saved_events)
        self.assertEqual(health.read_bytes(), saved_health)
        self.close.assert_called_once_with(BROWSER_SESSION)

    def test_source_selection_resolves_across_scenes(self):
        with patch.object(scrape_native, "_scrape_scene", return_value=True) as scrape:
            with self.assertRaises(SystemExit) as failure:
                self.run_cli("--scene", "all", "--sources", "film-browser,unknown")
            self.assertEqual(failure.exception.code, 2)
            self.assertIn("unknown source ID(s): unknown", self.stderr.getvalue())
            scrape.assert_not_called()
            self.assertEqual(self.run_cli("--scene", "all", "--sources", "film-browser,lit-browser",
                                          "--dry-run"), 0)
        self.assertEqual([(c.args[0], c.args[3]) for c in scrape.call_args_list],
                         [("film", {"film-browser"}), ("lit", {"lit-browser"})])

    def test_unexpected_scene_crash_does_not_stop_later_scenes_and_closes_session(self):
        def crash_first(slug, *_args):
            if slug == "film":
                raise RuntimeError("fixture crash")
            return True

        with patch.object(scrape_native, "_scrape_scene", side_effect=crash_first) as scrape:
            self.assertEqual(self.run_cli("--scene", "all", "--dry-run"), 0)
        self.assertEqual([c.args[0] for c in scrape.call_args_list], list(NATIVE_SCENES))
        self.assertIn("[film] fixture crash", self.stderr.getvalue())
        self.close.assert_called_once_with(BROWSER_SESSION)
        self.close.reset_mock()
        with patch.object(scrape_native, "_scrape_scene", side_effect=RuntimeError("failed")):
            self.assertEqual(self.run_cli("--scene", "all", "--dry-run"), 1)
        self.close.assert_called_once_with(BROWSER_SESSION)

class NativeUpdateTests(unittest.TestCase):
    DATA = Path("scenes/film/data/events.json")

    def setUp(self):
        workspace = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root, self.remote = workspace / "local", workspace / "remote.git"
        self.git("init", "--bare", "--initial-branch=main", str(self.remote), cwd=workspace)
        self.git("clone", str(self.remote), str(self.root), cwd=workspace)
        self.configure_git(self.root)
        (self.root / ".gitignore").write_text(".cache/\n", encoding="utf-8")
        (self.root / "README.md").write_text("fixture\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "Initial fixture")
        self.git("push", "-q", "origin", "main")
        self.initial_sha = self.git("rev-parse", "HEAD")
        self.active_session = self.root / ".cache/native/active-session.json"
        self.enterContext(patch.object(update_native, "REPO_ROOT", self.root))
        self.close = self.enterContext(patch.object(update_native, "_close_browser_session"))
        self.stderr = self.enterContext(redirect_stderr(io.StringIO()))

    def git(self, *args, cwd=None):
        return subprocess.run(
            ["git", *args], cwd=cwd or self.root, check=True, capture_output=True, text=True,
        ).stdout.strip()

    def configure_git(self, root):
        self.git("config", "user.name", "Fixture", cwd=root)
        self.git("config", "user.email", "fixture@example.org", cwd=root)
        self.git("config", "commit.gpgsign", "false", cwd=root)
        self.git("config", "core.hooksPath", str(root / ".git" / "no-hooks"), cwd=root)

    def main(self, scrape):
        cwd = Path.cwd()
        try:
            with patch.object(update_native, "_run_scraper", side_effect=scrape):
                return update_native.main()
        finally:
            os.chdir(cwd)

    def emit(self, title="Fresh", *, root=None):
        atomic_write_json((root or self.root) / self.DATA, {"events": [{"title": title}]})

    def assert_clean(self):
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(self.git("rev-parse", "HEAD"),
                         self.git("rev-parse", "refs/heads/main", cwd=self.remote))

    def test_clean_publish_then_no_op_to_bare_remote(self):
        self.assertEqual(self.main(lambda _: self.emit()), 0)
        published = self.git("rev-parse", "HEAD")
        self.assertNotEqual(published, self.initial_sha)
        self.assertTrue(self.git("log", "-1", "--format=%s").startswith("Update native scene data "))
        self.assertEqual(self.git("diff", "--name-only", self.initial_sha), str(self.DATA))
        self.assertEqual(json.loads(self.git("show", f"main:{self.DATA}", cwd=self.remote)),
                         {"events": [{"title": "Fresh"}]})
        self.assert_clean()
        self.assertEqual(self.main(lambda _: self.emit()), 0)
        self.assertEqual(self.git("rev-parse", "HEAD"), published)
        self.assert_clean()
        self.assertFalse(self.active_session.exists())

    def test_interrupted_native_commit_and_dirty_files_are_discarded_before_scrape(self):
        self.emit("abandoned commit")
        self.git("add", str(self.DATA))
        self.git("commit", "-qm", "Update native scene data interrupted")
        self.emit("abandoned working edit")
        extra = self.root / self.DATA.with_name("venues.json")
        atomic_write_json(extra, {})
        stale_stage = self.active_session.parent / "stage-old"
        stale_stage.mkdir(parents=True)
        (stale_stage / "file").touch()

        def after_recovery(_session):
            self.assertEqual(self.git("rev-parse", "HEAD"), self.initial_sha)
            self.assertFalse((self.root / self.DATA).exists())
            self.assertFalse(extra.exists())
            self.assertFalse(stale_stage.exists())
            self.emit()

        with patch.object(update_native.shutil, "rmtree", wraps=shutil.rmtree) as remove:
            self.assertEqual(self.main(after_recovery), 0)
        self.assertIn(call(stale_stage), remove.call_args_list)
        self.assert_clean()
        self.assertEqual(self.git("rev-list", "--count", f"{self.initial_sha}..HEAD"), "1")

    def test_refuses_dirty_non_data_path_without_clobbering_it(self):
        unexpected = self.root / "README.md"
        unexpected.write_text("manual edit\n", encoding="utf-8")
        scrape = Mock()
        self.assertEqual(self.main(scrape), 1)
        scrape.assert_not_called()
        self.assertIn("unexpected checkout path: 'README.md'", self.stderr.getvalue())
        self.assertEqual(unexpected.read_text(encoding="utf-8"), "manual edit\n")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.initial_sha)

    def test_rejects_symlinked_generated_file_and_rolls_back(self):
        target = self.root.parent / "outside.json"
        target.write_text("outside\n", encoding="utf-8")
        path = self.root / self.DATA

        def create_symlink(_session):
            path.parent.mkdir(parents=True)
            path.symlink_to(target)

        self.assertEqual(self.main(create_symlink), 1)
        self.assertIn(f"expected a regular generated file: {self.DATA}", self.stderr.getvalue())
        self.assertEqual(target.read_text(encoding="utf-8"), "outside\n")
        self.assertFalse(path.is_symlink())
        self.assert_clean()
        self.assertEqual(self.git("rev-parse", "HEAD"), self.initial_sha)

    def test_concurrent_upstream_native_edit_aborts_without_overwriting_remote(self):
        other = self.root.parent / "other"
        self.git("clone", str(self.remote), str(other))
        self.configure_git(other)

        def concurrent_change(_session):
            self.emit("local")
            self.emit("upstream", root=other)
            self.git("add", str(self.DATA), cwd=other)
            self.git("commit", "-qm", "Publish upstream native data", cwd=other)
            self.git("push", "-q", "origin", "main", cwd=other)

        self.assertEqual(self.main(concurrent_change), 1)
        self.assertIn("origin/main changed native data during the scrape", self.stderr.getvalue())
        self.assert_clean()
        self.assertEqual(read_json(self.root / self.DATA), {"events": [{"title": "upstream"}]})
        self.assertEqual(self.git("log", "-1", "--format=%s"), "Publish upstream native data")

    def test_unique_sessions_reap_valid_prior_session_and_tolerate_malformed_records(self):
        prior = "rva-native-prior-owner"
        atomic_write_json(self.active_session, {"session": prior})
        sessions = []

        def capture_session(session):
            self.assertRegex(session, rf"^rva-native-{os.getpid()}-[0-9a-f]{{8}}$")
            self.assertEqual(read_json(self.active_session)["session"], session)
            sessions.append(session)

        self.assertEqual(self.main(capture_session), 0)
        self.assertFalse(self.active_session.exists())
        self.active_session.write_text("{bad", encoding="utf-8")
        self.assertEqual(self.main(capture_session), 0)
        self.assertFalse(self.active_session.exists())
        self.assertNotEqual(*sessions)
        self.assertEqual(self.close.call_args_list, [call(prior), *(call(s) for s in sessions)])
        self.assert_clean()

    def test_expired_owner_leaves_successor_checkout_and_browser_session_alone(self):
        lock_path = self.root / ".cache/native-update.lock"
        successor = PipelineLock(lock_path, stale_seconds=10, clock=lambda: 20)
        self.addCleanup(successor.release)
        successor_session = "rva-native-successor"
        old_owner_sessions = []

        def take_over(session):
            old_owner_sessions.append(session)
            successor.acquire()
            successor.run_fenced(lambda: update_native._prepare_session(
                self.active_session, successor_session))
            self.emit("successor")

        with (
            PipelineLock(lock_path, stale_seconds=10, clock=lambda: 0) as old,
            patch.object(update_native, "_run_scraper", side_effect=take_over),
            patch.object(update_native, "_rollback") as rollback,
            patch.object(update_native, "_stage_and_publish") as publish,
        ):
            with self.assertRaises(LockHeldError):
                update_native._update(old)
        rollback.assert_not_called()
        publish.assert_not_called()
        old_session, = old_owner_sessions
        self.assertNotEqual(old_session, successor_session)
        self.assertEqual(self.close.call_args_list, [call(old_session), call(old_session)])
        self.assertEqual(read_json(self.root / self.DATA), {"events": [{"title": "successor"}]})
        self.assertEqual(read_json(self.active_session)["session"], successor_session)
        successor.run_fenced(lambda: self.assertTrue(lock_path.is_dir()))


class NativeTimeoutTests(unittest.TestCase):
    def test_timeout_signals_only_the_spawned_process_group(self):
        proc = Mock(pid=12345)
        proc.wait.side_effect = [
            subprocess.TimeoutExpired("scraper", update_native.SCRAPE_TIMEOUT_SECONDS),
            subprocess.TimeoutExpired("scraper", 20),
            -signal.SIGKILL,
        ]
        with (
            patch.object(update_native.subprocess, "Popen", return_value=proc) as spawn,
            patch.object(update_native.os, "getpgid", side_effect=lambda pid: pid or 4321),
            patch.object(update_native.os, "killpg") as kill,
        ):
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                update_native._run_scraper(BROWSER_SESSION)
        self.assertTrue(spawn.call_args.kwargs["start_new_session"])
        self.assertEqual(spawn.call_args.args[0], [
            sys.executable, str(ROOT / "scripts/scrape_native.py"),
            "--scene", "all", "--browser-session", BROWSER_SESSION,
        ])
        self.assertEqual(kill.call_args_list,
                         [call(proc.pid, signal.SIGTERM), call(proc.pid, signal.SIGKILL)])

    def test_refuses_zero_or_parent_group(self):
        for pgid in (0, 4321):
            with (
                self.subTest(pgid=pgid),
                patch.object(update_native.os, "getpgid", return_value=pgid),
                patch.object(update_native.os, "killpg") as kill,
            ):
                with self.assertRaisesRegex(RuntimeError, "refusing to signal"):
                    update_native._terminate_scraper(Mock(pid=4321))
                kill.assert_not_called()
