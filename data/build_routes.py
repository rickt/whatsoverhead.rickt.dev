"""Build a compact callsign index from the Virtual Radar Server CC0 extract."""
from collections import defaultdict
import json
from pathlib import Path
import re
import sqlite3
import sys
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


def build(source, target):
    db = sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)
    version, created = db.execute("SELECT Version, CreatedUtc FROM DatabaseVersion").fetchone()
    if version != 1:
        raise ValueError("Check the new VRS schema before importing it.")

    airports = {}
    for key, code, city, country, lat, lon in db.execute("""
            SELECT AirportId, Iata, Location, Iso2, Latitude, Longitude
            FROM Airport JOIN Country USING (CountryId)
            WHERE Iata != '' AND Location != '' AND Latitude IS NOT NULL AND Longitude IS NOT NULL
            """):
        if re.fullmatch("[A-Z]{3}", code) and re.fullmatch("[A-Z]{2}", country):
            airports[key] = dict(code=code, city=city.strip(), country=country,
                                 lat=round(lat, 4), lon=round(lon, 4))

    # A callsign alone cannot identify the current leg on a multi-stop route.
    by_prefix = defaultdict(dict)
    used = set()
    for flight, origin, dest in db.execute("""
            SELECT Callsign, FromAirportId, ToAirportId FROM Route
            WHERE NOT EXISTS (SELECT 1 FROM RouteStop WHERE RouteStop.RouteId = Route.RouteId)
            ORDER BY Callsign
            """):
        if not re.fullmatch("[A-Z]{3}[A-Z0-9]{1,4}", flight) or not any(c.isdigit() for c in flight):
            continue
        if origin not in airports or dest not in airports or airports[origin]["code"] == airports[dest]["code"]:
            continue
        by_prefix[flight[:3]][flight] = [str(origin), str(dest)]
        used.update((origin, dest))
    db.close()

    def write(name, value):
        data = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        archive.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)

    with ZipFile(target, "w") as archive:
        archive.comment = f"Virtual Radar Server standing-data CC0, {created} UTC".encode()
        write("airports", {key: airports[key] for key in sorted(used)})
        for prefix, routes in by_prefix.items():
            write(prefix, routes)
    print(f"{sum(map(len, by_prefix.values()))} callsigns, {len(used)} airports")


if __name__ == "__main__":
    build(Path(sys.argv[1]), Path(__file__).with_name("routes.zip"))
