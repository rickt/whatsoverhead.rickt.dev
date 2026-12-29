"""Aircraft information for the website. Shortcut text has its own formatter."""
import json
from math import atan2, degrees, radians, sin
from pathlib import Path
import re

from routes import flight_route
from tracks import aircraft_icao, number, vertical_rate


AIRLINES = json.loads((Path(__file__).parent / "config" / "airlines.json").read_text(encoding="utf-8"))
DIRECTIONS = ("north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest")


def sky_guide(ac, distance_km, bearing, elevation_ft):
    """Where to look now, facing the aircraft. Elevation is above the horizon."""
    altitude = number(ac.get("alt_geom"))
    if altitude is None:
        altitude = number(ac.get("alt_baro"))
    if altitude is None or number(elevation_ft) is None or altitude <= elevation_ft:
        return None
    angle = round(degrees(atan2((altitude - elevation_ft) * 0.3048, distance_km * 1000)))
    direction = DIRECTIONS[int((bearing + 22.5) // 45) % 8]
    motion = None
    if angle >= 80:
        look, height = "Look straight up", None
    else:
        look = f"Look {direction}"
        if angle < 15:
            height = "just above the horizon"
        elif angle < 35:
            height = "about a quarter of the way up"
        elif angle < 56:
            height = "about halfway up the sky"
        else:
            height = "high in the sky"
        # The component perpendicular to the line of sight sets left/right.
        # A head-on flight has no reliable sideways direction.
        track, speed = number(ac.get("track")), number(ac.get("gs"))
        if track is not None and 0 <= track <= 360 and speed is not None and speed >= 5:
            across = sin(radians(track - bearing))
            if abs(across) > 0.25:
                motion = "left to right" if across > 0 else "right to left"
    return {"elevation_deg": angle, "look": look, "height": height, "motion": motion}


def observer_details(ac, distance_km, bearing, elevation_ft):
    return {"sky": sky_guide(ac, distance_km, bearing, elevation_ft), "route": flight_route(ac)}


def aircraft_details(ac):
    callsign = str(ac.get("flight") or "").strip().upper()
    registration = str(ac.get("r") or "").strip().upper()
    if callsign == "N/A":
        callsign = ""
    # A registration can look like a flight number. Only infer the operator
    # from a transmitted callsign with a flight suffix that contains a digit.
    airline = None
    match = re.fullmatch(r"([A-Z]{3})([A-Z0-9]{1,4})", callsign)
    if match and any(c.isdigit() for c in match[2]) and callsign != registration.replace("-", ""):
        airline = AIRLINES.get(match[1])
    year = str(ac.get("year") or "").strip()
    return {
        "icao": aircraft_icao(ac),
        "flight": callsign or registration or "Unknown flight",
        "airline": airline,
        "ownop": str(ac.get("ownOp") or "").strip() or None,
        "year": int(year) if re.fullmatch(r"(?:19|20)[0-9]{2}", year) else None,
        "desc": ac.get("desc") or ac.get("t") or "Unknown aircraft",
    }


def overhead_row(ac, distance_km, bearing):
    altitude = number(ac.get("alt_baro"))
    if altitude is None:
        altitude = number(ac.get("alt_geom"))
    speed = number(ac.get("gs"))
    track = number(ac.get("track"))
    rate = vertical_rate(ac)
    return {
        **aircraft_details(ac),
        "status": "detected",
        "distance_km": round(distance_km, 1),
        "bearing": round(bearing) % 360,
        "altitude_ft": round(altitude) if altitude is not None else None,
        "speed_knots": round(speed) if speed is not None else None,
        "track_deg": round(track) % 360 if track is not None else None,
        "vertical_rate_fpm": round(rate) if rate is not None else None,
    }
