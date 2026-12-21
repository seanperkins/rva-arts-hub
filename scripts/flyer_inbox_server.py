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
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from rva_calendar_core.ingest.flyer_ocr import (  # noqa: E402
    HANDLE_RE, MAX_IMAGE_BYTES, ExtractionError, MlxClient, process_inbox, store_upload,
)
from rva_calendar_core.ingest.queue import printable, private_dir  # noqa: E402
from scenes.registry import SCENE_IDS  # noqa: E402
from scripts.ingest_flyers import FLYER_DIR, print_reports  # noqa: E402
from scripts.review_inbox import open_queue  # noqa: E402

MAX_BODY_BYTES = MAX_IMAGE_BYTES + 64 * 1024
MIN_TOKEN_CHARS = 16
RETRY_SECONDS = 300
MAX_CONNECTIONS = 8
REQUEST_DEADLINE_SECONDS = 60
DRAIN_BYTES = 16 * 1024
DRAIN_SECONDS = 0.5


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
    if any(len(headers.get_all(name) or []) > 1 for name in ("Authorization", "Content-Length")):
        return 400, {"error": "duplicate header"}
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
    if handle and not HANDLE_RE.fullmatch(handle):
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


def make_handler(token: str, inbox_dir: Path, wake: threading.Event,
                 request_deadline: float = REQUEST_DEADLINE_SECONDS):
    class Handler(BaseHTTPRequestHandler):
        timeout = 30
        server_version = "RVAFlyerInbox"
        sys_version = ""

        def setup(self):
            super().setup()
            # ``timeout`` bounds each read; this bounds a client that keeps trickling.
            self._deadline = threading.Timer(request_deadline, self._cut_off)
            self._deadline.daemon = True
            self._deadline.start()

        def handle(self):
            try:
                super().handle()
            except OSError:
                pass

        def finish(self):
            self._deadline.cancel()
            super().finish()

        def _cut_off(self):
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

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
            """Take a small unread body so closing does not reset the reply away.

            Refused clients are not trusted, so a large or slow body is abandoned.
            """
            length = self.headers.get("Content-Length", "")
            left = min(int(length), DRAIN_BYTES) if length.isdecimal() else 0
            end = time.monotonic() + DRAIN_SECONDS
            try:
                while left > 0 and (remaining := end - time.monotonic()) > 0:
                    self.connection.settimeout(remaining)
                    chunk = self.rfile.read1(min(left, 4096))
                    if not chunk:
                        break
                    left -= len(chunk)
            except OSError:
                pass

    return Handler


class BoundedServer(ThreadingHTTPServer):
    """A threading server that drops connections beyond ``MAX_CONNECTIONS``."""

    daemon_threads = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def drain(inbox_dir: Path, client: MlxClient, wake: threading.Event) -> None:
    queue = open_queue()
    while True:
        wake.clear()
        try:
            print_reports(process_inbox(inbox_dir, queue, client))
        except Exception as exc:  # the worker must outlive one bad run
            print(printable(f"error: {type(exc).__name__}: {exc}"), file=sys.stderr)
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

    private_dir(args.dir)
    wake = threading.Event()
    if client:
        threading.Thread(target=drain, args=(args.dir, client, wake), daemon=True).start()
    else:
        print("MLX_BASE_URL is unset: uploads are saved for scripts/ingest_flyers.py",
              file=sys.stderr)
    server = BoundedServer((args.host, args.port), make_handler(token, args.dir, wake))
    print(f"listening on {args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
