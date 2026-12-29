"""Estimate departures from runway geometry and ADS-B climb reports."""
from landing import flight_row
from tracks import read_track


HISTORY_SECONDS = 300
HISTORY_LIMIT = 5


def _alignment(track, runway):
    delta = abs((track.heading - runway.heading + 180) % 360 - 180)
    if delta > 15:
        return None
    along, cross = runway.project(track)
    past = along - runway.length_m
    beyond = max(0, past)
    if along < 300 or past > 10000 or abs(cross) > 200 + 0.09 * beyond:
        return None

    # Allow liftoff anywhere along the strip. Interpolate pavement elevation
    # up to the departure end, then use that end as the height reference.
    slope = (runway.exit_elevation_ft - runway.elevation_ft) / runway.length_m
    elevation = runway.elevation_ft + slope * min(along, runway.length_m)
    height = track.altitude_ft + track.rate_ft_min * track.age_s / 60 - elevation
    if not max(20, beyond * 0.04) <= height <= min(6500, 300 + along * 0.55):
        return None

    # The corridor widens after the runway end to allow for small course
    # changes. Require strong evidence from at least one of climb or alignment.
    aligned = delta <= 10 and abs(cross) <= 120 + 0.045 * beyond
    climbing = track.rate_ft_min >= 250
    if not aligned and not climbing:
        return None
    status = "detected" if aligned and climbing else "possible"
    return abs(cross) + 20 * delta, runway.name, past, status


def detect(aircraft, runways, snapshot_age_s, previous, now, *, airport=None):
    rows = []
    history = {key: row for key, row in previous.items()
               if row["lastSeenAt"] > now - HISTORY_SECONDS}
    current = set()
    for ac in aircraft:
        track = read_track(ac, snapshot_age_s)
        if not track or not 30 <= track.speed_m_s <= 155:
            continue
        if track.has_rate and track.rate_ft_min <= 0:
            continue
        matches = (_alignment(track, r) for r in runways)
        best = min((m for m in matches if m), default=None)
        if not best:
            continue
        _, name, past, status = best
        reference = "past_end" if past >= 0 else "before_end"
        row = flight_row(ac, track, name, abs(past), reference, status, airport=airport)
        key = str(ac.get("hex") or ac.get("r") or ac.get("flight") or "").strip().upper()
        if key:
            if key in current:
                continue
            current.add(key)
            if status == "detected":
                history[key] = dict(row, lastSeenAt=now)
        rows.append(row)

    # Remember the last strong match while a weaker observation is on screen.
    latest = sorted(history, key=lambda k: history[k]["lastSeenAt"], reverse=True)
    history = {k: dict(history[k], visible=k in current) for k in latest[:HISTORY_LIMIT]}
    rows.sort(key=lambda row: (row["status"], row["distance_km"]))
    return rows, history


def recent(history, now):
    return [{k: v for k, v in row.items() if k != "visible"}
            for row in sorted(history.values(), key=lambda r: r["lastSeenAt"], reverse=True)
            if not row["visible"] and row["lastSeenAt"] > now - HISTORY_SECONDS]
