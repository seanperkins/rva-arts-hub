#!/usr/bin/env python3
"""Review staged events: list, approve into manual-events.json, or reject."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from rva_calendar_core.ingest.queue import InboxQueue, QueueError  # noqa: E402
from rva_calendar_core.schema import PROFILES  # noqa: E402
from scenes.registry import NATIVE_PROFILES, SITE_URL  # noqa: E402


def open_queue(root: Path = REPO_ROOT) -> InboxQueue:
    return InboxQueue(root, profiles={**PROFILES, **NATIVE_PROFILES}, site_url=SITE_URL)


def describe(entry: dict) -> str:
    event = entry["event"]
    when = " ".join(filter(None, (event.get("date") or "date?", event.get("startTime"))))
    until = " ".join(filter(None, (event.get("endDate"), event.get("endTime"))))
    if until:
        when = f"{when} to {until}"
    lines = [
        f"{entry['id']}  {entry['confidence']:.2f}  [{event.get('scene') or 'scene?'}] "
        f"{when}  {event.get('title')}",
        f"    at {event.get('location') or '?'} | {event.get('address') or '?'}",
        f"    from {entry['sourceType']}: {entry['sourceRef']}",
    ]
    if event.get("url"):
        lines.append(f"    url {event['url']}")
    cost = " ".join(str(part) for part in (event.get("cost"), event.get("costValue"))
                    if part not in (None, ""))
    if cost:
        lines.append(f"    cost {cost}")
    if event.get("description"):
        lines.append(f"    description: {event['description']}")
    lines.extend(f"    ! {issue}" for issue in entry["issues"])
    lines.extend(f"    ? {warning}" for warning in entry["warnings"])
    return "\n".join(_printable(line) for line in lines)


def _printable(text: str) -> str:
    """Drop terminal escapes and direction overrides from untrusted text."""
    return "".join(char for char in text if char.isprintable())


def _parse_overrides(pairs: list) -> dict:
    overrides = {}
    for pair in pairs:
        name, separator, value = pair.partition("=")
        if not separator:
            raise QueueError(f"--set needs field=value, got {pair!r}")
        overrides[name] = value
    return overrides


def main(argv=None, queue: InboxQueue | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="show pending events")
    approve = commands.add_parser("approve", help="publish into scenes/manual-events.json")
    approve.add_argument("ids", nargs="*")
    approve.add_argument("--all-high", action="store_true",
                         help="approve high-confidence entries with no issues or warnings")
    approve.add_argument("--set", action="append", default=[], metavar="FIELD=VALUE",
                         help="correct a field before approving (one id only)")
    reject = commands.add_parser("reject", help="discard and never re-queue")
    reject.add_argument("ids", nargs="+")
    args = parser.parse_args(argv)
    queue = queue or open_queue()

    failed = False
    try:
        if args.command == "list":
            entries = queue.entries()
            print("\n".join(describe(entry) for entry in entries) or "Queue is empty.")
        elif args.command == "reject":
            for entry_id in args.ids:
                print(f"rejected {queue.reject(entry_id)['event']['title']}")
        else:
            overrides = _parse_overrides(args.set)
            if args.all_high == bool(args.ids) or (overrides and len(args.ids) != 1):
                raise QueueError("give ids or --all-high; --set needs exactly one id")
            if args.all_high:
                rows, refusals = queue.approve_all_high()
                for refusal in refusals:
                    print(f"skipped {refusal}", file=sys.stderr)
            else:
                rows = [queue.approve(entry_id, overrides) for entry_id in args.ids]
            for row in rows:
                print(f"approved {row['date']} {row['title']}")
            if rows:
                print("Commit and push scenes/manual-events.json to publish.")
    except QueueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
