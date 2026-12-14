"""Command line entry points, called by the vertical repos' bootstrap shims."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

from .cache import (
    atomic_write_json, atomic_write_text, load_uid_registry, read_json, save_uid_registry,
)
from .drivers import ClaudeBrowserDriver, PlaywrightJsDriver
from .geocode import Geocoder, update_venues
from .pipeline import VerticalConfig, merge_snapshots, render_outputs, run_pipeline
from .validate import build_source_allowed_domains, load_events_file, validate_events


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="rva-calendar")
    commands = parser.add_subparsers(dest="command", required=True)

    validate = commands.add_parser("validate", help="validate an events file")
    validate.add_argument("file")
    validate.add_argument("previous", nargs="?")
    validate.add_argument("--profile")
    validate.add_argument("--sources")
    for flag in ("--require-array", "--strict", "--allow-empty", "--allow-regression"):
        validate.add_argument(flag, action="store_true")

    for name, help_text in (("ics", "write ICS feeds"), ("rss", "write the RSS feed")):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("events", nargs="?")
        command.add_argument("output", nargs="?")
        command.add_argument("--uid-registry")

    geocode = commands.add_parser("geocode", help="update venues.json")
    geocode.add_argument("events", nargs="?")
    geocode.add_argument("venues", nargs="?")

    commands.add_parser("merge", help="rebuild events.json from dance source snapshots")

    run = commands.add_parser("run", help="scrape, merge and publish")
    run.add_argument("--force", action="store_true")
    run.add_argument("--allow-regression", action="store_true")
    return parser


def default_scraper(config: VerticalConfig):
    if config.profile == "dance":
        return PlaywrightJsDriver(
            Path(config.root) / "scripts" / "extractors",
            sources_path=config.sources_path).scrape
    timeout = 600 if config.profile == "burlesque" else 300
    return ClaudeBrowserDriver(default_timeout=timeout).scrape


def _sources(path: Path) -> list:
    sources = read_json(path)
    if not isinstance(sources, list):
        raise ValueError(f"{path} is not a JSON list of sources")
    return sources


def _validate(args, config) -> int:
    profile = args.profile or (config and config.profile)
    if not profile:
        raise ValueError("--profile is required")
    sources_path = Path(args.sources) if args.sources else (config and config.sources_path)
    domains = build_source_allowed_domains(_sources(sources_path)) if sources_path else None
    previous = load_events_file(args.previous) if args.previous else None
    if isinstance(previous, dict):
        previous = previous.get("events", [])
    result = validate_events(
        load_events_file(args.file, args.require_array), profile,
        source_allowed_domains=domains, previous_events=previous,
        allow_empty=args.allow_empty, allow_regression=args.allow_regression,
        strict=args.strict)
    for row in result.quarantined:
        event = row["event"]
        title = event.get("title") if isinstance(event, dict) else event
        print(f"QUARANTINED {title!r}: {'; '.join(row['errors'])}", file=sys.stderr)
    for error in result.errors:
        print(f"ERROR: {error}", file=sys.stderr)
    print(f"{'PASS' if result.ok else 'FAIL'}: {len(result.events)} valid, "
          f"{len(result.quarantined)} quarantined")
    return 0 if result.ok else 1


def _feeds(args, config) -> int:
    """``ics``/``rss``. With an output path, write only the master file there."""
    events = Path(args.events or config.data_dir / "events.json")
    data = read_json(events)
    if not isinstance(data, dict):
        raise ValueError(f"cannot read events from {events}")
    registry = load_uid_registry(args.uid_registry) if args.uid_registry else None
    outputs, updated = render_outputs(config, data, registry)
    if args.command == "rss":
        selected = {config.rss_file: outputs[config.rss_file]}
        master = config.rss_file
    else:
        selected = {name: text for name, text in outputs.items() if name != config.rss_file}
        master = next(f.file for f in config.feeds if f.slug is None)
    if args.output:
        atomic_write_text(args.output, selected[master])
    else:
        for name, text in selected.items():
            atomic_write_text(config.data_dir / name, text)
    if args.uid_registry:
        save_uid_registry(args.uid_registry, updated, datetime.now(timezone.utc))
    return 0


def _dispatch(args, config, scrape) -> int:
    if args.command == "validate":
        return _validate(args, config)
    if args.command == "geocode" and args.events and args.venues:
        update_venues(load_events_file(args.events)["events"], args.venues, Geocoder())
        return 0
    if config is None:
        raise ValueError(f"'{args.command}' needs a VerticalConfig: call main(config=...)")
    if args.command in ("ics", "rss"):
        return _feeds(args, config)
    if args.command == "geocode":
        events = load_events_file(args.events or config.data_dir / "events.json")
        update_venues(events["events"], args.venues or config.data_dir / "venues.json",
                      Geocoder())
        return 0
    sources = _sources(config.sources_path)
    if args.command == "merge":
        atomic_write_json(config.data_dir / "events.json", {
            "lastUpdated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "events": merge_snapshots(config, sources),
        })
        return 0
    result = run_pipeline(
        config, sources, scrape or default_scraper(config), geocoder=Geocoder(),
        force=args.force, allow_regression=args.allow_regression)
    for entry in result.sources:
        print(f"  {entry['id']}: {entry['status']} ({entry['eventCount']} events)")
    for error in result.errors:
        print(f"{'WARNING' if result.ok else 'ERROR'}: {error}", file=sys.stderr)
    return 0 if result.ok else 1


def main(argv: list | None = None, *, config: VerticalConfig | None = None, scrape=None) -> int:
    args = _parser().parse_args(argv)
    try:
        return _dispatch(args, config, scrape)
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
