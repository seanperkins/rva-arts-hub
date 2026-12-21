#!/usr/bin/env python3
"""Receive flyer images from an iOS Shortcut and feed them to the review queue.

    POST /v1/flyer   Authorization: Bearer $FLYER_INBOX_TOKEN
    GET  /healthz

Binds 127.0.0.1 by default; expose it over the tailnet with ``tailscale serve``.
"""

from __future__ import annotations

import argparse
import email.parser
import email.policy
import hmac
import json
import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from rva_calendar_core.ingest.flyer_ocr import (  # noqa: E402
    MAX_IMAGE_BYTES, ExtractionError, MlxClient, process_inbox, store_upload,
)
from scenes.registry import SCENE_IDS  # noqa: E402
from scripts.ingest_flyers import FLYER_DIR, print_reports  # noqa: E402
from scripts.review_inbox import open_queue  # noqa: E402

MAX_BODY_BYTES = MAX_IMAGE_BYTES + 64 * 1024
MIN_TOKEN_CHARS = 16
RETRY_SECONDS = 300
_HANDLE_RE = re.compile(r"[A-Za-z0-9._]{1,30}")


def check_token(token: str) -> str:
    if len(token) < MIN_TOKEN_CHARS or token.startswith("REPLACE"):
        raise ValueError(f"FLYER_INBOX_TOKEN must be a secret of {MIN_TOKEN_CHARS}+ characters")
    return token


def authorized(header: str, token: str) -> bool:
    return hmac.compare_digest(header.encode("utf-8"), f"Bearer {token}".encode("utf-8"))


def _image_from(content_type: str, body: bytes) -> bytes:
    if not content_type.lower().startswith("multipart/"):
        return body
    head = f"Content-Type: {content_type}\r\n\r\n".encode("latin-1")
    message = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(head + body)
    for part in message.iter_parts():
        if part.get_filename() or part.get_content_maintype() == "image":
            return part.get_payload(decode=True) or b""
    raise ExtractionError("multipart body has no file part")


def handle_upload(headers, read, *, token: str, inbox_dir: Path) -> tuple[int, dict]:
    """Authenticate and size-check before reading; ``read(n)`` returns body bytes."""
    if not authorized(headers.get("Authorization", ""), token):
        return 401, {"error": "unauthorized"}
    length = headers.get("Content-Length", "")
    if headers.get("Transfer-Encoding") or not (length.isascii() and length.isdigit()):
        return 411, {"error": "Content-Length is required"}
    if int(length) > MAX_BODY_BYTES:
        return 413, {"error": "upload is over 10 MB"}
    body = read(int(length))
    if len(body) != int(length):
        return 400, {"error": "incomplete upload"}
    handle = headers.get("X-RVA-Handle", "").strip().lstrip("@")
    scene = headers.get("X-RVA-Scene", "").strip().lower()
    if handle and not _HANDLE_RE.fullmatch(handle):
        return 400, {"error": "X-RVA-Handle is not an Instagram handle"}
    if scene and scene not in SCENE_IDS:
        return 400, {"error": f"X-RVA-Scene must be one of {', '.join(SCENE_IDS)}"}
    try:
        data = _image_from(headers.get("Content-Type", ""), body)
        if len(data) > MAX_IMAGE_BYTES:
            return 413, {"error": "upload is over 10 MB"}
        saved = store_upload(inbox_dir, data, handle, scene)
    except ExtractionError as exc:
        return 415, {"error": str(exc)}
    return 202, {"status": "queued", "id": saved.stem}


def make_handler(token: str, inbox_dir: Path, wake: threading.Event):
    class Handler(BaseHTTPRequestHandler):
        timeout = 30
        server_version = "RVAFlyerInbox"
        sys_version = ""

        def _reply(self, status: int, payload: dict) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/healthz":
                self._reply(200, {"status": "ok"})
            else:
                self._reply(404, {"error": "not found"})

        def do_POST(self):
            consumed = []

            def read(size):
                consumed.append(size)
                return self.rfile.read(size)

            if self.path == "/v1/flyer":
                status, payload = handle_upload(
                    self.headers, read, token=token, inbox_dir=inbox_dir)
            else:
                status, payload = 404, {"error": "not found"}
            self._reply(status, payload)
            if status == 202:
                wake.set()
            if not consumed:
                self._discard_body()

        def _discard_body(self):
            """Closing with unread data resets the connection and loses the reply."""
            length = self.headers.get("Content-Length", "")
            left = min(int(length), MAX_BODY_BYTES) if length.isdecimal() else 0
            try:
                while left > 0 and (chunk := self.rfile.read1(min(left, 65536))):
                    left -= len(chunk)
            except OSError:
                pass

    return Handler


def drain(inbox_dir: Path, client: MlxClient, wake: threading.Event) -> None:
    queue = open_queue()
    while True:
        wake.clear()
        try:
            print_reports(process_inbox(inbox_dir, queue, client))
        except Exception as exc:  # the worker must outlive one bad run
            print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.stdout.flush()
        wake.wait(RETRY_SECONDS)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--dir", type=Path, default=FLYER_DIR)
    args = parser.parse_args(argv)
    try:
        token = check_token(os.environ.get("FLYER_INBOX_TOKEN", ""))
        client = MlxClient.from_env()
    except ValueError as exc:
        parser.error(str(exc))

    args.dir.mkdir(parents=True, exist_ok=True)
    wake = threading.Event()
    if client:
        threading.Thread(target=drain, args=(args.dir, client, wake), daemon=True).start()
    else:
        print("MLX_BASE_URL is unset: uploads are saved for scripts/ingest_flyers.py",
              file=sys.stderr)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(token, args.dir, wake))
    print(f"listening on {args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
