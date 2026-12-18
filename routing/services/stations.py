"""Fuel-station dataset: loaded once, indexed in a lat/lon grid.

Station coordinates are city centroids (see scripts/enrich_stations.py), so
a station's "detour" is the distance from its city centroid to the route.
That is an approximation: it ranks nearby towns correctly, which is what
matters for choosing where to stop, but it is not a driveway-level location.
"""
import csv
import math
from dataclasses import dataclass
from functools import lru_cache

from django.conf import settings

from .geometry import haversine_miles, project_onto_segment, resample_polyline


@dataclass(frozen=True)
class Station:
    opis_id: str
    name: str
    address: str
    city: str
    state: str
    price_per_gallon: float
    latitude: float
    longitude: float
    coordinate_source: str = "unknown"


@dataclass
class Candidate:
    station: Station
    mile_marker: float  # distance along the route of the closest route point
    detour_miles: float  # one-way distance from route to station (approx.)


@dataclass(frozen=True)
class InitialFuelQuote:
    station: Station
    distance_miles: float
    used_nearest_fallback: bool


class StationDataUnavailable(Exception):
    """The configured station dataset cannot provide a fuel quote."""


@lru_cache(maxsize=1)
def load_stations():
    path = settings.FUEL_STATIONS_CSV
    try:
        with open(path, newline="", encoding="utf-8-sig") as fh:
            stations = [
                Station(
                    opis_id=row["opis_id"],
                    name=row["name"],
                    address=row["address"],
                    city=row["city"],
                    state=row["state"],
                    price_per_gallon=float(row["price_per_gallon"]),
                    latitude=float(row["latitude"]),
                    longitude=float(row["longitude"]),
                    coordinate_source=row.get("coordinate_source") or "unknown",
                )
                for row in csv.DictReader(fh)
            ]
    except (csv.Error, OSError, KeyError, TypeError, ValueError) as exc:
        raise StationDataUnavailable("The fuel-price dataset could not be loaded.") from exc
    if not stations:
        raise StationDataUnavailable("No fuel-price data is available.")
    grid = {}
    for station in stations:
        if not (
            math.isfinite(station.price_per_gallon) and station.price_per_gallon > 0
            and -90 <= station.latitude <= 90 and -180 <= station.longitude <= 180
        ):
            raise StationDataUnavailable("The fuel-price dataset contains invalid station data.")
        key = (math.floor(station.latitude), math.floor(station.longitude))
        grid.setdefault(key, []).append(station)
    return stations, grid


def _stations_in_bbox(min_lat, max_lat, min_lon, max_lon):
    _, grid = load_stations()
    for lat_cell in range(math.floor(min_lat), math.floor(max_lat) + 1):
        for lon_cell in range(math.floor(min_lon), math.floor(max_lon) + 1):
            for station in grid.get((lat_cell, lon_cell), ()):
                if min_lat <= station.latitude <= max_lat and min_lon <= station.longitude <= max_lon:
                    yield station


def stations_near_point(lat, lon, radius_miles):
    lat_delta = radius_miles / 69.0
    lon_delta = radius_miles / max(20.0, 69.0 * math.cos(math.radians(lat)))
    return [
        s
        for s in _stations_in_bbox(lat - lat_delta, lat + lat_delta, lon - lon_delta, lon + lon_delta)
        if haversine_miles(lat, lon, s.latitude, s.longitude) <= radius_miles
    ]


def initial_fuel_quote(lat, lon):
    """Price of the initial fill: cheapest station within 25 miles of the
    start, falling back to the nearest station at any distance."""
    def distance(station):
        return haversine_miles(lat, lon, station.latitude, station.longitude)

    nearby = stations_near_point(lat, lon, 25.0)
    if nearby:
        station = min(nearby, key=lambda s: (s.price_per_gallon, distance(s)))
        return InitialFuelQuote(station, distance(station), False)
    stations, _ = load_stations()
    station = min(stations, key=distance)
    return InitialFuelQuote(station, distance(station), True)


def candidates_along_route(route_coords, route_distance_miles, max_detour_miles):
    """Stations within ``max_detour_miles`` of the route, with mile markers.

    route_coords is the OSRM GeoJSON geometry: [(lon, lat), ...].
    """
    points, cumulative = resample_polyline(route_coords, step_miles=2.0)
    if not points:
        return []
    # Scale sampled cumulative distance to OSRM's authoritative route length.
    scale = route_distance_miles / cumulative[-1] if cumulative[-1] else 1.0

    # Collect stations near any sampled route point (samples every ~10 miles,
    # search radius padded so nothing within max_detour is missed).
    search_radius = max_detour_miles + 6.0
    # Remember the nearest sampled route point for each station found, so
    # exact projection only needs to check a few segments around it.
    found = {}
    sample_step = 5  # resampled points are ~2 miles apart
    sample_indices = list(range(0, len(points), sample_step)) + [len(points) - 1]
    for sample_idx in sample_indices:
        lon, lat = points[sample_idx]
        cos_lat = math.cos(math.radians(lat))
        for station in stations_near_point(lat, lon, search_radius):
            key = station.opis_id + station.name
            d_sq = ((lon - station.longitude) * cos_lat) ** 2 + (lat - station.latitude) ** 2
            if key not in found or d_sq < found[key][1]:
                found[key] = (station, d_sq, sample_idx)

    candidates = []
    for station, _d_sq, best_idx in found.values():
        best = None
        for idx in range(max(0, best_idx - 6), min(len(points) - 1, best_idx + 6)):
            dist, frac = project_onto_segment(
                station.latitude, station.longitude, points[idx], points[idx + 1]
            )
            if best is None or dist < best[0]:
                seg_miles = cumulative[idx + 1] - cumulative[idx]
                best = (dist, (cumulative[idx] + frac * seg_miles) * scale)
        if best and best[0] <= max_detour_miles:
            candidates.append(
                Candidate(station=station, mile_marker=best[1], detour_miles=best[0])
            )

    # Several stations share a city centroid (identical mile marker and
    # detour); only the cheapest of those can ever be optimal.
    cheapest_by_location = {}
    for cand in candidates:
        key = (cand.station.latitude, cand.station.longitude)
        if key not in cheapest_by_location or (
            cand.station.price_per_gallon
            < cheapest_by_location[key].station.price_per_gallon
        ):
            cheapest_by_location[key] = cand
    return sorted(cheapest_by_location.values(), key=lambda c: c.mile_marker)
