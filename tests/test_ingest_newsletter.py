"""Offline tests for newsletter parsing, extraction and the read-only JMAP client."""

import contextlib
import io
import json
import tempfile
import unittest
import urllib.request
import urllib.response
from email.message import EmailMessage, Message
from pathlib import Path
from unittest.mock import MagicMock, patch

from rva_calendar_core.ingest import newsletter
from rva_calendar_core.ingest.flyer_ocr import ModelUnavailable
from scripts import ingest_newsletters
from tests.test_ingest_queue import NOW, make_queue

HTML = """<html><head><style>p {color: red}</style></head><body>
<p>Hello friends! Since January 2019 we have been at it.</p>
<h2>Winter Variety Hour</h2>
<p>Saturday, January 9 &middot; Doors 7pm, show 8pm</p>
<p>Where: Gallery5</p>
<p>200 W Marshall St, Richmond, VA 23220</p>
<p>$12 advance. <a href="https://www.zeffy.com/ticketing/winter?utm_campaign=x">Get tickets</a></p>
<h2>Open Mic</h2>
<p>Fri 1/15, 7-9pm at The Canteen</p>
<p><a href="https://click.list-manage.com/track?u=1">Read more</a></p>
<script>alert("January 3 at 9pm")</script>
</body></html>"""


def eml(body=HTML, subtype="html", message_id="<n1@example.org>"):
    message = EmailMessage()
    message["Subject"] = "This month"
    message["From"] = "news@gallery.example"
    message["Date"] = "Sun, 20 Dec 2026 09:00:00 -0500"
    message["Message-ID"] = message_id
    message.set_content(body, subtype=subtype)
    return message.as_bytes()


def parsed(**kwargs):
    return newsletter.parse_eml(eml(**kwargs), NOW)


class ParseTest(unittest.TestCase):
    def test_html_becomes_text_with_clean_links_and_no_script(self):
        message = parsed()
        self.assertNotIn("alert", message.text)
        self.assertNotIn("color: red", message.text)
        self.assertIn("https://www.zeffy.com/ticketing/winter", message.links)

    def test_dated_blocks_become_events_with_rollover(self):
        (first, warnings), (second, _) = newsletter.extract_events(parsed())
        self.assertEqual(warnings, [])
        self.assertEqual(
            {key: first[key] for key in ("title", "date", "startTime", "location", "url")},
            {"title": "Winter Variety Hour", "date": "2027-01-09", "startTime": "20:00",
             "location": "Gallery5", "url": "https://www.zeffy.com/ticketing/winter"})
        self.assertEqual(first["address"], "200 W Marshall St, Richmond, VA 23220")
        self.assertEqual(first["costValue"], 12.0)
        self.assertEqual(
            (second["title"], second["date"], second["startTime"], second["endTime"],
             second["location"], second["url"]),
            ("Open Mic", "2027-01-15", "19:00", "21:00", "The Canteen", ""))

    def test_plain_text_and_inline_title(self):
        message = parsed(body="Jan 30, 2027 - Puppet Slam at Gallery5, 8pm\n", subtype="plain")
        (event, warnings), = newsletter.extract_events(message)
        self.assertEqual((event["title"], event["date"], warnings),
                         ("Puppet Slam", "2027-01-30", []))

    def test_symlinked_mail_is_not_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            mail = Path(tmp) / "mail"
            mail.mkdir()
            (Path(tmp) / "outside.txt").write_text("\nJan 9 secret show 8pm", encoding="utf-8")
            (mail / "leak.eml").symlink_to(Path(tmp) / "outside.txt")
            messages, errors = newsletter.read_eml_dir(mail, NOW)
        self.assertEqual((messages, len(errors)), ([], 1))

    def test_eml_dir_reports_bad_files_and_keeps_going(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "good.eml").write_bytes(eml())
            (Path(tmp) / "big.eml").write_bytes(b"x" * (newsletter.MAX_MESSAGE_BYTES + 1))
            messages, errors = newsletter.read_eml_dir(tmp, NOW)
        self.assertEqual((len(messages), len(errors)), (1, 1))


class TimeRangeTest(unittest.TestCase):
    def test_printed_ranges_keep_both_endpoints(self):
        for printed, expected in (
            ("8pm to 11pm", ("20:00", "23:00")),
            ("7:00 PM - 9:30 PM", ("19:00", "21:30")),
            ("10pm until 1am", ("22:00", "01:00")),
            ("11-1am", ("23:00", "01:00")),
            ("11-1pm", ("11:00", "13:00")),
            ("Doors 7pm, show 8pm", ("20:00", None)),
        ):
            message = parsed(body=f"Jan 30, 2027 - Puppet Slam at Gallery5, {printed}\n",
                             subtype="plain")
            (event, _), = newsletter.extract_events(message)
            self.assertEqual((event["startTime"], event["endTime"]), expected, printed)


class ModelTest(unittest.TestCase):
    def client(self, url):
        answer = {"events": [{"title": "Model Show", "date": "2027-02-06", "url": url,
                              "location": "Gallery5", "scene": "burlesque"}]}
        return MagicMock(chat=MagicMock(return_value=json.dumps(answer)))

    def test_model_url_must_be_an_event_link_from_the_email(self):
        tracked = "https://click.list-manage.com/track?u=1"
        for url, expected in (
            ("https://www.zeffy.com/ticketing/winter", "https://www.zeffy.com/ticketing/winter"),
            ("https://www.zeffy.com/ticketing/invented", ""),
            (tracked, ""),
        ):
            (event, _), = newsletter.extract_with_model(parsed(), self.client(url))
            self.assertEqual(event["url"], expected, url)
        client = self.client("")
        client.chat.return_value = json.dumps({"events": [
            {"title": "T", "date": "2027-02-06", "description": f"Join us {tracked} now"}]})
        (event, _), = newsletter.extract_with_model(parsed(), client)
        self.assertNotIn("list-manage", event["description"])

    def test_model_outage_falls_back_and_retries_next_run(self):
        client = MagicMock(chat=MagicMock(side_effect=ModelUnavailable("down")))
        with tempfile.TemporaryDirectory() as tmp:
            queue = make_queue(Path(tmp))
            state = Path(tmp) / "state.json"
            report, = newsletter.ingest_messages(
                [parsed()], queue, state_path=state, client=client, scene="burlesque")
            self.assertEqual((report["error"], len(report["results"])), ("down", 2))
            self.assertFalse(state.exists())


class ConcurrencyTest(unittest.TestCase):
    def test_overlapping_runs_keep_both_checkpoints(self):
        with tempfile.TemporaryDirectory() as tmp:
            queue = make_queue(Path(tmp))
            state = Path(tmp) / "state.json"

            def interrupted(content):
                newsletter.ingest_messages(
                    [parsed(message_id="<second@x>")], queue, state_path=state)
                return '{"events": []}'

            newsletter.ingest_messages(
                [parsed(message_id="<first@x>")], queue, state_path=state,
                client=MagicMock(chat=interrupted))
            self.assertEqual(
                newsletter.processed_keys(state),
                {newsletter.message_key("<first@x>"), newsletter.message_key("<second@x>")})


class ProvenanceTest(unittest.TestCase):
    def test_model_read_mail_is_labelled_and_printed_safely(self):
        answer = {"events": [{"title": "Model Show", "date": "2027-02-06"}]}
        client = MagicMock(chat=MagicMock(return_value=json.dumps(answer)))
        with tempfile.TemporaryDirectory() as tmp:
            queue = make_queue(Path(tmp))
            newsletter.ingest_messages(
                [parsed(message_id="<m@x>")], queue, state_path=Path(tmp) / "s.json",
                client=client)
            newsletter.ingest_messages(
                [parsed()], queue, state_path=Path(tmp) / "s.json", scene="burlesque")
            sources = [entry["sourceType"] for entry in queue.entries()]
        self.assertEqual(sources, ["newsletter-model", "newsletter", "newsletter"])

    def test_reports_cannot_write_terminal_sequences(self):
        with tempfile.TemporaryDirectory() as tmp:
            queue = make_queue(Path(tmp))
            (Path(tmp) / "a\x1b]0;x.eml").write_bytes(b"x" * (newsletter.MAX_MESSAGE_BYTES + 1))
            (Path(tmp) / "b.eml").write_bytes(eml().replace(
                b"Subject: This month", b"Subject: =?utf-8?q?Hi=C2=9B31m?="))
            with patch.dict("os.environ", {}, clear=True), \
                    contextlib.redirect_stdout(io.StringIO()) as out, \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                ingest_newsletters.main(["--eml-dir", tmp], queue, Path(tmp) / "s.json")
        printed = out.getvalue() + err.getvalue()
        self.assertIn("Hi31m", printed)
        self.assertNotIn("\x1b", printed)
        self.assertNotIn("\x9b", printed)


class CheckpointTest(unittest.TestCase):
    def test_old_checkpoints_are_never_evicted(self):
        with tempfile.TemporaryDirectory() as tmp:
            queue = make_queue(Path(tmp))
            state = Path(tmp) / "state.json"
            earlier = [f"key{n}" for n in range(6000)]
            state.write_text(json.dumps({"processed": earlier}), encoding="utf-8")
            newsletter.ingest_messages([parsed()], queue, state_path=state)
            self.assertEqual(len(newsletter.processed_keys(state)), 6001)


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.queue = make_queue(self.root)
        (self.root / "mail").mkdir()
        (self.root / "mail" / "a.eml").write_bytes(eml())
        self.state = self.root / "state.json"

    def run_cli(self, *args):
        with patch.dict("os.environ", {}, clear=True), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            code = ingest_newsletters.main(
                ["--eml-dir", str(self.root / "mail"), "--scene", "burlesque", *args],
                self.queue, self.state)
        return code, out.getvalue()

    def test_messages_are_staged_once(self):
        self.assertEqual(self.run_cli()[0], 0)
        self.assertEqual(len(self.queue.entries()), 2)
        self.assertEqual(self.queue.entries()[0]["sourceType"], "newsletter")
        self.assertIn("0 new message(s) of 1", self.run_cli()[1])

    def test_dry_run_writes_nothing(self):
        self.assertIn("staged Winter Variety Hour", self.run_cli("--dry-run")[1])
        self.assertEqual(self.queue.entries(), [])
        self.assertFalse(self.state.exists())

    def test_unresolved_model_failure_is_a_failed_run(self):
        (self.root / "mail" / "a.eml").write_bytes(eml(body="<p>Nothing dated</p>"))
        env = {"MLX_BASE_URL": "http://127.0.0.1:1/v1", "MLX_MODEL": "m"}
        with patch.dict("os.environ", env, clear=True), \
                patch.object(newsletter.MlxClient, "chat",
                             side_effect=ModelUnavailable("down")), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            code = ingest_newsletters.main(
                ["--eml-dir", str(self.root / "mail")], self.queue, self.state)
        self.assertEqual(code, 1)

    def test_jmap_requires_a_filter(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            ingest_newsletters.main(["--jmap"], self.queue, self.state)


class JmapTest(unittest.TestCase):
    SESSION = {"apiUrl": "https://api.fastmail.com/jmap/api/",
               "primaryAccounts": {"urn:ietf:params:jmap:mail": "u1"}}

    def opener(self, *documents):
        opener = MagicMock()
        responses = []
        for document in documents:
            response = MagicMock()
            response.__enter__.return_value.read.return_value = json.dumps(document).encode()
            responses.append(response)
        opener.open.side_effect = responses
        return opener

    def server(self, count):
        """A fake JMAP endpoint holding ``count`` messages, newest first."""
        def open_(request, timeout):
            if not request.data:
                document = self.SESSION
            else:
                responses, ids = [], []
                for name, args, call_id in json.loads(request.data)["methodCalls"]:
                    self.calls.append((name, args))
                    if name == "Mailbox/get":
                        result = {"list": [{"id": "box1", "name": "Venues"}]}
                    elif name == "Email/query":
                        every = [f"M{n}" for n in range(count)]
                        ids = every[args["position"]:args["position"] + args["limit"]]
                        result = {"ids": ids}
                    else:
                        result = {"list": [{
                            "id": key, "messageId": [f"{key}@x"], "subject": key,
                            "receivedAt": "2026-12-20T12:00:00Z",
                            "htmlBody": [{"partId": "1", "type": "text/html"}],
                            "bodyValues": {"1": {"value": "<p>Jan 9 show 8pm</p>"}},
                        } for key in args.get("ids", ids)]}
                    responses.append([name, result, call_id])
                document = {"methodResponses": responses}
            response = MagicMock()
            response.__enter__.return_value.read.return_value = json.dumps(document).encode()
            return response

        self.calls = []
        return MagicMock(open=MagicMock(side_effect=open_))

    def test_reads_only_the_filtered_mailbox(self):
        client = newsletter.JmapClient("tok", self.server(1))
        message, = client.messages(NOW, mailbox="venues")
        self.assertEqual((message.message_id, message.text), ("M0@x", "Jan 9 show 8pm"))
        self.assertEqual(
            {name for name, _ in self.calls}, {"Mailbox/get", "Email/query", "Email/get"})
        query = next(args for name, args in self.calls if name == "Email/query")
        self.assertIn({"inMailbox": "box1"}, query["filter"]["conditions"])

    def test_pages_past_processed_mail_and_bounds_each_body_batch(self):
        client = newsletter.JmapClient("tok", self.server(120))
        found = client.messages(
            NOW, to="events@example.org", skip=lambda mid: int(mid[1:-2]) < 100)
        self.assertEqual([m.message_id for m in found], [f"M{n}@x" for n in range(100, 120)])
        self.assertEqual(len(client.messages(NOW, to="events@example.org")), 120)
        bodies = [args["ids"] for name, args in self.calls
                  if name == "Email/get" and args.get("fetchHTMLBodyValues")]
        self.assertLessEqual(max(map(len, bodies)), newsletter.BODY_BATCH)

    def test_redirects_are_never_followed_with_the_token(self):
        sent = []

        class Redirector(urllib.request.HTTPSHandler):
            def https_open(self, request):
                sent.append(request.full_url)
                headers = Message()
                headers["Location"] = "https://evil.example/collect"
                response = urllib.response.addinfourl(
                    io.BytesIO(b"{}"), headers, request.full_url, 302 if len(sent) == 1 else 200)
                response.msg = "Found"
                return response

        client = newsletter.JmapClient("tok", newsletter.strict_opener(Redirector))
        with self.assertRaises(newsletter.JmapError):
            client.messages(NOW, to="events@example.org")
        self.assertEqual(sent, [newsletter.SESSION_URL])

    def test_two_mailboxes_with_the_same_name_are_refused(self):
        boxes = {"list": [{"id": "a", "name": "Venues"}, {"id": "b", "name": "VENUES"}]}
        opener = self.opener(
            self.SESSION, {"methodResponses": [["Mailbox/get", boxes, "mailboxes"]]})
        with self.assertRaisesRegex(newsletter.JmapError, "2 mailboxes"):
            newsletter.JmapClient("tok", opener).messages(NOW, mailbox="venues")
        self.assertEqual(opener.open.call_count, 2)

    def test_token_is_never_sent_elsewhere(self):
        for url in ("https://evil.example/api", "http://api.fastmail.com/x",
                    "https://fastmail.com.evil.example/", "https://other.fastmail.com/x",
                    "https://api.fastmail.com:8443/x", "https://u:p@api.fastmail.com/x"):
            opener = self.opener({**self.SESSION, "apiUrl": url})
            with self.subTest(url=url), self.assertRaisesRegex(newsletter.JmapError, "refusing"):
                newsletter.JmapClient("tok", opener).messages(NOW, to="events@example.org")
            self.assertEqual(opener.open.call_count, 1)

    def test_unfiltered_reads_and_missing_token_are_refused(self):
        with self.assertRaises(newsletter.JmapError):
            newsletter.JmapClient("")
        with self.assertRaises(newsletter.JmapError):
            newsletter.JmapClient("tok", self.opener()).messages(NOW)


class PoisonMailTest(unittest.TestCase):
    def message(self, header):
        return eml().replace(b"Date: Sun, 20 Dec 2026 09:00:00 -0500", b"Date: " + header)

    def test_impossible_date_headers_never_abort_the_batch(self):
        headers = (
            b"Fri, 31 Dec 9999 23:59:00 -0500", b"Mon, 1 Jan 0001 00:00:00 +0500",
            b"Fri, 9 Jan 0001 12:00:00 -0500", b"Fri, 1 Jan 99999999999999999999 00:00:00 -0500",
        )
        with tempfile.TemporaryDirectory() as tmp:
            mail = Path(tmp) / "mail"
            mail.mkdir()
            for index, header in enumerate(headers):
                (mail / f"{index}.eml").write_bytes(
                    self.message(header).replace(b"n1@", f"n{index}@".encode()))
            (mail / "z.eml").write_bytes(eml(message_id="<good@example.org>"))
            messages, errors = newsletter.read_eml_dir(mail, NOW)
            reports = newsletter.ingest_messages(
                messages, make_queue(Path(tmp)), state_path=Path(tmp) / "state.json")
        self.assertEqual((len(reports), errors), (len(headers) + 1, []))

    def test_impossible_printed_date_is_skipped(self):
        message = parsed(body="Jan 30 - Puppet Slam at Gallery5, 8pm\n", subtype="plain")
        with patch.object(newsletter, "infer_year", side_effect=OverflowError):
            self.assertEqual(newsletter.extract_events(message), [])

    def test_ranges_ending_in_the_morning_start_the_evening_before(self):
        for text, expected in (
            ("10-2am", ("22:00", "02:00")), ("9-1am", ("21:00", "01:00")),
            ("12-2am", ("00:00", "02:00")), ("8-11am", ("08:00", "11:00")),
            ("10-2pm", ("10:00", "14:00")), ("8-11pm", ("20:00", "23:00")),
        ):
            with self.subTest(text=text):
                self.assertEqual(newsletter._times(f"Neon Dance Party {text}"), expected)

    def test_omitted_head_end_tag_does_not_hide_the_body(self):
        head = "<html><head><meta charset=utf-8><title>Secret title</title><style>p{}</style>"
        for body in ("<body><h2>Big Show</h2>", "<h5>Big Show</h5>", "<center>Big Show</center>",
                     "<table><tr><td>Big Show</td></tr></table>"):
            with self.subTest(body=body):
                text, _ = newsletter.html_to_text(head + body + "<p>Jan 9 show 8pm</p>")
                self.assertIn("Big Show", text)
                self.assertIn("Jan 9 show 8pm", text)
                self.assertNotIn("Secret", text)
                self.assertNotIn("p{}", text)

    def test_events_over_the_limit_are_reported_and_still_checkpointed(self):
        body = "".join(
            f"Jan {day}, 2027 - Puppet Slam {day} at Gallery5, 8pm\n\n" for day in range(1, 26))
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            report, = newsletter.ingest_messages(
                [parsed(body=body, subtype="plain")], make_queue(Path(tmp)), state_path=state)
            self.assertEqual(len(report["results"]), newsletter.MAX_EVENTS_PER_MESSAGE)
            self.assertIn("5 more", report["warning"])
            self.assertEqual(report["error"], "")
            self.assertEqual(len(newsletter.processed_keys(state)), 1)
            (Path(tmp) / "long.eml").write_bytes(eml(body=body, subtype="plain"))
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                ingest_newsletters.main(
                    ["--eml-dir", tmp, "--no-llm"], make_queue(Path(tmp)),
                    Path(tmp) / "cli-state.json")
            self.assertIn("5 more", err.getvalue())


class PoisonCandidateMailTest(unittest.TestCase):
    def test_one_unstorable_candidate_does_not_abort_the_batch(self):
        messages = [
            parsed(body=f"Jan {day}, 2027 - Puppet Slam {day} at Gallery5, 8pm\n",
                   subtype="plain", message_id=f"<m{day}@example.org>")
            for day in (8, 9)]
        with tempfile.TemporaryDirectory() as tmp:
            queue, state = make_queue(Path(tmp)), Path(tmp) / "state.json"
            real = queue.stage

            def stage(candidate, **source):
                if candidate["date"] == "2027-01-08":
                    raise OverflowError("date value out of range")
                return real(candidate, **source)

            queue.stage = stage
            first, second = newsletter.ingest_messages(messages, queue, state_path=state)
            self.assertEqual(
                (first["results"][0]["status"], second["results"][0]["status"], first["error"]),
                ("invalid", "staged", ""))
            self.assertIn("out of range", first["results"][0]["reason"])
            self.assertEqual(len(newsletter.processed_keys(state)), 2)

    def test_model_read_extreme_date_is_staged_or_reported(self):
        client = MagicMock()
        client.chat.return_value = json.dumps({"events": [{
            "title": "Far Future", "date": "9999-12-31", "startTime": "23:00",
            "endDate": "01-10", "location": "Gallery5", "scene": "burlesque"}]})
        with tempfile.TemporaryDirectory() as tmp:
            report, = newsletter.ingest_messages(
                [parsed()], make_queue(Path(tmp)), state_path=Path(tmp) / "state.json",
                client=client)
        self.assertEqual(report["results"][0]["status"], "staged", report["results"][0])


class DateBesideTimeTest(unittest.TestCase):
    def test_the_printed_day_is_never_read_as_a_start_hour(self):
        for line, expected in (
            ("Saturday, January 9 - 7pm", ("19:00", None)),
            ("Friday, January 8 - 9pm", ("21:00", None)),
            ("January 5 - 8pm", ("20:00", None)),
            ("Jan 9 - 7-10pm", ("19:00", "22:00")),
            ("Jan 9, 10-2am", ("22:00", "02:00")),
            ("Jan 9 - Doors 7pm, show 8pm", ("20:00", None)),
            ("January 8-10 - 7pm", ("19:00", None)),
            ("Jan 8 & 9 - 7pm", ("19:00", None)),
            ("Jan 9 - Puppet Slam at Gallery5 - 8pm", ("20:00", None)),
            ("Studio 5 Jan 9 - 7pm", ("19:00", None)),
        ):
            with self.subTest(line=line):
                message = parsed(body=f"Big Show\n{line}\n", subtype="plain")
                (event, _), = newsletter.extract_events(message)
                self.assertEqual((event["startTime"], event["endTime"]), expected)
                self.assertIn(" ".join(line.split()), event["description"])


class ModelTextLimitTest(unittest.TestCase):
    LONG = "Filler words. " * 1000 + "\n\nBig Show\nJan 9, 2027 at Gallery5, 8pm\n"

    def client(self, count=1):
        client = MagicMock()
        client.chat.return_value = json.dumps({"events": [{
            "title": f"Puppet Slam {number}", "date": "2027-01-09", "startTime": "20:00",
            "location": "Gallery5", "scene": "burlesque"} for number in range(count)]})
        return client

    def ingest(self, body, client):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            report, = newsletter.ingest_messages(
                [parsed(body=body, subtype="plain")], make_queue(Path(tmp)), state_path=state,
                client=client)
            return report, len(newsletter.processed_keys(state))

    def test_text_the_model_never_saw_is_reported(self):
        client = self.client()
        report, checkpoints = self.ingest(self.LONG, client)
        self.assertNotIn("Big Show", client.chat.call_args[0][0])
        self.assertIn("not read by the model", report["warning"])
        self.assertEqual((report["error"], checkpoints), ("", 1))
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "long.eml").write_bytes(eml(body=self.LONG, subtype="plain"))
            with patch.object(ingest_newsletters.MlxClient, "from_env", return_value=client), \
                    contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                ingest_newsletters.main(
                    ["--eml-dir", tmp], make_queue(Path(tmp)), Path(tmp) / "state.json")
        self.assertIn("not read by the model", err.getvalue())

    def test_a_short_mail_has_no_warning(self):
        report, _ = self.ingest("Big Show\nJan 9, 2027 at Gallery5, 8pm\n", self.client())
        self.assertNotIn("warning", report)

    def test_both_limits_are_reported_together(self):
        report, _ = self.ingest(self.LONG, self.client(23))
        self.assertIn("not read by the model", report["warning"])
        self.assertIn("3 more", report["warning"])


if __name__ == "__main__":
    unittest.main()
