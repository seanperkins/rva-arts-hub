import unittest
from datetime import date, datetime, timezone

from rva_calendar_core.merge import (
    BURLESQUE_VENUE_ALIASES, dance_merge, parse_schedule, replace_dedup, tentative_promote,
)

NOW = datetime(2026, 12, 14, 17, 0, tzinfo=timezone.utc)  # Monday noon in Richmond
TODAY = date(2026, 12, 14)


def ev(**over):
    event = {
        "source": "gallery5", "title": "Show", "date": "2026-12-20", "startTime": "20:00",
        "endTime": "23:00", "location": "Gallery5", "address": "200 W Marshall St",
        "status": "confirmed",
    }
    event.update(over)
    return event


def weekly(schedule, day="2026-12-09", **over):
    return ev(source="tadams", date=day, recurring=True, recurringSchedule=schedule, **over)


def project(rows, **kw):
    merged = dance_merge(rows, now_utc=NOW, reference_date=TODAY, **kw)
    return [e["date"] for e in merged if e["status"] == "projected"]


class BurlesqueTests(unittest.TestCase):
    def merge(self, existing, incoming, **kw):
        return tentative_promote(existing, incoming, now_utc=NOW, **kw)

    def test_ended_rows_and_untouched_sources_survive(self):
        ended = ev(title="old", date="2026-11-01")
        upcoming = ev(title="gone", date="2026-12-21")
        other = ev(source="ember", title="other", location="Ember")
        fresh = ev(title="new", date="2026-12-22")
        titles = [e["title"] for e in self.merge([ended, upcoming, other], [fresh])]
        self.assertEqual(titles, ["old", "other", "new"])

    def test_empty_covered_source_replaces_upcoming_rows(self):
        rows = [ev(title="old", date="2026-11-01"), ev(title="upcoming"),
                ev(title="tba", date=None, dateTBA=True)]
        self.assertEqual([e["title"] for e in self.merge(rows, [], covered_sources={"gallery5"})],
                         ["old"])
        self.assertEqual(len(self.merge(rows, [])), 3)

    def test_overnight_row_still_running_is_replaceable(self):
        running = ev(date="2026-12-13", startTime="23:00", endTime="13:00")
        self.assertEqual(self.merge([running], [], covered_sources={"gallery5"}), [])

    def test_tentative_dropped_for_scraped_month(self):
        ended_tentative = ev(title="past-tbd", date="2026-12-05", status="tentative", tentative=True)
        upcoming_tentative = ev(title="tbd", date="2026-12-18", status="tentative", tentative=True)
        january = ev(title="jan", date="2027-01-05", status="tentative", tentative=True)
        titles = [e["title"] for e in self.merge(
            [ended_tentative, upcoming_tentative, january], [ev(title="real")])]
        self.assertEqual(titles, ["past-tbd", "real", "jan"])

    def test_uncovered_source_never_promotes_tentative(self):
        upcoming_tentative = ev(title="tbd", date="2026-12-18", status="tentative", tentative=True)
        merged = self.merge([upcoming_tentative], [ev(title="cached")], covered_sources=set())
        self.assertEqual([e["title"] for e in merged], ["tbd", "cached"])

        ended_confirmed = ev(title="past", date="2026-12-01")
        merged_ended = self.merge([upcoming_tentative], [ended_confirmed])
        self.assertEqual([e["title"] for e in merged_ended], ["past", "tbd"])

    def test_confirmed_wins_and_aliases_collapse(self):
        confirmed = ev(source="a", location="Basic City Beer Co.", title="real")
        tentative = ev(source="b", location="Basic City RVA", status="tentative")
        for rows in ([confirmed, tentative], [tentative, confirmed]):
            merged = self.merge([], rows, venue_aliases=BURLESQUE_VENUE_ALIASES)
            self.assertEqual([e["title"] for e in merged], ["real"])

    def test_tba_and_unlocated_do_not_collapse(self):
        rows = [ev(title="A", date=None, dateTBA=True), ev(title="B", date=None, dateTBA=True),
                ev(title="C", location=None), ev(title="D", location=None)]
        self.assertEqual(len(self.merge([], rows)), 4)

    def test_replace_dedup_prunes_in_utc(self):
        late = ev(date="2026-12-13", startTime="23:00", endTime="01:00")
        at_0015 = datetime(2026, 12, 14, 5, 15, tzinfo=timezone.utc)
        self.assertEqual(len(replace_dedup([late, late], now_utc=at_0015)), 1)
        self.assertEqual(replace_dedup([late], now_utc=NOW), [])


class ScheduleTests(unittest.TestCase):
    def test_grammar(self):
        for text, expected in (
            ("every-friday", ("every", (), 4)), ("Every-Other-Wednesday", ("every-other", (), 2)),
            ("1st-saturday", ("nth", (1,), 5)), ("2nd-sunday", ("nth", (2,), 6)),
            ("third-friday", ("nth", (3,), 4)), ("4th-saturday", ("nth", (4,), 5)),
            ("last-monday", ("nth", (-1,), 0)), ("1st-and-3rd-friday", ("nth", (1, 3), 4)),
            ("second-and-fourth-tuesday", ("nth", (2, 4), 1)), ("weekly", None),
            ("5th-friday", None), (None, None),
        ):
            self.assertEqual(parse_schedule(text), expected, text)

    def test_projection_dates(self):
        cases = {
            "every-wednesday": ["2026-12-16", "2026-12-23", "2026-12-30", "2027-01-06"],
            "every-other-wednesday": ["2026-12-23", "2027-01-06"],
            "1st-saturday": ["2027-01-02"],
            "2nd-saturday": ["2027-01-09"],
            "3rd-friday": ["2026-12-18"],
            "fourth-saturday": ["2026-12-26"],
            "last-thursday": ["2026-12-31"],
            "1st-and-3rd-friday": ["2026-12-18", "2027-01-01"],
            "2nd-and-4th-sunday": ["2026-12-27", "2027-01-10"],
        }
        for schedule, expected in cases.items():
            self.assertEqual(project([weekly(schedule)]), expected, schedule)

    def test_weekly_warns_and_keeps_confirmed_row(self):
        with self.assertLogs("rva_calendar_core.merge", "WARNING"):
            merged = dance_merge([weekly("weekly", "2026-12-16")], now_utc=NOW,
                                 reference_date=TODAY)
        self.assertEqual([e["status"] for e in merged], ["confirmed"])

    def test_cancelled_and_confirmed_slots_are_reserved(self):
        seed = weekly("every-wednesday")
        cancelled = weekly("every-wednesday", "2026-12-23", title="CANCELLED: Show")
        cancelled["status"] = "cancelled"
        confirmed = weekly("every-wednesday", "2026-12-30")
        merged = dance_merge([seed, cancelled, confirmed], now_utc=NOW, reference_date=TODAY)
        by_date = {}
        for event in merged:
            by_date.setdefault(event["date"], []).append(event["status"])
        self.assertEqual(by_date["2026-12-23"], ["cancelled"])
        self.assertEqual(by_date["2026-12-30"], ["confirmed"])
        self.assertEqual(by_date["2026-12-16"], ["projected"])

    def test_cancelled_and_projected_never_seed(self):
        for status in ("cancelled", "projected"):
            seed = weekly("every-wednesday", status=status)
            self.assertEqual(project([seed]), [], status)

    def test_source_priority_dedup(self):
        low = ev(source="eventbrite", date="2026-12-16")
        high = ev(source="dancespace", date="2026-12-16")
        merged = dance_merge([low, high], now_utc=NOW, reference_date=TODAY)
        self.assertEqual([e["source"] for e in merged], ["dancespace"])


if __name__ == "__main__":
    unittest.main()
