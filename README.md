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

Or with Docker:

```bash
docker build -t fuel-route-api .
docker run -p 8000:8000 fuel-route-api
```

## API

### `GET /api/route/`

| Parameter | Required | Default | Notes |
|---|---|---|---|
| `start` | yes | — | US place name (`Chicago, IL`) or coordinates (`41.878,-87.630`) |
| `finish` | yes | — | Same as `start` |
| `range_miles` | no | `500` | Vehicle range on a full tank |
| `mpg` | no | `10` | Fuel economy |
| `initial_fuel_gallons` | no | `0` | Fuel already in the tank at departure (assumed already paid for) |
| `max_detour_miles` | no | `20` | How far off-route a station may be to be considered |

`POST /api/route/` with a JSON body of the same fields is also supported.
`GET /api/health/` returns service status and the station count.

Example response (abridged; full sample in `examples/sample-response.json`):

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
              "initial_fuel_gallons": 0},
  "fuel_plan": {
    "initial_fill_gallons": 32.0,
    "initial_fill_cost": 97.89,
    "stops": [
      {"name": "HUCKS FOOD & FUEL #379", "city": "Marion", "state": "IL",
       "mile_marker": 316.8, "detour_miles_one_way": 1.4,
       "price_per_gallon": 2.929, "gallons_bought": 49.0, "cost": 143.52},
      {"name": "EXTRA MILE TRUCK STOP", "city": "Hooks", "state": "TX",
       "mile_marker": 804.1, "detour_miles_one_way": 0.6,
       "price_per_gallon": 2.817, "gallons_bought": 16.0, "cost": 45.08}
    ],
    "stop_count": 2,
    "total_gallons_bought": 97.0,
    "total_fuel_cost": 286.49,
    "total_distance_driven_miles": 971.1,
    "fuel_remaining_gallons": 0.0
  },
  "meta": {"geocode_calls": 2, "routing_calls": 1, "external_calls": 3,
           "cache_hits": 0, "candidate_stations_considered": 60,
           "response_time_ms": 2038}
}
```

Errors are JSON with an `error` field: `400` for bad input, `422` for a place
that can't be found / no route / no feasible chain of stations, `502` if an
upstream service fails.

## How it works

### External call budget (the "don't hammer the free API" requirement)

| Input type | Geocode calls | Routing calls | Total |
|---|---|---|---|
| Coordinates for both ends | 0 | 1 (OSRM) | **1** |
| Place names | 2 (Nominatim) | 1 (OSRM) | **3** |
| Repeat of a previous request | 0 | 0 | **0** (cached for 24 h) |

Station data is never fetched per-request: the supplied CSV is enriched
offline (see below) and loaded into memory at startup. The response `meta`
block reports exactly how many external calls were made, so this is easy to
verify. Both services' usage policies are respected: an identifying
User-Agent is sent, results are cached, attribution is returned in every
response and shown on the map, and request volume is one route per user
action. For production traffic, self-host OSRM/Nominatim and point
`OSRM_BASE_URL` / `NOMINATIM_BASE_URL` at them (env vars, no code change),
and swap the cache backend to Redis.

### Finding stations along the route

1. The OSRM geometry is resampled to a point every ~2 miles.
2. Stations live in an in-memory lat/lon grid; only grid cells near the route
   are touched, so lookup cost scales with route length, not dataset size.
3. Each nearby station is projected onto the route to get its **mile marker**
   and **detour distance** (one-way miles off-route).
4. Candidates are pruned per 20-mile bucket to the Pareto frontier on
   (price, detour): a station that is both pricier and further off-route than
   a neighbour can never be the optimal stop.

### Choosing stops optimally

Dijkstra search over `(node, fuel-on-board)` states. Nodes are the start,
each candidate station (reached via a detour edge from its route projection),
and the destination. Edges are "drive" (burns fuel, free) and "buy 0.5
gallon here" (costs that station's price). Because detour fuel is part of
the graph, a cheap station 15 miles off-route only wins if the saving beats
the detour — a plain "stop at the cheapest station in range" greedy gets
this wrong and also makes many tiny stops. Fuel is tracked in 0.1-gallon
units, so the plan is cost-optimal within ~0.5 gallon of rounding. A
dominance rule (more fuel for less money at the same node always wins) keeps
the search fast: ~300 ms even for New York → Los Angeles, ~100 ms total
internal time for a typical ~1,000-mile route. End-to-end latency is
dominated by the external calls (~2 s cold, ~0.1 s cached in testing).

### Assumptions worth knowing

- **Initial fill.** With the default `initial_fuel_gallons=0`, fuel bought
  before departure is priced at the cheapest station within 25 miles of the
  start, so `total_fuel_cost` is the cost of *all* fuel the trip consumes
  (a 300-mile trip still costs money). Pass `initial_fuel_gallons=50` to
  model starting on an already-paid full tank instead.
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
  driveway-level. If exact coordinates become available, drop them into
  `data/stations.csv` and nothing else changes.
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
    optimizer.py   Dijkstra fuel-stop optimiser
    geometry.py    Haversine, resampling, projection helpers
  templates/       Leaflet map page
  tests/           Optimiser, geometry, dataset and API tests (13 tests)
data/
  fuel-prices-for-be-assessment.csv   Supplied file, untouched
  stations.csv                        Enriched, deduped, US-only stations
scripts/
  enrich_stations.py                  Regenerates data/stations.csv
examples/
  sample-response.json                Real Chicago → Dallas response
```

## Tests

```bash
python manage.py test
```

Covers optimiser correctness (buy-minimum-at-expensive-stations, range
feasibility, detour fuel accounting, infeasible gaps), geometry, dataset
loading, and the API contract including the one-external-call guarantee for
coordinate inputs (external services are mocked in tests).

## Configuration

Environment variables: `DJANGO_SECRET_KEY`, `DJANGO_DEBUG`,
`DJANGO_ALLOWED_HOSTS`, `OSRM_BASE_URL`, `NOMINATIM_BASE_URL`,
`EXTERNAL_USER_AGENT`, `EXTERNAL_TIMEOUT_SECONDS`, `EXTERNAL_CACHE_SECONDS`,
`FUEL_STATIONS_CSV`.
