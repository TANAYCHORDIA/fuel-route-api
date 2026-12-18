"""Offline geographic validation for user-supplied U.S. coordinates."""

import gzip
import json
from functools import lru_cache

from django.conf import settings


@lru_cache(maxsize=1)
def _polygons():
    with gzip.open(settings.BASE_DIR / "data" / "us-boundary.geojson.gz", "rt") as source:
        polygons = json.load(source)["coordinates"]
    result = []
    for exterior, *holes in polygons:
        longitudes, latitudes = zip(*exterior)
        bounds = min(longitudes), min(latitudes), max(longitudes), max(latitudes)
        result.append((bounds, exterior, holes))
    return result


def _contains_point(ring, lon, lat):
    inside = False
    x1, y1 = ring[-1]
    for x2, y2 in ring:
        if (y1 > lat) != (y2 > lat):
            intersection = (x2 - x1) * (lat - y1) / (y2 - y1) + x1
            if lon < intersection:
                inside = not inside
        x1, y1 = x2, y2
    return inside


def is_us_coordinate(lat, lon):
    return any(
        west <= lon <= east
        and south <= lat <= north
        and _contains_point(exterior, lon, lat)
        and not any(_contains_point(hole, lon, lat) for hole in holes)
        for (west, south, east, north), exterior, holes in _polygons()
    )
