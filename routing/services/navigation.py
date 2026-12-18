"""Link a planned trip to Google Maps driving directions."""

from dataclasses import dataclass
from urllib.parse import quote_plus, urlencode


GOOGLE_MAPS_DIRECTIONS = "https://www.google.com/maps/dir/"
MOBILE_WAYPOINT_LIMIT = 3
# Origin, destination and three waypoints must fit a 2,048-character URL.
MAX_ENCODED_LOCATION = 380


@dataclass(frozen=True)
class NavigationPoint:
    name: str
    location: str


def _coordinates(latitude, longitude):
    return f"{latitude:.6f},{longitude:.6f}"


def _station_point(station):
    name = station.name or station.city or "Fuel stop"
    coordinates = _coordinates(station.latitude, station.longitude)
    if station.coordinate_source == "verified_station":
        return NavigationPoint(name, coordinates)

    # For city-level map pins, let Google resolve the station's address.
    area = (station.city, station.state, "USA")
    for details in ((station.name, station.address), (station.name,)):
        if not any(details):
            continue
        parts = (" ".join(part.replace("|", " ").split()) for part in (*details, *area) if part)
        location = ", ".join(part for part in parts if part)
        if len(quote_plus(location)) <= MAX_ENCODED_LOCATION:
            return NavigationPoint(name, location)
    return NavigationPoint(name, coordinates)


def google_maps_legs(start, finish, stops):
    start_lat, start_lon, start_name = start
    finish_lat, finish_lon, finish_name = finish
    points = [
        NavigationPoint(start_name, _coordinates(start_lat, start_lon)),
        *(_station_point(stop.candidate.station) for stop in stops),
        NavigationPoint(finish_name, _coordinates(finish_lat, finish_lon)),
    ]
    legs = []
    stride = MOBILE_WAYPOINT_LIMIT + 1
    for offset in range(0, len(points) - 1, stride):
        origin, *waypoints, destination = points[offset:offset + stride + 1]
        params = {
            "api": 1,
            "origin": origin.location,
            "destination": destination.location,
            "travelmode": "driving",
            "dir_action": "navigate",
        }
        if waypoints:
            params["waypoints"] = "|".join(point.location for point in waypoints)
        legs.append({
            "url": f"{GOOGLE_MAPS_DIRECTIONS}?{urlencode(params)}",
            "origin_name": origin.name,
            "destination_name": destination.name,
        })
    return legs
