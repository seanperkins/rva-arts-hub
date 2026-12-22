"""Offline tests for the review queue and its approval path into aggregate.py."""

import contextlib
import fcntl
import io
import json
import os
import stat
import tempfile
import time
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

from rva_calendar_core.ingest import queue as queue_module
from rva_calendar_core.ingest.queue import QueueError, clean_url, infer_year
from scripts import aggregate, review_inbox

NOW = datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc)


def make_queue(root: Path, published=()):
    (root / "scenes").mkdir(parents=True, exist_ok=True)
    (root / "site" / "data").mkdir(parents=True, exist_ok=True)
    (root / "scenes" / "manual-events.json").write_text('{"events": []}', encoding="utf-8")
    (root / "site" / "data" / "events.json").write_text(
        json.dumps({"events": list(published)}), encoding="utf-8")
    queue = review_inbox.open_queue(root)
    queue._now_utc = NOW
    return queue


def event(**overrides):
    row = {
        "scene": "comedy", "title": "Cellar Laughs", "date": "2027-01-09", "startTime": "20:00",
        "location": "Coalition Theater", "address": "8 W Broad St, Richmond, VA 23220",
        "url": "https://www.eventbrite.com/e/cellar-laughs-1",
    }
    row.update(overrides)
    return row


class QueueTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.queue = make_queue(self.root)

    def stage(self, source_type="flyer", **overrides):
        return self.queue.stage(event(**overrides), source_type=source_type, source_ref="a.png")

    def manual_rows(self):
        return json.loads(self.queue.manual_path.read_text(encoding="utf-8"))["events"]

    def test_stage_records_provenance_without_publishing(self):
        entry = self.stage()["entry"]
        self.assertEqual(entry["issues"], [])
        self.assertEqual(entry["sourceType"], "flyer")
        self.assertEqual(entry["extractedAt"], "2026-12-20T15:00:00Z")
        self.assertEqual(entry["confidence"], 1.0)
        self.assertEqual(self.manual_rows(), [])

    def test_approved_rows_survive_the_aggregator(self):
        native = self.stage(url="https://www.zeffy.com/ticketing/x?utm_source=ig&mc_eid=1")
        dance = self.stage(
            scene="dance", title="Friday Salsa Social", location="RVA Dance Studio", url="",
            address="3000 W Cary St, Richmond, VA 23221")
        self.queue.approve(native["id"])
        self.queue.approve(dance["id"])
        rows = self.manual_rows()
        self.assertEqual(rows[0]["url"], "https://www.zeffy.com/ticketing/x")
        self.assertEqual({row["source"] for row in rows}, {"manual"})
        self.assertFalse(
            {"confidence", "sourceRef", "sourceType", "warnings"} & set().union(*rows))
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            published = aggregate.ingest_manual_events(self.queue.manual_path, {}, NOW)
        self.assertEqual(stderr.getvalue(), "")
        self.assertEqual(sorted(published), ["comedy", "dance"])
        self.assertEqual(self.queue.entries(), [])

    def test_incomplete_entry_needs_a_correction_before_approval(self):
        staged = self.stage(address="", location="A Basement")
        with self.assertRaisesRegex(QueueError, "address is required"):
            self.queue.approve(staged["id"])
        self.assertEqual(self.manual_rows(), [])
        self.queue.approve(staged["id"], {"address": "1 E Main St, Richmond, VA"})
        self.assertEqual(self.manual_rows()[0]["address"], "1 E Main St, Richmond, VA")

    def test_override_cannot_set_private_fields_or_unsafe_urls(self):
        staged = self.stage()
        for overrides in ({"source": "x"}, {"url": "javascript:alert(1)"}):
            with self.subTest(overrides=overrides), self.assertRaises(QueueError):
                self.queue.approve(staged["id"], overrides)
        self.assertEqual(self.manual_rows(), [])

    def test_duplicates_are_skipped_against_every_store(self):
        queue = make_queue(self.root, [event(source="coalition-theater", title="Cellar Laughs!")])
        result = queue.stage(event(), source_type="flyer", source_ref="b.png")
        self.assertEqual((result["status"], result["of"]), ("duplicate", "events.json"))
        queue = make_queue(self.root)
        first = queue.stage(event(), source_type="flyer", source_ref="c.png")
        self.assertEqual(self.stage()["of"], "pending queue")
        queue.approve(first["id"])
        self.assertEqual(self.stage()["of"], "manual-events.json")

    def test_rejected_entry_is_not_requeued(self):
        self.queue.reject(self.stage()["id"])
        self.assertEqual(self.stage()["of"], "rejected")
        self.assertEqual(self.queue.entries(), [])

    def test_other_scene_at_same_venue_and_time_is_not_a_duplicate(self):
        self.stage()
        self.assertEqual(self.stage(scene="lit", title="Poetry Hour")["status"], "staged")

    def test_past_event_is_not_staged(self):
        self.assertEqual(self.stage(date="2026-10-01")["status"], "past")

    def test_malformed_window_is_staged_with_an_issue_not_dropped_as_past(self):
        for index, extra in enumerate((
            {"endDate": "01-10"},
            {"startTime": "21:00", "endTime": "01:00", "endDate": "2027-01-09"},
        )):
            result = self.stage(title=f"Late Show {index}", **extra)
            self.assertEqual(result["status"], "staged", extra)
            self.assertTrue(result["entry"]["issues"], extra)

    def test_entry_approved_with_corrections_is_not_requeued(self):
        staged = self.stage(date="")
        self.queue.approve(staged["id"], {"date": "2027-01-09"})
        self.assertEqual(self.stage(date="")["of"], "approved")

    def test_zero_cost_can_be_set(self):
        self.assertEqual(self.queue.approve(self.stage()["id"], {"costValue": "0"})["costValue"], 0)

    def test_review_listing_shows_everything_that_would_publish(self):
        self.queue.stage(
            event(endDate="2027-01-10", endTime="23:00", cost="$40 cash", description="Fine print"),
            source_type="newsletter", source_ref="x\x1b[2J <a@b.example>: hi\u202e")
        text = review_inbox.describe(self.queue.entries()[0])
        for expected in ("2027-01-10", "23:00", "$40 cash", "Fine print", "<a@b.example>"):
            self.assertIn(expected, text)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\u202e", text)

    def test_address_is_filled_from_a_known_venue_and_flagged(self):
        queue = make_queue(self.root, [event(title="Other", date="2027-02-01")])
        entry = queue.stage(event(address=""), source_type="flyer", source_ref="d.png")["entry"]
        self.assertEqual(entry["event"]["address"], event()["address"])
        self.assertEqual(entry["warnings"], ["address filled from a known venue"])
        self.assertEqual(queue.approve_all_high(), ([], []))

    def test_all_high_skips_weak_and_flagged_entries(self):
        self.stage("biolink")
        self.stage("biolink", title="Vague Night", date="2027-01-16", address="", url="",
                   startTime="")
        rows, refusals = self.queue.approve_all_high()
        self.assertEqual([row["title"] for row in rows], ["Cellar Laughs"])
        self.assertEqual(refusals, [])
        self.assertEqual(len(self.queue.entries()), 1)

    def test_corrupt_files_are_never_overwritten(self):
        staged = self.stage()
        self.queue.manual_path.write_text("{broken", encoding="utf-8")
        with self.assertRaises(QueueError):
            self.queue.approve(staged["id"])
        self.assertEqual(self.queue.manual_path.read_text(encoding="utf-8"), "{broken")
        self.queue.pending_path.write_text("[]", encoding="utf-8")
        with self.assertRaises(QueueError):
            self.stage(title="Another")
        self.assertEqual(self.queue.pending_path.read_text(encoding="utf-8"), "[]")

    def test_markup_is_stripped_from_untrusted_text(self):
        entry = self.stage(title="<img src=x onerror=1>Show &amp; Tell", sourceRef="leak")["entry"]
        self.assertEqual(entry["event"]["title"], "Show & Tell")
        self.assertNotIn("sourceRef", entry["event"])

    def test_model_read_entries_are_never_bulk_approved(self):
        for index, source_type in enumerate(("flyer", "newsletter-model")):
            self.stage(source_type, title=f"Model Read {index}", date=f"2027-02-0{index + 1}")
        self.assertEqual(self.queue.approve_all_high(), ([], []))
        self.assertEqual(len(self.queue.entries()), 2)

    def test_private_queue_is_readable_by_the_owner_only(self):
        previous = os.umask(0o022)
        self.addCleanup(os.umask, previous)
        first = self.stage()["id"]
        self.stage(title="Second", date="2027-01-23")
        self.queue.reject(first)
        inbox = self.queue.pending_path.parent
        self.assertEqual(stat.S_IMODE(inbox.stat().st_mode), 0o700)
        self.queue.approve(self.queue.entries()[0]["id"])
        for path in inbox.iterdir():
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600, path.name)
        self.assertEqual(stat.S_IMODE(self.queue.manual_path.stat().st_mode), 0o644)

    def test_control_and_direction_characters_never_reach_published_text(self):
        staged = self.stage(title="Show\x9b31m\u202ekcab\xa0Night", description="a\u2066b\x9d")
        self.queue.approve(staged["id"])
        row = self.manual_rows()[0]
        self.assertEqual((row["title"], row["description"]), ("Show31mkcab Night", "ab"))

    def test_cli_reports_refusals_with_exit_status(self):
        staged = self.stage(address="", location="Nowhere")
        with contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(review_inbox.main(["list"], self.queue), 0)
            self.assertEqual(review_inbox.main(["approve", staged["id"]], self.queue), 1)
            self.assertEqual(review_inbox.main(["approve"], self.queue), 1)
            self.assertEqual(review_inbox.main(["reject", staged["id"]], self.queue), 0)
        self.assertIn("address is required", out.getvalue() + err.getvalue())


class UrlAndDateTest(unittest.TestCase):
    def test_unsafe_and_shortened_urls_are_dropped(self):
        for url in (
            "https://bit.ly/abc", "https://www.tinyurl.com/x", "http://127.0.0.1/x",
            "http://10.0.0.5/", "http://169.254.169.254/latest", "http://[::1]/",
            "http://breezy.local/x", "http://localhost/x", "http://2130706433/",
            "https://user:pw@example.com/", "ftp://example.com/",
        ):
            with self.subTest(url=url):
                self.assertEqual(clean_url(url), "")

    def test_disguised_addresses_are_dropped(self):
        for url in (
            "http://127.0.0.0x1/admin", "http://0x7f.0x1/admin", "http://[64:ff9b::127.0.0.1]/a",
            "http://[64:ff9b::169.254.169.254]/latest", "http://[2606:4700::1111]/",
            "http://8.8.8.8/", "http://127.0.0.%31/", "https://example.com/\u202egpj.exe",
        ):
            with self.subTest(url=url):
                self.assertEqual(clean_url(url), "")
        self.assertEqual(clean_url("https://xn--caf-dma.xn--p1ai/x"),
                         "https://xn--caf-dma.xn--p1ai/x")

    def test_tracking_parameters_are_matched_in_any_case(self):
        self.assertEqual(
            clean_url("https://zeffy.com/x?MC_EID=subscriber&UTM_Source=ig&Fbclid=1&id=2"),
            "https://zeffy.com/x?id=2")

    def test_yearless_dates_roll_into_next_year(self):
        anchor = date(2026, 12, 20)
        self.assertEqual(infer_year(1, 9, anchor), (date(2027, 1, 9), True))
        self.assertEqual(infer_year(12, 31, anchor), (date(2026, 12, 31), True))
        self.assertEqual(infer_year(1, 9, anchor, weekday=5), (date(2027, 1, 9), True))
        self.assertFalse(infer_year(1, 9, anchor, weekday=0)[1])
        with self.assertRaises(ValueError):
            infer_year(2, 30, anchor)


class PoisonAndRejectionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.queue = make_queue(Path(self.tmp.name))

    def stage(self, source_ref="a.png", **overrides):
        return self.queue.stage(event(**overrides), source_type="flyer", source_ref=source_ref)

    def test_lone_surrogates_never_reach_the_queue_file(self):
        entry = self.stage(
            source_ref="mail \ud83d", description="fun \ud83d", title="Cellar \udc00Laughs",
        )["entry"]
        self.assertEqual(
            (entry["sourceRef"], entry["event"]["description"], entry["event"]["title"]),
            ("mail", "fun", "Cellar Laughs"))
        self.assertEqual(len(self.queue.entries()), 1)

    def test_rejecting_a_misread_does_not_hide_the_real_event_in_its_slot(self):
        self.queue.reject(self.stage(title="Misread Garbage")["id"])
        self.assertEqual(self.stage(title="Real Improv Championship")["status"], "staged")

    def test_a_rejected_title_stays_rejected_with_new_details(self):
        self.queue.reject(self.stage()["id"])
        again = self.stage(title="CELLAR LAUGHS!", url="")
        self.assertEqual((again["status"], again.get("of")), ("duplicate", "rejected"))
        self.assertEqual(self.stage()["of"], "rejected")
        self.assertEqual(self.stage(date="2027-01-16")["status"], "staged")

    def test_long_markup_runs_are_bounded_before_stripping(self):
        started = time.monotonic()
        entry = self.stage(description="<" * 200_000)["entry"]
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(len(entry["event"]["description"]), 1000)

    def test_undecodable_published_events_are_a_queue_error(self):
        self.queue.events_path.write_bytes(b"\xff\xfe")
        with self.assertRaises(QueueError):
            self.stage()

    def test_pending_writes_happen_under_an_exclusive_lock(self):
        real, held = queue_module.write_private_json, []

        def write(target, data):
            descriptor = os.open(self.queue.pending_path.parent / ".lock", os.O_RDWR)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                held.append(False)
            except BlockingIOError:
                held.append(True)
            finally:
                os.close(descriptor)
            real(target, data)

        with patch.object(queue_module, "write_private_json", write):
            self.stage()
        self.assertEqual(held, [True])


if __name__ == "__main__":
    unittest.main()
