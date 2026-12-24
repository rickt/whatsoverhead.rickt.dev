"""Estimate a recent pass from one ADS-B position and ground velocity."""
from dataclasses import dataclass
from math import atan2, ceil, cos, degrees, hypot, radians, sin
import re
from typing import Optional

from tracks import number, read_track


SOUND_M_S = 343.0
LOOKBACK_S = 90
REACTION_S = 10
SEARCH_KM = 30
SEARCH_NM = ceil(SEARCH_KM / 1.852)
NO_MATCH = "I couldn't identify a plane that recently passed nearby."


@dataclass
class Pass:
    aircraft: dict
    distance_km: float
    bearing: float
    closest_km: float
    seconds_since_pass: float  # Negative for an approaching aircraft.
    seconds_since_sound: float
    elevation: float
    pass_altitude_ft: float
    score: float


def _candidate(ac, lat, lon, snapshot_age_s, radius_km, elevation_ft, max_alt, movement):
    track = read_track(ac, snapshot_age_s)
    if not track or track.altitude_ft - elevation_ft <= 100:
        return None
    if max_alt is not None and track.altitude_ft > max_alt:
        return None
    east, north = track.offset(lat, lon)
    u, v = sin(radians(track.heading)), cos(radians(track.heading))

    # Project onto and across the track. Positive along-track distance means
    # the aircraft has already crossed the point closest to the observer.
    along = east * u + north * v
    cross = abs(east * v - north * u)
    elapsed = along / track.speed_m_s
    if cross > radius_km * 1000 or not -30 <= elapsed <= LOOKBACK_S:
        return None
    if (movement == "approaching" and along >= 0) or (movement == "receding" and along <= 0):
        return None

    pass_altitude = track.altitude_ft - track.rate_ft_min * (elapsed - track.age_s) / 60
    height = (pass_altitude - elevation_ft) * 0.3048
    if height <= 0:
        return None
    slant = hypot(cross, height)
    sound_age = elapsed - slant / SOUND_M_S
    distance = hypot(cross, along)
    elevation = degrees(atan2(height, cross))

    # First prefer a pass whose closest sound could already have arrived.
    # A plane nearby now can still be audible before closest approach.
    if sound_age > 40 or (sound_age < 0 and distance > min(radius_km * 1000, 2500)):
        return None

    # Heuristic costs, not probabilities. One timing unit is 10 seconds.
    # Prefer a high angle, shorter sound path and fresher position on ties.
    score = abs(sound_age - REACTION_S) / 10 + cross / slant + slant / 12000 + track.age_s / 15
    if sound_age < 0:
        score += 2
    bearing = degrees(atan2(east, north)) % 360
    return Pass(ac, distance / 1000, bearing, cross / 1000, elapsed, sound_age,
                elevation, pass_altitude, score)


def find_heard(aircraft, lat, lon, *, snapshot_age_s=0, radius_km=5, elevation_ft=0,
               max_alt=None, movement=None) -> Optional[Pass]:
    matches = (_candidate(ac, lat, lon, snapshot_age_s, radius_km, elevation_ft,
                          max_alt, (movement or "").lower()) for ac in aircraft)
    return min((m for m in matches if m), key=lambda m: m.score, default=None)


AIRLINES = {
    "AAL": "American", "ASA": "Alaska", "BAW": "British Airways",
    "DAL": "Delta", "JBU": "JetBlue", "SWA": "Southwest", "UAL": "United",
}


def spoken_identity(ac):
    flight = str(ac.get("flight") or "").strip().upper()
    match = re.fullmatch(r"([A-Z]{3})([0-9]+)", flight)
    if match and match[1] in AIRLINES:
        flight = f"{AIRLINES[match[1]]} flight {match[2]}"
    if flight in ("", "N/A"):
        flight = str(ac.get("r") or "").strip()
    model = str(ac.get("desc") or ac.get("t") or "").strip()
    model = re.sub(r"\s*\(.*", "", model)
    model = model.replace("BOEING ", "Boeing ").replace("AIRBUS ", "Airbus ")
    model = re.sub(r"Airbus A-(\d)", r"Airbus A\1", model)
    if not model:
        return flight or "an unidentified aircraft"
    article = "an" if model[0].lower() in "aeiou" else "a"
    return f"{flight}, {article} {model}" if flight else f"{article} {model}"


def spoken_location(ac, bearing):
    directions = ("north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest")
    direction = directions[round(bearing / 45) % 8]
    altitude = number(ac.get("alt_baro")) or number(ac.get("alt_geom"))
    return f"to the {direction} at {altitude:,.0f} feet"


def describe_pass(match):
    identity = spoken_identity(match.aircraft)
    seconds = round(abs(match.seconds_since_pass))
    where = "overhead" if match.elevation >= 60 else "nearby"
    altitude = f"{round(match.pass_altitude_ft, -2):,.0f} feet"
    if seconds <= 3:
        return f"There's {identity} {where} now at {altitude}."
    if match.seconds_since_pass < 0:
        return f"There's {identity} approaching. It could pass {where} in about {seconds} seconds."
    if match.seconds_since_sound < 0:
        return f"There's {identity} nearby. It passed {where} about {seconds} seconds ago."
    return f"That was probably {identity}. It passed {where} about {seconds} seconds ago at {altitude}."
