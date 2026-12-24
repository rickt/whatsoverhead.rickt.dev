"""Print the runway geometry in use. This command does not change the configuration."""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from landing import coverage, load_runways


def main():
    airports = json.loads((ROOT / "config" / "airports.json").read_text(encoding="utf-8"))
    runways = load_runways(tuple(cfg["icao"] for cfg in airports.values()))
    for cfg in airports.values():
        ends = runways[cfg["icao"]]
        lat, lon, radius = coverage(ends)
        print(f"{cfg['code']}  {lat}, {lon}  {radius} NM")
        for end in sorted(ends, key=lambda r: r.name):
            print(f"  {end.name:3}  {end.heading:05.1f}° true  {end.length_m:.0f} m"
                  f"  {end.lat}, {end.lon}")


if __name__ == "__main__":
    main()
