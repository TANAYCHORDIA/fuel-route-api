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
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings
from django.core.cache import cache

from .boundary import is_us_coordinate
from .directions import route_directions
from .geometry import METERS_PER_MILE

_NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_COORD_RE = re.compile(rf"^\s*({_NUMBER})\s*,\s*({_NUMBER})\s*$")
_US_COUNTRY_CODES = "us,pr,gu,vi,as,mp"
_PUBLIC_NOMINATIM_HOST = "nominatim.openstreetmap.org"


class UpstreamError(Exception):
    pass


class PlaceNotFound(Exception):
    pass


class GeocodingBusy(Exception):
    pass


def _wait_for_geocoding_slot(cache_key):
    if urllib.parse.urlsplit(settings.NOMINATIM_BASE_URL).hostname != _PUBLIC_NOMINATIM_HOST:
        return None
    deadline = time.monotonic() + 3
    while True:
        cached = cache.get(cache_key)
        if cached is not None:
            return cached
        if cache.add("nominatim:request-slot", True, timeout=1):
            return cache.get(cache_key)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise GeocodingBusy("The geocoding service is busy. Try again shortly.")
        time.sleep(min(0.1, remaining))


def _get_json(url, *, route=False):
    request = urllib.request.Request(
        url, headers={"User-Agent": settings.EXTERNAL_USER_AGENT, "Accept": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=settings.EXTERNAL_TIMEOUT_SECONDS) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        with exc:
            if route and exc.code == 400:
                try:
                    payload = json.loads(exc.read())
                except ValueError:
                    payload = None
                if isinstance(payload, dict) and payload.get("code") in ("NoRoute", "NoSegment"):
                    raise PlaceNotFound("No driving route found between those locations.") from exc
        raise UpstreamError("The external map service returned an error.") from exc
    except (OSError, ValueError) as exc:
        raise UpstreamError("The external map service returned no usable response.") from exc


def parse_coordinates(text):
    """Return (lat, lon) if text is 'lat,lon', else None."""
    match = _COORD_RE.match(text or "")
    if not match:
        return None
    lat, lon = float(match.group(1)), float(match.group(2))
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise PlaceNotFound(f"Coordinates out of range: {text!r}")
    return lat, lon


def geocode(place, stats):
    """Place name -> (lat, lon, display_name). Cached; counts real calls."""
    coords = parse_coordinates(place)
    if coords:
        if not is_us_coordinate(*coords):
            raise PlaceNotFound("Coordinates are outside the supported U.S. boundaries.")
        return coords[0], coords[1], place

    query_key = settings.NOMINATIM_BASE_URL + "|" + " ".join(place.lower().split())
    cache_key = "geocode:v2:" + hashlib.sha256(query_key.encode()).hexdigest()
    cached = cache.get(cache_key)
    if cached is None:
        cached = _wait_for_geocoding_slot(cache_key)
    if cached is not None:
        stats["cache_hits"] += 1
        return cached

    query = urllib.parse.urlencode({
        "q": place, "format": "jsonv2", "limit": 1,
        "countrycodes": _US_COUNTRY_CODES, "addressdetails": 1,
    })
    stats["geocode_calls"] += 1
    results = _get_json(f"{settings.NOMINATIM_BASE_URL}/search?{query}")
    if results == []:
        raise PlaceNotFound(f"Could not find a US location matching {place!r}")
    try:
        top = results[0]
        lat, lon = float(top["lat"]), float(top["lon"])
        display_name, country = top["display_name"], top["address"]["country_code"]
        if not (-90 <= lat <= 90 and -180 <= lon <= 180 and isinstance(display_name, str)):
            raise ValueError
    except (IndexError, KeyError, TypeError, ValueError, OverflowError) as exc:
        raise UpstreamError("The geocoding service returned an invalid location.") from exc
    if country not in _US_COUNTRY_CODES.split(","):
        raise PlaceNotFound("The geocoded location is outside the USA.")
    result = (lat, lon, display_name)
    cache.set(cache_key, result, timeout=settings.EXTERNAL_CACHE_SECONDS)
    return result


def fetch_route(start_lat, start_lon, finish_lat, finish_lon, stats):
    """Return distance, duration, coordinates and instructions from one call."""
    cache_key = "route:v3:" + hashlib.sha256(
        f"{settings.OSRM_BASE_URL}|{start_lat},{start_lon};{finish_lat},{finish_lon}".encode()
    ).hexdigest()
    cached = cache.get(cache_key)
    if cached:
        stats["cache_hits"] += 1
        return cached

    coords = f"{start_lon},{start_lat};{finish_lon},{finish_lat}"
    query = urllib.parse.urlencode(
        {"overview": "full", "geometries": "geojson", "steps": "true"}
    )
    stats["routing_calls"] += 1
    payload = _get_json(f"{settings.OSRM_BASE_URL}/route/v1/driving/{coords}?{query}", route=True)
    if isinstance(payload, dict) and payload.get("code") in ("NoRoute", "NoSegment"):
        raise PlaceNotFound("No driving route found between those locations.")
    try:
        if payload["code"] != "Ok":
            raise ValueError
        route = payload["routes"][0]
        distance = float(route["distance"]) / METERS_PER_MILE
        duration = float(route["duration"])
        geometry = [(float(lon), float(lat)) for lon, lat in route["geometry"]["coordinates"]]
        if not (
            math.isfinite(distance) and distance >= 0
            and math.isfinite(duration) and duration >= 0
            and len(geometry) >= 2
            and all(-180 <= lon <= 180 and -90 <= lat <= 90 for lon, lat in geometry)
        ):
            raise ValueError
    except (IndexError, KeyError, TypeError, ValueError, OverflowError) as exc:
        raise UpstreamError("The routing service returned an invalid route.") from exc
    result = (distance, duration, geometry, route_directions(route.get("legs", [])))
    cache.set(cache_key, result, timeout=settings.EXTERNAL_CACHE_SECONDS)
    return result
