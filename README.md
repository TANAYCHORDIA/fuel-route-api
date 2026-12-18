# Fuel Route API

A Django API that takes a start and finish location anywhere in the USA and
returns:

- the driving route as GeoJSON (ready to draw on a map), plus a built-in
  Leaflet map page at `/`,
- the cost-optimal fuel stops along the route, assuming a **500-mile range**
  and **10 mpg** (a 50-gallon tank),
- the **total money spent on fuel** for the trip.

Built with **Django 6.1.4** (latest stable) and only free, keyless external
services: **OSRM** for routing and **Nominatim** for geocoding, both on
OpenStreetMap data.

## Quick start

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python manage.py runserver
```

Then open <http://127.0.0.1:8000/> for the map, or call the API:

```bash
curl "http://127.0.0.1:8000/api/route/?start=Chicago,%20IL&finish=Dallas,%20TX"
```

## Run locally with Docker

Build the image from the repository root and start it on the loopback interface.

```bash
docker build -t fuel-route-api .
docker run --rm --name fuel-route-local \
  -e DJANGO_DEBUG=1 -p 127.0.0.1:8000:8000 fuel-route-api
```

Open <http://127.0.0.1:8000/>. Check the running container at
<http://127.0.0.1:8000/api/health/>. Use `docker stop fuel-route-local` from
another terminal before starting a new container on port 8000. Rebuild the
image after changing the application.

`DJANGO_DEBUG=1` enables local HTTP. The image defaults to production mode,
which requires a `DJANGO_SECRET_KEY`. See [Configuration](#configuration)
for public deployments.

The map uses OpenFreeMap's Liberty vector basemap with OpenStreetMap data
and visible attribution. The basemap requires a WebGL-capable browser and
loads directly from OpenFreeMap. The route line and fuel stops remain
available if the background fails to load. [OpenFreeMap quick start](https://openfreemap.org/quick_start/)

## Follow a route

Open **Driving directions** in the fuel panel to see the planned route's
turns and fuel stops in order. Select any step to locate it on the map.
These are trip instructions for the road route. For a fuel detour, use the
listed address or highway exit because some station pins represent a town
center. The planner does not track GPS or reroute while driving.

The API includes the maneuver locations and distances in `route.directions`.
Directions come from the same OSRM request as the route geometry.

### Open a trip in Google Maps

After planning a trip, open **Open in Google Maps** in the fuel panel.
Google Maps opens the driving directions in the app when supported, or in
the browser. Long trips show numbered links. Open them in order, starting
each new part at the previous part's final fuel stop.

The API returns the ordered links in `navigation.google_maps_legs`. Each
link has up to three intermediate fuel stops for mobile browser support.
Links use verified station coordinates when available and otherwise try
the station's name and address. Google Maps calculates the road directions
between those locations. The route line, fuel prices, and cost estimates
remain in the fuel planner. [Google Maps directions URL documentation](https://developers.google.com/maps/documentation/urls/get-started#directions-action)

## API

### `GET /api/route/`

| Parameter | Required | Default | Notes |
|---|---|---|---|
| `start` | yes | — | US place name (`Chicago, IL`) or coordinates (`41.878,-87.630`) |
| `finish` | yes | — | Same as `start` |
| `range_miles` | no | `500` | Vehicle range on a full tank |
| `mpg` | no | `10` | Fuel economy |
| `max_detour_miles` | no | `20` | How far off-route a station may be to be considered |

`POST /api/route/` with a JSON body of the same fields is also supported.
`GET /api/health/` returns service status and the station count.

Example response (abridged from `examples/sample-response.json`):

```json
{
  "start":  {"query": "Chicago, IL", "name": "Chicago, Cook County, Illinois, United States",
             "latitude": 41.8756, "longitude": -87.6244},
  "finish": {"query": "Dallas, TX", "name": "Dallas, Dallas County, Texas, United States",
             "latitude": 32.7763, "longitude": -96.7969},
  "route": {
    "distance_miles": 967.2,
    "duration_hours": 14.6,
    "geometry": {"type": "LineString", "coordinates": [[-87.6244, 41.8756], "…"]}
  },
  "vehicle": {"range_miles": 500, "mpg": 10, "tank_capacity_gallons": 50.0,
              "initial_fuel_gallons": 50.0},
  "fuel_plan": {
    "initial_fill_gallons": 50.0,
    "initial_fill_cost": 152.95,
    "initial_fill_price_source": {
      "station_name": "Gulf", "city": "Bensenville", "state": "IL",
      "price_per_gallon": 3.059, "distance_miles": 17.1,
      "coordinate_source": "geonames_city_centroid", "used_nearest_fallback": false
    },
    "stops": [
      {"name": "HUCKS FOOD & FUEL #379", "city": "Marion", "state": "IL",
       "mile_marker": 315.1, "detour_miles_one_way": 1.3,
       "price_per_gallon": 2.929, "gallons_bought": 30.72, "cost": 89.98},
      {"name": "EXTRA MILE TRUCK STOP", "city": "Hooks", "state": "TX",
       "mile_marker": 804.1, "detour_miles_one_way": 0.5,
       "price_per_gallon": 2.817, "gallons_bought": 16.36, "cost": 46.10}
    ],
    "stop_count": 2,
    "total_gallons_bought": 97.08,
    "total_fuel_cost": 289.03,
    "total_distance_driven_miles": 970.8,
    "fuel_remaining_gallons": 0.0
  },
  "meta": {"geocode_calls": 2, "routing_calls": 1, "external_calls": 3,
           "cache_hits": 0, "candidate_stations_considered": 135,
           "response_time_ms": 96}
}
```

Errors have a JSON `error` field. Invalid inputs return `400`. Unknown or
unsupported locations, unavailable driving routes, and fuel gaps return
`422`. Provider failures return `502`. Geocoding saturation, unavailable
cache, or missing or invalid price data returns `503`. Explicit coordinates are
checked offline with Natural Earth 1:10m U.S. boundaries, which are
generalized along coasts and borders. Place-name searches use the
geocoder's country filter.

## How it works

### External call budget (the "don't hammer the free API" requirement)

| Input type | Geocode calls | Routing calls | Total |
|---|---|---|---|
| Coordinates for both ends | 0 | 1 (OSRM) | **1** |
| Place names | 2 (Nominatim) | 1 (OSRM) | **3** |
| Repeat of a previous request | 0 | 0 | **0** (cached for 24 h) |

Station prices are enriched offline and loaded into memory on first use.
The response `meta` reports each external call. Public Nominatim requests
are paced at one request per second across workers using the same Redis
cache, or within one process in local development. Configure an identifying
`EXTERNAL_USER_AGENT` when hosting publicly. For sustained traffic, configure
dedicated providers with `OSRM_BASE_URL` and `NOMINATIM_BASE_URL`.

### Finding stations along the route

1. The OSRM geometry is resampled to a point every ~2 miles.
2. Stations live in an in-memory lat/lon grid; only grid cells near the route
   are touched, so lookup cost scales with route length, not dataset size.
3. Each nearby station is projected onto the route to get its **mile marker**
   and **detour distance** (one-way miles off-route).
4. Stations at different route positions remain eligible. At a shared
   coordinate the planner uses the cheapest price.

### Choosing stops optimally

The planner evaluates reachable stations in route order. At each purchase
it considers filling the tank or buying just enough to reach the next
purchase or destination. Those quantities are sufficient to minimize cost
with linear per-gallon prices. Leg distance includes the estimated detours
from the previous station and to the next one. Fuel is calculated before
rounding the displayed amounts. A cold request with place names may spend
at least a second pacing the two geocoding calls.

### Assumptions worth knowing

- **Initial fill.** Every trip starts with a full tank priced at the cheapest
  station within 25 miles of the start, or the nearest station if none is
  within that radius. `total_fuel_cost` includes that fill and any en-route
  purchases. `vehicle.initial_fuel_gallons` reports the fuel on board at
  departure. The price source includes its straight-line distance from the
  start and whether the nearest-station fallback was used.
- **Station coordinates are city centroids.** The supplied CSV has no
  lat/lon, only a highway-style address, city and state, and bulk-geocoding
  ~7,500 addresses would breach Nominatim's usage policy. So
  `scripts/enrich_stations.py` matched each station's city to the GeoNames
  US populated-places dump (CC-BY) offline: 100% of US rows matched after 15
  manual overrides. Non-US rows (Canadian provinces) were dropped and
  duplicate locations deduped keeping the cheapest price, leaving **6,143
  stations** in `data/stations.csv`. The practical effect: detour distances
  are approximate (city centre vs. actual truck stop), which is fine for
  ranking stops but means marker positions on the map are town-level, not
  driveway-level. To use verified station coordinates, regenerate the
  dataset with `scripts/enrich_stations.py --station-coordinates verified.csv`.
  That CSV takes `opis_id,latitude,longitude` columns. Stops expose their
  coordinate source. The supplied dataset has no entries in Alaska, Hawaii,
  or D.C., so consider coverage when interpreting a fallback price.
- Prices are used exactly as supplied ($/gallon); the file doesn't state a
  fuel type or date, so no adjustment is made.

## Project layout

```
config/            Django project (settings, urls)
routing/
  views.py         JSON API + map page
  services/
    external.py    Nominatim geocoding + OSRM routing, cached, call-counted
    stations.py    Station dataset, grid index, route projection, pruning
    optimizer.py   Fuel-stop and purchase optimizer
    geometry.py    Haversine, resampling, projection helpers
  templates/       Leaflet map page
  tests/           Optimizer, geometry, dataset and API tests
data/
  fuel-prices-for-be-assessment.csv   Supplied file, untouched
  stations.csv                        Enriched, deduped, US-only stations
  us-boundary.geojson.gz              Compressed Natural Earth U.S. boundaries
scripts/
  enrich_stations.py                  Regenerates data/stations.csv
examples/
  sample-response.json                Chicago → Dallas example using a saved route
```

## Tests

```bash
python manage.py test
```

Covers purchase quantities, range boundaries, detours and fuel gaps, station
data, coordinate validation, provider failures, and cache behavior. External
providers are mocked in the test suite. The example response uses a saved
route and simulated provider calls.

## Configuration

For production, set `DJANGO_DEBUG=0`, a random `DJANGO_SECRET_KEY` of at
least 50 characters, and a comma-separated `DJANGO_ALLOWED_HOSTS` allowlist.
Serve the container behind an HTTPS reverse proxy and set
`DJANGO_TRUST_PROXY_HTTPS=1` only when the proxy overwrites
`X-Forwarded-Proto`. HSTS applies to the configured host. If every subdomain
is HTTPS-only, `DJANGO_HSTS_SUBDOMAINS=1` extends it to those subdomains and
`DJANGO_HSTS_PRELOAD=1` opts into sending the preload directive.

Gunicorn defaults to one worker. Set `REDIS_URL` to the same Redis instance
for every worker and replica before increasing `WEB_CONCURRENCY` or scaling
out. Use a Redis instance with capacity for the route cache and without key
eviction so the public-geocoder rate slot lasts for its configured interval.

Other settings include `OSRM_BASE_URL`, `NOMINATIM_BASE_URL`,
`EXTERNAL_USER_AGENT`, `EXTERNAL_TIMEOUT_SECONDS`, `EXTERNAL_CACHE_SECONDS`,
and `FUEL_STATIONS_CSV`.

The boundary asset contains the U.S., Puerto Rico, Guam, U.S. Virgin
Islands, American Samoa, and Northern Mariana Islands geometries from
[Natural Earth 1:10m Admin 0 Countries, v5.1.2](https://github.com/nvkelso/natural-earth-vector/blob/v5.1.2/geojson/ne_10m_admin_0_countries.geojson).
[Natural Earth terms of use](https://www.naturalearthdata.com/about/terms-of-use/)
