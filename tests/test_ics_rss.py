import json
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from rva_calendar_core.ics import (
    FeedSpec, assign_canonical_uids, fold_line, render_feeds, render_ics,
)
from rva_calendar_core.rss import render_rss

NOW = datetime(2026, 12, 14, 17, 0, tzinfo=timezone.utc)
STAMP = "2026-12-14T17:00:00Z"


def ev(**over):
    event = {
        "source": "gallery5", "title": "Show", "date": "2026-12-20", "startTime": "20:00",
        "endTime": "23:00", "location": "Gallery5", "address": "200 W Marshall St",
        "url": "https://gallery5arts.org/show", "status": "confirmed",
    }
    event.update(over)
    return event


def assign(events, mode="simple", domain="rvaburlesque", **kw):
    return assign_canonical_uids(events, domain=domain, mode=mode, now_utc=NOW, **kw)


def uids(events, **kw):
    return [uid for _, uid in assign(events, **kw).items]


def ics(events, **kw):
    return render_ics(assign(events, **kw).items, prodid="-//T//EN", calendar_name="C",
                      calendar_description="D", last_updated=STAMP)


def rss(events):
    return render_rss(assign(events).items, title="T", site_url="https://site.test/",
                      feed_url="https://site.test/feed.xml", description="D", last_updated=STAMP)


def unfold(text):
    return text.replace("\r\n ", "")


class UidTests(unittest.TestCase):
    def test_unambiguous_uids_keep_existing_shapes(self):
        self.assertEqual(uids([ev()]), ["2026-12-20-2000-gallery5@rvaburlesque"])
        self.assertEqual(uids([ev(startTime=None)], domain="rvafiguredrawing"),
                         ["2026-12-20-0000-gallery5@rvafiguredrawing"])
        [dance] = uids([ev(title="Salsa Night!")], mode="dance", domain="rvadance")
        self.assertRegex(dance, r"^2026-12-20-2000-gallery5-salsanight-[0-9a-f]{6}@rvadance$")
        [hub] = uids([ev(scene="burlesque")], mode="hub", domain="rva-arts-hub")
        self.assertRegex(hub, r"^burlesque-2026-12-20-2000-gallery5-[0-9a-f]{8}@rva-arts-hub$")

    def test_two_branches_get_distinct_uids(self):
        branches = [ev(address="100 Main St"), ev(address="212 Main St")]
        for mode in ("simple", "dance", "hub"):
            self.assertEqual(len(set(uids(branches, mode=mode))), 2, mode)

    def test_removing_a_peer_never_mutates_survivor(self):
        a, b = ev(address="100 Main St"), ev(address="212 Main St")
        first = assign([a, b])
        for survivor, original in zip((a, b), first.items):
            self.assertEqual(uids([survivor], uid_registry=first.registry), [original[1]])

    def test_new_peer_does_not_steal_registered_uid(self):
        first = assign([ev(address="100 Main St")])
        second = uids([ev(address="212 Main St"), ev(address="100 Main St")],
                      uid_registry=first.registry)
        self.assertEqual(second[1], first.items[0][1])
        self.assertNotEqual(second[0], second[1])

    def test_absent_owner_uid_stays_reserved_across_refreshes(self):
        # [A] -> [B] -> [A, B]: A keeps base UID; B gets a stable suffixed UID on run 2 and keeps it on run 3
        a = ev(location="A", address="1 Main St")
        b = ev(location="B", address="2 Main St")
        run1 = assign([a])
        run2 = assign([b], uid_registry=run1.registry)
        run3 = assign([a, b], uid_registry=run2.registry)
        a_uid = run1.items[0][1]
        b_uid = run2.items[0][1]
        self.assertEqual(a_uid, "2026-12-20-2000-gallery5@rvaburlesque")
        self.assertNotEqual(b_uid, a_uid)
        self.assertEqual([u for _, u in run3.items], [a_uid, b_uid])

    def test_returning_event_never_shares_a_registered_uid(self):
        original = assign([ev()])
        renamed = assign([ev(title="Renamed")], uid_registry=original.registry)
        both = uids([ev(), ev(title="Renamed")], uid_registry=renamed.registry)
        self.assertEqual(len(set(both)), 2)
        self.assertEqual(both[0], original.items[0][1])
        self.assertEqual(both[1], renamed.items[0][1])

    def test_registry_input_is_not_modified_and_duplicates_differ(self):
        registry = {}
        result = assign([ev(), ev()], uid_registry=registry)
        self.assertEqual(registry, {})
        self.assertEqual(len({uid for _, uid in result.items}), 2)

    def test_assign_canonical_uids_registry_preserves_three_and_four_identical_occurrences(self):
        rows = [
            ev(scene="film", endDate="2026-12-20"),
            ev(scene="film", endDate="2026-12-21"),
            ev(scene="film", endDate="2026-12-22"),
            ev(scene="film", endDate="2026-12-23"),
        ]
        first = assign(rows, mode="hub", domain="rva-arts-hub")
        first_uids = [uid for _, uid in first.items]
        self.assertEqual(len(set(first_uids)), 4)
        self.assertEqual(len(first.registry), 4)
        replayed = assign(rows, mode="hub", domain="rva-arts-hub", uid_registry=first.registry)
        self.assertEqual([uid for _, uid in replayed.items], first_uids)

    def test_filtering(self):
        rows = [ev(dateTBA=True, date=None), ev(status="tentative"), ev(date="2026-05-01")]
        self.assertEqual(len(assign(rows).items), 1)
        self.assertEqual(assign(rows, future_only=True).items, [])

    def test_sub_feeds_and_rss_share_uids(self):
        rows = [ev(address="1 A St", danceStyles=["salsa"]),
                ev(address="2 B St", danceStyles=["tango"])]
        assigned = assign(rows, mode="dance", domain="rvadance")
        feeds = (FeedSpec(None, "All events", "calendar.ics"),
                 FeedSpec("salsa", "Salsa only", "calendar-salsa.ics", styles=("salsa",)))
        outputs = render_feeds(assigned.items, feeds, prodid="p", calendar_name="C",
                               calendar_description="D", last_updated=STAMP)
        self.assertEqual(json.loads(outputs["feeds.json"]), [
            {"slug": None, "name": "All events", "file": "calendar.ics", "count": 2},
            {"slug": "salsa", "name": "Salsa only", "file": "calendar-salsa.ics", "count": 1}])
        salsa_uid = assigned.items[0][1]
        self.assertIn(f"UID:{salsa_uid}", unfold(outputs["calendar-salsa.ics"]))
        self.assertIn(f"UID:{salsa_uid}", unfold(outputs["calendar.ics"]))
        xml = render_rss(assigned.items, title="T", site_url="https://s.test/",
                         feed_url="https://s.test/f", description="D", last_updated=STAMP)
        guids = {g.text for g in ET.fromstring(xml.encode()).iter("guid")}
        self.assertEqual(guids, {uid for _, uid in assigned.items})


class IcsTests(unittest.TestCase):
    def test_deterministic_and_tz_block(self):
        first = ics([ev()])
        self.assertEqual(first, ics([ev()]))
        self.assertIn("DTSTAMP:20261214T170000Z\r\n", first)
        self.assertIn("BEGIN:VTIMEZONE\r\nTZID:America/New_York", first)
        self.assertIn("DTSTART;TZID=America/New_York:20261220T200000\r\n", first)
        with self.assertRaises(ValueError):
            render_ics([], prodid="p", calendar_name="c", calendar_description="d",
                       last_updated=None)

    def test_fall_back_second_occurrence_is_utc(self):
        out = ics([ev(date="2027-11-07", startTime="00:30", endTime=None)])
        self.assertIn("DTSTART;TZID=America/New_York:20271107T003000\r\n", out)
        self.assertIn("DTEND:20271107T063000Z\r\n", out)

    def test_overnight_and_all_day(self):
        self.assertIn("DTEND;TZID=America/New_York:20261221T010000",
                      ics([ev(startTime="23:00", endTime="01:00")]))
        out = ics([ev(startTime=None, endTime=None, endDate="2026-12-22")])
        self.assertIn("DTSTART;VALUE=DATE:20261220\r\nDTEND;VALUE=DATE:20261223\r\n", out)

    def test_crlf_injection_is_neutralized(self):
        payload = "END:VEVENT\r\nBEGIN:VEVENT"
        out = ics([ev(title=payload, location=payload, description=payload + "\x0b;,\\",
                      source="a\r\nX-EVIL:1", url="https://x.test/\r\nX-EVIL:1")])
        lines = unfold(out).split("\r\n")
        self.assertEqual(lines.count("BEGIN:VEVENT"), 1)
        self.assertFalse([line for line in lines if line.startswith(("X-EVIL", "URL:"))])
        self.assertNotIn("\x0b", out)
        self.assertIn("SUMMARY:END:VEVENT BEGIN:VEVENT", lines)
        self.assertTrue(any(line.startswith("DESCRIPTION:END:VEVENT\\nBEGIN:VEVENT") for line in lines))
        self.assertIn("\\;\\,\\\\", unfold(out))

    def test_folding_is_by_octet_and_whole_character(self):
        title = "Révéler – 🎭" * 20
        folded = fold_line(f"SUMMARY:{title}")
        physical = folded.split("\r\n")
        self.assertGreater(len(physical), 1)
        for line in physical:
            self.assertLessEqual(len(line.encode("utf-8")), 75)
        self.assertEqual(unfold(folded), f"SUMMARY:{title}")

    def test_cancelled_and_unsafe_url(self):
        out = ics([ev(status="cancelled", url="javascript:alert(1)")])
        self.assertIn("SUMMARY:[CANCELLED] Show\r\n", out)
        self.assertIn("STATUS:CANCELLED\r\n", out)
        self.assertNotIn("javascript", out)

    def test_unicode_line_separators_stripped(self):
        out = ics([ev(title="A\u0085B\u2028C\u2029D", description="X\u2028Y",
                      url="https://x.test/e\u2028Z")])
        for ch in ("\u0085", "\u2028", "\u2029"):
            self.assertNotIn(ch, out)
        self.assertNotIn("URL:", out)


class RssTests(unittest.TestCase):
    def test_double_unescape_and_cdata_payloads_stay_inert(self):
        payload = "&lt;img src=x onerror=alert(1)&gt; ]]> <script>\x01"
        out = rss([ev(title=payload, location=payload, description=payload, cost=payload,
                      url="javascript:alert(1)")])
        self.assertEqual(out, rss([ev(title=payload, location=payload, description=payload,
                                      cost=payload, url="javascript:alert(1)")]))
        root = ET.fromstring(out.encode("utf-8"))
        item = root.find("channel/item")
        body = item.find("description").text
        self.assertNotIn("<img", body)
        self.assertNotIn("<script", body)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", body)
        self.assertEqual(item.find("link").text, "https://site.test/")
        self.assertEqual(root.find("channel/lastBuildDate").text,
                         "Mon, 14 Dec 2026 17:00:00 +0000")

    def test_cancelled_prefix_and_no_tentative(self):
        out = rss([ev(status="cancelled"), ev(title="Maybe", tentative=True)])
        self.assertIn("<title>[CANCELLED] Show</title>", out)
        self.assertNotIn("Maybe", out)


if __name__ == "__main__":
    unittest.main()
