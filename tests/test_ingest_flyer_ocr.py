"""Offline tests for flyer extraction and the upload receiver."""

import contextlib
import fcntl
import io
import json
import plistlib
import tempfile
import unittest
import urllib.error
from datetime import date
from email.message import Message
from pathlib import Path
from unittest.mock import MagicMock, patch

from rva_calendar_core.cache import atomic_write_json
from rva_calendar_core.ingest import flyer_ocr
from scripts import flyer_inbox_server, ingest_flyers
from tests.test_ingest_queue import make_queue

ROOT = Path(__file__).resolve().parents[1]
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32
TOKEN = "t" * 32
FLYER = {"events": [{
    "title": "Glitter Bomb", "date": "01-09", "weekday": "Saturday", "startTime": "21:00",
    "location": "Gallery5", "address": "200 W Marshall St, Richmond, VA", "scene": "burlesque",
    "cost": "$15", "costValue": "15", "url": "http://10.0.0.1/admin",
}]}


class FakeClient:
    def __init__(self, answer=None, error=None):
        self.answer = json.dumps(FLYER) if answer is None else answer
        self.error = error
        self.calls = []

    def chat(self, content):
        self.calls.append(content)
        if self.error:
            raise self.error
        return self.answer


class MlxClientTest(unittest.TestCase):
    def response(self, body):
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value.read.return_value = body
        return flyer_ocr.MlxClient("http://127.0.0.1:8080", "vision", opener), opener

    def test_request_goes_to_the_configured_endpoint(self):
        client, opener = self.response(b'{"choices": [{"message": {"content": "hi"}}]}')
        self.assertEqual(client.chat("x"), "hi")
        self.assertEqual(opener.open.call_args[0][0].full_url,
                         "http://127.0.0.1:8080/v1/chat/completions")

    def test_failures_are_reported_as_unavailable(self):
        for body in (b"not json", b"{}", b"x" * (flyer_ocr.MAX_MODEL_RESPONSE_BYTES + 1)):
            client, _ = self.response(body)
            with self.assertRaises(flyer_ocr.ModelUnavailable):
                client.chat("x")
        client, opener = self.response(b"")
        opener.open.side_effect = urllib.error.URLError("refused")
        with self.assertRaises(flyer_ocr.ModelUnavailable):
            client.chat("x")

    def test_configuration_comes_from_the_environment(self):
        self.assertIsNone(flyer_ocr.MlxClient.from_env({}))
        with self.assertRaises(ValueError):
            flyer_ocr.MlxClient.from_env({"MLX_BASE_URL": "http://h/v1"})
        with self.assertRaises(ValueError):
            flyer_ocr.MlxClient.from_env({"MLX_BASE_URL": "file:///x", "MLX_MODEL": "m"})


class ModelErrorTest(unittest.TestCase):
    def error_for(self, failure):
        opener = MagicMock()
        opener.open.side_effect = failure
        with self.assertRaises((flyer_ocr.ModelUnavailable, flyer_ocr.ExtractionError)) as caught:
            flyer_ocr.MlxClient("http://127.0.0.1:1", "m", opener).chat("x")
        return type(caught.exception)

    def test_only_endpoint_wide_failures_stop_a_run(self):
        def http(code):
            return urllib.error.HTTPError("u", code, "no", {}, None)

        for failure, expected in (
            (urllib.error.URLError("refused"), flyer_ocr.ModelUnavailable),
            (http(404), flyer_ocr.ModelUnavailable),
            (http(400), flyer_ocr.ExtractionError),
            (http(500), flyer_ocr.ModelFailed),
            (TimeoutError("slow"), flyer_ocr.ModelFailed),
        ):
            self.assertIs(self.error_for(failure), expected, failure)


class ExtractionTest(unittest.TestCase):
    def test_fenced_json_is_parsed_and_the_year_inferred_from_the_weekday(self):
        client = FakeClient(f"```json\n{json.dumps(FLYER)}\n```")
        (candidate, warnings), = flyer_ocr.extract_flyer(PNG, client, date(2026, 12, 20))
        self.assertEqual((candidate["date"], warnings), ("2027-01-09", []))
        self.assertTrue(client.calls[0][1]["image_url"]["url"].startswith("data:image/png;base64,"))

    def test_weekday_conflict_and_missing_weekday_are_flagged(self):
        anchor = date(2026, 12, 20)
        for extra, expected in (
            ({"weekday": "Monday"}, ["printed weekday does not match the date"]),
            ({"weekday": ""}, ["year inferred"]),
        ):
            item = {**FLYER["events"][0], **extra}
            self.assertEqual(flyer_ocr.model_candidate(item, anchor)[1], expected)

    def test_end_date_is_resolved_from_the_start_date(self):
        anchor = date(2026, 12, 20)
        for end, expected in (("01-10", "2027-01-10"), ("01-09", None), ("soon", None)):
            item = {**FLYER["events"][0], "endDate": end}
            self.assertEqual(flyer_ocr.model_candidate(item, anchor)[0]["endDate"], expected, end)

    def test_bad_answers_and_bad_images_are_rejected(self):
        for answer in ("no", "[1]", '{"events": 3}', '{"other": []}'):
            with self.subTest(answer=answer), self.assertRaises(flyer_ocr.ExtractionError):
                flyer_ocr.parse_model_events(answer)
        for data in (b"<svg/>", b"\0\0\0\x18ftypheic", PNG + b"\0" * flyer_ocr.MAX_IMAGE_BYTES):
            with self.assertRaises(flyer_ocr.ExtractionError):
                flyer_ocr.sniff_image(data)


class InboxTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.queue = make_queue(Path(self.tmp.name))
        self.inbox = Path(self.tmp.name) / "flyers"
        self.inbox.mkdir()

    def run_cli(self, client, *args):
        with contextlib.redirect_stdout(io.StringIO()):
            return ingest_flyers.main(["--dir", str(self.inbox), *args], self.queue, client)

    def test_image_is_staged_then_moved_and_never_reprocessed(self):
        (self.inbox / "a.png").write_bytes(PNG)
        client = FakeClient()
        self.assertEqual(self.run_cli(client, "--handle", "@gallery5"), 0)
        entry, = self.queue.entries()
        self.assertEqual(entry["sourceRef"], "a.png @gallery5")
        self.assertEqual(entry["event"]["url"], "")
        self.assertTrue((self.inbox / "processed" / "a.png").exists())
        (self.inbox / "again.png").write_bytes(PNG)
        self.run_cli(client)
        self.assertEqual(len(client.calls), 1)

    def test_unreachable_model_leaves_the_image_in_place(self):
        (self.inbox / "a.png").write_bytes(PNG)
        client = FakeClient(error=flyer_ocr.ModelUnavailable("down"))
        self.assertEqual(self.run_cli(client), 1)
        self.assertTrue((self.inbox / "a.png").exists())

    def test_one_bad_image_does_not_block_the_rest(self):
        for failure, left_in_place in (
            (flyer_ocr.ModelFailed("500"), True), (flyer_ocr.ExtractionError("400"), False),
        ):
            (self.inbox / "a.png").write_bytes(PNG + b"a" + str(left_in_place).encode())
            (self.inbox / "b.png").write_bytes(PNG + b"b" + str(left_in_place).encode())
            client = FakeClient()
            client.chat = MagicMock(side_effect=[failure, json.dumps(FLYER)])
            self.run_cli(client)
            self.assertEqual(client.chat.call_count, 2)
            self.assertEqual((self.inbox / "a.png").exists(), left_in_place)
            self.assertFalse((self.inbox / "b.png").exists())
            (self.inbox / "a.png").unlink(missing_ok=True)

    def test_upload_during_extraction_is_kept_and_its_correction_applied(self):
        saved = flyer_ocr.store_upload(self.inbox, PNG, "", "burlesque")

        def answer(content):
            if len(client.calls) == 0:
                flyer_ocr.store_upload(self.inbox, PNG, "", "drag-circus")
            client.calls.append(content)
            return json.dumps(FLYER)

        client = FakeClient()
        client.chat = answer
        self.run_cli(client)
        self.assertTrue(saved.exists(), "the later upload must stay in the inbox")
        self.assertEqual(self.queue.entries(), [], "stale candidates must not be approvable")
        self.run_cli(client)
        entry, = self.queue.entries()
        self.assertEqual(entry["event"]["scene"], "drag-circus")
        self.assertFalse(saved.exists())

    def test_reupload_without_new_hints_is_not_extracted_again(self):
        flyer_ocr.store_upload(self.inbox, PNG, "gallery5", "burlesque")
        client = FakeClient()
        self.run_cli(client)
        flyer_ocr.store_upload(self.inbox, PNG)
        self.run_cli(client)
        self.assertEqual(len(client.calls), 1)

    def extracted_then_corrected(self):
        flyer_ocr.store_upload(self.inbox, PNG, "", "burlesque")
        self.run_cli(FakeClient())
        saved = flyer_ocr.store_upload(self.inbox, PNG, "", "drag-circus")
        return saved, self.queue.entries()

    def test_correction_with_nothing_usable_keeps_the_earlier_candidates(self):
        saved, before = self.extracted_then_corrected()
        self.assertEqual(self.run_cli(FakeClient('{"events": []}')), 1)
        self.assertEqual(self.queue.entries(), before)
        self.assertTrue((self.inbox / "failed" / saved.name).exists())

    def test_failed_write_keeps_the_earlier_candidates(self):
        saved, before = self.extracted_then_corrected()
        def write(path, doc):
            if doc["pending"]:
                raise OSError("disk full")
            atomic_write_json(path, doc)

        with patch("rva_calendar_core.ingest.queue.atomic_write_json", side_effect=write), \
                self.assertRaises(OSError):
            self.run_cli(FakeClient())
        self.assertEqual(self.queue.entries(), before)
        self.assertTrue(saved.exists())

    def test_uploads_wait_while_candidates_are_queued(self):
        flyer_ocr.store_upload(self.inbox, PNG)
        original = self.queue.stage_batch

        def checked(*args, **kwargs):
            with open(self.inbox / ".pair.lock", "a+") as guard, \
                    self.assertRaises(BlockingIOError):
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return original(*args, **kwargs)

        with patch.object(self.queue, "stage_batch", side_effect=checked) as staged:
            self.run_cli(FakeClient())
        staged.assert_called_once()


        (self.inbox / "a.heic").write_bytes(b"heic")
        self.assertEqual(self.run_cli(FakeClient()), 1)
        self.assertTrue((self.inbox / "failed" / "a.heic").exists())

    def test_dry_run_writes_nothing(self):
        (self.inbox / "a.png").write_bytes(PNG)
        self.run_cli(FakeClient(), "--dry-run")
        self.assertTrue((self.inbox / "a.png").exists())
        self.assertEqual(self.queue.entries(), [])


class UploadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.inbox = Path(self.tmp.name)

    def post(self, body=PNG, **extra):
        headers = Message()
        values = {"Authorization": f"Bearer {TOKEN}", "Content_Length": str(len(body)), **extra}
        for name, value in values.items():
            if value is not None:
                headers[name.replace("_", "-")] = value
        read = MagicMock(side_effect=io.BytesIO(body).read)
        status, payload = flyer_inbox_server.handle_upload(
            headers, read, token=TOKEN, inbox_dir=self.inbox)
        return status, payload, read

    def test_raw_image_is_stored_under_its_hash_with_hints(self):
        status, payload, _ = self.post(X_RVA_Handle="@gallery5", X_RVA_Scene="drag-circus")
        self.assertEqual(status, 202)
        self.assertEqual((self.inbox / f"{payload['id']}.png").read_bytes(), PNG)
        hints = json.loads((self.inbox / f"{payload['id']}.json").read_text(encoding="utf-8"))
        self.assertEqual(hints, {"handle": "gallery5", "scene": "drag-circus"})

    def test_multipart_upload_ignores_the_client_filename(self):
        body = (b'--B\r\nContent-Disposition: form-data; name="f"; filename="../../x.sh"\r\n'
                b"Content-Type: image/png\r\n\r\n" + PNG + b"\r\n--B--\r\n")
        status, payload, _ = self.post(body, Content_Type="multipart/form-data; boundary=B")
        self.assertEqual(status, 202)
        self.assertEqual((self.inbox / f"{payload['id']}.png").read_bytes(), PNG)

    def test_bad_auth_is_refused_before_the_body_is_read(self):
        for header in (None, "", "Bearer wrong", TOKEN, f"Bearer {TOKEN}x", "Bearer é"):
            status, _, read = self.post(Authorization=header)
            self.assertEqual(status, 401, header)
            read.assert_not_called()

    def test_comparison_is_constant_time(self):
        with patch("hmac.compare_digest", return_value=False) as compare:
            self.assertEqual(self.post()[0], 401)
        compare.assert_called_once()

    def test_oversized_and_unsized_uploads_are_refused_unread(self):
        for extra, expected in (
            ({"Content_Length": str(20 * 1024 * 1024)}, 413),
            ({"Content_Length": None}, 411),
            ({"Content_Length": "-1"}, 411),
            ({"Transfer_Encoding": "chunked"}, 411),
        ):
            status, _, read = self.post(**extra)
            self.assertEqual(status, expected, extra)
            read.assert_not_called()
        self.assertEqual(self.post(PNG + b"\0" * flyer_ocr.MAX_IMAGE_BYTES)[0], 413)
        self.assertEqual(list(self.inbox.iterdir()), [])

    def test_bad_content_and_hints_are_refused(self):
        self.assertEqual(self.post(b"#!/bin/sh")[0], 415)
        self.assertEqual(self.post(X_RVA_Handle="../x")[0], 400)
        self.assertEqual(self.post(X_RVA_Scene="nope")[0], 400)

    def test_refused_body_is_discarded_only_if_it_was_not_read(self):
        def send(body, authorization):
            handler_class = flyer_inbox_server.make_handler(TOKEN, self.inbox, MagicMock())
            handler = handler_class.__new__(handler_class)
            handler.path, handler.headers = "/v1/flyer", Message()
            handler.headers["Authorization"] = authorization
            handler.headers["Content-Length"] = str(len(body))
            stream = io.BytesIO(body + b"next")
            handler.rfile = MagicMock(read=MagicMock(side_effect=stream.read),
                                      read1=MagicMock(side_effect=stream.read1))
            handler._reply = MagicMock()
            handler.do_POST()
            return handler.rfile, stream

        rfile, stream = send(b"x" * 100, "Bearer wrong")
        self.assertEqual(stream.tell(), 100)
        rfile.read.assert_not_called()
        rfile, stream = send(b"#!/bin/sh", f"Bearer {TOKEN}")
        rfile.read1.assert_not_called()

    def test_server_refuses_to_start_without_a_real_token(self):
        for token in ("", "short", "REPLACE_WITH_A_LONG_RANDOM_SECRET"):
            with patch.dict("os.environ", {"FLYER_INBOX_TOKEN": token}), \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                flyer_inbox_server.main([])

    def test_launch_agent_template_parses_and_holds_no_secrets(self):
        path = ROOT / "scripts" / "launchd" / "com.rva-arts-hub.flyer-inbox.plist"
        plist = plistlib.loads(path.read_bytes())
        env = plist["EnvironmentVariables"]
        for name in ("FLYER_INBOX_TOKEN", "MLX_BASE_URL", "MLX_MODEL"):
            self.assertTrue(env[name].startswith("REPLACE"), name)


if __name__ == "__main__":
    unittest.main()
