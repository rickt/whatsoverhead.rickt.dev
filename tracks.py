"""Position and velocity from a single ADS-B snapshot."""
import re
from dataclasses import dataclass
from math import asin, atan2, cos, degrees, isfinite, radians, sin, sqrt
from typing import Optional


MAX_POSITION_AGE_S = 15


def aircraft_icao(ac):
    """Use only the aircraft address. A leading ~ marks a non-ICAO address."""
    address = ac.get("hex")
    if not isinstance(address, str):
        return None
    address = address.strip().lower()
    if address in ("000000", "ffffff") or not re.fullmatch(r"[0-9a-f]{6}", address):
        return None
    return address


def number(value):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if isfinite(result) else None


def vertical_rate(ac):
    rate = number(ac.get("geom_rate"))
    return rate if rate is not None else number(ac.get("baro_rate"))


def snapshot_age(data, now):
    timestamp = number(data.get("now"))
    if timestamp is None:
        return 0.0
    if timestamp > 1e12:
        timestamp /= 1000
    return max(0.0, now - timestamp)


@dataclass
class Track:
    lat: float
    lon: float
    altitude_ft: float
    speed_m_s: float
    heading: Optional[float]
    rate_ft_min: float
    age_s: float
    has_rate: bool

    def offset(self, lat, lon):
        """East and north in metres, projected to the time of the request."""
        dx = (self.lon - lon + 180) % 360 - 180
        east = 6371000 * radians(dx) * cos(radians((lat + self.lat) / 2))
        north = 6371000 * radians(self.lat - lat)
        if self.heading is None:
            return east, north
        advance = self.speed_m_s * self.age_s
        return east + advance * sin(radians(self.heading)), north + advance * cos(radians(self.heading))


def read_track(ac, snapshot_age_s, *, require_motion=True, max_age_s=MAX_POSITION_AGE_S):
    if not isinstance(ac, dict) or str(ac.get("alt_baro")).lower() == "ground":
        return None
    altitude = number(ac.get("alt_geom"))
    if altitude is None:
        altitude = number(ac.get("alt_baro"))
    lat, lon, gs, heading = (number(ac.get(k)) for k in ("lat", "lon", "gs", "track"))
    age = number(ac.get("seen_pos", ac.get("seen", 0)))
    if None in (lat, lon, gs, age, altitude):
        return None
    if require_motion and (gs == 0 or heading is None):
        return None
    if heading is None and ac.get("track") is not None:
        return None
    if heading is not None and not 0 <= heading <= 360:
        return None
    if not (0 <= gs < 1000 and age >= 0):
        return None
    age += snapshot_age_s
    if age > max_age_s or abs(lat) > 90 or abs(lon) > 180:
        return None
    rate = vertical_rate(ac)
    return Track(lat, lon, altitude, gs * 1852 / 3600, heading, rate or 0, age, rate is not None)

def calculate_bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> int:
    # calculate the bearing between two lat/lon points
    lat1_rad = radians(lat1)
    lat2_rad = radians(lat2)
    delta_lon = radians(lon2 - lon1)

    x = sin(delta_lon) * cos(lat2_rad)
    y = cos(lat1_rad) * sin(lat2_rad) - sin(lat1_rad) * cos(lat2_rad) * cos(delta_lon)

    initial_bearing_rad = atan2(x, y)
    initial_bearing_deg = (degrees(initial_bearing_rad) + 360) % 360
    return int(round(initial_bearing_deg))


def haversine_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    # calculates the distance between two points using the haversine formula
    r_km = 6371.0
    lat1_rad, lon1_rad, lat2_rad, lon2_rad = map(radians, [lat1, lon1, lat2, lon2])
    dlon = lon2_rad - lon1_rad
    dlat = lat2_rad - lat1_rad
    a = sin(dlat/2)**2 + cos(lat1_rad) * cos(lat2_rad) * sin(dlon/2)**2
    c = 2 * asin(sqrt(min(a, 1)))
    distance_km = r_km * c
    return distance_km
