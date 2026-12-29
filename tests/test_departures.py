import time
import unittest
from collections import Counter
from math import hypot
from unittest.mock import patch

import departures
import landing
from test_landing import inbound
from test_shortcuts import ShortcutTest, site


def outbound(runway, past=1000, **fields):
    km = (runway.displacement_m - runway.length_m - past) / 1000
    return inbound(runway, km=km, **dict(
        {"alt_baro": 800, "baro_rate": 1500, "hex": "aabcde"}, **fields
    ))


class DepartureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.airports = site.load_airports_config()
        cls.ends = landing.load_runways(tuple(a["icao"] for a in cls.airports.values()))
        cls.runway = next(r for r in cls.ends["KLAX"] if r.name == "24L")

    def test_runway_coverage_and_unique_direction_per_view(self):
        counts = dict(lax=8, jfk=8, lga=4, lhr=4, lgw=4, cdg=8, hnd=8, nrt=4)
        for key, cfg in self.airports.items():
            ends = self.ends[cfg["icao"]]
            self.assertEqual(len(ends), counts[key])
            self.assertEqual(Counter(r.name for r in ends),
                             Counter(n for names in cfg["views"].values() for n in names))
            lat, lon, radius = landing.coverage(ends)
            for r in ends:
                with self.subTest(airport=key, runway=r.name):
                    self.assertLess(hypot(*landing.offsets(lat, lon, r.lat, r.lon))
                                    + landing.APPROACH_M, radius * 1852)
                    rows, _ = departures.detect([outbound(r)], ends, 0, {}, 1000)
                    self.assertEqual(len(rows), 1)
                    self.assertEqual(rows[0]["runway"], r.name)
                    self.assertEqual(rows[0]["status"], "detected")
                    self.assertEqual(rows[0]["distance_reference"], "past_end")
                    self.assertEqual(rows[0]["distance_km"], 1)

    def test_screen_positions_and_uncertain_climb(self):
        dal = dict(flight="DAL65", lat=33.945595, lon=-118.443629, track=263, gs=171, alt_baro=800)
        rows, history = departures.detect([dal], self.ends["KLAX"], 0, {}, 1000)
        self.assertEqual(rows[0]["status"], "possible")
        self.assertIsNone(rows[0]["vertical_rate_fpm"])
        self.assertIsNone(rows[0]["icao"])
        self.assertFalse(history)
        rows, _ = departures.detect([dict(dal, geom_rate=1100)], self.ends["KLAX"], 0, {}, 1000)
        self.assertEqual(rows[0]["status"], "detected")
        self.assertEqual(rows[0]["runway"], "24L")
        jal = dict(flight="JAL670", lat=35.526696, lon=139.792638, track=330, gs=128, alt_baro=150)
        for rate in [None, -750, 1300]:
            rows, _ = departures.detect([dict(jal, baro_rate=rate)], self.ends["RJTT"], 0, {}, 1000)
            self.assertFalse(rows)
        self.assertEqual(landing.approaches([dict(jal, baro_rate=-750)], self.ends["RJTT"], 0)[0]["runway"], "34L")

    def test_initial_climb_before_runway_end(self):
        r = self.runway
        ac = outbound(r, past=-1000, seen_pos=2, alt_baro=280)
        rows, _ = departures.detect([ac], [r], 2, {}, 1000)
        self.assertEqual(rows[0]["distance_reference"], "before_end")
        self.assertEqual(rows[0]["distance_km"], 0.7)
        self.assertEqual(rows[0]["altitude_ft"], 380)

    def test_reject_ground_level_descent_overflight_crossing_and_stale(self):
        r = self.runway
        for fields in [{"alt_baro": "ground", "alt_geom": 500}, {"alt_baro": 5200},
                       {"track": 194}, {"baro_rate": -500}, {"geom_rate": 0},
                       {"seen_pos": 16}, {"gs": 20}, {"past": 11000}, {"lateral": 500},
                       {"baro_rate": None, "lateral": 210}]:
            with self.subTest(fields=fields):
                self.assertEqual(departures.detect([outbound(r, **fields)], [r], 0, {}, 1000), ([], {}))

    def test_history_only_keeps_recent_strong_matches_once(self):
        r = self.runway
        ac = outbound(r)
        rows, history = departures.detect([ac, ac], [r], 0, {}, 1000)
        self.assertEqual(len(rows), 1)
        for t, rate in [(1030, 1200), (1060, 100)]:
            rows, history = departures.detect([dict(ac, baro_rate=rate)], [r], 0, history, t)
            self.assertFalse(departures.recent(history, t))
        _, history = departures.detect([], [r], 0, history, 1090)
        self.assertEqual([r["lastSeenAt"] for r in departures.recent(history, 1090)], [1030])
        self.assertFalse(departures.recent(history, 1330))
        for i in range(8):
            _, history = departures.detect([dict(ac, hex=str(i))], [r], 0, history, 1400 + i)
        _, history = departures.detect([], [r], 0, history, 1410)
        self.assertEqual([r["lastSeenAt"] for r in departures.recent(history, 1410)], list(range(1407, 1402, -1)))
        self.assertEqual(departures.detect([], [r], 0, history, 1800), ([], {}))


@patch.object(site, "DEV", "True")
class TrafficTest(ShortcutTest):
    def setUp(self):
        super().setUp()
        site._dev_airports.clear()
        self.addCleanup(site._dev_airports.clear)
        self.runway = next(r for r in landing.load_runways(("KLAX",))["KLAX"] if r.name == "24L")

    def test_shared_fields_history_and_legacy(self):
        self.snapshot.return_value = {"aircraft": [
            outbound(self.runway, flight="UAL98", year=2018, ownOp="A TRUSTEE"),
            inbound(self.runway, flight="AFR41", hex="781DD7"),
        ]}
        url = "/cached?code=lax"
        dep = self.client.get(url + "&mode=departures").json()
        arr = self.client.get(url + "&mode=landing").json()
        self.assertEqual(dep.keys(), arr.keys())
        self.assertEqual(dep["results"][0].keys(), arr["results"][0].keys())
        self.assertEqual(dep["results"][0]["airline"], "United Airlines")
        self.assertEqual(dep["results"][0]["route"]["destination"]["code"], "MEL")
        self.assertEqual(dep["results"][0]["year"], 2018)
        self.assertEqual(arr["results"][0]["airline"], "Air France")
        self.assertEqual(dep["results"][0]["icao"], "aabcde")
        self.assertEqual(arr["results"][0]["icao"], "781dd7")
        self.assertFalse(dep["recent"])
        self.assertEqual(arr["results"][0]["distance_reference"], "threshold")
        self.assertEqual(dep["results"][0]["vertical_rate_fpm"], 1500)
        self.assertEqual(arr["results"][0]["vertical_rate_fpm"], -700)
        self.assertFalse(self.client.get(url + "&mode=departures&view=east_alt").json()["results"])
        legacy = self.client.get(url).json()
        self.assertNotIn("departureHistory", legacy)
        self.assertIn("UAL98", legacy["results"][0]["message"])
        self.fetch.assert_called_once()

        self.snapshot.return_value = {"aircraft": []}
        site._dev_airports["lax"]["updatedAt"] -= 61
        next_dep = self.client.get(url + "&mode=departures&view=west_primary").json()
        self.assertEqual(self.fetch.call_count, 2)
        self.assertFalse(next_dep["results"])
        self.assertEqual(next_dep["recent"], [dict(dep["results"][0], lastSeenAt=dep["updatedAt"])])
        self.assertFalse(self.client.get(url + "&mode=landing").json()["recent"])

    def test_provider_failure_does_not_replace_snapshot(self):
        url = "/cached?code=lax&mode=departures"
        self.snapshot.return_value = {"aircraft": [outbound(self.runway)]}
        self.client.get(url)
        site._dev_airports["lax"]["updatedAt"] -= 61
        for data in [{}, {"aircraft": [], "now": time.time() - 60}]:
            self.snapshot.return_value = data
            self.assertEqual(self.client.get(url).status_code, 502)
            self.assertTrue(site._dev_airports["lax"]["departures"])
