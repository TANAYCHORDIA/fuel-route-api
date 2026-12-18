"""Small, dependency-free geographic helpers (all distances in miles)."""
import math

EARTH_RADIUS_MILES = 3958.7613
METERS_PER_MILE = 1609.344


def haversine_miles(lat1, lon1, lat2, lon2):
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * math.asin(math.sqrt(a))


def resample_polyline(coords, step_miles=2.0):
    """coords: [(lon, lat), ...] -> ([(lon, lat), ...], [cumulative_miles, ...])

    Points are interpolated so consecutive points are roughly ``step_miles``
    apart. This bounds the work needed to project stations onto the route
    while keeping mile-marker error well under a mile on highways.
    """
    if len(coords) < 2:
        return list(coords), [0.0] * len(coords)
    points = [coords[0]]
    cumulative = [0.0]
    carry = 0.0  # distance already travelled into the current step
    for (lon1, lat1), (lon2, lat2) in zip(coords, coords[1:]):
        seg = haversine_miles(lat1, lon1, lat2, lon2)
        if seg == 0:
            continue
        travelled = 0.0
        while carry + (seg - travelled) >= step_miles:
            advance = step_miles - carry
            travelled += advance
            frac = travelled / seg
            points.append((lon1 + (lon2 - lon1) * frac, lat1 + (lat2 - lat1) * frac))
            cumulative.append(cumulative[-1] + step_miles)
            carry = 0.0
        carry += seg - travelled
    if points[-1] != coords[-1]:
        points.append(coords[-1])
        cumulative.append(cumulative[-1] + carry)
    return points, cumulative


def project_onto_segment(lat, lon, a, b):
    """Project (lat, lon) onto segment a->b, where a/b are (lon, lat).

    Uses a local equirectangular projection centred on the segment, which is
    accurate to well under 1% for the short segments used here.
    Returns (distance_miles, fraction_along_segment).
    """
    lat0 = math.radians((a[1] + b[1]) / 2)
    kx = EARTH_RADIUS_MILES * math.cos(lat0)  # miles per radian of longitude
    ky = EARTH_RADIUS_MILES  # miles per radian of latitude
    ax, ay = math.radians(a[0]) * kx, math.radians(a[1]) * ky
    bx, by = math.radians(b[0]) * kx, math.radians(b[1]) * ky
    px, py = math.radians(lon) * kx, math.radians(lat) * ky
    dx, dy = bx - ax, by - ay
    length_sq = dx * dx + dy * dy
    if length_sq == 0:
        frac = 0.0
    else:
        frac = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length_sq))
    closest_x, closest_y = ax + frac * dx, ay + frac * dy
    return math.hypot(px - closest_x, py - closest_y), frac


def simplify_polyline(coords, step_miles=2.0):
    """Display geometry: resample to a point every ~2 miles.

    OSRM returns tens of thousands of points cross-country; the map only
    needs the shape. Candidate search still uses the full geometry.
    """
    points, _ = resample_polyline(coords, step_miles=step_miles)
    return points if len(points) >= 2 else list(coords)
