from copy import deepcopy
from math import cos, degrees, radians, sin
import time
import unittest
from unittest.mock import patch

from landing import approaches, load_runways
from test_shortcuts import ShortcutTest, site


def inbound(runway, km=5, lateral=0, **fields):
    """Build a descending track before the displaced threshold."""
    u, v = sin(radians(runway.heading)), cos(radians(runway.heading))
    along = runway.displacement_m - km * 1000
    lat = runway.lat + degrees((along * v - lateral * u) / 6371000)
    lon = runway.lon + degrees((along * u + lateral * v) / (6371000 * cos(radians(runway.lat))))
    aircraft = dict(flight="UAL123 ", desc="BOEING 787-9", lat=lat, lon=lon,
                    track=runway.heading, gs=150, alt_baro=round(runway.elevation_ft + km * 170),
                    baro_rate=-700, seen_pos=0)
    return {**aircraft, **fields}


class ApproachTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        airports = site.load_airports_config()
        cls.runways = load_runways(tuple(cfg["icao"] for cfg in airports.values()))
        cls.runway = next(r for r in cls.runways["KLAX"] if r.name == "25L")

    def test_both_directions_and_parallel_runways(self):
        self.assertEqual(len(self.runways), 8)
        for airport, ends in self.runways.items():
            self.assertTrue(ends)
            for runway in ends:
                with self.subTest(airport=airport, runway=runway.name):
                    result = approaches([inbound(runway)], ends, 0)
                    self.assertEqual(len(result), 1)
                    self.assertEqual(result[0]["runway"], runway.name)
                    self.assertEqual(result[0]["distance_km"], 5)

    def test_not_on_final(self):
        for fields in ({"km": -1, "alt_baro": 200}, {"km": 14}, {"lateral": 900},
                       {"baro_rate": 1200}, {"baro_rate": None}, {"geom_rate": 0},
                       {"track": 285}, {"track": 83}, {"seen_pos": 17},
                       {"alt_baro": "ground"}, {"alt_baro": 7000}):
            with self.subTest(fields=fields):
                self.assertFalse(approaches([inbound(self.runway, **fields)], [self.runway], 0))

    def test_nearest_first_and_position_age(self):
        flights = [inbound(self.runway, km=10), inbound(self.runway, seen_pos=3, flight="DAL56")]
        results = approaches(flights, [self.runway], 2)
        self.assertEqual([r["flight"] for r in results], ["DAL56", "UAL123"])
        self.assertEqual(results[0]["distance_km"], 4.6)


class AirportCacheTest(ShortcutTest):
    def setUp(self):
        super().setUp()
        client = patch.object(site, "get_firestore_client")
        self.doc = client.start().return_value.collection.return_value.document.return_value
        self.addCleanup(client.stop)
        self.doc.get.return_value.exists = True
        self.doc.get.return_value.to_dict.return_value = {}

    @patch.object(site, "validate_poll_secret")
    @patch.object(site, "acquire_poller_lock", return_value=(True, None))
    @patch.object(site, "release_poller_lock")
    def test_single_poll_populates_both_views(self, release, acquire, validate):
        config = site.load_airports_config()
        ends = load_runways(tuple(cfg["icao"] for cfg in config.values()))
        runway = next(r for r in ends["KLAX"] if r.name == "25L")
        self.snapshot.return_value = {"aircraft": [inbound(runway, flight="BAW283")]}
        poll = self.client.post("/poll").json()
        self.assertEqual(poll["errors"], [])
        self.assertEqual(poll["updated"], list(config))
        self.assertEqual(self.fetch.call_count, len(config))
        self.assertEqual(self.limiter.background_calls, len(config))
        self.assertEqual(self.doc.set.call_count, len(config))
        docs = {call.args[0]["airportKey"]: call.args[0] for call in self.doc.set.call_args_list}
        self.assertTrue(all("landing" in d for d in docs.values()))
        self.doc.get.return_value.to_dict.side_effect = lambda: deepcopy(docs["lax"])
        departures = self.client.get("/cached?code=lax").json()
        self.assertNotIn("landing", departures)
        self.assertEqual(departures["results"][0]["view"], "west_primary")
        landing = self.client.get("/cached?code=lax&mode=landing").json()
        self.assertEqual(landing["results"][0]["runway"], "25L")
        self.assertEqual(landing["results"][0]["route"]["origin"]["code"], "LHR")
        self.assertEqual(landing["results"][0]["flight"], "BAW283")
        self.assertEqual(landing["updatedAt"], departures["updatedAt"])
        for code, doc in docs.items():
            with self.subTest(code=code):
                self.doc.get.return_value.to_dict.side_effect = lambda: deepcopy(doc)
                data = self.client.get(f"/cached?code={code}&mode=landing").json()
                self.assertEqual(data["title"].replace("Landing", "Taking Off"), config[code]["title"])
                self.assertEqual(data["lat"], doc["meta"]["fetch_lat"])
                self.assertEqual(data["lon"], doc["meta"]["fetch_lon"])
        self.assertEqual(self.fetch.call_count, len(config))

    def test_legacy_cache_empty_and_stale(self):
        doc = dict(code="LAX", provider="adsb.fi", updatedAt=int(time.time()), results=[])
        self.doc.get.return_value.to_dict.side_effect = lambda: deepcopy(doc)
        url = "/cached?code=lax&mode=landing"
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.get("/cached?code=lax").status_code, 200)
        doc.update(landing=[])
        self.assertFalse(self.client.get(url).json()["stale"])
        doc.update(updatedAt=int(time.time()) - 121, landing=[{"flight": "OLD"}])
        response = self.client.get(url).json()
        self.assertTrue(response["stale"])
        self.assertEqual(response["results"], [])
        self.fetch.assert_not_called()


@patch.object(site, "DEV", "True")
class DevelopmentServiceTest(ShortcutTest):
    @patch.object(site, "get_firestore_client")
    def test_dev_shares_the_snapshot_and_never_polls_firestore(self, firestore):
        site._dev_airports.clear()
        self.addCleanup(site._dev_airports.clear)
        self.assertEqual(self.client.post("/poll").status_code, 404)
        self.assertEqual(self.client.get("/cached?code=unknown").status_code, 404)
        self.fetch.assert_not_called()
        runway = next(r for r in load_runways(("KLAX",))["KLAX"] if r.name == "25L")
        self.snapshot.return_value = {"aircraft": [inbound(runway)]}
        departures = self.client.get("/cached?code=lax").json()
        landing = self.client.get("/cached?code=lax&mode=landing").json()
        self.assertEqual(landing["results"][0]["runway"], "25L")
        self.assertEqual(landing["updatedAt"], departures["updatedAt"])
        self.assertNotIn("landing", departures)
        self.fetch.assert_called_once()
        firestore.assert_not_called()

    def test_dev_home_uses_shared_controls(self):
        page = self.client.get("/").text
        self.assertIn("What's Overhead? (dev)", page)
        self.assertIn('id="heardBtn"', page)
        self.assertIn('id="airportLinks"', page)
        self.assertNotIn("api-dev.whatsoverhead", page)
        self.assertNotIn("googletagmanager", page)


class HomeNavigationTest(ShortcutTest):
    def test_overhead_tab_and_airport_choosers(self):
        for path in ["/", "/index.html"]:
            with self.subTest(path=path):
                page = self.client.get(path).text
                nav = page.split('<nav id="traffic"', 1)[1].split('</nav>', 1)[0]
                self.assertIn('href="/" aria-current="page">Overhead', nav)
                self.assertIn('href="/static/takingoff/airport.html">Taking Off', nav)
                self.assertIn('href="/static/takingoff/airport.html?mode=landing">Landing', nav)
                self.assertEqual(nav.count('aria-current'), 1)
