"""Free external services: Nominatim (geocoding) and OSRM (routing).

Call budget per API request:
* start/finish given as coordinates -> 1 external call (OSRM route)
* start/finish given as place names -> at most 3 (2 geocodes + 1 route)
Repeat requests are served from Django's cache and make no external calls.

Both services are free and keyless. Their usage policies require an
identifying User-Agent, attribution, caching, and modest request rates
(Nominatim: max 1 req/s for the whole application; OSRM demo server:
reasonable non-commercial use). For production traffic, point
OSRM_BASE_URL / NOMINATIM_BASE_URL at self-hosted instances.
"""
import hashlib
import json
import re
import urllib.parse
import urllib.request

from django.conf import settings
from django.core.cache import cache

_COORD_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")
# Rough USA bounding box (includes Alaska, Hawaii, Puerto Rico).
_US_BBOX = (17.0, 72.0, -180.0, -65.0)  # min_lat, max_lat, min_lon, max_lon


class UpstreamError(Exception):
    pass


class PlaceNotFound(Exception):
    pass


def _get_json(url):
    request = urllib.request.Request(
        url, headers={"User-Agent": settings.EXTERNAL_USER_AGENT, "Accept": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=settings.EXTERNAL_TIMEOUT_SECONDS) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # URLError, HTTPError, timeout, bad JSON
        raise UpstreamError(f"External service request failed: {exc}") from exc


def parse_coordinates(text):
    """Return (lat, lon) if text is 'lat,lon', else None."""
    match = _COORD_RE.match(text or "")
    if not match:
        return None
    lat, lon = float(match.group(1)), float(match.group(2))
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise PlaceNotFound(f"Coordinates out of range: {text!r}")
    return lat, lon


def _check_in_usa(lat, lon, label):
    min_lat, max_lat, min_lon, max_lon = _US_BBOX
    if not (min_lat <= lat <= max_lat and min_lon <= lon <= max_lon):
        raise PlaceNotFound(f"{label} appears to be outside the USA: {lat}, {lon}")


def geocode(place, stats):
    """Place name -> (lat, lon, display_name). Cached; counts real calls."""
    coords = parse_coordinates(place)
    if coords:
        _check_in_usa(coords[0], coords[1], place)
        return coords[0], coords[1], place

    cache_key = "geocode:" + hashlib.sha1(" ".join(place.lower().split()).encode()).hexdigest()
    cached = cache.get(cache_key)
    if cached:
        stats["cache_hits"] += 1
        return cached

    query = urllib.parse.urlencode(
        {"q": place, "format": "jsonv2", "limit": 1, "countrycodes": "us"}
    )
    stats["geocode_calls"] += 1
    results = _get_json(f"{settings.NOMINATIM_BASE_URL}/search?{query}")
    if not results:
        raise PlaceNotFound(f"Could not find a US location matching {place!r}")
    top = results[0]
    result = (float(top["lat"]), float(top["lon"]), top.get("display_name", place))
    _check_in_usa(result[0], result[1], place)
    cache.set(cache_key, result, timeout=settings.EXTERNAL_CACHE_SECONDS)
    return result


def fetch_route(start_lat, start_lon, finish_lat, finish_lon, stats):
    """One OSRM call -> (distance_miles, duration_seconds, [(lon, lat), ...])."""
    cache_key = "route:" + hashlib.sha1(
        f"{start_lat:.5f},{start_lon:.5f};{finish_lat:.5f},{finish_lon:.5f}".encode()
    ).hexdigest()
    cached = cache.get(cache_key)
    if cached:
        stats["cache_hits"] += 1
        return cached

    coords = f"{start_lon},{start_lat};{finish_lon},{finish_lat}"
    query = urllib.parse.urlencode(
        {"overview": "full", "geometries": "geojson", "steps": "false"}
    )
    stats["routing_calls"] += 1
    payload = _get_json(f"{settings.OSRM_BASE_URL}/route/v1/driving/{coords}?{query}")
    if payload.get("code") != "Ok" or not payload.get("routes"):
        raise PlaceNotFound("No driving route found between those locations.")
    route = payload["routes"][0]
    result = (
        route["distance"] / 1609.344,  # metres -> miles
        route["duration"],
        [tuple(point) for point in route["geometry"]["coordinates"]],
    )
    cache.set(cache_key, result, timeout=settings.EXTERNAL_CACHE_SECONDS)
    return result
