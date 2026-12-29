# whatsoverhead.py

from fastapi import FastAPI, HTTPException, Response, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from typing import Optional, Any, Dict, List, Tuple
import requests
from collections import deque
from email.utils import parsedate_to_datetime
from ipaddress import ip_address
from threading import Condition, Lock
from cachetools import TTLCache
import heard
import landing
import departures
from lookups import ClientLimiter, LiveSnapshots, fresh_snapshot
from aircraft import observer_details, overhead_row, sky_guide
from tracks import (MAX_POSITION_AGE_S, aircraft_icao, calculate_bearing, haversine_distance,
                    read_track, snapshot_age)
from math import atan2, ceil, cos, degrees, hypot, radians
import os
import json
import hmac
import re
import time
from dotenv import load_dotenv
from datetime import datetime, timezone, timedelta
from pathlib import Path

import logging
from google.cloud.logging_v2.handlers import CloudLoggingHandler
from google.cloud import logging as gcp_logging

try:
    from google.cloud import firestore
except Exception:
    firestore = None

try:
    from google.cloud import secretmanager
except Exception:
    secretmanager = None

#
# env
#

load_dotenv(override=True)
ADSB_API = os.getenv("ADSB_API")
APP_NAME = os.getenv("APP_NAME")
APP_VERSION = os.getenv("APP_VERSION")
DEV = os.getenv("DEV")
DISTANCE = os.getenv("DISTANCE")
GCP_LOG = os.getenv("GCP_LOG")
FIRESTORE_DB = os.getenv("FIRESTORE_DB")
FIRESTORE_COLLECTION = os.getenv("FIRESTORE_COLLECTION", "airport_cache")
FIRESTORE_LOCK_DOC = os.getenv("FIRESTORE_LOCK_DOC", "locks/poller")
POLL_SLEEP_MS = int(os.getenv("POLL_SLEEP_MS", "1100"))
PROVIDER_TIMEOUT_S = 10
LAST_KNOWN_POSITION_LIMIT_S = 30
POLL_LEASE_SECONDS = int(os.getenv("POLL_LEASE_SECONDS", "55"))
ACTIVE_VIEW_WINDOW_SECONDS = int(os.getenv("ACTIVE_VIEW_WINDOW_SECONDS", str(7 * 24 * 60 * 60)))
AIRPORTS_CONFIG_PATH = os.getenv("AIRPORTS_CONFIG_PATH", "config/airports.json")
POLL_SHARED_SECRET = os.getenv("POLL_SHARED_SECRET")
POLL_SECRET_NAME = os.getenv("POLL_SECRET_NAME")
AIRPORT_KEY_RE = re.compile(r"^[a-z0-9_-]+$")
VIEW_STATS_VERSION = 3

#
# app
#

app = FastAPI(title=APP_NAME, version=APP_VERSION)

# cors
allowed_origins = [
    "https://whatsoverhead.rickt.dev",
    "https://whatsoverhead-dev.rickt.dev",
    "https://takingoff.rickt.dev",
    "https://takingoff-dev.rickt.dev",
    "https://lax.takingoff.rickt.dev",
    "https://lax.takingoff-dev.rickt.dev"
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=False,
    allow_methods=["GET"],
    allow_headers=["*"],
    expose_headers=["Retry-After"],
)


@app.middleware("http")
async def prevent_shared_caching(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.rstrip("/") in ("/poll", "/nearest_plane"):
        response.headers["Cache-Control"] = "no-store"
    return response

# static dir
app.mount("/static", StaticFiles(directory="static"), name="static")

#
# gcp logging client
#

logging_client = gcp_logging.Client()
logger = logging_client.logger(GCP_LOG)

# capture uvicorn logs
uvicorn_error_name = f"{GCP_LOG}_error"
uvicorn_access_name = f"{GCP_LOG}_access"

uvicorn_error_handler = CloudLoggingHandler(client=logging_client, name=uvicorn_error_name)
uvicorn_access_handler = CloudLoggingHandler(client=logging_client, name=uvicorn_access_name)

uvicorn_error_logger = logging.getLogger("uvicorn.error")
uvicorn_error_logger.setLevel(logging.INFO)
uvicorn_error_logger.addHandler(uvicorn_error_handler)

uvicorn_access_logger = logging.getLogger("uvicorn.access")
uvicorn_access_logger.setLevel(logging.INFO)
uvicorn_access_logger.addHandler(uvicorn_access_handler)

# root logs go to gcp_log
root_handler = CloudLoggingHandler(client=logging_client, name=GCP_LOG)
root_logger = logging.getLogger()
root_logger.setLevel(logging.INFO)
root_logger.addHandler(root_handler)

# say hello
log_entry = {
    "message": f"{APP_NAME} v{APP_VERSION} starting up",
    "severity": "INFO"
}
logger.log_struct(log_entry)

#
# templates
#

templates = Jinja2Templates(directory="templates")

#
# classes
#

class AircraftRequest(BaseModel):
    lat: float = Field(..., description="latitude of the location.")
    lon: float = Field(..., description="longitude of the location.")
    dist: float = Field(5.0, description="search radius in kilometers (default: 5 km).")
    format: Optional[str] = Field(
        "json",
        description="response format: 'json' or 'text'. defaults to 'json'."
    )

class AircraftResponse(BaseModel):
    flight: str
    desc: str
    alt_baro: Optional[str] = Field(default=None, coerce_numbers_to_str=True)
    alt_geom: Optional[int] = None
    gs: Optional[int] = None
    track: Optional[int] = None
    year: Optional[int] = None
    ownop: Optional[str] = None
    distance_km: float
    bearing: int
    relative_speed_knots: Optional[float] = None
    message: Optional[str] = None

#
# funcs
#

_firestore_client = None
_secret_manager_client = None
_cached_poll_secret = None


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def get_firestore_client():
    global _firestore_client

    if _firestore_client is not None:
        return _firestore_client

    if firestore is None:
        raise HTTPException(status_code=500, detail="Firestore library is not available.")

    project_id = os.getenv("GCP_PROJECT_ID")
    client_kwargs: Dict[str, Any] = {}
    if project_id:
        client_kwargs["project"] = project_id
    if FIRESTORE_DB:
        client_kwargs["database"] = FIRESTORE_DB

    _firestore_client = firestore.Client(**client_kwargs)
    return _firestore_client


def get_secretmanager_client():
    global _secret_manager_client

    if _secret_manager_client is not None:
        return _secret_manager_client

    if secretmanager is None:
        raise HTTPException(status_code=500, detail="Secret Manager library is not available.")

    _secret_manager_client = secretmanager.SecretManagerServiceClient()
    return _secret_manager_client


def resolve_secret_version_name(secret_name: str) -> str:
    raw = (secret_name or "").strip()
    if not raw:
        raise HTTPException(status_code=500, detail="POLL_SECRET_NAME is empty.")

    if raw.startswith("projects/"):
        if "/versions/" in raw:
            return raw
        return f"{raw.rstrip('/')}/versions/latest"

    project_id = os.getenv("GCP_PROJECT_ID")
    if not project_id:
        raise HTTPException(
            status_code=500,
            detail="GCP_PROJECT_ID is required when POLL_SECRET_NAME is not a full resource path.",
        )

    return f"projects/{project_id}/secrets/{raw}/versions/latest"


def get_poll_secret_value() -> Optional[str]:
    global _cached_poll_secret

    if _cached_poll_secret is not None:
        return _cached_poll_secret

    if POLL_SECRET_NAME:
        try:
            client = get_secretmanager_client()
            secret_version_name = resolve_secret_version_name(POLL_SECRET_NAME)
            response = client.access_secret_version(request={"name": secret_version_name})
            secret = response.payload.data.decode("utf-8").strip()
        except HTTPException:
            raise
        except Exception as e:
            logger.log_struct(
                {
                    "message": "failed to fetch poll secret from Secret Manager",
                    "secret_name": POLL_SECRET_NAME,
                    "error": get_error_text(e),
                    "severity": "ERROR",
                }
            )
            raise HTTPException(status_code=500, detail="Failed to load poll secret from Secret Manager.")

        if not secret:
            raise HTTPException(status_code=500, detail="Poll secret is empty.")

        _cached_poll_secret = secret
        return _cached_poll_secret

    if POLL_SHARED_SECRET:
        _cached_poll_secret = POLL_SHARED_SECRET
        return _cached_poll_secret

    return None


def get_lock_doc_ref(client):
    parts = [p for p in FIRESTORE_LOCK_DOC.split("/") if p]
    if len(parts) < 2 or len(parts) % 2 != 0:
        raise ValueError(
            "FIRESTORE_LOCK_DOC must be a document path like 'locks/poller' "
            f"(got '{FIRESTORE_LOCK_DOC}')"
        )

    ref = client.collection(parts[0]).document(parts[1])
    for i in range(2, len(parts), 2):
        ref = ref.collection(parts[i]).document(parts[i + 1])
    return ref


def acquire_poller_lock(client, holder: str, run_id: str) -> Tuple[bool, Optional[datetime]]:
    lock_ref = get_lock_doc_ref(client)
    now = utc_now()
    lease_until = now + timedelta(seconds=POLL_LEASE_SECONDS)

    transaction = client.transaction()

    @firestore.transactional
    def txn(txn_obj):
        snap = lock_ref.get(transaction=txn_obj)
        if snap.exists:
            data = snap.to_dict() or {}
            current_lease = data.get("leaseUntil")
            if isinstance(current_lease, datetime):
                if current_lease.tzinfo is None:
                    current_lease = current_lease.replace(tzinfo=timezone.utc)
                else:
                    current_lease = current_lease.astimezone(timezone.utc)
                if current_lease > now:
                    return False, current_lease

        txn_obj.set(
            lock_ref,
            {
                "leaseUntil": lease_until,
                "updatedAt": now,
                "holder": holder,
                "runId": run_id,
            },
            merge=True,
        )
        return True, None

    return txn(transaction)


def release_poller_lock(client, holder: str):
    lock_ref = get_lock_doc_ref(client)
    now = utc_now()
    lock_ref.set(
        {
            "leaseUntil": now,
            "updatedAt": now,
            "holder": holder,
        },
        merge=True,
    )


def load_airports_config() -> Dict[str, Any]:
    config_path = Path(AIRPORTS_CONFIG_PATH)
    if not config_path.is_absolute():
        config_path = Path(__file__).resolve().parent / config_path

    if not config_path.exists():
        raise HTTPException(
            status_code=500,
            detail=f"Airports config not found at '{config_path}'.",
        )

    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise HTTPException(
            status_code=500,
            detail=f"Invalid airports config JSON: {e}",
        )

    if not isinstance(data, dict):
        raise HTTPException(status_code=500, detail="Airports config must be a JSON object.")
    return data


def _angular_diff_degrees(a: float, b: float) -> float:
    diff = abs((a - b) % 360.0)
    return min(diff, 360.0 - diff)


def build_empty_aircraft_payload(message: str) -> Dict[str, Any]:
    return {
        "flight": "N/A",
        "desc": message,
        "alt_baro": None,
        "alt_geom": None,
        "gs": None,
        "track": None,
        "year": None,
        "ownop": None,
        "distance_km": 0.0,
        "bearing": 0,
        "relative_speed_knots": None,
        "message": message,
    }


def build_aircraft_payload(
    nearest_aircraft: Dict[str, Any], center_lat: float, center_lon: float, distance_km: float
) -> Dict[str, Any]:
    flight = nearest_aircraft.get('flight', 'N/A').strip()
    desc = nearest_aircraft.get('desc', 'Unknown TIS-B aircraft')
    alt_baro = nearest_aircraft.get('alt_baro')
    alt_geom = nearest_aircraft.get('alt_geom')
    gs = nearest_aircraft.get('gs')
    track = nearest_aircraft.get('track')
    year = nearest_aircraft.get('year')
    ownop = nearest_aircraft.get('ownOp')
    aircraft_lat = nearest_aircraft.get('lat')
    aircraft_lon = nearest_aircraft.get('lon')
    bearing = calculate_bearing(center_lat, center_lon, aircraft_lat, aircraft_lon)
    distance_km = round(distance_km, 1)

    # ground speed
    if isinstance(gs, (int, float)):
        gs = int(round(gs))
    else:
        gs = None

    # track speed
    if isinstance(track, (int, float)):
        track = int(round(track))
    else:
        track = None

    # determine which altitude to use
    if alt_baro is not None and not isinstance(alt_baro, str):
        used_altitude = alt_baro
    elif alt_geom is not None:
        used_altitude = alt_geom
    else:
        used_altitude = None

    # calculate relative speed based on ground speed and track
    if gs is not None and track is not None:
        relative_speed_knots = calculate_relative_speed(gs, track, bearing)
    else:
        relative_speed_knots = None

    # build the message parts
    message_parts = [f"{flight} is a"]
    if year:
        message_parts.append(f"{year}")
    message_parts.append(f"{desc}")
    if ownop:
        message_parts.append(f"operated by {ownop}")

    direction = get_ordinal_direction(bearing)
    message_parts.append(f"at bearing {bearing}º ({direction}),")

    if used_altitude is not None:
        message_parts.append(f"{distance_km} kilometers away at {used_altitude}ft,")
    else:
        message_parts.append(f"{distance_km} kilometers away,")

    if gs is not None:
        message_parts.append(f"speed {gs} knots,")
    if track is not None:
        message_parts.append(f"ground track {track}º,")

    if relative_speed_knots is not None:
        if relative_speed_knots > 0:
            message_parts.append(f"approaching at {relative_speed_knots:.0f} knots.")
        elif relative_speed_knots < 0:
            message_parts.append(f"receding at {abs(relative_speed_knots):.0f} knots.")
        else:
            message_parts.append("maintaining distance.")

    final_msg = ' '.join(message_parts)

    return {
        "flight": flight,
        "desc": desc,
        "alt_baro": alt_baro,
        "alt_geom": alt_geom,
        "gs": gs,
        "track": track,
        "year": year,
        "ownop": ownop,
        "distance_km": distance_km,
        "bearing": bearing,
        "relative_speed_knots": relative_speed_knots,
        "message": final_msg,
    }


def get_error_text(exc: Exception) -> str:
    if isinstance(exc, HTTPException):
        return str(exc.detail)
    return str(exc)


def validate_poll_secret(request: Request):
    # If configured, require the poll secret from Secret Manager (or fallback env var).
    expected_secret = get_poll_secret_value()
    if not expected_secret:
        return

    presented = request.headers.get("X-Poll-Secret")
    if not presented or not hmac.compare_digest(presented, expected_secret):
        raise HTTPException(status_code=401, detail="Unauthorized poll request.")


def build_cached_results_for_airport(views, rows, lat, lon):
    """Keep the original view-based response for clients that omit mode."""
    results = []
    for view, names in views.items():
        flights = [row for row in rows if row["runway"] in names]
        messages = []
        for row in flights:
            label = "Departure" if row["status"] == "detected" else "Possible departure"
            messages.append(
                f"{label} on runway {row['runway']}: {row['flight']} ({row['desc']}) "
                f"at {row['altitude_ft']:,} ft, {row['speed_knots']} knots."
            )
        results.append({
            "view": view, "label": f"Departures (RWY {'/'.join(names)})",
            "message": "\n".join(messages) or "No departures detected.",
            "lat": lat, "lon": lon, "mapZoom": 11,
            "primary": not results, "active": any(r["status"] == "detected" for r in flights),
            "possible": any(r["status"] == "possible" for r in flights),
        })
    return results


def _coerce_int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def filter_cached_results_for_recency(cached_doc: Dict[str, Any]) -> Dict[str, Any]:
    doc = dict(cached_doc or {})
    raw_results = doc.get("results")
    if not isinstance(raw_results, list):
        doc["results"] = []
        return doc

    meta = doc.get("meta")
    if not isinstance(meta, dict):
        meta = {}
        doc["meta"] = meta

    stats_version = _coerce_int(meta.get("view_stats_version"))
    view_stats_raw = meta.get("view_stats") if stats_version == VIEW_STATS_VERSION else {}
    view_stats = view_stats_raw if isinstance(view_stats_raw, dict) else {}

    now_epoch = int(utc_now().timestamp())
    cutoff_epoch = now_epoch - max(ACTIVE_VIEW_WINDOW_SECONDS, 0)
    filtered: List[Dict[str, Any]] = []

    for result in raw_results:
        if not isinstance(result, dict):
            continue

        view_name = str(result.get("view", "")).strip()
        if not view_name:
            continue

        stats = view_stats.get(view_name)
        if not isinstance(stats, dict):
            stats = {}

        last_positive_at = _coerce_int(stats.get("lastPositiveAt"))
        primary_from_stats = bool(stats.get("primary"))
        primary = bool(result.get("primary")) or primary_from_stats or view_name == "departures"
        active = bool(result.get("active"))
        seen_recently = last_positive_at is not None and last_positive_at >= cutoff_epoch

        if primary or active or seen_recently or result.get("possible"):
            filtered.append(
                {
                    "view": view_name,
                    "label": result.get("label", view_name),
                    "message": result.get("message", ""),
                    "lat": result.get("lat"),
                    "lon": result.get("lon"),
                    "mapZoom": result.get("mapZoom"),
                }
            )

    if not filtered:
        # Backward-compatible fallback so callers always have something to render.
        first = next((r for r in raw_results if isinstance(r, dict)), None)
        if first:
            filtered.append(
                {
                    "view": first.get("view", "departures"),
                    "label": first.get("label", "Departures"),
                    "message": first.get("message", "No aircraft found within the specified radius."),
                    "lat": first.get("lat"),
                    "lon": first.get("lon"),
                    "mapZoom": first.get("mapZoom"),
                }
            )

    doc["results"] = filtered
    meta["active_view_window_seconds"] = max(ACTIVE_VIEW_WINDOW_SECONDS, 0)
    meta["view_stats_version"] = VIEW_STATS_VERSION
    return doc

def calculate_relative_speed(gs: float, aircraft_track: float, user_to_aircraft_bearing: float) -> float:
    # calculate the bearing from aircraft to user
    aircraft_to_user_bearing = (user_to_aircraft_bearing + 180) % 360
    # calculate the angle difference between the aircraft's track and the bearing to user
    angle_diff = aircraft_track - aircraft_to_user_bearing
    # normalize the angle to be within [-180, 180]
    angle_diff = (angle_diff + 180) % 360 - 180
    # calculate the relative speed
    relative_speed = gs * cos(radians(angle_diff))
    return relative_speed  # positive: approaching, negative: moving away

def find_nearest_aircraft(
    aircraft_list: list,
    center_lat: float,
    center_lon: float,
    max_alt: float = None,
    movement: str = None,
    max_distance_km: float = None,
    expected_track: float = None,
    track_tolerance: float = None,
):
    # find the nearest aircraft that is airborne with valid speed
    if not aircraft_list:
        return None, None

    nearest = None
    min_distance = float('inf')

    for aircraft in aircraft_list:
        # get the geometric & barometric altitude and ground speed
        alt_geom = aircraft.get('alt_geom')
        alt_baro = aircraft.get('alt_baro')
        gs = aircraft.get('gs')
        track = aircraft.get('track')

        # exclude aircraft on the ground
        if isinstance(alt_baro, str) and alt_baro.lower() == "ground":
            continue

        # determine aircraft's altitude by various means
        if alt_baro is not None:
            try:
                altitude = float(alt_baro)
            except (ValueError, TypeError):
                continue
        elif alt_geom is not None:
            try:
                altitude = float(alt_geom)
            except (ValueError, TypeError):
                continue
        else:
            continue

        # skip if altitude < 100ft
        if altitude <= 100:
            continue

        # skip if altitude > max_alt (if provided)
        if max_alt is not None and altitude > max_alt:
            continue

        if gs is None or gs == 0:
            continue

        # skip if no lat/lon
        aircraft_lat = aircraft.get('lat')
        aircraft_lon = aircraft.get('lon')
        if aircraft_lat is None or aircraft_lon is None:
            continue

        if expected_track is not None:
            if track is None:
                continue
            tol = 35.0 if track_tolerance is None else float(track_tolerance)
            if _angular_diff_degrees(float(track), float(expected_track)) > tol:
                continue

        # filter by movement (receding/approaching)
        if movement:
            if track is None:
                continue
            
            # calculate bearing and relative speed for filtering
            bearing = calculate_bearing(center_lat, center_lon, aircraft_lat, aircraft_lon)
            rel_speed = calculate_relative_speed(gs, track, bearing)
            
            if movement.lower() == "receding" and rel_speed >= 0:
                continue # skip if approaching or stationary
            elif movement.lower() == "approaching" and rel_speed <= 0:
                continue # skip if receding or stationary

        # calculate the distance
        distance_km = haversine_distance(center_lat, center_lon, aircraft_lat, aircraft_lon)
        if max_distance_km is not None and distance_km > max_distance_km:
            continue
        if distance_km < min_distance:
            min_distance = distance_km
            nearest = aircraft

    if nearest:
        log_entry = {
            "flight": (nearest.get('flight') or 'N/A').strip(),
            "description": nearest.get('desc', 'Unknown TIS-B aircraft'),
            "altitude_baro": nearest.get('alt_baro'),
            "altitude_geom": nearest.get('alt_geom'),
            "ground_speed": nearest.get('gs'),
            "track": nearest.get('track'),
            "year": nearest.get('year'),
            "operator": nearest.get('ownOp'),
            "distance_km": min_distance,
            "bearing_deg": calculate_bearing(center_lat, center_lon, nearest.get('lat'), nearest.get('lon')),
            "timestamp": datetime.utcnow().isoformat() + 'Z'
        }
        logger.log_struct(log_entry, severity="INFO")

    return nearest, min_distance


def retry_after_seconds(value):
    """Retry-After can specify seconds or an HTTP date."""
    if not isinstance(value, str) or not value:
        return 0
    try:
        if value.isdigit():
            return float(int(value))
        return max(0, parsedate_to_datetime(value).timestamp() - time.time())
    except (ValueError, TypeError, OverflowError):
        return 0


class ProviderLimiter:
    """One process-wide adsb.fi budget, with interactive requests first."""

    def __init__(self, interval):
        self.interval = interval
        self.condition = Condition()
        self.interactive = deque()
        self.background = deque()
        self.background_calls = 0
        self.next_start = 0.0
        self.busy = False

    def _acquire(self, background, deadline):
        queue = self.background if background else self.interactive
        ticket = object()
        with self.condition:
            queue.append(ticket)
            try:
                while True:
                    now = time.monotonic()
                    if now >= deadline or self.next_start > deadline:
                        raise requests.Timeout("Flight data queue timed out.")
                    # Recheck priority after every wakeup. A sleeping poller
                    # cannot reserve the next slot ahead of a new lookup.
                    first = (self.interactive or self.background)[0]
                    if self.busy or first is not ticket:
                        self.condition.wait(deadline - now)
                    elif now < self.next_start:
                        self.condition.wait(self.next_start - now)
                    else:
                        self.busy = True
                        self.next_start = now + self.interval
                        if background:
                            self.background_calls += 1
                        return
            finally:
                queue.remove(ticket)
                self.condition.notify_all()

    def get(self, url, *, background, deadline):
        self._acquire(background, deadline)
        cooldown = 0
        try:
            response = requests.get(url, timeout=PROVIDER_TIMEOUT_S)
            if response.status_code == 429:
                cooldown = max(self.interval, retry_after_seconds(response.headers.get("Retry-After")))
            return response
        finally:
            with self.condition:
                if cooldown:
                    self.next_start = time.monotonic() + cooldown
                self.busy = False
                self.condition.notify_all()


# Cloud Run uses one instance and one Uvicorn worker per service.
provider_limiter = ProviderLimiter(max(1.0, POLL_SLEEP_MS / 1000))
client_limiter = ClientLimiter()
live_snapshots = LiveSnapshots()


def lookup_client(request):
    # Direct Cloud Run ingress appends the peer address. Ignore any prefix
    # sent by the caller. Outside Cloud Run use the ASGI server's peer.
    if os.getenv("K_SERVICE"):
        forwarded = request.headers.getlist("x-forwarded-for")
        if forwarded:
            try:
                return str(ip_address(forwarded[-1].rsplit(",", 1)[-1].strip()))
            except ValueError:
                pass
    return request.client.host if request.client else "unknown"


def get_aircraft_data(lat: float, lon: float, dist: float, *, background=False, deadline=None):
    url = f"{ADSB_API}/lat/{lat}/lon/{lon}/dist/{dist}"
    if deadline is None:
        deadline = time.monotonic() + PROVIDER_TIMEOUT_S

    try:
        response = provider_limiter.get(url, background=background, deadline=deadline)
        if response.status_code == 429:
            # Retry once through the same queue, including the shared cooldown.
            response = provider_limiter.get(url, background=background, deadline=deadline)
        response.raise_for_status()
        return response.json()
    except requests.exceptions.RequestException as e:
        raise HTTPException(status_code=502, detail=f"Error fetching data from ads-b api: {e}")
    except ValueError:
        raise HTTPException(status_code=502, detail="Error decoding json response from ads-b api.")

def get_ordinal_direction(bearing: int) -> str:
    # determine the ordinal direction from the bearing
    direction_index = int(((bearing + 22.5) % 360) // 45)
    directions = ["north", "northeast", "east", "southeaast", "south", "southwest", "west", "northweest"]
    return directions[direction_index]

#
# api endpoints
#

# home page render
@app.get("/")
@app.get("/index.html")
def render_whatsoverhead(request: Request):
    return templates.TemplateResponse(
        request=request, name="whatsoverhead_dev.html" if DEV == "True" else "whatsoverhead.html"
    )

# healthcheck
@app.get("/health")
def health_check():
    return {"status": "healthy"}

@app.get("/healthz")
def healthz_check():
    return {"status": "ok"}


@app.get("/airports")
def list_airports():
    airports = load_airports_config()
    items: List[Dict[str, Any]] = []

    for key_raw, cfg in airports.items():
        key = str(key_raw).strip().lower()
        if not key:
            continue
        if not isinstance(cfg, dict):
            continue

        code = str(cfg.get("code", key)).upper()
        title = str(cfg.get("title", f"What's Taking Off at {code}?"))
        views = cfg.get("views")
        view_count = len(views) if isinstance(views, dict) else 0

        items.append(
            {
                "key": key,
                "code": code,
                "title": title,
                "view_count": view_count,
            }
        )

    items.sort(key=lambda x: x["code"])
    return {"airports": items, "count": len(items)}


def build_airport_document(airport_key, airport_cfg, existing_doc, provider_data,
                           provider_ms, run_id, ends):
    fetch_lat, fetch_lon, fetch_dist_nm = landing.coverage(ends)
    if not isinstance(provider_data, dict) or not isinstance(provider_data.get("aircraft"), list):
        raise HTTPException(status_code=502, detail="Invalid aircraft data.")
    aircraft_list = provider_data["aircraft"]
    now = time.time()
    age = snapshot_age(provider_data, now)
    if age > MAX_POSITION_AGE_S:
        raise HTTPException(status_code=502, detail="Aircraft data is out of date.")

    now_epoch = int(now)
    code = airport_cfg.get("code", airport_key.upper())
    rows, history = departures.detect(
        aircraft_list, ends, age, existing_doc.get("departureHistory", {}), now_epoch, airport=code
    )
    results = build_cached_results_for_airport(airport_cfg["views"], rows, fetch_lat, fetch_lon)
    prev_meta = existing_doc.get("meta") if isinstance(existing_doc.get("meta"), dict) else {}
    prev_stats_version = _coerce_int(prev_meta.get("view_stats_version"))
    prev_stats_raw = (
        prev_meta.get("view_stats")
        if prev_stats_version == VIEW_STATS_VERSION and isinstance(prev_meta.get("view_stats"), dict)
        else {}
    )
    view_stats: Dict[str, Dict[str, Any]] = {}

    for result in results:
        view_name = str(result.get("view", "")).strip()
        if not view_name:
            continue

        prev_stat = prev_stats_raw.get(view_name)
        if not isinstance(prev_stat, dict):
            prev_stat = {}

        last_positive_at = _coerce_int(prev_stat.get("lastPositiveAt"))
        if bool(result.get("active")):
            last_positive_at = now_epoch

        view_stats[view_name] = {
            "lastPositiveAt": last_positive_at,
            "primary": bool(result.get("primary", False)),
        }

    cache_doc = {
        "airportKey": airport_key,
        "code": code,
        "title": airport_cfg.get("title", f"What's Taking Off at {airport_key.upper()}?"),
        "updatedAt": now_epoch,
        "provider": "adsb.fi",
        "results": results,
        "landing": landing.approaches(aircraft_list, ends, age, airport=code),
        "departures": rows,
        "departureHistory": history,
        "meta": {
            "fetch_lat": fetch_lat,
            "fetch_lon": fetch_lon,
            "fetch_dist_nm": fetch_dist_nm,
            "fetch_dist_km": fetch_dist_nm * 1.852,
            "aircraft_count": len(aircraft_list),
            "poll_run_id": run_id,
            "provider_call_ms": provider_ms,
            "view_stats": view_stats,
            "view_stats_version": VIEW_STATS_VERSION,
        },
    }

    return cache_doc


# Dev has no scheduler. Load only the requested airport and share its result
# across both tabs. Never read or update production Firestore from this path.
_dev_airports = TTLCache(maxsize=64, ttl=departures.HISTORY_SECONDS + 60)
_dev_airport_lock = Lock()


def dev_airport_document(airport_key):
    with _dev_airport_lock:
        existing = _dev_airports.get(airport_key, {})
        if time.time() - existing.get("updatedAt", 0) >= 30:
            airports = load_airports_config()
            if airport_key not in airports:
                raise HTTPException(status_code=404, detail="Unknown airport.")
            cfg = airports[airport_key]
            runways = landing.load_runways(tuple(a.get("icao") for a in airports.values()))
            start = time.monotonic()
            ends = runways[cfg["icao"]]
            data = get_aircraft_data(*landing.coverage(ends))
            elapsed_ms = int((time.monotonic() - start) * 1000)
            _dev_airports[airport_key] = build_airport_document(
                airport_key, cfg, existing, data, elapsed_ms, "dev", ends
            )
        return _dev_airports[airport_key].copy()


def firestore_airport_document(airport_key):
    try:
        client = get_firestore_client()
        snap = client.collection(FIRESTORE_COLLECTION).document(airport_key).get()
    except HTTPException:
        raise
    except Exception as e:
        logger.log_struct(
            {
                "message": "cached read failed",
                "airport_key": airport_key,
                "error": get_error_text(e),
                "severity": "ERROR",
            }
        )
        raise HTTPException(status_code=500, detail="Failed to read cache.")

    if not snap.exists:
        raise HTTPException(status_code=404, detail=f"No cache available for code '{airport_key}'.")

    return snap.to_dict() or {}


@app.get("/cached")
def get_cached_airport(code: str, response: Response, mode: str = "", view: str = ""):
    airport_key = (code or "").strip().lower()
    if not airport_key or not AIRPORT_KEY_RE.match(airport_key):
        raise HTTPException(status_code=400, detail="Missing or invalid code.")

    if DEV == "True":
        cached_doc = dev_airport_document(airport_key)
    else:
        cached_doc = firestore_airport_document(airport_key)
    response.headers["Cache-Control"] = "public, max-age=5"
    mode = mode.lower()
    history = cached_doc.pop("departureHistory", {})
    rows = {name: cached_doc.pop(name, None) for name in ("landing", "departures")}
    if mode not in rows:
        return filter_cached_results_for_recency(cached_doc)
    if rows[mode] is None:
        raise HTTPException(status_code=404, detail="Airport data is not available yet.")

    now = time.time()
    updated = cached_doc["updatedAt"]
    stale = now - updated > 120
    title = cached_doc.get("title") or f"What's Taking Off at {cached_doc['code']}?"
    results = rows[mode]
    recent = []
    if mode == "landing":
        title = title.replace("Taking Off", "Landing", 1)
    else:
        recent = departures.recent(history, now)
        if view:
            names = load_airports_config()[airport_key]["views"].get(view.lower())
            if not names:
                raise HTTPException(status_code=400, detail="Unknown airport view.")
            results = [r for r in results if r["runway"] in names]
            recent = [r for r in recent if r["runway"] in names]
    meta = cached_doc.get("meta") or {}
    return {
        "airportKey": airport_key, "code": cached_doc["code"], "title": title,
        "lat": meta.get("fetch_lat"), "lon": meta.get("fetch_lon"),
        "updatedAt": updated, "provider": cached_doc["provider"],
        "stale": stale, "results": [] if stale else results, "recent": recent,
    }


@app.post("/poll")
def poll_cache(request: Request):
    if DEV == "True":
        raise HTTPException(status_code=404, detail="Scheduled polling is disabled in dev.")
    validate_poll_secret(request)

    run_started = utc_now()
    run_id = run_started.isoformat().replace("+00:00", "Z")
    holder = request.headers.get("X-CloudScheduler-JobName") or request.headers.get("User-Agent") or "poller"

    updated: List[str] = []
    skipped: List[str] = []
    errors: List[Dict[str, str]] = []

    try:
        client = get_firestore_client()
    except HTTPException:
        raise
    except Exception as e:
        logger.log_struct(
            {
                "message": "poll failed to create firestore client",
                "run_id": run_id,
                "error": get_error_text(e),
                "severity": "ERROR",
            }
        )
        raise HTTPException(status_code=500, detail="Failed to initialize Firestore client.")

    try:
        acquired, lease_until = acquire_poller_lock(client, holder=holder, run_id=run_id)
    except Exception as e:
        logger.log_struct(
            {
                "message": "poll failed to acquire lock",
                "run_id": run_id,
                "error": get_error_text(e),
                "severity": "ERROR",
            }
        )
        raise HTTPException(status_code=500, detail="Failed to acquire poll lock.")

    if not acquired:
        logger.log_struct(
            {
                "message": "poll skipped due to active lease",
                "run_id": run_id,
                "lease_until": lease_until.isoformat().replace("+00:00", "Z") if lease_until else None,
                "severity": "INFO",
            }
        )
        return {
            "ok": True,
            "skipped_all": True,
            "updated": updated,
            "skipped": skipped,
            "errors": errors,
            "run_id": run_id,
        }

    calls_before_poll = provider_limiter.background_calls
    # Leave time for the last HTTP call before the poll lease expires.
    poll_deadline = time.monotonic() + POLL_LEASE_SECONDS - PROVIDER_TIMEOUT_S

    try:
        airports = load_airports_config()
        try:
            runways = landing.load_runways(tuple(
                cfg.get("icao") for cfg in airports.values() if isinstance(cfg, dict)
            ))
        except (OSError, KeyError, ValueError) as exc:
            # Keep the existing departure cache available if the runway file is missing.
            runways = {}
            errors.append({"code": "_runways", "error": str(exc)})

        for airport_key_raw, airport_cfg in airports.items():
            airport_key = str(airport_key_raw).strip().lower()

            if not airport_key or not AIRPORT_KEY_RE.match(airport_key):
                err = "Invalid airport key."
                errors.append({"code": str(airport_key_raw), "error": err})
                skipped.append(str(airport_key_raw))
                continue

            if not isinstance(airport_cfg, dict):
                err = "Invalid airport config."
                errors.append({"code": airport_key, "error": err})
                skipped.append(airport_key)
                continue

            try:
                ends = runways[airport_cfg["icao"]]
                fetch = landing.coverage(ends)

                existing_doc: Dict[str, Any] = {}
                try:
                    existing_snap = client.collection(FIRESTORE_COLLECTION).document(airport_key).get()
                    if existing_snap.exists:
                        existing_doc = existing_snap.to_dict() or {}
                except Exception as e:
                    logger.log_struct(
                        {
                            "message": "failed to read existing cache doc before update",
                            "run_id": run_id,
                            "airport_key": airport_key,
                            "error": get_error_text(e),
                            "severity": "WARNING",
                        }
                    )

                provider_t0 = time.time()
                provider_data = get_aircraft_data(*fetch, background=True, deadline=poll_deadline)
                provider_ms = int((time.time() - provider_t0) * 1000)

                cache_doc = build_airport_document(
                    airport_key, airport_cfg, existing_doc, provider_data, provider_ms,
                    run_id, ends,
                )

                client.collection(FIRESTORE_COLLECTION).document(airport_key).set(cache_doc)
                updated.append(airport_key)

                logger.log_struct(
                    {
                        "message": "airport cache updated",
                        "run_id": run_id,
                        "airport_key": airport_key,
                        "provider_call_ms": provider_ms,
                        "aircraft_count": cache_doc["meta"]["aircraft_count"],
                        "result_count": len(cache_doc["results"]),
                        "severity": "INFO",
                    }
                )
            except Exception as e:
                err_text = get_error_text(e)
                errors.append({"code": airport_key, "error": err_text})
                logger.log_struct(
                    {
                        "message": "airport poll failed",
                        "run_id": run_id,
                        "airport_key": airport_key,
                        "error": err_text,
                        "severity": "ERROR",
                    }
                )
    except Exception as e:
        err_text = get_error_text(e)
        errors.append({"code": "_poll", "error": err_text})
        logger.log_struct(
            {
                "message": "poll failed before completion",
                "run_id": run_id,
                "error": err_text,
                "severity": "ERROR",
            }
        )
    finally:
        try:
            release_poller_lock(client, holder=holder)
        except Exception as e:
            logger.log_struct(
                {
                    "message": "failed to release poll lock (lease will expire)",
                    "run_id": run_id,
                    "error": get_error_text(e),
                    "severity": "ERROR",
                }
            )

    logger.log_struct(
        {
            "message": "poll completed",
            "run_id": run_id,
            "updated": updated,
            "skipped": skipped,
            "errors": errors,
            "provider_calls": provider_limiter.background_calls - calls_before_poll,
            "severity": "INFO",
        }
    )

    return {
        "ok": True,
        "skipped_all": False,
        "updated": updated,
        "skipped": skipped,
        "errors": errors,
        "run_id": run_id,
    }


def overhead_response(data, lat, lon, dist, max_alt, movement, elevation_ft, output, include_icao, mode):
    smart = mode == "smart"
    select = heard.find_smart if smart else heard.find_heard
    match = select(
        data["aircraft"], lat, lon, snapshot_age_s=snapshot_age(data, time.time()),
        radius_km=dist, elevation_ft=elevation_ft, max_alt=max_alt, movement=movement,
    )
    if not match:
        message = heard.SMART_NO_MATCH if smart else heard.NO_MATCH
        if output in ("text", "siri"):
            return Response(content=message, media_type="text/plain")
        return {"message": message} if output == "web" else build_empty_aircraft_payload(message)

    recent = match.recent if smart else match
    if output == "web":
        row = overhead_row(match.aircraft, match.distance_km, match.bearing)
        row.update(match.details if smart else observer_details(
            match.aircraft, match.distance_km, match.bearing, elevation_ft))
        if smart:
            row["match_type"] = match.kind
        if recent:
            row.update(
                seconds_since_pass=round(recent.seconds_since_pass),
                pass_overhead=recent.elevation >= heard.OVERHEAD_DEG,
                pass_altitude_ft=round(recent.pass_altitude_ft, -2),
            )
        return row

    message = heard.describe_smart(match) if smart else heard.describe_pass(match)
    if output in ("text", "siri"):
        return Response(content=message, media_type="text/plain")
    ac = match.aircraft
    result = {
        **({"icao": aircraft_icao(ac)} if include_icao else {}),
        "flight": str(ac.get("flight") or "").strip() or "N/A",
        "desc": ac.get("desc") or ac.get("t") or "Unknown aircraft",
        "alt_baro": str(ac["alt_baro"]) if ac.get("alt_baro") is not None else None,
        "alt_geom": ac.get("alt_geom"),
        "gs": ac.get("gs"), "track": ac.get("track"),
        "year": ac.get("year"), "ownop": ac.get("ownOp"),
        "distance_km": round(match.distance_km, 1),
        "bearing": round(match.bearing) % 360,
        "relative_speed_knots": (calculate_relative_speed(float(ac["gs"]), float(ac["track"]), match.bearing)
                                 if ac.get("track") is not None else None),
        "message": message,
    }
    if smart:
        result["match_type"] = match.kind
        result.update(match.details)
    if recent:
        result.update(
            closest_distance_km=round(recent.closest_km, 2),
            seconds_since_pass=round(recent.seconds_since_pass, 1),
            seconds_since_sound=round(recent.seconds_since_sound, 1),
        )
    return result


# find nearest plane
@app.get("/nearest_plane")
def nearest_plane(
    request: Request,
    lat: float,
    lon: float,
    dist: Optional[float] = 5.0,
    max_alt: Optional[float] = None,
    movement: Optional[str] = None,
    format: Optional[str] = "text",
    mode: Optional[str] = None,
    elevation_ft: float = 0,
    include_icao: bool = False,
):

    if dist is None:
        dist = float(DISTANCE)

    output = format.lower()
    siri = output == "siri"
    selection = (mode or ("smart" if siri else "nearest")).lower()
    wide_search = selection in ("heard", "smart")
    # Keep the original upstream radius and selection for existing Shortcuts.
    # Both pass-aware modes need a wider snapshot, in nautical miles.
    if wide_search and not (
        0 < dist <= heard.SEARCH_KM and -90 <= lat <= 90 and -180 <= lon <= 180
        and -2000 <= elevation_ft <= 30000
    ):
        raise HTTPException(status_code=422, detail="Invalid coordinates, elevation or pass radius.")
    retry = client_limiter.retry_after(lookup_client(request))
    if retry:
        headers = {"Retry-After": str(retry)}
        message = f"Please wait {retry} {'second' if retry == 1 else 'seconds'} before trying again."
        # Both the original and Smart Shortcuts speak the response directly.
        if output in ("text", "siri"):
            return Response(message, media_type="text/plain", headers=headers)
        raise HTTPException(status_code=429, detail=message, headers=headers)
    try:
        data = live_snapshots.get(lat, lon, heard.SEARCH_NM if wide_search else dist,
                                  get_aircraft_data, timeout=2 * PROVIDER_TIMEOUT_S)
        if (wide_search or siri) and not fresh_snapshot(data):
            raise HTTPException(status_code=502, detail="Invalid aircraft data.")
    except HTTPException as exc:
        if siri and exc.status_code == 502:
            return Response("I couldn't get flight data right now. Please try again.", media_type="text/plain")
        raise
    if wide_search:
        return overhead_response(data, lat, lon, dist, max_alt, movement, elevation_ft, output,
                                 include_icao, selection)

    aircraft_list = data.get('aircraft', [])
    nearest_aircraft, distance_km = find_nearest_aircraft(aircraft_list, lat, lon, max_alt, movement)
    if siri:
        message = "I couldn't find an aircraft nearby."
        if nearest_aircraft:
            bearing = calculate_bearing(lat, lon, nearest_aircraft["lat"], nearest_aircraft["lon"])
            identity = heard.spoken_identity(nearest_aircraft)
            message = f"The closest aircraft is {identity}, {heard.spoken_location(nearest_aircraft, bearing)}."
        return Response(content=message, media_type="text/plain")

    if not nearest_aircraft:
        message = "No aircraft found within the specified radius."
        if output == "web":
            return {"message": message}
        if output == "text":
            return Response(content=message, media_type="text/plain")
        return AircraftResponse(**build_empty_aircraft_payload(message))

    if output == "web":
        bearing = calculate_bearing(lat, lon, nearest_aircraft["lat"], nearest_aircraft["lon"])
        track = read_track(nearest_aircraft, snapshot_age(data, time.time()),
                           require_motion=False, max_age_s=LAST_KNOWN_POSITION_LIMIT_S)
        if track and track.age_s > MAX_POSITION_AGE_S:
            # Keep the reported position. Do not project it or infer current motion.
            row = overhead_row(nearest_aircraft, distance_km, bearing)
            sky = sky_guide(nearest_aircraft, distance_km, bearing, elevation_ft)
            if sky:
                row["sky"] = {"elevation_deg": sky["elevation_deg"],
                              "last_known_age_s": ceil(track.age_s)}
            return row
        if track and track.age_s and track.heading is not None:
            east, north = track.offset(lat, lon)
            distance_km = hypot(east, north) / 1000
            bearing = degrees(atan2(east, north)) % 360
        row = overhead_row(nearest_aircraft, distance_km, bearing)
        if track:
            row.update(observer_details(nearest_aircraft, distance_km, bearing, elevation_ft))
        if row["track_deg"] is not None and row["speed_knots"] is not None:
            row["relative_speed_knots"] = round(calculate_relative_speed(
                row["speed_knots"], row["track_deg"], bearing
            ))
        return row

    payload = build_aircraft_payload(nearest_aircraft, lat, lon, distance_km)

    # log it
    logger.log_struct(
        {
            "message": payload["message"],
            "severity": "INFO"
        }
    )

    # text requested, return simple
    if format.lower() == "text":
        return Response(content=payload["message"] + "\n", media_type="text/plain")

    result = AircraftResponse(**payload)
    if include_icao:
        return {**result.model_dump(), "icao": aircraft_icao(nearest_aircraft)}
    return result

# EOF
