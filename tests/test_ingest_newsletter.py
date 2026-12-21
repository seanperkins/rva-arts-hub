"""Offline tests for newsletter parsing, extraction and the read-only JMAP client."""

import contextlib
import io
import json
import tempfile
import unittest
from email.message import EmailMessage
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

    def test_eml_dir_reports_bad_files_and_keeps_going(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "good.eml").write_bytes(eml())
            (Path(tmp) / "big.eml").write_bytes(b"x" * (newsletter.MAX_MESSAGE_BYTES + 1))
            messages, errors = newsletter.read_eml_dir(tmp, NOW)
        self.assertEqual((len(messages), len(errors)), (1, 1))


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

    def test_reads_only_the_filtered_mailbox(self):
        mail = {"id": "M1", "messageId": ["a@b"], "subject": "News",
                "from": [{"email": "v@example.org"}], "receivedAt": "2026-12-20T12:00:00Z",
                "htmlBody": [{"partId": "1", "type": "text/html"}],
                "bodyValues": {"1": {"value": "<p>Jan 9 show 8pm</p>"}}}
        opener = self.opener(
            self.SESSION,
            {"methodResponses": [["Mailbox/get", {"list": [
                {"id": "box1", "name": "Venues"}]}, "mailboxes"]]},
            {"methodResponses": [["Email/query", {"ids": ["M1"]}, "query"],
                                 ["Email/get", {"list": [mail]}, "get"]]})
        message, = newsletter.JmapClient("tok", opener).messages(NOW, mailbox="venues")
        self.assertEqual((message.message_id, message.text), ("a@b", "Jan 9 show 8pm"))
        requests = [call.args[0] for call in opener.open.call_args_list]
        methods = [name for request in requests[1:]
                   for name, _, _ in json.loads(request.data)["methodCalls"]]
        self.assertEqual(methods, ["Mailbox/get", "Email/query", "Email/get"])
        query = json.loads(requests[2].data)["methodCalls"][0][1]
        self.assertIn({"inMailbox": "box1"}, query["filter"]["conditions"])

    def test_token_is_never_sent_elsewhere(self):
        for url in ("https://evil.example/api", "http://api.fastmail.com/x",
                    "https://fastmail.com.evil.example/"):
            opener = self.opener({**self.SESSION, "apiUrl": url})
            with self.subTest(url=url), self.assertRaisesRegex(newsletter.JmapError, "refusing"):
                newsletter.JmapClient("tok", opener).messages(NOW, to="events@example.org")
            self.assertEqual(opener.open.call_count, 1)

    def test_unfiltered_reads_and_missing_token_are_refused(self):
        with self.assertRaises(newsletter.JmapError):
            newsletter.JmapClient("")
        with self.assertRaises(newsletter.JmapError):
            newsletter.JmapClient("tok", self.opener()).messages(NOW)


if __name__ == "__main__":
    unittest.main()
