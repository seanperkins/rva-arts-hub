#!/usr/bin/env python3
"""Refresh the Hub's native scenes using structured feeds and Claude Browser."""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from rva_calendar_core.cache import ScraperCache, validate_source_id  # noqa: E402
from rva_calendar_core.drivers.claude_browser import ClaudeBrowserDriver  # noqa: E402
from rva_calendar_core.geocode import Geocoder  # noqa: E402
from rva_calendar_core.pipeline import clear_cache, run_pipeline  # noqa: E402
from scenes.registry import NATIVE_SCENE_IDS, make_native_config, native_prompt_template  # noqa: E402

SESSION_RE = re.compile(r"^rva-native-[a-zA-Z0-9_-]{1,52}$")
STRUCTURED_DRIVERS = ("tribe_events", "squarespace_json")


def _read_sources(path: Path) -> list[dict]:
    sources = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(sources, list):
        raise ValueError(f"{path} must contain a JSON array of sources")
    ids = set()
    for source in sources:
        sid = validate_source_id(source["id"])
        if sid in ids:
            raise ValueError(f"duplicate source ID: {sid}")
        ids.add(sid)
        if source["driver"] not in (*STRUCTURED_DRIVERS, "claude_browser"):
            raise ValueError(f"unknown driver for {sid}: {source['driver']!r}")
    return sources


def _close_browser_session(session_name: str) -> None:
    try:
        subprocess.run(
            ["agent-browser", "--session", session_name, "close"],
            env={**os.environ, "AGENT_BROWSER_SESSION": session_name},
            timeout=15, check=False, capture_output=True,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def _scrape_scene(slug, config, sources, selected, args, feed_driver, geocoder, session_name):
    browser_driver = ClaudeBrowserDriver(
        prompt_template=native_prompt_template(slug), session=session_name,
    )

    def scrape(source):
        driver = feed_driver if source["driver"] in STRUCTURED_DRIVERS else browser_driver
        return driver.scrape(source)

    options = {
        "only_sources": selected,
        "force": args.force,
        "allow_regression": args.allow_regression,
    }
    if args.dry_run:
        with TemporaryDirectory(prefix="rva-native-") as tmp:
            temp_config = make_native_config(slug, repo_root=Path(tmp))
            temp_config.root.mkdir(parents=True)
            shutil.copyfile(config.sources_path, temp_config.sources_path)
            if config.data_dir.is_dir():
                shutil.copytree(config.data_dir, temp_config.data_dir)
            result = run_pipeline(temp_config, sources, scrape, geocoder=None, **options)
    else:
        result = run_pipeline(config, sources, scrape, geocoder=geocoder, **options)
    for source in result.sources:
        detail = f" ({source['error']})" if source.get("error") else ""
        print(f"[{slug}/{source['id']}] {source['status']}: {source['eventCount']} events{detail}")
    for error in result.errors:
        print(f"[{slug}] {error}", file=sys.stderr)
    if result.ok:
        action = "Would write" if args.dry_run else "Wrote"
        print(f"[{slug}] {action} {len(result.events)} events")
    return result.ok


def _manage_cache(slug, config, sources, selected, args):
    if args.stats:
        ttls = {s["id"]: s.get("cacheTtlHours", config.default_cache_ttl_hours) for s in sources}
        cache = ScraperCache(config.cache_dir / "scraper_cache.json", ttls=ttls)
        stats = cache.get_stats()["sources"]
        if selected is not None:
            stats = {sid: info for sid, info in stats.items() if sid in selected}
        print(f"[{slug}] {len(stats)} cached sources")
        for sid, info in stats.items():
            state = "expired" if info["expired"] else "valid"
            print(f"  {sid}: {info['event_count']} events, {info['age_minutes']} min old ({state})")
    elif args.dry_run:
        print(f"[{slug}] Would clear scraper cache")
    else:
        clear_cache(config, selected, known_sources=sources)
        print(f"[{slug}] Cleared scraper cache")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scene", choices=("all", *NATIVE_SCENE_IDS), default="all")
    parser.add_argument("--sources", help="Comma-separated source IDs")
    parser.add_argument("--structured-only", action="store_true", help="Only scrape JSON feeds")
    parser.add_argument("--browser-session", help="Override the unique rva-native-* browser session")
    parser.add_argument("--force", action="store_true", help="Refresh without using cached results")
    parser.add_argument("--allow-regression", action="store_true", help="Allow active-event count drops")
    cache_action = parser.add_mutually_exclusive_group()
    cache_action.add_argument("--stats", action="store_true", help="Show scraper cache statistics")
    cache_action.add_argument("--clear-cache", action="store_true", help="Clear scraper cache entries")
    parser.add_argument("--dry-run", action="store_true", help="Run with temporary data and cache")
    args = parser.parse_args(argv)

    session_name = args.browser_session
    if session_name is None:
        session_name = f"rva-native-{os.getpid()}-{secrets.token_hex(4)}"
    elif not SESSION_RE.fullmatch(session_name):
        parser.error("--browser-session must be rva-native- followed by 1–52 letters, digits, underscores or hyphens")

    requested = None
    if args.sources is not None:
        requested = {sid.strip() for sid in args.sources.split(",") if sid.strip()}
        if not requested:
            parser.error("--sources requires at least one source ID")

    scenes = NATIVE_SCENE_IDS if args.scene == "all" else (args.scene,)
    configs = {}
    known_ids = set()
    failed = 0
    for slug in scenes:
        try:
            config = make_native_config(slug, repo_root=REPO_ROOT)
            sources = _read_sources(config.sources_path)
            configs[slug] = (config, sources)
            known_ids.update(source["id"] for source in sources)
        except Exception as exc:
            print(f"[{slug}] {exc}", file=sys.stderr)
            failed += 1
    if requested and (unknown := requested - known_ids):
        parser.error(f"unknown source ID(s): {', '.join(sorted(unknown))}")

    cache_only = args.stats or args.clear_cache
    geocoder = None
    feed_driver = None
    if not cache_only:
        from rva_calendar_core.drivers.feed_json import FeedJsonDriver

        feed_driver = FeedJsonDriver()
        if not args.dry_run:
            geocoder = Geocoder(
                cache_path=REPO_ROOT / ".cache" / "native" / "geocode.json",
                seed_venues_path=REPO_ROOT / "site" / "data" / "venues.json",
            )

    succeeded = 0
    try:
        for slug, (config, sources) in configs.items():
            selected = None
            if requested is not None or args.structured_only:
                selected = {
                    source["id"] for source in sources
                    if (requested is None or source["id"] in requested)
                    and (not args.structured_only or source["driver"] in STRUCTURED_DRIVERS)
                }
                if not selected:
                    continue
            try:
                if cache_only:
                    _manage_cache(slug, config, sources, selected, args)
                    succeeded += 1
                elif _scrape_scene(slug, config, sources, selected, args,
                                   feed_driver, geocoder, session_name):
                    succeeded += 1
                else:
                    failed += 1
            except Exception as exc:
                print(f"[{slug}] {exc}", file=sys.stderr)
                failed += 1
    finally:
        if not cache_only:
            _close_browser_session(session_name)
    return int(failed > 0 and succeeded == 0)


def _terminate(signum, _frame):
    # Unwind through the driver's cleanup for its separately grouped Claude child.
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, _terminate)
    sys.exit(main())
