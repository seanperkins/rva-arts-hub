#!/usr/bin/env python3
"""Stage events found behind the public bio-link hubs in the watchlist."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from rva_calendar_core.drivers.base import ScrapeError  # noqa: E402
from rva_calendar_core.drivers.biolink import BioLinkDriver  # noqa: E402
from rva_calendar_core.ingest.queue import InboxQueue, QueueError, printable  # noqa: E402
from scripts.review_inbox import open_queue  # noqa: E402

WATCHLIST = REPO_ROOT / "data" / "biolink_watchlist.json"


def main(argv=None, queue: InboxQueue | None = None, driver: BioLinkDriver | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--watchlist", type=Path, default=WATCHLIST)
    parser.add_argument("--only", help="run one watchlist entry id")
    parser.add_argument("--scene", help="override the entry's scene")
    parser.add_argument("--dry-run", action="store_true", help="report without writing the queue")
    args = parser.parse_args(argv)
    queue = queue or open_queue()
    driver = driver or BioLinkDriver()

    entries = json.loads(args.watchlist.read_text(encoding="utf-8"))["entries"]
    if args.only:
        entries = [entry for entry in entries if entry["id"] == args.only]
        if not entries:
            parser.error(f"no watchlist entry {args.only!r}")
    failures = attempted = unstored = 0
    for entry in entries:
        if not entry.get("hubUrl"):
            continue
        attempted += 1
        if args.scene:
            entry = {**entry, "scene": args.scene}
        try:
            candidates, errors = driver.scrape(entry)
        except (ScrapeError, ValueError, OverflowError) as exc:
            print(printable(f"{entry['id']}: {exc}"), file=sys.stderr)
            failures += 1
            continue
        for error in errors:
            print(printable(f"{entry['id']}: {error}"), file=sys.stderr)
        for candidate in candidates:
            try:
                result = queue.stage(
                    candidate, source_type="biolink", source_ref=entry["hubUrl"],
                    source_url=entry["hubUrl"], dry_run=args.dry_run)
            except QueueError:
                raise
            except (ValueError, OverflowError) as exc:
                print(printable(f"{entry['id']}: not queued: {exc}"), file=sys.stderr)
                unstored += 1
                continue
            print(printable(f"{entry['id']}: {result['status']} {candidate.get('title')}"))
    return 1 if unstored or (attempted and failures == attempted) else 0


if __name__ == "__main__":
    raise SystemExit(main())
