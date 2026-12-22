#!/usr/bin/env python3
"""Stage events from flyer images in a folder (needs MLX_BASE_URL and MLX_MODEL)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from rva_calendar_core.ingest.flyer_ocr import HANDLE_RE, MlxClient, process_inbox  # noqa: E402
from rva_calendar_core.ingest.queue import InboxQueue, QueueError, printable  # noqa: E402
from scenes.registry import SCENE_IDS  # noqa: E402
from scripts.review_inbox import open_queue  # noqa: E402

FLYER_DIR = REPO_ROOT / "data" / "inbox" / "flyers"


def print_reports(reports: list) -> None:
    for report in reports:
        detail = report.get("error") or ", ".join(
            f"{result['status']} {result.get('title', '')}".strip()
            for result in report.get("results", []))
        print(printable(f"{report['file']}: {report['status']} {detail}".rstrip()))
        if report.get("warning"):
            print(printable(f"{report['file']}: {report['warning']}"))


def main(argv=None, queue: InboxQueue | None = None, client: MlxClient | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, default=FLYER_DIR)
    parser.add_argument("--scene", choices=SCENE_IDS, default="")
    parser.add_argument("--handle", default="", help="Instagram account the flyers came from")
    parser.add_argument("--dry-run", action="store_true", help="extract without writing anything")
    args = parser.parse_args(argv)
    handle = args.handle.lstrip("@")
    if handle and not HANDLE_RE.fullmatch(handle):
        parser.error("--handle is not an Instagram handle")
    try:
        client = client or MlxClient.from_env()
    except ValueError as exc:
        parser.error(str(exc))
    if client is None:
        parser.error("set MLX_BASE_URL and MLX_MODEL")

    try:
        reports = process_inbox(args.dir, queue or open_queue(), client, scene=args.scene,
                                handle=handle, dry_run=args.dry_run)
    except QueueError as exc:
        print(printable(f"error: {exc}"), file=sys.stderr)
        return 1
    print_reports(reports)
    return 1 if any(report["status"] in ("retry", "failed") for report in reports) else 0


if __name__ == "__main__":
    raise SystemExit(main())
