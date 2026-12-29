"""Infer final approaches from the same snapshot used for departures."""
import csv
from dataclasses import dataclass
from functools import lru_cache
from math import atan2, ceil, cos, degrees, hypot, radians, sin
from pathlib import Path

from aircraft import aircraft_details
from routes import flight_route
from tracks import read_track


APPROACH_M = 12000


@dataclass
class Runway:
    name: str
    lat: float
    lon: float
    elevation_ft: float
    heading: float
    displacement_m: float
    length_m: float
    exit_elevation_ft: float

    def project(self, track):
        """Metres along the pavement from its start, and right of the centreline."""
        east, north = track.offset(self.lat, self.lon)
        u, v = sin(radians(self.heading)), cos(radians(self.heading))
        return east * u + north * v, east * v - north * u


def offsets(lat, lon, other_lat, other_lon):
    east = 6371000 * radians(other_lon - lon) * cos(radians((other_lat + lat) / 2))
    north = 6371000 * radians(other_lat - lat)
    return east, north


def coverage(runways):
    """Cover every runway and its extended approach in one provider query."""
    if not runways:
        raise ValueError("Missing airport runway data.")
    lat = round(sum(r.lat for r in runways) / len(runways), 6)
    lon = round(sum(r.lon for r in runways) / len(runways), 6)
    reach = max(hypot(*offsets(lat, lon, r.lat, r.lon)) for r in runways)
    # Allow an extra kilometre for lateral error and threshold rounding.
    return lat, lon, ceil((reach + APPROACH_M + 1000) / 1852)


@lru_cache(maxsize=1)
def load_runways(airport_ids):
    """Read the bundled OurAirports file once. Keep only configured runways."""
    by_airport = {key: [] for key in airport_ids if key}
    path = Path(__file__).parent / "data" / "runways.csv"
    with path.open(encoding="utf-8", newline="") as source:
        for row in csv.DictReader(source):
            airport = row["airport_ident"]
            if airport not in by_airport or row["closed"] == "1":
                continue
            if int(row["length_ft"] or 0) < 3000:
                continue
            for end, other in (("le_", "he_"), ("he_", "le_")):
                lat = float(row[end + "latitude_deg"])
                lon = float(row[end + "longitude_deg"])
                east, north = offsets(lat, lon, float(row[other + "latitude_deg"]),
                                      float(row[other + "longitude_deg"]))
                by_airport[airport].append(Runway(
                    row[end + "ident"], lat, lon, float(row[end + "elevation_ft"]),
                    degrees(atan2(east, north)) % 360,
                    float(row[end + "displaced_threshold_ft"] or 0) * 0.3048,
                    hypot(east, north), float(row[other + "elevation_ft"]),
                ))
    return by_airport


def _alignment(track, runway):
    # Resolve position along the inbound centreline and perpendicular to it.
    delta = (track.heading - runway.heading + 180) % 360 - 180
    if abs(delta) > 15:
        return None
    along, cross = runway.project(track)
    remaining = runway.displacement_m - along
    lateral = abs(cross)
    if not 0 < remaining <= APPROACH_M or lateral > 150 + 0.05 * remaining:
        return None

    # Allow for pressure altitude error and different descent profiles.
    height = track.altitude_ft + track.rate_ft_min * track.age_s / 60 - runway.elevation_ft
    if not max(0, remaining * 0.06 - 350) < height < remaining * 0.32 + 350:
        return None
    return lateral + abs(delta) * 20, remaining, runway.name


def approaches(aircraft, runways, snapshot_age_s, *, airport=None):
    results = []
    for ac in aircraft:
        track = read_track(ac, snapshot_age_s)
        if not track or track.rate_ft_min > -100 or not 25 <= track.speed_m_s <= 140:
            continue
        # One aircraft can line up with more than one parallel runway.
        matches = (_alignment(track, runway) for runway in runways)
        best = min((m for m in matches if m), default=None)
        if not best:
            continue
        _, remaining, name = best
        results.append(flight_row(ac, track, name, remaining, "threshold", airport=airport))
    return sorted(results, key=lambda result: result["distance_km"])


def flight_row(ac, track, runway, distance_m, reference, status="detected", *, airport=None):
    route = (flight_route(ac, arriving=airport) if reference == "threshold"
             else flight_route(ac, departing=airport))
    return {
        **aircraft_details(ac),
        "route": route,
        "runway": runway,
        "status": status,
        "distance_km": round(distance_m / 1000, 1),
        "distance_reference": reference,
        "altitude_ft": round(track.altitude_ft + track.rate_ft_min * track.age_s / 60),
        "speed_knots": round(track.speed_m_s * 3600 / 1852),
        "track_deg": round(track.heading) % 360,
        "vertical_rate_fpm": round(track.rate_ft_min) if track.has_rate else None,
    }
