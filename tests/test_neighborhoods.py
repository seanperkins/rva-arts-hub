import json
from pathlib import Path
import subprocess
import unittest

from hub_lib.neighborhoods import NEIGHBORHOODS, NEIGHBORHOOD_IDS, classify_neighborhood

ROOT = Path(__file__).resolve().parents[1]


class NeighborhoodTest(unittest.TestCase):
    def classify_at(self, lat, lng, **event_fields):
        event = {"address": "123 Test St", "venueKey": "test", **event_fields}
        return classify_neighborhood(event, {"test": {"lat": lat, "lng": lng}})

    def test_manual_override_requires_exact_canonical_slug(self):
        event = {"address": "200 W Marshall St", "neighborhood": "greater-rva"}
        self.assertEqual(classify_neighborhood(event), "greater-rva")
        for override in ("Greater-RVA", "unknown", False, ["greater-rva"], None):
            with self.subTest(override=override):
                self.assertEqual(classify_neighborhood({**event, "neighborhood": override}), "arts-district")

    def test_landmarks_by_street_and_by_venue_name(self):
        examples = (
            ("arts-district", "200  West Marshall Street, Richmond, VA 23220", "Gallery 5"),
            ("arts-district", "1609 W Broad St, Richmond, VA 23220", "Firehouse Theatre"),
            ("arts-district", "8 W Broad St", "Coalition Theater"),
            ("arts-district", "601 W Broad St, Richmond, VA 23220", "ICA"),
            ("arts-district", "319 W Broad St", "1708 Gallery"),
            ("arts-district", "401 E Grace St", "Sandman"),
            ("arts-district", "308 E Grace St", "Godfrey’s"),
            ("arts-district", "309 E Broad St", "Ember"),
            ("arts-district", "300 E Broad St", "Basement"),
            ("arts-district", "403 N 3rd St", "Greater Richmond Convention Center"),
            ("scotts-addition", "3110 W. Leigh St.", "Strangeways Brewing"),
            ("scotts-addition", "1509B Belleville St", "Veil Brewing"),
            ("scotts-addition", "4811 Bethlehem Road", "Blue Bee Cider"),
            ("scotts-addition", "2410 Ownby Lane", "Hardywood"),
            ("scotts-addition", "1300 Altamont Avenue", "Richmond Triangle Players"),
            ("museum-district", "200 North Arthur Ashe Boulevard, Richmond, VA 23220", "VMFA"),
            ("museum-district", "3000 Cutshaw Ave", "Host of Sparrows"),
            ("the-fan", "1812 W Main St, Richmond, VA 23220", "VisArts"),
            ("the-fan", "1 N Lombardy St, Richmond, VA 23220", "Small Friend"),
            ("carytown", "2908 W Cary St", "Byrd Theatre"),
            ("carytown", "2913 W Cary St", "Shelf Life Books"),
            ("carytown", "3108 W Cary St", "Révéler"),
            ("carytown", "3108 W Cary St", "Reveler"),
            ("carytown", "3166 W Cary St", "Babe's of Carytown"),
            ("manchester", "212 W 6th St", "Basic City"),
            ("manchester", "1800 Decatur St", "Crescent Collective"),
            ("manchester", "109 W 15th St", "Studio Two Three"),
            ("manchester", "320 Hull St", "Art Works"),
            ("shockoe", "1914 E Main St", "Poe Museum"),
            ("shockoe", "1312 E Cary St", "Fountain Bookstore"),
            ("shockoe", "110 N 18th St", "DreamHaus"),
            ("shockoe", "117 N 18th St", "Fallout"),
            ("shockoe", "2113 E Main St", "Grandstaff & Stein"),
            ("northside", "322 W Brookland Park Blvd", "Scrap RVA"),
        )
        for slug, address, location in examples:
            with self.subTest(address=address, location=location):
                self.assertEqual(self.classify_at(37.545, -77.450, address=address), slug)
                self.assertEqual(classify_neighborhood({"address": "Richmond, VA", "location": location}), slug)

        event = {"address": "3000 Cutshaw Ave", "location": "Strangeways Brewing"}
        self.assertEqual(classify_neighborhood(event), "museum-district")

    def test_coarse_addresses_skip_city_and_outer_coordinates(self):
        for address in ("", None, "Richmond, VA", "TBA", "Online", "Various", "Richmond, VA 23220"):
            for point in ((37.5385, -77.4343), (37.65, -77.51)):
                with self.subTest(address=address, point=point):
                    self.assertEqual(self.classify_at(*point, address=address), "")

    def test_central_grid_covers_all_eleven_city_neighborhoods(self):
        observed = set()
        for lat in range(37500, 37591, 5):
            for lng in range(-77520, -77399, 5):
                point = lat / 1000, lng / 1000
                with self.subTest(point=point):
                    slug = self.classify_at(*point)
                    self.assertIn(slug, NEIGHBORHOOD_IDS[:-1])
                    observed.add(slug)
        self.assertEqual(observed, set(NEIGHBORHOOD_IDS[:-1]))

    def test_landmark_coordinates_and_adjacent_neighborhoods(self):
        for point, slug in (
            ((37.545, -77.440), "arts-district"),
            ((37.5696, -77.4712), "scotts-addition"),
            ((37.550, -77.464), "the-fan"),
            ((37.5597, -77.4794), "museum-district"),
            ((37.553, -77.481), "carytown"),
            ((37.526, -77.442), "manchester"),
            ((37.534, -77.427), "shockoe"),
            ((37.532, -77.416), "church-hill"),
            ((37.577, -77.446), "northside"),
            ((37.560, -77.510), "near-west-end"),
            ((37.520, -77.476), "southside"),
        ):
            with self.subTest(point=point):
                self.assertEqual(self.classify_at(*point), slug)

    def test_shared_edges_use_canonical_precedence(self):
        for point, slug in (
            ((37.5656, -77.47725), "scotts-addition"),  # Broad
            ((37.55815, -77.4725), "the-fan"),         # Arthur Ashe Boulevard
            ((37.545, -77.44802771084337), "arts-district"),  # Belvidere
            ((37.555, -77.43675), "arts-district"),   # I-95
            ((37.5324, -77.4497), "arts-district"),   # James River at Lee Bridge
        ):
            with self.subTest(point=point):
                self.assertEqual(self.classify_at(*point), slug)
        self.assertEqual(self.classify_at(37.5319, -77.4495), "manchester")

    def test_text_fallback_uses_word_boundaries_and_rejects_ambiguous_zips(self):
        for location, slug in (
            ("Tiffany", ""), ("Fan", ""), ("Carytownish", ""),
            ("Scotts Addition", "scotts-addition"), ("Scott’s Addition", "scotts-addition"),
            ("Carytown", "carytown"), ("Shockoe Bottom", "shockoe"), ("Manchester", "manchester"),
            ("Church Hill", "church-hill"), ("The Fan", "the-fan"),
            ("Arts District", "arts-district"), ("Jackson Ward", "arts-district"),
            ("Museum District", "museum-district"), ("Brookland Park", "northside"),
            ("Forest Hill", "southside"),
        ):
            with self.subTest(location=location):
                self.assertEqual(classify_neighborhood({"location": location}), slug)

        for address in ("Henrico, VA", "Bon Air, VA", "Richmond, VA 23229", "Richmond, VA 23060"):
            with self.subTest(address=address):
                self.assertEqual(classify_neighborhood({"address": address}), "greater-rva")
        for zip_code in ("23219", "23220", "23221", "23223", "23230"):
            with self.subTest(zip_code=zip_code):
                self.assertEqual(classify_neighborhood({"address": f"123 Test St, Richmond, VA {zip_code}"}), "")
        self.assertEqual(self.classify_at(37.65, -77.51, location="The Fan"), "the-fan")
        self.assertEqual(self.classify_at(37.545, -77.440, location="The Fan"), "arts-district")

    def test_metro_box_is_inclusive_and_requires_numeric_coordinates(self):
        for point in ((37.25, -77.75), (37.80, -77.15), (37.65, -77.51)):
            with self.subTest(point=point):
                self.assertEqual(self.classify_at(*point), "greater-rva")
        for point in ((37.24, -77.5), (37.81, -77.5), (37.6, -77.76), (37.6, -77.14),
                      ("37.65", -77.51), (37.65, None), (float("nan"), -77.51),
                      (37.65, float("inf")), (True, -77.51)):
            with self.subTest(point=point):
                self.assertEqual(self.classify_at(*point), "")

    def test_javascript_registry_matches_python(self):
        registry_json = subprocess.check_output(
            ["node", "--input-type=module", "-e",
             "import { NEIGHBORHOODS, NEIGHBORHOOD_IDS } from './site/filter-engine.mjs';"
             "console.log(JSON.stringify([NEIGHBORHOODS, NEIGHBORHOOD_IDS]));"],
            cwd=ROOT, text=True,
        )
        self.assertEqual(json.loads(registry_json), [list(NEIGHBORHOODS), list(NEIGHBORHOOD_IDS)])
