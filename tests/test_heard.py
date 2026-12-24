import unittest
from math import degrees

from heard import describe_pass, find_heard, spoken_identity
from tracks import snapshot_age


def plane(seconds=39, offset_km=0, **fields):
    # Eastbound track near the equator. A positive time is a past pass.
    gs = fields.get("gs", 450)
    data = dict(flight="UAL123", gs=gs, track=90, alt_baro=35000,
                lon=degrees(seconds * gs * 1852 / 3600 / 6371000),
                lat=degrees(offset_km / 6371))
    return {**data, **fields}


class HeardTest(unittest.TestCase):
    def test_timing_can_beat_a_closer_aircraft(self):
        just_passed = plane(39)
        closer = plane(8, alt_baro=35000)
        for flights in ([closer, just_passed], [just_passed, closer]):
            self.assertIs(find_heard(flights, 0, 0).aircraft, just_passed)

    def test_position_age_and_snapshot_age_add_to_elapsed_time(self):
        now = 1800000000
        for timestamp in (now - 2, (now - 2) * 1000):
            age = snapshot_age({"now": timestamp}, now)
            match = find_heard([plane(34, seen_pos=3)], 0, 0, snapshot_age_s=age)
            self.assertAlmostEqual(match.seconds_since_pass, 39)
            self.assertAlmostEqual(match.distance_km, 9.0285)
            self.assertAlmostEqual(match.seconds_since_sound, 39 - 10668 / 343)

    def test_altitude_and_vertical_rate_at_pass(self):
        match = find_heard([plane(30, alt_geom=11000, geom_rate=1200)], 0, 0, elevation_ft=400)
        self.assertAlmostEqual(match.seconds_since_sound, 30 - 3048 / 343)

    def test_cross_track_and_slant_distance(self):
        flight = plane(25, offset_km=3, alt_baro=4000 / 0.3048)
        match = find_heard([flight], 0, 0, radius_km=3.1)
        self.assertAlmostEqual(match.closest_km, 3)
        self.assertAlmostEqual(match.seconds_since_sound, 25 - 5000 / 343, places=4)
        self.assertIn("nearby", describe_pass(match))
        self.assertIsNone(find_heard([flight], 0, 0, radius_km=2.9))

    def test_now_and_future(self):
        self.assertIn("overhead now", describe_pass(find_heard([plane(0)], 0, 0)))
        self.assertIn("approaching", describe_pass(find_heard([plane(-6)], 0, 0)))
        self.assertIsNone(find_heard([plane(-20)], 0, 0))

    def test_reject_invalid_stale_and_implausible_passes(self):
        for item in (None, {}, plane(95), plane(77), plane(-50), plane(offset_km=6),
                     plane(alt_baro="ground", alt_geom=900), plane(alt_baro=40),
                     plane(seen_pos=16, seen=0), plane(track=None), plane(gs=0),
                     plane(lat="NaN"), plane(alt_baro="bad"), plane(alt_baro=None)):
            with self.subTest(item=item):
                self.assertIsNone(find_heard([item], 0, 0))
        self.assertIsNone(find_heard([plane()], 0, 0, snapshot_age_s=20))

    def test_southbound_track_and_dateline(self):
        north = plane(lat=-plane()["lon"], lon=0, track=180)
        self.assertAlmostEqual(find_heard([north], 0, 0).seconds_since_pass, 39)
        east = plane(lon=-180.01 + plane()["lon"])
        self.assertAlmostEqual(find_heard([east], 0, 179.99).seconds_since_pass, 39)

    def test_identity_without_owner_or_fabricated_airline(self):
        self.assertEqual(spoken_identity(dict(flight="DAL456 ", desc="AIRBUS A-320")),
                         "Delta flight 456, an Airbus A320")
        self.assertEqual(spoken_identity(dict(flight="", r="N123", desc="Robinson R44")),
                         "N123, a Robinson R44")
        self.assertEqual(spoken_identity(dict(flight="XYZ19", ownOp="TRUST")), "XYZ19")
        self.assertEqual(spoken_identity({}), "an unidentified aircraft")
