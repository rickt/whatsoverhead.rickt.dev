"""Exercise the HTTP route without contacting Google Cloud or adsb.fi."""
import logging
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

with patch("google.cloud.logging.Client"), patch(
    "google.cloud.logging_v2.handlers.CloudLoggingHandler", side_effect=lambda **kw: logging.NullHandler()
):
    import whatsoverhead as site


NEAR = dict(flight="ABC123  ", desc="Boeing 737", lat=0, lon=0.01,
            alt_geom=3000, gs=150, track=270, ownOp="Example Inc.")
FAR = dict(flight="UAL123 ", desc="BOEING 787-9", lat=0, lon=0.081,
           alt_geom=35000, gs=450, track=90, ownOp="A TRUSTEE")
MESSAGE = ("ABC123 is a Boeing 737 operated by Example Inc. at bearing 90º (east), "
           "1.1 kilometers away at 3000ft, speed 150 knots, ground track 270º, "
           "approaching at 150 knots.")
EMPTY = "No aircraft found within the specified radius."


class ShortcutTest(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(site.app)
        self.addCleanup(self.client.close)
        self.now = 0
        live = patch.multiple(site, client_limiter=site.ClientLimiter(timer=lambda: self.now),
                              live_snapshots=site.LiveSnapshots(timer=lambda: self.now))
        live.start()
        self.addCleanup(live.stop)
        limiter = patch.object(site, "provider_limiter", site.ProviderLimiter(0))
        self.limiter = limiter.start()
        self.addCleanup(limiter.stop)
        provider = patch.object(site.requests, "get")
        self.fetch = provider.start()
        self.addCleanup(provider.stop)
        self.snapshot = self.fetch.return_value.json
        self.snapshot.return_value = {"aircraft": [FAR, NEAR]}

    def lookup(self, **params):
        return self.client.get("/nearest_plane", params={"lat": 0, "lon": 0, **params})


class ExistingShortcuts(ShortcutTest):
    def test_default_and_explicit_text(self):
        for params in ({}, {"format": "text", "dist": 5}, {"format": "TEXT"}):
            with self.subTest(params=params):
                response = self.lookup(**params)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["content-type"], "text/plain; charset=utf-8")
                self.assertEqual(response.text, MESSAGE + "\n")
                self.fetch.assert_called_with(
                    f"{site.ADSB_API}/lat/0.0/lon/0.0/dist/5.0", timeout=10
                )

    def test_json_contract(self):
        response = self.lookup(format="json", dist=12, movement="approaching")
        self.fetch.assert_called_once_with(
            f"{site.ADSB_API}/lat/0.0/lon/0.0/dist/12.0", timeout=10
        )
        self.assertEqual(response.json(), {
            "flight": "ABC123", "desc": "Boeing 737", "alt_baro": None,
            "alt_geom": 3000, "gs": 150, "track": 270, "year": None,
            "ownop": "Example Inc.", "distance_km": 1.1, "bearing": 90,
            "relative_speed_knots": 150.0, "message": MESSAGE,
        })

    def test_icao_is_opt_in_and_uses_the_selected_aircraft(self):
        self.snapshot.return_value = {"aircraft": [dict(FAR, hex="781DD7"), dict(NEAR, hex=" 0aBCd1 ")]}
        for mode, address in [("nearest", "0abcd1"), ("heard", "781dd7")]:
            with self.subTest(mode=mode):
                original = self.lookup(mode=mode, format="json").json()
                self.assertNotIn("icao", original)
                self.fetch.reset_mock()
                linked = self.lookup(mode=mode, format="json", include_icao=True).json()
                self.fetch.assert_not_called()
                self.assertEqual(linked, dict(original, icao=address))
        self.assertEqual(self.lookup().text, MESSAGE + "\n")
        self.assertNotIn("781dd7", self.lookup(format="siri").text)

    def test_no_link_for_invalid_or_non_icao_addresses(self):
        for address in [None, 123456, "~781dd7", "000000", "ffffff", "123xy5", "a23456&x=y"]:
            with self.subTest(address=address):
                self.now += 3
                self.snapshot.return_value = {"aircraft": [dict(NEAR, hex=address)]}
                self.assertIsNone(self.lookup(format="json", include_icao=True).json()["icao"])

    def test_movement_and_altitude(self):
        self.assertTrue(self.lookup(movement="receding").text.startswith("UAL123 is a"))
        self.assertEqual(self.lookup(max_alt=2500).text, EMPTY)

    def test_numeric_provider_altitude_preserves_json_string_contract(self):
        self.snapshot.return_value = {"aircraft": [dict(NEAR, alt_baro=2925)]}
        self.assertEqual(self.lookup(format="json").json()["alt_baro"], "2925")
        self.assertIn("2925ft", self.lookup().text)

    def test_empty_responses(self):
        self.snapshot.return_value = {"aircraft": []}
        self.assertEqual(self.lookup().text, EMPTY)
        self.assertEqual(self.lookup(format="json").json(), {
            "flight": "N/A", "desc": EMPTY, "alt_baro": None, "alt_geom": None,
            "gs": None, "track": None, "year": None, "ownop": None,
            "distance_km": 0.0, "bearing": 0, "relative_speed_knots": None,
            "message": EMPTY,
        })

    def test_provider_failure(self):
        self.fetch.side_effect = site.requests.Timeout("timeout")
        response = self.lookup()
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json(), {"detail": "Error fetching data from ads-b api: timeout"})

    def test_iphone_health_then_coordinates_only(self):
        api = "https://api.whatsoverhead.rickt.dev"
        self.assertEqual(self.client.get(api + "/health").json(), {"status": "healthy"})
        self.fetch.assert_not_called()
        url = api + "/nearest_plane?lat=0.0&lon=0.0"
        self.assertEqual(self.client.get(url).content, (MESSAGE + "\n").encode())
        self.fetch.assert_called_once()


class SpokenShortcuts(ShortcutTest):
    def test_siri_defaults_to_smart_with_one_wider_fetch(self):
        response = self.lookup(format="siri")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "text/plain; charset=utf-8")
        self.assertEqual(response.text,
                         "Look east, about halfway up the sky. "
                         "That was probably United flight 123, a Boeing 787-9. "
                         "It passed overhead about 39 seconds ago and is now 9 kilometres away.")
        self.fetch.assert_called_once_with(
            f"{site.ADSB_API}/lat/0.0/lon/0.0/dist/17", timeout=10
        )
        self.assertEqual(self.lookup(mode="smart", format="siri").text, response.text)
        self.assertEqual(self.lookup(mode="smart").text, response.text)
        data = self.lookup(mode="smart", format="json").json()
        self.assertEqual(data["match_type"], "passed")
        self.assertEqual(data["seconds_since_pass"], 38.9)
        self.assertEqual(data["message"], response.text)

    def test_explicit_heard_keeps_original_speech(self):
        message = ("That was probably United flight 123, a Boeing 787-9. "
                   "It passed overhead about 39 seconds ago at 35,000 feet.")
        self.assertEqual(self.lookup(mode="heard", format="siri").text, message)
        self.assertEqual(self.lookup(mode="heard").text, message)

    def test_overhead_now_wins_over_recent_pass_and_closer_low_aircraft(self):
        overhead = dict(NEAR, flight="DAL65", desc="AIRBUS A-350", lon=.002, alt_geom=12000)
        low = dict(NEAR, lon=.001, alt_geom=200)
        for aircraft in ([low, FAR, overhead], [overhead, FAR, low]):
            self.now += 3
            self.snapshot.return_value = {"aircraft": aircraft}
            self.assertEqual(self.lookup(format="siri").text,
                             "Look straight up. There's Delta flight 65, an Airbus A350 overhead now, "
                             "at an altitude of 12,000 feet.")
            row = self.lookup(format="web", mode="smart").json()
            self.assertEqual(row["match_type"], "overhead")
            self.assertNotIn("seconds_since_pass", row)

    def test_siri_nearest_is_explicit(self):
        response = self.lookup(mode="nearest", format="siri")
        self.assertEqual(response.text, "The closest aircraft is ABC123, a Boeing 737, "
                                        "to the east at 3,000 feet.")
        self.assertNotIn("Example Inc.", response.text)
        self.fetch.assert_called_once_with(
            f"{site.ADSB_API}/lat/0.0/lon/0.0/dist/5.0", timeout=10
        )

    def test_estimated_times_and_distances(self):
        data = self.lookup(mode="heard", format="json").json()
        self.assertEqual(data["flight"], "UAL123")
        self.assertEqual(data["distance_km"], 9.0)
        self.assertEqual(data["closest_distance_km"], 0)
        self.assertAlmostEqual(data["seconds_since_pass"], 38.9, places=1)
        self.assertAlmostEqual(data["seconds_since_sound"], 7.8, places=1)
        self.assertEqual(data["message"], self.lookup(mode="heard", format="siri").text)

    def test_filters_and_fallback(self):
        for options in ({"movement": "approaching"}, {"max_alt": 10000}):
            response = self.lookup(format="siri", mode="heard", **options)
            self.assertIn("ABC123", response.text)
            self.assertIn("approaching", response.text)
            self.assertIn("14 seconds", response.text)
            smart = self.lookup(format="siri", **options)
            self.assertEqual(smart.text, "Look east, about halfway up the sky. There's ABC123, "
                             "a Boeing 737, 1.1 kilometres away, at an altitude of 3,000 feet.")
        self.assertIn("United", self.lookup(format="siri", movement="receding").text)

    def test_nearby_uses_current_position_and_does_not_require_heading(self):
        heli = dict(NEAR, flight="N323CH", desc="Sikorsky S-76", gs=30, track=None,
                    alt_geom=300, lon=.032, hex="781dd7")
        self.snapshot.return_value = {"aircraft": [heli]}
        data = self.lookup(mode="smart", format="json", include_icao=True).json()
        self.assertEqual(data["match_type"], "nearby")
        self.assertIsNone(data["relative_speed_knots"])
        self.assertEqual(data["icao"], "781dd7")
        self.assertNotIn("seconds_since_pass", data)
        self.assertIn("Look east, just above the horizon.", data["message"])
        self.assertIn("3.6 kilometres away, at an altitude of 300 feet", data["message"])
        for filters in ({"dist": 3}, {"movement": "approaching"}, {"elevation_ft": 250}):
            self.assertEqual(self.lookup(format="siri", **filters).text, site.heard.SMART_NO_MATCH)

    def test_low_speed_drift_ground_and_stale_positions_are_not_matches(self):
        drift = dict(NEAR, flight="N323CH", gs=1, track=0, alt_geom=200, baro_rate=0,
                     category="A7", lon=.032)
        self.snapshot.return_value = {"aircraft": [
            drift, dict(NEAR, seen_pos=16), dict(NEAR, alt_baro="ground"),
            dict(NEAR, gs=0), dict(FAR, track="NaN"), None, {},
        ]}
        self.assertEqual(self.lookup(format="siri").text, site.heard.SMART_NO_MATCH)
        for heli in (dict(drift, gs=0, track=None, alt_geom=800), dict(drift, baro_rate=400)):
            self.now += 3
            self.snapshot.return_value = {"aircraft": [heli]}
            self.assertIn("N323CH", self.lookup(format="siri").text)
            self.assertEqual(self.lookup(mode="smart", format="json").json()["match_type"], "nearby")

    def test_no_match_and_provider_error_are_distinct_spoken_answers(self):
        self.snapshot.return_value = {"aircraft": []}
        self.assertEqual(self.lookup(format="siri").text, site.heard.SMART_NO_MATCH)
        self.assertEqual(self.lookup(format="siri", mode="heard").text, site.heard.NO_MATCH)
        self.assertEqual(self.lookup(mode="heard", format="json").json()["flight"], "N/A")
        self.now += 3
        self.snapshot.return_value = {"error": "bad snapshot"}
        unavailable = "I couldn't get flight data right now. Please try again."
        self.assertEqual(self.lookup(format="siri").text, unavailable)
        self.snapshot.return_value = {"aircraft": [FAR], "now": 1000}
        self.assertEqual(self.lookup(format="siri").text, unavailable)
        self.fetch.side_effect = site.requests.Timeout("private URL with coordinates")
        response = self.lookup(format="siri")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.text, unavailable)
        self.assertEqual(self.lookup(mode="heard").status_code, 502)

    def test_no_upstream_call_for_bad_heard_inputs(self):
        for params in ({"dist": -1}, {"lat": 98}, {"elevation_ft": "nan"}):
            self.assertEqual(self.lookup(format="siri", **params).status_code, 422)
        self.fetch.assert_not_called()
