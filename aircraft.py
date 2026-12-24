"""Aircraft information for the website. Shortcut text has its own formatter."""
import json
from pathlib import Path
import re

from tracks import aircraft_icao, number, vertical_rate


AIRLINES = json.loads((Path(__file__).parent / "config" / "airlines.json").read_text(encoding="utf-8"))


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
