# whatsoverhead
what aircraft is overhead?

live demo: [https://whatsoverhead.rickt.dev](https://whatsoverhead.rickt.dev)

## what is it

a self-contained python app that reports if any aircraft are overhead of a given location / set of coordinates. 

uses the free [adsb.fi](https://adsb.fi) [ADS-B API](https://github.com/adsbfi/opendata/blob/main/README.md). 

* static assets (frontend HTML/JS, a PNG and an .ico) are in the [static](https://github.com/rickt/whatsoverhead/tree/main/static) and [templates](https://github.com/rickt/whatsoverhead/tree/main/templates) folders
* (old) scripts to build/push/deploy to GCP Cloud Run are in [scripts](https://github.com/rickt/whatsoverhead/tree/main/scripts)
* i deploy automatically on commits to GCP Cloud Run using a [workflow](https://github.com/rickt/whatsoverhead/tree/main/.github/workflows) but you can put it wherever. 

## how it works
1. use as a webpage
* `/` home page or base URL renders the web page HTML/JS from the [templates](https://github.com/rickt/whatsoverhead/tree/main/templates) folder
* asks user to allow giving their location to the webpage 
* shows the user if any aircraft are overhead
2. use as an API
* `/nearest_plane` URL takes parameters and returns JSON or text as you prefer

## Siri and Smart mode

Name the Shortcut “What aircraft is overhead?”
Set the URL action to the URL below. Keep the Latitude and Longitude variables
in place of the braces.

```text
https://api.whatsoverhead.rickt.dev/nearest_plane?format=siri&lat={Latitude}&lon={Longitude}
```

Keep the `/health` request, location actions and **Speak Contents of URL** action.
If the URL already has `format=siri` and no `mode`, no change is necessary.
Shortcuts that send only coordinates still get the original nearest aircraft text.

`format=siri` selects Smart mode by default. One request gets one ADS-B snapshot.
The server checks these conditions in order.

1. If aircraft are overhead now, report the one with the highest elevation angle
   within the search radius. The minimum angle is 60 degrees above the horizon.
2. Otherwise, check for a recent pass at the same minimum angle. The aircraft
   can now be outside the radius. Estimate when its sound reached the listener.
   Consider sound that arrived in the last 40 seconds. Report the most likely
   aircraft, the time since the pass and its current distance and direction.
3. Otherwise, report the nearest eligible aircraft within the radius.
   Give the horizontal distance and direction separately from the altitude.

Smart mode ignores positions older than 15 seconds. Below 5 knots, it requires
at least 200 ft/min of vertical motion or a rotorcraft report at least 500 ft
above the specified observer elevation. These slow aircraft can qualify for
a current position only. Siri gives the reported aircraft altitude.
The height above the listener can be different.

Use `mode=smart` to select Smart mode explicitly. With `format=json`, a match
includes `match_type` (`overhead`, `passed` or `nearby`). Only `passed` includes
the pass timing fields. Smart mode and Just Passed use the same distance
and elevation parameters below.

Use `mode=nearest&format=siri` for the closest aircraft only.
Use `mode=heard&format=siri` for the original Just Passed estimate.
Siri receives plain text. If the provider fails, Siri gets a spoken error
message with HTTP 200 so the Shortcut can read it.

## Where to look

The Overhead page and Smart mode estimate the current direction and angle above
the horizon from aircraft position, altitude and observer elevation. North is at
the top of the compass. The centre is directly overhead. The plane points along
the ground track. A dot indicates that the direction of travel is uncertain.
Face the indicated direction to follow left or right movement.
The display shows the position at lookup time. Run the lookup again to update it.

For **Find Nearest Aircraft**, a dashed ring marks the last reported position
if it was more than 15 seconds and at most 30 seconds old at lookup time.
The age label updates without another request. The marker stays at the
reported coordinates. Older positions have no compass.

The site uses browser altitude when its reported accuracy is within 100 metres.
For a Shortcut, supply `elevation_ft` in feet above sea level if known.
Otherwise the estimate assumes sea level. A higher observer elevation reduces
the angle. The compass does not need access to the device orientation sensor.

## Estimated routes

Smart mode and the site use a local index of callsigns from
[Virtual Radar Server standing data](https://github.com/vradarserver/standing-data)
(CC0). These are estimates. A callsign can change route. The app skips
multi-stop routes, registration matches and routes that conflict with the
aircraft position or the selected runway airport. It sends no requests for routes.

`format=web` and `mode=smart&format=json` can include `sky` and `route`.
The airport rows can also include `route`. If data is missing, the field
can be absent or null. The original coordinates-only Shortcut and explicit
`nearest` and `heard` speech formats stay the same.

To refresh the bundled snapshot, download the
[VRS SQLite extract](https://www.virtualradarserver.co.uk/Files/vrs-standing-data.zip).
Extract `vrs-standing-data.sqb`. Run the command below from the repository root.
Include the new `data/routes.zip` in the next release.

```sh
python data/build_routes.py /path/to/vrs-standing-data.sqb
```

## Just Passed

Select **What did I just hear?** on the home page to identify a recent flight.
**Find Nearest Aircraft** still selects the closest aircraft by horizontal distance.

For other clients, use `mode=heard` with `format=text` or `format=json`.
The server gets one snapshot within 17 nautical miles. It projects each
aircraft along its current track for up to 90 seconds into the past.
The estimate uses ground speed, vertical rate, position age and a sound speed of 343 m/s.
It favors sound that reached you about 10 seconds before the request.
It can also report a nearby aircraft that is overhead now or approaching.
Turns, weather and changes in speed can affect the result.

In this mode, `dist` limits the horizontal distance at closest approach in km
(default 5, maximum 30). Set `elevation_ft` to your elevation above sea level
in feet if known. The default is sea level.
For a match, JSON includes `closest_distance_km`, `seconds_since_pass` and
`seconds_since_sound`. Negative times indicate a future event.

Use `format=json&include_icao=true` with any lookup mode to get the aircraft
address in `icao` for a match. The site uses this address for ADS-B Exchange links.
If the address is missing or invalid, the site shows plain text.

## Flight rows

The site uses `/nearest_plane` with `format=web` for Overhead and Just Passed.
This returns one flight row or a `message` if there is no match. Existing
`text`, `json` and `siri` responses stay the same.

All views use `config/airlines.json` to look up the three-letter callsign prefix.
The file contains common display names. Check new prefixes against the
[FAA company designators](https://www.faa.gov/air_traffic/publications/atpubs/cnt_html/chap3_section_3.html).
The service reads the file once at startup. This lookup needs no network request.
The inferred airline can differ from the airline that sold the ticket.

A flight row includes `airline`, `ownop` and `year` when available. If the lookup
has no match, the site can show the reported owner or operator. A registration
alone does not identify an airline.

## Airport pages

Open `/static/takingoff/airport.html?code=lax`. Select **Taking Off** or **Landing**.
Both tabs use one aircraft snapshot per airport. A visible page checks for new data.
The service uses [OurAirports runway data](https://ourairports.com/data/) in
`data/runways.csv`. Run `python data/gencoords.py` to see each runway direction,
length and search radius. The service calculates the runway axis from both ends.
The first group in each airport's `views` list is the primary view for older clients.

Use `/cached?code=lax&mode=departures` or `/cached?code=lax&mode=landing` for JSON.
Omit `mode` for the original response with a message for each visible view.
Both modes give the same fields in `results`.

* `icao` gives the aircraft address when available.
* `flight`, `desc`, `runway` and `status` identify the flight, aircraft type,
  estimated runway and detection status.
* `distance_km` is the distance along the runway axis. `distance_reference` is
  `threshold` for an approach, or `before_end` or `past_end` for a departure.
* `altitude_ft`, `speed_knots`, `track_deg` and `vertical_rate_fpm` give the flight
  data. A positive rate indicates a climb. A null rate indicates missing data.

A green departure requires alignment and a climb of at least 250 ft/min.
The service checks aircraft over the runway and up to 10 km past its end.
Amber indicates a possible departure with weaker alignment or climb data.
The `recent` list holds up to five detected departures from the last five minutes.
The list excludes current flights. `lastSeenAt` is the observation time in Unix
seconds. It does not give the time of liftoff.

The service checks for descending aircraft within 12 km of the landing threshold.
An approach cannot confirm touchdown. Both modes hide current results after
two minutes and set `stale` to `true`. The endpoint returns HTTP 404 until the
first poll supplies the data.

## API endpoints
* render web page
  * **GET** `/`
  * description:
    * renders the home page of the app

* health check
  * **GET** `/health`
  * description:
    * returns health status of the API
  * parameters:
    * none
  * response:
    ```
    {
       "status": "healthy"
    }
    ```

* nearest plane
  * **GET** `/nearest_plane`
  * description:
    * returns the nearest aircraft to the given coordinates within a specified distance
     * parameters:
       ```
          | Name   | Type   | Default | Description                           |
          |--------|--------|---------|---------------------------------------|
          | lat    | float  | None    | Latitude of the location (required).  |
          | lon    | float  | None    | Longitude of the location (required). |
          | dist   | float  | 5.0     | Search radius in kilometers.          |
          | max_alt| float  | None    | Max altitude in feet (optional).      |
          | movement| string| None    | Filter: 'receding' or 'approaching'.  |
          | format | string | text    | Response format (text, json or siri). |
          | mode   | string | nearest | Use smart, heard or nearest. Siri defaults to smart. |
       ```
      * responses:
        * text:
          ```
          ABC123 is a Boeing 737-800 operated by Airline Inc. at bearing 270º (west), 3.2 kilometers away at 35000ft, speed 500 knots, ground track 270º, receding at 120 knots.
          ```
        * JSON:
          ```
          {
            "flight": "ABC123",
            "desc": "Boeing 737-800",
            "alt_baro": "35000",
            "alt_geom": 35000,
            "gs": 500,
            "track": 270,
            "year": 2023,
            "ownop": "Airline Inc.",
            "distance_km": 3.2,
            "bearing": 270,
            "relative_speed_knots": 120,
            "message": "ABC123 is a Boeing 737-800 operated by Airline Inc. at bearing 270º (west), 3.2 kilometers away at 35000ft, speed 500 knots, ground track 270º, receding at 120 knots."
          }
          ```
        * error example:
          ```
          {
             "detail": "Error fetching data from ads-b API: Timeout occurred."
          }
          ```

## Live search limits

Both home page buttons stay disabled during a search. They share a minimum
interval of 3 seconds between requests. The browser can reuse a location
for 15 seconds. It stops a flight request after 20 seconds and ignores late
responses.

Each IP address can make 20 requests to `/nearest_plane` in a rolling
60-second period. This includes cache hits and all output formats.
Health checks, airport pages and scheduled refreshes have a separate path.
At the limit, web and JSON requests get HTTP 429. The original text and
Siri Shortcuts get HTTP 200 with a spoken wait time. Both responses include
`Retry-After` in seconds.

Concurrent searches share one adsb.fi request if the coordinates and
provider radius match exactly. The service reuses a fresh snapshot for
up to 2.5 seconds. It applies filters and formats each answer separately.
The snapshot cache and IP counters run in memory in each worker.

## Shared adsb.fi request limit

The site, Siri and the scheduled airport refresh share one request queue.
The service starts one adsb.fi request at a time. The minimum interval between
starts is `POLL_SLEEP_MS` (default 1,100 ms, minimum 1,000 ms). A waiting
interactive lookup takes priority over the next scheduled airport request.
Cache reads do not use the queue.

After HTTP 429, the service waits at least one interval and retries once.
If adsb.fi specifies a longer `Retry-After`, the whole queue waits that long.
An interactive lookup has 10 seconds to start its requests. The poller reserves
the last 10 seconds of its lease for the final response. If the delay exceeds
the deadline, the service returns an error and keeps the existing airport data.

The queue runs in memory. Each Cloud Run service uses one instance with one
Uvicorn worker. Use a shared queue across processes before increasing either count.

## Development service

Use the dev Cloud Run URL for both the site and the API.
Dev fetches an airport snapshot on request and reuses it for 30 seconds.
The two tabs share this snapshot. Dev disables `/poll` and does not use Firestore.
Dev records departures only when a request gets new data. The history resets
when the instance stops.

## Local tests

Run these commands in a virtual environment from the repository root.
The tests use simulated provider responses and Firestore documents.

```sh
python -m pip install -r requirements-test.txt
python -m unittest discover -s tests
```

## notes
* the github [workflow](https://github.com/rickt/whatsoverhead/tree/main/.github/workflows) has separate deploy logic for commits to dev or main

## inspiration
inspiration for this came from John Wiseman's [whatsoverhead.com](https://whatsoverhead.com), which i loved! i wanted to know how it works and ended up writing my own version. 

