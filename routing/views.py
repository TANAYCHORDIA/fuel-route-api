import json
import math
import time

from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods
from redis.exceptions import RedisError

from .services import external, geometry as geometry_service, optimizer, stations
from .services.navigation import google_maps_legs


def _float_param(params, name, default, *, minimum=None, maximum=None):
    raw = params.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must be a number")
    if isinstance(raw, bool) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{name} must be at most {maximum}")
    return value


def _round(value, places=2):
    return round(value, places)


@require_GET
@never_cache
def index(request):
    return render(request, "routing/index.html")


@require_GET
def health(request):
    try:
        station_list, _ = stations.load_stations()
    except stations.StationDataUnavailable as exc:
        return JsonResponse({"status": "unavailable", "error": str(exc)}, status=503)
    return JsonResponse({"status": "ok", "stations_loaded": len(station_list)})


@csrf_exempt  # This read-only endpoint does not use credentials or session state.
@require_http_methods(["GET", "POST"])
def route_api(request):
    """GET /api/route/?start=Chicago, IL&finish=St. Louis, MO
    POST /api/route/  {"start": "...", "finish": "..."}

    start/finish accept a US place name or "lat,lon" coordinates.
    Optional: range_miles (500), mpg (10), max_detour_miles (20).
    """
    started = time.perf_counter()
    if request.method == "POST":
        try:
            params = json.loads(request.body or b"{}")
        except (ValueError, RecursionError):
            return JsonResponse({"error": "Request body must be valid JSON."}, status=400)
        if not isinstance(params, dict):
            return JsonResponse({"error": "Request body must be a JSON object."}, status=400)
    else:
        params = request.GET

    try:
        places = []
        for name in ("start", "finish"):
            value = params.get(name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a place name or 'lat,lon'.")
            if len(value.strip()) > 256:
                raise ValueError(f"{name} must be at most 256 characters.")
            places.append(value.strip())
        start, finish = places
        range_miles = _float_param(params, "range_miles", 500.0, minimum=10, maximum=2000)
        mpg = _float_param(params, "mpg", 10.0, minimum=1, maximum=100)
        max_detour = _float_param(params, "max_detour_miles", 20.0, minimum=0, maximum=100)
    except ValueError as exc:
        return JsonResponse({"error": str(exc)}, status=400)

    stats = {"geocode_calls": 0, "routing_calls": 0, "cache_hits": 0}
    try:
        stations.load_stations()
        start_lat, start_lon, start_name = external.geocode(start, stats)
        finish_lat, finish_lon, finish_name = external.geocode(finish, stats)
        distance_miles, duration_seconds, geometry, directions = external.fetch_route(
            start_lat, start_lon, finish_lat, finish_lon, stats
        )
        candidates = stations.candidates_along_route(geometry, distance_miles, max_detour)
        quote = stations.initial_fuel_quote(start_lat, start_lon)
        plan = optimizer.plan_fuel(
            candidates,
            distance_miles,
            range_miles=range_miles,
            mpg=mpg,
            start_fuel_price=quote.station.price_per_gallon,
        )
    except stations.StationDataUnavailable as exc:
        return JsonResponse({"error": str(exc)}, status=503)
    except external.GeocodingBusy as exc:
        return JsonResponse({"error": str(exc)}, status=503, headers={"Retry-After": "1"})
    except RedisError:
        return JsonResponse({"error": "The route cache is temporarily unavailable."}, status=503)
    except external.PlaceNotFound as exc:
        return JsonResponse({"error": str(exc)}, status=422)
    except optimizer.InfeasibleRoute as exc:
        return JsonResponse({"error": str(exc)}, status=422)
    except ValueError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    except external.UpstreamError as exc:
        return JsonResponse({"error": str(exc)}, status=502)

    stops = []
    for stop in plan.stops:
        station = stop.candidate.station
        stops.append(
            {
                "name": station.name,
                "address": station.address,
                "city": station.city,
                "state": station.state,
                "latitude": station.latitude,
                "longitude": station.longitude,
                "coordinate_source": station.coordinate_source,
                "mile_marker": _round(stop.mile_marker, 1),
                "detour_miles_one_way": _round(stop.detour_miles, 1),
                "price_per_gallon": _round(stop.price_per_gallon, 3),
                "gallons_bought": _round(stop.gallons_bought),
                "cost": _round(stop.cost),
                "fuel_on_arrival_gallons": _round(stop.fuel_on_arrival_gallons),
                "fuel_on_departure_gallons": _round(stop.fuel_on_departure_gallons),
            }
        )

    return JsonResponse(
        {
            "start": {"query": start, "name": start_name,
                      "latitude": start_lat, "longitude": start_lon},
            "finish": {"query": finish, "name": finish_name,
                       "latitude": finish_lat, "longitude": finish_lon},
            "route": {
                "distance_miles": _round(distance_miles, 1),
                "duration_hours": _round(duration_seconds / 3600),
                "directions": directions,
                "geometry": {
                    "type": "LineString",
                    "coordinates": [[lon, lat] for lon, lat in geometry_service.simplify_polyline(geometry)],
                },
            },
            "vehicle": {
                "range_miles": range_miles,
                "mpg": mpg,
                "tank_capacity_gallons": _round(range_miles / mpg),
                "initial_fuel_gallons": _round(plan.initial_fill_gallons),
            },
            "fuel_plan": {
                "initial_fill_gallons": _round(plan.initial_fill_gallons),
                "initial_fill_cost": _round(plan.initial_fill_cost),
                "initial_fill_price_source": {
                    "station_name": quote.station.name,
                    "city": quote.station.city,
                    "state": quote.station.state,
                    "price_per_gallon": _round(quote.station.price_per_gallon, 4),
                    "distance_miles": _round(quote.distance_miles, 1),
                    "coordinate_source": quote.station.coordinate_source,
                    "used_nearest_fallback": quote.used_nearest_fallback,
                },
                "stops": stops,
                "stop_count": len(stops),
                "total_gallons_bought": _round(plan.total_gallons_bought),
                "total_fuel_cost": _round(plan.total_fuel_cost),
                "total_distance_driven_miles": _round(plan.total_distance_driven_miles, 1),
                "fuel_remaining_gallons": _round(plan.fuel_remaining_gallons),
            },
            "navigation": {
                "google_maps_legs": google_maps_legs(
                    (start_lat, start_lon, start_name),
                    (finish_lat, finish_lon, finish_name),
                    plan.stops,
                ),
            },
            "meta": {
                **stats,
                "external_calls": stats["geocode_calls"] + stats["routing_calls"],
                "candidate_stations_considered": len(candidates),
                "response_time_ms": round((time.perf_counter() - started) * 1000),
                "attribution": (
                    "Route and geocoding © OpenStreetMap contributors (ODbL), "
                    "via OSRM and Nominatim. Station city coordinates: GeoNames (CC-BY)."
                ),
            },
        }
    )
