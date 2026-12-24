"""Infer final approaches from the same snapshot used for departures."""
import csv
from dataclasses import dataclass
from functools import lru_cache
from math import cos, radians, sin
from pathlib import Path

from tracks import read_track


@dataclass
class Runway:
    name: str
    lat: float
    lon: float
    elevation_ft: float
    heading: float
    displacement_m: float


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
            for end in ("le_", "he_"):
                if not row[end + "heading_degT"]:  # Skip helipads.
                    continue
                by_airport[airport].append(Runway(
                    row[end + "ident"], float(row[end + "latitude_deg"]),
                    float(row[end + "longitude_deg"]), float(row[end + "elevation_ft"]),
                    float(row[end + "heading_degT"]),
                    float(row[end + "displaced_threshold_ft"] or 0) * 0.3048,
                ))
    return by_airport


def _alignment(track, runway):
    # Resolve position along the inbound centreline and perpendicular to it.
    delta = (track.heading - runway.heading + 180) % 360 - 180
    if abs(delta) > 15:
        return None
    east, north = track.offset(runway.lat, runway.lon)
    u, v = sin(radians(runway.heading)), cos(radians(runway.heading))
    remaining = runway.displacement_m - (east * u + north * v)
    lateral = abs(east * v - north * u)
    if not 0 < remaining <= 12000 or lateral > 150 + 0.05 * remaining:
        return None

    # Allow for pressure altitude error and different descent profiles.
    height = track.altitude_ft + track.rate_ft_min * track.age_s / 60 - runway.elevation_ft
    if not max(0, remaining * 0.06 - 350) < height < remaining * 0.32 + 350:
        return None
    return lateral + abs(delta) * 20, remaining, runway.name


def approaches(aircraft, runways, snapshot_age_s):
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
        results.append({
            "flight": str(ac.get("flight") or "").strip() or ac.get("r") or "Unknown flight",
            "desc": ac.get("desc") or ac.get("t") or "Unknown aircraft",
            "runway": name,
            "distance_km": round(remaining / 1000, 1),
            "altitude_ft": round(track.altitude_ft),
        })
    return sorted(results, key=lambda result: result["distance_km"])
