#!/usr/bin/env python3
"""Stage events from newsletters: a folder of .eml files, or Fastmail over JMAP.

JMAP reads FASTMAIL_API_TOKEN (a read-only token is enough). Set MLX_BASE_URL
and MLX_MODEL to extract with a local model.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from rva_calendar_core.ingest.flyer_ocr import MlxClient  # noqa: E402
from rva_calendar_core.ingest.newsletter import (  # noqa: E402
    JmapClient, JmapError, ingest_messages, message_key, processed_keys, read_eml_dir,
)
from rva_calendar_core.ingest.queue import InboxQueue, printable  # noqa: E402
from scenes.registry import SCENE_IDS  # noqa: E402
from scripts.review_inbox import open_queue  # noqa: E402

STATE_PATH = REPO_ROOT / "data" / "inbox" / "newsletter_state.json"


def main(argv=None, queue: InboxQueue | None = None, state_path: Path = STATE_PATH) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--eml-dir", type=Path)
    source.add_argument("--jmap", action="store_true")
    parser.add_argument("--mailbox", default="", help="JMAP: only this folder")
    parser.add_argument("--to", default="", help="JMAP: only mail sent to this alias")
    parser.add_argument("--since-days", type=int, default=30)
    parser.add_argument("--scene", choices=SCENE_IDS, default="")
    parser.add_argument("--no-llm", action="store_true", help="deterministic parser only")
    parser.add_argument("--dry-run", action="store_true", help="report without writing anything")
    args = parser.parse_args(argv)
    if args.jmap and not (args.mailbox or args.to):
        parser.error("--jmap needs --mailbox or --to")
    queue = queue or open_queue()
    try:
        client = None if args.no_llm else MlxClient.from_env()
    except ValueError as exc:
        parser.error(str(exc))

    errors = []
    try:
        if args.jmap:
            seen = processed_keys(state_path)
            messages = JmapClient(os.environ.get("FASTMAIL_API_TOKEN", "")).messages(
                queue.now(), mailbox=args.mailbox, to=args.to, since_days=args.since_days,
                skip=lambda message_id: message_key(message_id) in seen)
        else:
            messages, errors = read_eml_dir(args.eml_dir, queue.now())
    except (JmapError, OSError) as exc:
        print(printable(f"error: {exc}"), file=sys.stderr)
        return 1
    for error in errors:
        print(printable(f"error: {error}"), file=sys.stderr)

    reports = ingest_messages(messages, queue, state_path=state_path, scene=args.scene,
                              client=client, dry_run=args.dry_run)
    for report in reports:
        if report["error"]:
            print(printable(f"{report['subject']}: model failed, will retry: {report['error']}"),
                  file=sys.stderr)
        if report.get("warning"):
            print(printable(f"{report['subject']}: {report['warning']}"), file=sys.stderr)
        for result in report["results"]:
            line = f"{report['subject']}: {result['status']} {result.get('title', '')}"
            print(printable(f"{line} {result.get('reason', '')}".rstrip()))
    print(f"{len(reports)} new message(s) of {len(messages)}")
    return 1 if errors or any(report["error"] for report in reports) else 0


if __name__ == "__main__":
    raise SystemExit(main())
