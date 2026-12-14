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

    def test_cross_source_merge_combines_venue_details_and_ticket_url(self):
        firehouse = ev(
            source="firehouse",
            title="Burlesque Right Meow: Twisted Tassels: A Metal Burlesque Awakening",
            date="2027-01-09",
            startTime="20:00",
            endTime=None,
            location="Firehouse Theatre",
            address="1609 West Broad Street, Richmond, VA 23220",
            cost="$20 in advance, $25 day of show; $30 VIP",
            costValue=20,
            url="https://www.firehousetheatre.org/events/burlesque-right-meow-twisted-tassels",
            description="Full show description from Firehouse Theatre.",
            tags=["themed", "adult"],
            registrationStatus="available",
        )
        linktree = ev(
            source="brm-linktree",
            title="Twisted Tassels: A Metal Burlesque Awakening",
            date="2027-01-09",
            startTime=None,
            endTime=None,
            location="Firehouse Theatre",
            address="Richmond, VA",
            cost="",
            costValue=None,
            url="https://firehousetheatre.ludus.com/200560922",
            description="Short linktree blurb.",
            tags=["variety", "adult"],
            registrationStatus="unknown",
        )
        domains = {
            "firehouse": {"firehousetheatre.org", "ludus.com"},
            "brm-linktree": {"linktr.ee", "ludus.com"},
        }
        for rows in ([firehouse, linktree], [linktree, firehouse]):
            merged = self.merge(
                [], rows, venue_aliases=BURLESQUE_VENUE_ALIASES, source_allowed_domains=domains
            )
            self.assertEqual(len(merged), 1)
            item = merged[0]
            self.assertEqual(item["source"], "firehouse")
            self.assertEqual(item["startTime"], "20:00")
            self.assertEqual(item["cost"], "$20 in advance, $25 day of show; $30 VIP")
            self.assertEqual(item["costValue"], 20)
            self.assertEqual(item["address"], "1609 West Broad Street, Richmond, VA 23220")
            self.assertEqual(item["url"], "https://firehousetheatre.ludus.com/200560922")
            self.assertEqual(item["registrationStatus"], "available")
            self.assertEqual(set(item["tags"]), {"themed", "adult", "variety"})

    def test_cross_source_merge_respects_source_allowed_domains_for_url(self):
        firehouse = ev(
            source="firehouse",
            title="Twisted Tassels",
            date="2027-01-09",
            startTime="20:00",
            location="Firehouse Theatre",
            address="1609 W Broad St, Richmond, VA 23220",
            cost="$20",
            costValue=20,
            url="https://www.firehousetheatre.org/events/twisted-tassels",
        )
        linktree = ev(
            source="brm-linktree",
            title="Twisted Tassels",
            date="2027-01-09",
            startTime=None,
            location="Firehouse Theatre",
            address="Richmond, VA",
            cost="",
            costValue=None,
            url="https://firehousetheatre.ludus.com/200560922",
        )
        # firehouse does NOT allow ludus.com -> keep firehouse's own URL so validation stays green
        domains = {
            "firehouse": {"firehousetheatre.org"},
            "brm-linktree": {"linktr.ee", "ludus.com"},
        }
        merged = self.merge(
            [], [firehouse, linktree], venue_aliases=BURLESQUE_VENUE_ALIASES, source_allowed_domains=domains
        )
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["url"], "https://www.firehousetheatre.org/events/twisted-tassels")

    def test_cross_source_merge_collapses_doors_vs_showtime_and_venue_aliases(self):
        brm = ev(
            source="burlesque-right-meow",
            title="Pours and Pasties Burlesque and Variety Show",
            date="2026-12-19",
            startTime=None,
            location="Strangeways Brewing",
            address="Scott's Addition, Richmond, VA",
            cost="",
            costValue=None,
            url="https://buytickets.at/burlesquerightmeowllc/2512512",
        )
        cw = ev(
            source="richmond-cultureworks",
            title="Pours and Pasties Burlesque and Variety Show!",
            date="2026-12-19",
            startTime="20:30",
            location="Strangeways Brewing RVA – Scott's Addition",
            address="3110 W Leigh St, Richmond, VA 23230",
            cost="$15 - $22",
            costValue=15,
            url="https://calendar.richmondcultureworks.org/events/pours-and-pasties/",
        )
        merged = self.merge([], [brm, cw], venue_aliases=BURLESQUE_VENUE_ALIASES)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["startTime"], "20:30")
        self.assertEqual(merged[0]["cost"], "$15 - $22")
        self.assertEqual(merged[0]["costValue"], 15)
        self.assertEqual(merged[0]["address"], "3110 W Leigh St, Richmond, VA 23230")
        self.assertEqual(merged[0]["url"], "https://buytickets.at/burlesquerightmeowllc/2512512")

    def test_same_venue_distinct_shows_same_day_do_not_collapse(self):
        matinee = ev(
            source="gallery5",
            title="Sunday Brunch Comedy",
            date="2026-12-20",
            startTime="13:00",
            endTime="15:00",
            location="Gallery5",
            address="200 W Marshall St, Richmond, VA 23220",
        )
        evening = ev(
            source="gallery5",
            title="Winter Burlesque Revue",
            date="2026-12-20",
            startTime="20:00",
            endTime="23:00",
            location="Gallery5",
            address="200 W Marshall St, Richmond, VA 23220",
        )
        merged = self.merge([], [matinee, evening], venue_aliases=BURLESQUE_VENUE_ALIASES)
        self.assertEqual(len(merged), 2)

    def test_doors_vs_showtime_same_title_collapses(self):
        doors = ev(
            source="gallery5",
            title="Briney Brunch Variety Show",
            date="2026-12-20",
            startTime="13:00",
            location="Gallery5",
            address="200 W Marshall St, Richmond, VA 23220",
            url="https://gallery5arts.org/calendar/briney-brunch",
        )
        show = ev(
            source="gallery5",
            title="Briney Brunch Variety Show",
            date="2026-12-20",
            startTime="14:00",
            location="Gallery5",
            address="200 W Marshall St, Richmond, VA 23220",
            url="https://www.eventbrite.com/e/briney-brunch-123",
        )
        merged = self.merge([], [doors, show], venue_aliases=BURLESQUE_VENUE_ALIASES)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["url"], "https://www.eventbrite.com/e/briney-brunch-123")

    def test_producer_label_at_venue_merges_with_specific_show_title(self):
        venue_row = ev(
            source="basic-city",
            title="Burlesque Right Meow",
            date="2027-01-29",
            startTime="19:30",
            endTime="22:00",
            location="Basic City RVA",
            address="212 W 6th St, Richmond, VA 23224",
            cost="",
            costValue=None,
            url="https://basiccityrva.com/calendar",
            description="Burlesque Right Meow show listed on the Basic City RVA public events calendar.",
        )
        brm_row = ev(
            source="brm-linktree",
            title="The Reveal Revue: A Night Of Budding Burlesque Performances",
            date="2027-01-29",
            startTime=None,
            endTime=None,
            location="Basic City Beer Co",
            address="Richmond, VA",
            cost="$15",
            costValue=15,
            url="https://buytickets.at/burlesquerightmeowllc/2506569",
            description="A night of budding burlesque performances presented by Burlesque Right Meow.",
        )
        merged = self.merge([], [venue_row, brm_row], venue_aliases=BURLESQUE_VENUE_ALIASES)
        self.assertEqual(len(merged), 1)
        item = merged[0]
        self.assertEqual(item["title"], "The Reveal Revue: A Night Of Budding Burlesque Performances")
        self.assertEqual(item["startTime"], "19:30")
        self.assertEqual(item["cost"], "$15")
        self.assertEqual(item["costValue"], 15)
        self.assertEqual(item["address"], "212 W 6th St, Richmond, VA 23224")
        self.assertEqual(item["url"], "https://buytickets.at/burlesquerightmeowllc/2506569")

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
