import unittest
from datetime import datetime, timedelta, timezone

from rva_calendar_core.schema import (
    DANCE_STYLES, PROFILES, is_active_at, is_safe_http_url, is_tentative, normalize_event,
    occurrence_discriminator, resolve_effective_window,
)
from rva_calendar_core.validate import build_source_allowed_domains, validate_events

NOW = datetime(2026, 12, 14, 17, 0, tzinfo=timezone.utc)


def utc(*args):
    return datetime(*args, tzinfo=timezone.utc)


def arts(**over):
    event = {
        "source": "gallery5", "sourceUrl": "https://gallery5arts.org/calendar",
        "title": "Show", "date": "2026-12-20", "startTime": "20:00", "endTime": "23:00",
        "location": "Gallery5", "address": "200 W Marshall St, Richmond, VA 23220",
        "url": "https://gallery5arts.org/show",
    }
    event.update(over)
    return event


def dance(**over):
    event = arts(
        source="tadams", sourceUrl="https://tadamsva.org/dances/", url="https://tadamsva.org/d/1",
        description="Dance", danceStyles=["contra"], eventType="social", level="all-levels",
        status="confirmed",
    )
    event.update(over)
    return event


class NormalizeTests(unittest.TestCase):
    def test_unescape_controls_and_unknown_keys_round_trip(self):
        out = normalize_event(arts(
            title="  Tom &amp; Jerry\x00\r\n  Night ", location="Our Saviour&#8217;s",
            description="a\r\nb\x07", tentativeReason="TBD", vertical={"x": 1},
        ), "burlesque")
        self.assertEqual(out["title"], "Tom & Jerry Night")
        self.assertEqual(out["location"], "Our Saviour’s")
        self.assertEqual(out["description"], "a\nb")
        self.assertEqual(out["tentativeReason"], "TBD")
        self.assertEqual(out["vertical"], {"x": 1})

    def test_core_defaults(self):
        out = normalize_event({"source": "a"}, "figure-drawing")
        for key in ("source", "sourceUrl", "title", "date", "endDate", "startTime", "endTime",
                    "location", "address", "cost", "costValue", "url", "description", "status",
                    "registrationStatus"):
            self.assertIn(key, out)
        self.assertEqual((out["status"], out["registrationStatus"], out["tags"]),
                         ("confirmed", "unknown", []))

    def test_tentative_is_synchronized(self):
        for over in ({"status": "tentative"}, {"tentative": True}):
            out = normalize_event(arts(**over), "burlesque")
            self.assertTrue(is_tentative(out))
            self.assertEqual((out["status"], out["tentative"]), ("tentative", True))

    def test_discriminator_includes_address_location_and_title(self):
        a = arts(address="100 Main St", location="Basic City")
        self.assertNotEqual(occurrence_discriminator(a),
                            occurrence_discriminator({**a, "address": "212 Main St"}))
        self.assertNotEqual(occurrence_discriminator(a),
                            occurrence_discriminator({**a, "location": "Other"}))
        self.assertNotEqual(occurrence_discriminator(a),
                            occurrence_discriminator({**a, "title": "Other"}))
        self.assertEqual(occurrence_discriminator(a),
                         occurrence_discriminator({**a, "address": "100 Main Street"}))

    def test_safe_urls(self):
        self.assertTrue(is_safe_http_url("https://example.com/a?b=1"))
        for bad in ("javascript:alert(1)", "data:text/html,x", "vbscript:x", "//evil.com/x",
                    "https:///nohost", "https://a.com/\r\nX", "https://a.com/\x00",
                    "https://evil.com\\@eventbrite.com/", "https://a.com:abc/", "", None):
            self.assertFalse(is_safe_http_url(bad), bad)


class WindowTests(unittest.TestCase):
    def window(self, **over):
        return resolve_effective_window(arts(**over))

    def test_spring_forward_elapsed_default(self):
        _, end_local, _, end_utc = self.window(date="2027-03-14", startTime="01:30", endTime=None)
        self.assertEqual(end_utc, utc(2027, 3, 14, 8, 30))
        self.assertEqual((end_local.hour, end_local.minute, end_local.tzname()), (4, 30, "EDT"))

    def test_fall_back_elapsed_default_stays_active(self):
        event = arts(date="2027-11-07", startTime="00:30", endTime=None)
        _, end_local, _, end_utc = resolve_effective_window(event)
        self.assertEqual(end_utc, utc(2027, 11, 7, 6, 30))
        self.assertEqual((end_local.hour, end_local.minute, end_local.fold), (1, 30, 1))
        self.assertTrue(is_active_at(event, utc(2027, 11, 7, 5, 45)))
        self.assertFalse(is_active_at(event, utc(2027, 11, 7, 6, 31)))

    def test_overnight_rollover(self):
        for start, end, expected in (("19:00", "02:00", (15, 2)), ("23:00", "01:00", (15, 1)),
                                     ("23:00", None, (15, 1))):
            _, end_local, _, _ = self.window(date="2026-12-14", startTime=start, endTime=end)
            self.assertEqual((end_local.day, end_local.hour), expected)
        late = arts(date="2026-12-13", startTime="23:00", endTime="01:00")
        self.assertTrue(is_active_at(late, utc(2026, 12, 14, 5, 15)))  # 00:15 EST

    def test_contradictory_endpoint_raises(self):
        for end in ("20:00", "19:00"):
            with self.assertRaises(ValueError):
                self.window(endDate="2026-12-20", endTime=end)
        result = validate_events([arts(endDate="2026-12-20", endTime="19:00")], "burlesque",
                                 now_utc=NOW)
        self.assertEqual((result.ok, len(result.quarantined)), (False, 1))

    def test_all_day_and_tba(self):
        _, end_local, _, _ = self.window(startTime=None, endTime=None, endDate="2026-12-22")
        self.assertEqual((end_local.day, end_local.hour, end_local.minute), (22, 23, 59))
        self.assertIsNone(self.window(date=None, dateTBA=True))
        self.assertTrue(is_active_at({"dateTBA": True}, NOW))


class ValidateTests(unittest.TestCase):
    def check(self, events, profile="burlesque", **kw):
        kw.setdefault("now_utc", NOW)
        return validate_events(events, profile, **kw)

    def test_profiles(self):
        self.assertEqual((PROFILES["burlesque"].allow_empty, PROFILES["burlesque"].allow_empty_url),
                         (True, True))
        self.assertEqual((PROFILES["dance"].allow_empty, PROFILES["dance"].allow_empty_url),
                         (False, False))
        self.assertEqual(len(PROFILES["dance"].required_fields), 13)
        self.assertEqual(len(DANCE_STYLES), 18)
        self.assertTrue(self.check([arts(url="")]).ok)
        self.assertTrue(self.check([arts(url="")], "figure-drawing").ok)
        self.assertFalse(self.check([dance(url="")], "dance").ok)

    def test_dance_requires_every_field(self):
        self.assertTrue(self.check([dance()], "dance").ok)
        for name in PROFILES["dance"].required_fields:
            event = dance()
            del event[name]
            self.assertFalse(self.check([event], "dance").ok, name)

    def test_dance_enums_and_geo(self):
        for over in ({"danceStyles": ["polka"]}, {"eventType": "party"}, {"level": "pro"},
                     {"status": "tentative"}, {"address": "1 Main St, Boston, MA 02101"},
                     {"address": "1 Main St, Richmond, CA 94801", "location": "Hall"}):
            self.assertFalse(self.check([dance(**over)], "dance").ok, over)
        for over in ({"address": "1 Main St, Richmond, VA"}, {"address": "Henrico, Virginia"},
                     {"address": "somewhere", "location": "West End Ballroom"}):
            self.assertTrue(self.check([dance(**over)], "dance").ok, over)

    def test_field_errors(self):
        for over in ({"source": "Bad Source"}, {"sourceUrl": "ftp://x"}, {"title": " "},
                     {"date": "2026-02-30"}, {"date": None}, {"date": "2029-01-01"},
                     {"startTime": "25:00"}, {"costValue": -1}, {"costValue": float("nan")},
                     {"costValue": True}, {"url": "javascript:alert(1)"}, {"status": "maybe"},
                     {"registrationStatus": "nope"}, {"tags": "x"}, {"title": 5},
                     {"endDate": "2026-12-01"}, {"status": ["x"]}):
            result = self.check([arts(**over)])
            self.assertEqual(len(result.quarantined), 1, over)
        self.assertTrue(self.check([arts(date=None, dateTBA=True)]).ok)

    def test_quarantine_ratio_strict_and_empty(self):
        good, bad = arts(), arts(url="javascript:x")
        half = self.check([good, bad])
        self.assertEqual((half.ok, len(half.events), len(half.quarantined)), (True, 1, 1))
        self.assertFalse(self.check([good, bad, bad]).ok)
        self.assertFalse(self.check([good, good, bad], strict=True).ok)
        self.assertFalse(self.check([]).ok)
        self.assertTrue(self.check([], allow_empty=True).ok)
        self.assertTrue(self.check({"events": [good]}).ok)
        self.assertFalse(self.check({"nope": []}, allow_empty=True).ok)

    def test_domain_allowlist_fails_closed(self):
        domains = build_source_allowed_domains([
            {"id": "gallery5", "url": "https://www.gallery5arts.org/calendar",
             "allowedDomains": ["eventbrite.com"]},
            {"id": "tadams", "startUrl": "https://tadamsva.org/dances/"},
        ])
        self.assertEqual(domains["gallery5"], {"gallery5arts.org", "eventbrite.com"})
        self.assertEqual(domains["tadams"], {"tadamsva.org"})
        for url in ("https://www.eventbrite.com/e/1", "https://tickets.eventbrite.com/e/1"):
            self.assertTrue(self.check([arts(url=url)], source_allowed_domains=domains).ok)
        for over in ({"url": "https://evil-eventbrite.com/e/1"},
                     {"url": "https://tinyurl.com/sadqueer"}, {"source": "unknown"},
                     {"sourceUrl": "https://evil.com/"}):
            result = self.check([arts(**over)], source_allowed_domains=domains)
            self.assertEqual(len(result.quarantined), 1, over)
        self.assertTrue(self.check([arts(url="https://anything.test/x")]).ok)


class RegressionGuardTests(unittest.TestCase):
    def guard(self, before, after, **kw):
        previous = [arts(title=f"p{i}") for i in range(before)]
        new = [arts(title=f"n{i}") for i in range(after)]
        return validate_events(new, "burlesque", previous_events=previous, now_utc=NOW, **kw)

    def test_floor_formula(self):
        self.assertTrue(self.guard(11, 5).ok)
        self.assertFalse(self.guard(11, 4).ok)
        self.assertTrue(self.guard(10, 5).ok)
        self.assertFalse(self.guard(10, 4).ok)
        self.assertTrue(self.guard(11, 4, allow_regression=True).ok)

    def test_drop_to_zero_needs_both_flags(self):
        self.assertFalse(self.guard(1, 0, allow_empty=True).ok)
        self.assertFalse(self.guard(1, 0, allow_regression=True).ok)
        self.assertTrue(self.guard(1, 0, allow_empty=True, allow_regression=True).ok)

    def test_expired_baseline_does_not_block(self):
        previous = [dance(date="2026-05-27", title=f"may{i}") for i in range(51)]
        result = validate_events([dance()], "dance", previous_events=previous, now_utc=NOW)
        self.assertTrue(result.ok, result.errors)

    def test_projected_rows_ignored_before_projection(self):
        previous = [dance(title="a")] + [
            dance(title=f"p{i}", status="projected",
                  date=(NOW.date() + timedelta(days=7 * i + 1)).isoformat())
            for i in range(4)
        ]
        self.assertTrue(validate_events(
            [dance()], "dance", previous_events=previous, now_utc=NOW,
            compare_projected=False).ok)
        self.assertFalse(validate_events(
            [dance()], "dance", previous_events=previous, now_utc=NOW,
            compare_projected=True).ok)

    def test_tba_bad_types_cross_profile_dst_gap_and_slug_newline(self):
        # Unhashable startTime on dateTBA and invalid cross-profile fields rejected strictly
        bad_tba = arts(date=None, dateTBA=True, startTime=["20:00"])
        self.assertFalse(validate_events([bad_tba], "burlesque", strict=True, now_utc=NOW).ok)
        bad_styles = arts(danceStyles=1)
        self.assertFalse(validate_events([bad_styles], "burlesque", strict=True, now_utc=NOW).ok)
        bad_dance_tags = dance(tags=1)
        self.assertFalse(validate_events([bad_dance_tags], "dance", strict=True, now_utc=NOW).ok)
        # Falsey container endpoints on timed Dance events rejected strictly
        self.assertFalse(validate_events([dance(startTime=[])], "dance", strict=True, now_utc=NOW).ok)
        self.assertFalse(validate_events([dance(endTime={})], "dance", strict=True, now_utc=NOW).ok)
        # Spring-forward DST gap producing non-positive UTC interval rejected
        dst_gap = arts(date="2027-03-14", startTime="02:30", endTime="03:00")
        self.assertFalse(validate_events([dst_gap], "burlesque", strict=True, now_utc=NOW).ok)
        # Trailing newline in source slug rejected (fullmatch, not match)
        bad_slug = arts(source="gallery5\n")
        self.assertFalse(validate_events([bad_slug], "burlesque", strict=True, now_utc=NOW).ok)
        # Unicode line separators rejected in URLs
        bad_url = arts(url="https://gallery5arts.org/e\u2028X-EVIL:1")
        self.assertFalse(validate_events([bad_url], "burlesque", strict=True, now_utc=NOW).ok)


if __name__ == "__main__":
    unittest.main()
