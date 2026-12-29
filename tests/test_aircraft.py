import re
import unittest

from aircraft import aircraft_details, AIRLINES
from test_shortcuts import FAR, NEAR, ShortcutTest


class AircraftDetailsTest(unittest.TestCase):
    def test_airline_prefix_and_aircraft_year(self):
        self.assertTrue(all(re.fullmatch("[A-Z]{3}", key) and name for key, name in AIRLINES.items()))
        for callsign, name in [(" ual98 ", "United Airlines"), ("BEL5MA", "Brussels Airlines"),
                               ("CSG2514", "China Southern Cargo"), ("JAL670", "Japan Airlines"),
                               ("AUR601A", "Aurigny"), ("MGL502", "MIAT Mongolian Airlines"),
                               ("VRE177", "Air Côte d’Ivoire"),
                               ("BAW819K", "British Airways"), ("AFR24ZY", "Air France")]:
            with self.subTest(callsign=callsign):
                row = aircraft_details(dict(flight=callsign, year="2017", ownOp="A TRUSTEE"))
                self.assertEqual(row["airline"], name)
                self.assertEqual(row["ownop"], "A TRUSTEE")
                self.assertEqual(row["year"], 2017)

    def test_no_airline_inferred_from_registration_owner_or_invalid_prefix(self):
        for callsign in [None, "", "N/A", "N213PF", "XYZ123", "UAL", "UALABC", "UAL12345", "UAL23"]:
            with self.subTest(callsign=callsign):
                row = aircraft_details(dict(flight=callsign, r="U-AL23", ownOp="LAPD AIR SUPPORT DIVISION", year="N/A"))
                self.assertIsNone(row["airline"])
                self.assertIsNone(row["year"])
                self.assertEqual(row["ownop"], "LAPD AIR SUPPORT DIVISION")
        self.assertEqual(aircraft_details(dict(flight=" ", r="UAL98"))["flight"], "UAL98")


class WebLookupTest(ShortcutTest):
    def test_nearest_and_heard_return_web_rows_in_one_request(self):
        self.snapshot.return_value = {"aircraft": [dict(FAR, hex="aabcde", year=2017, geom_rate=0),
                                                   dict(NEAR, flight="N213PF", baro_rate=-384)]}
        nearest = self.lookup(format="web").json()
        self.fetch.assert_called_once()
        self.assertIsNone(nearest["airline"])
        self.assertEqual(nearest["ownop"], "Example Inc.")
        self.assertEqual(nearest["relative_speed_knots"], 150)
        self.assertEqual(nearest["vertical_rate_fpm"], -384)
        self.assertEqual(nearest["bearing"], 90)
        self.assertEqual(nearest["distance_km"], 1.1)
        self.assertEqual(nearest["status"], "detected")
        self.fetch.reset_mock()
        heard = self.lookup(mode="heard", format="web").json()
        self.fetch.assert_called_once()
        self.assertEqual(heard["flight"], "UAL123")
        self.assertEqual(heard["airline"], "United Airlines")
        self.assertEqual(heard["icao"], "aabcde")
        self.assertEqual(heard["year"], 2017)
        self.assertEqual(heard["vertical_rate_fpm"], 0)
        self.assertEqual(heard["altitude_ft"], 35000)
        self.assertEqual(heard["seconds_since_pass"], 39)
        self.assertTrue(heard["pass_overhead"])
        self.assertEqual(heard["pass_altitude_ft"], 35000)
        self.assertIn("United flight 123", self.lookup(format="siri").text)
        self.assertNotIn("airline", self.lookup(format="json", include_icao=True).json())

    def test_missing_track_and_no_match(self):
        self.snapshot.return_value = {"aircraft": [dict(NEAR, flight=None, r="N213PF", track=None)]}
        row = self.lookup(format="web").json()
        self.assertEqual(row["flight"], "N213PF")
        self.assertIsNone(row["track_deg"])
        self.assertNotIn("relative_speed_knots", row)
        self.now += 3
        self.snapshot.return_value = {"aircraft": []}
        for mode in ["nearest", "heard"]:
            self.assertEqual(self.lookup(format="web", mode=mode).json().keys(), {"message"})
