"""Estimate a recent pass from one ADS-B position and ground velocity."""
from dataclasses import dataclass
from functools import cached_property
from math import atan2, ceil, cos, degrees, hypot, radians, sin
import re
from typing import Optional

from aircraft import DIRECTIONS, aircraft_details, observer_details
from tracks import number, read_track


SOUND_M_S = 343.0
LOOKBACK_S = 90
REACTION_S = 10
SEARCH_KM = 30
SEARCH_NM = ceil(SEARCH_KM / 1.852)
NO_MATCH = "I couldn't identify a plane that recently passed nearby."
SMART_NO_MATCH = "I couldn't find an aircraft overhead or nearby."
OVERHEAD_DEG = 60
MIN_PASS_SPEED_M_S = 5 * 1852 / 3600  # 5 knots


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


def _positions(aircraft, lat, lon, snapshot_age_s, elevation_ft, max_alt, movement, *, smart=False):
    movement = (movement or "").lower()
    for ac in aircraft:
        track = read_track(ac, snapshot_age_s, require_motion=not smart)
        if not track or track.altitude_ft - elevation_ft <= 100:
            continue
        if max_alt is not None and track.altitude_ft > max_alt:
            continue
        east, north = track.offset(lat, lon)
        along = cross = None
        if track.heading is not None and track.speed_m_s > 0:
            u, v = sin(radians(track.heading)), cos(radians(track.heading))
            along = east * u + north * v
            cross = abs(east * v - north * u)
        if movement == "approaching" and (along is None or along >= 0):
            continue
        if movement == "receding" and (along is None or along <= 0):
            continue
        yield ac, track, east, north, along, cross


def _candidate(ac, track, east, north, along, cross, radius_km, elevation_ft):
    # Project onto and across the track. Positive along-track distance means
    # the aircraft has already crossed the point closest to the observer.
    elapsed = along / track.speed_m_s
    if cross > radius_km * 1000 or not -30 <= elapsed <= LOOKBACK_S:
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
    positions = _positions(aircraft, lat, lon, snapshot_age_s, elevation_ft, max_alt, movement)
    matches = (_candidate(*position, radius_km, elevation_ft) for position in positions)
    return min((m for m in matches if m), key=lambda m: m.score, default=None)


@dataclass
class SmartMatch:
    aircraft: dict
    distance_km: float
    bearing: float
    kind: str
    observer_elevation_ft: float
    recent: Optional[Pass] = None

    @cached_property
    def details(self):
        return observer_details(self.aircraft, self.distance_km, self.bearing, self.observer_elevation_ft)


def find_smart(aircraft, lat, lon, *, snapshot_age_s=0, radius_km=5, elevation_ft=0,
               max_alt=None, movement=None) -> Optional[SmartMatch]:
    """Prefer a high current angle, then a recent audible pass, then proximity."""
    positions = _positions(aircraft, lat, lon, snapshot_age_s, elevation_ft, max_alt,
                           movement, smart=True)
    overhead = recent = nearby = None
    best_angle = -1
    for ac, track, east, north, along, cross in positions:
        height_ft = track.altitude_ft - elevation_ft
        slow = track.speed_m_s < MIN_PASS_SPEED_M_S
        # A low, nearly stationary report can be GPS drift on the ground.
        # Allow a vertical takeoff or a hovering rotorcraft well above the observer.
        hover = ac.get("category") == "A7" and height_ft >= 500
        if slow and abs(track.rate_ft_min) < 200 and not hover:
            continue
        distance = hypot(east, north)
        angle = degrees(atan2(height_ft * 0.3048, distance))
        bearing = degrees(atan2(east, north)) % 360
        if distance <= radius_km * 1000:
            if angle >= OVERHEAD_DEG:
                if angle > best_angle:
                    best_angle = angle
                    overhead = SmartMatch(ac, distance / 1000, bearing, "overhead", elevation_ft)
                continue
            if nearby is None or distance / 1000 < nearby.distance_km:
                nearby = SmartMatch(ac, distance / 1000, bearing, "nearby", elevation_ft)

        # The aircraft may have left the radius since it passed. Require
        # a high pass whose sound has already had time to reach the listener.
        if slow or along is None or along <= 0:
            continue
        match = _candidate(ac, track, east, north, along, cross, radius_km, elevation_ft)
        if not match or match.elevation < OVERHEAD_DEG or match.seconds_since_pass <= 3:
            continue
        if match.seconds_since_sound >= 0 and (recent is None or match.score < recent.score):
            recent = match

    if overhead:
        return overhead
    if recent:
        return SmartMatch(recent.aircraft, recent.distance_km, recent.bearing, "passed", elevation_ft, recent)
    return nearby


AIRLINES = {
    "AAL": "American", "ASA": "Alaska", "BAW": "British Airways",
    "DAL": "Delta", "JBU": "JetBlue", "SWA": "Southwest", "UAL": "United",
}


def spoken_identity(ac, *, use_local_airlines=False):
    flight = str(ac.get("flight") or "").strip().upper()
    match = re.fullmatch(r"([A-Z]{3})([0-9]+)", flight)
    if match and match[1] in AIRLINES:
        flight = f"{AIRLINES[match[1]]} flight {match[2]}"
    elif use_local_airlines and (airline := aircraft_details(ac)["airline"]):
        flight = f"{airline} flight {flight[3:]}"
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
    direction = DIRECTIONS[round(bearing / 45) % 8]
    altitude = number(ac.get("alt_baro")) or number(ac.get("alt_geom"))
    return f"to the {direction} at {altitude:,.0f} feet"


def describe_smart(match):
    ac = match.aircraft
    sky, route = match.details["sky"], match.details["route"]
    identity = spoken_identity(ac, use_local_airlines=True)
    altitude = number(ac.get("alt_baro"))
    if altitude is None:
        altitude = number(ac.get("alt_geom"))
    level = f"at an altitude of {altitude:,.0f} feet"
    if match.kind == "overhead":
        message = f"There's {identity} overhead now, {level}."
    else:
        km = round(match.distance_km, 1)
        if km < 1:
            distance = f"{max(10, round(match.distance_km * 1000, -1)):g} metres"
        else:
            distance = "1 kilometre" if km == 1 else f"{km:g} kilometres"
        if match.recent:
            seconds = round(match.recent.seconds_since_pass)
            message = (f"That was probably {identity}. It passed overhead about {seconds} seconds ago "
                       f"and is now {distance} away.")
        else:
            message = f"There's {identity}, {distance} away, {level}."

    if sky:
        cue = sky["look"] + (", " + sky["height"] if sky["height"] else "") + "."
        if sky["motion"]:
            cue += f" It's moving {sky['motion']}."
        message = f"{cue} {message}"
    if route:
        message += f" Its likely route is from {route['origin']['city']} to {route['destination']['city']}."
    return message


def describe_pass(match):
    identity = spoken_identity(match.aircraft)
    seconds = round(abs(match.seconds_since_pass))
    where = "overhead" if match.elevation >= OVERHEAD_DEG else "nearby"
    altitude = f"{round(match.pass_altitude_ft, -2):,.0f} feet"
    if seconds <= 3:
        return f"There's {identity} {where} now at {altitude}."
    if match.seconds_since_pass < 0:
        return f"There's {identity} approaching. It could pass {where} in about {seconds} seconds."
    if match.seconds_since_sound < 0:
        return f"There's {identity} nearby. It passed {where} about {seconds} seconds ago."
    return f"That was probably {identity}. It passed {where} about {seconds} seconds ago at {altitude}."
