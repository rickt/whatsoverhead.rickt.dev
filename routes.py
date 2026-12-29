"""Estimate routes offline from Virtual Radar Server callsigns."""
from functools import lru_cache
import json
from pathlib import Path
import re
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

from tracks import calculate_bearing, haversine_distance, number, vertical_rate


INDEX = Path(__file__).parent / "data" / "routes.zip"


@lru_cache(maxsize=1)
def _index():
    return ZipFile(INDEX)


@lru_cache(maxsize=64)
def _table(name):
    # Load only the airline prefixes in use. A missing index must never
    # prevent a flight lookup, including on an older deployment.
    try:
        return json.loads(_index().read(name))
    except (OSError, KeyError, ValueError, BadZipFile, ZlibError):
        return {}


def _plausible(ac, origin, destination):
    lat, lon = number(ac.get("lat")), number(ac.get("lon"))
    if lat is None or lon is None:
        return False
    start = origin["lat"], origin["lon"]
    end = destination["lat"], destination["lon"]
    flown = haversine_distance(*start, lat, lon)
    remaining = haversine_distance(lat, lon, *end)
    # Allow for runway turns, but reject a climb at the supposed destination
    # or a descent into the supposed origin.
    if min(flown, remaining) < 40:
        rate = vertical_rate(ac) or 0
        return rate > -500 if flown < remaining else rate < 500

    # Callsigns get reassigned. Reject large detours and opposite headings.
    direct = haversine_distance(*start, *end)
    if flown + remaining - direct > min(250, max(40, direct * 0.04)):
        return False
    heading = number(ac.get("track"))
    if heading is None:
        return False
    toward = calculate_bearing(lat, lon, *end)
    return abs((heading - toward + 180) % 360 - 180) < 80


def flight_route(ac, *, departing=None, arriving=None):
    flight = str(ac.get("flight") or "").strip().upper()
    if (not re.fullmatch("[A-Z]{3}[A-Z0-9]{1,4}", flight)
            or flight == str(ac.get("r") or "").replace("-", "").strip().upper()):
        return None
    pair = _table(flight[:3]).get(flight)
    if not pair:
        return None
    airports = _table("airports")
    origin, destination = (airports.get(key) for key in pair)
    if not origin or not destination:
        return None
    if departing and origin["code"] != departing:
        return None
    if arriving and destination["code"] != arriving:
        return None
    if not (departing or arriving) and not _plausible(ac, origin, destination):
        return None

    def public(airport):
        return {key: airport[key] for key in ("code", "city", "country")}

    return {"origin": public(origin), "destination": public(destination), "estimated": True}
