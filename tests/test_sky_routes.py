import unittest
from unittest.mock import patch

from aircraft import sky_guide
from heard import SMART_NO_MATCH
from routes import flight_route
from test_shortcuts import ShortcutTest
import routes


FLIGHT = dict(flight="BAW283 ", desc="BOEING 777-300ER", lat=33.94, lon=-118.38,
              alt_geom=3281, gs=145, track=270, baro_rate=-700)


class SkyTest(unittest.TestCase):
    def test_left_and_right_depend_on_where_the_observer_faces(self):
        westbound = sky_guide(FLIGHT, 1, 0, 0)
        self.assertEqual(westbound["elevation_deg"], 45)
        self.assertEqual(westbound["look"], "Look north")
        self.assertEqual(westbound["motion"], "right to left")
        self.assertEqual(sky_guide(FLIGHT, 1, 180, 0)["motion"], "left to right")
        self.assertEqual(sky_guide(FLIGHT, 1, 359, 0)["look"], "Look north")
        for bearing in (90, 270):
            self.assertIsNone(sky_guide(FLIGHT, 1, bearing, 0)["motion"])

    def test_overhead_missing_data_and_elevation(self):
        zenith = sky_guide(FLIGHT, 0, 0, 0)
        self.assertEqual(zenith["look"], "Look straight up")
        self.assertIsNone(zenith["motion"])
        self.assertIsNone(sky_guide(FLIGHT, 1, 0, 4000))
        self.assertIsNone(sky_guide({}, 1, 0, 0))
        for fields in (dict(gs=1), dict(track=None)):
            self.assertIsNone(sky_guide(dict(FLIGHT, **fields), 1, 0, 0)["motion"])


class RouteTest(unittest.TestCase):
    def test_exact_callsign_and_airport_direction(self):
        route = flight_route(FLIGHT)
        self.assertEqual(route["origin"], dict(code="LHR", city="London", country="GB"))
        self.assertEqual(route["destination"], dict(code="LAX", city="Los Angeles", country="US"))
        self.assertTrue(route["estimated"])
        self.assertEqual(flight_route(FLIGHT, arriving="LAX"), route)
        self.assertIsNone(flight_route(FLIGHT, departing="LAX"))
        self.assertIsNone(flight_route(FLIGHT, arriving="JFK"))
        self.assertEqual(flight_route(dict(flight="ual98"), departing="LAX")["destination"]["code"], "MEL")

    def test_reject_registration_unknown_or_implausible_flight(self):
        for update in (dict(r="BA-W283"), dict(flight="N12345"), dict(flight=""),
                       dict(flight="BAW283X"), dict(lat=0, lon=0), dict(baro_rate=1500)):
            with self.subTest(update=update):
                self.assertIsNone(flight_route(dict(FLIGHT, **update)))
        enroute = dict(FLIGHT, lat=52, lon=-1, track=310)
        self.assertIsNotNone(flight_route(enroute))
        self.assertIsNone(flight_route(dict(enroute, track=120)))

    def test_unavailable_index_does_not_break_a_lookup(self):
        routes._table.cache_clear()
        self.addCleanup(routes._table.cache_clear)
        with patch.object(routes, "_index", side_effect=FileNotFoundError):
            self.assertIsNone(flight_route(FLIGHT))


class SmartRouteTest(ShortcutTest):
    def test_one_snapshot_for_web_and_spoken_directions(self):
        self.snapshot.return_value = {"aircraft": [FLIGHT]}
        params = dict(lat=33.931, lon=-118.38)
        web = self.lookup(**params, format="web").json()
        self.fetch.assert_called_once()
        self.assertEqual(web["sky"]["motion"], "right to left")
        self.assertEqual(web["route"]["origin"]["code"], "LHR")
        self.fetch.reset_mock()
        text = self.lookup(**params, format="siri").text
        self.fetch.assert_called_once()
        self.assertIn("Look north, about halfway up the sky.", text)
        self.assertIn("moving right to left", text)
        self.assertIn("from London to Los Angeles", text)
        self.assertNotIn("route", self.lookup(**params, format="json").json())
        self.assertNotIn("Look", self.lookup(**params).text)

    def test_nearest_last_known_position_uses_reported_coordinates(self):
        params = dict(lat=33.931, lon=-118.38)
        self.snapshot.return_value = {"now": 1000, "aircraft": [dict(FLIGHT, seen_pos=16)]}
        with patch("time.time", return_value=1002):
            web = self.lookup(**params, format="web").json()
            self.assertEqual(web["sky"], {"last_known_age_s": 18, "elevation_deg": 45})
            self.assertEqual((web["bearing"], web["distance_km"]), (0, 1.0))
            self.assertNotIn("relative_speed_knots", web)
            self.assertNotIn("route", web)
            self.assertNotIn("sky", self.lookup(**params, format="json").json())
            for mode in ("smart", "heard"):
                self.assertNotIn("flight", self.lookup(**params, format="web", mode=mode).json())
            self.assertEqual(self.lookup(**params, format="siri").text, SMART_NO_MATCH)

    def test_last_known_age_boundaries_and_invalid_positions(self):
        for age, expected in [(15, "fresh"), (15.1, 16), (30, 30), (30.1, None)]:
            with self.subTest(age=age):
                self.now += 3
                self.snapshot.return_value = {"aircraft": [dict(FLIGHT, seen_pos=age, seen=1)]}
                web = self.lookup(lat=33.931, lon=-118.38, format="web").json()
                if expected == "fresh":
                    self.assertIn("look", web["sky"])
                    self.assertNotIn("last_known_age_s", web["sky"])
                    self.assertNotEqual(web["bearing"], 0)
                elif expected:
                    self.assertEqual(web["sky"]["last_known_age_s"], expected)
                else:
                    self.assertNotIn("sky", web)
        for fields in (dict(seen_pos=-1), dict(seen_pos=18, track=370), dict(seen_pos=18, alt_geom=200)):
            self.now += 3
            self.snapshot.return_value = {"aircraft": [dict(FLIGHT, **fields)]}
            web = self.lookup(lat=33.931, lon=-118.38, elevation_ft=500, format="web").json()
            self.assertNotIn("sky", web)
