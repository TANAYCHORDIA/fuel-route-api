"""Convert OSRM route steps into readable, map-linked driving instructions."""

import math

from .geometry import METERS_PER_MILE


def _instruction(step, maneuver):
    kind = maneuver["type"]
    modifier = maneuver.get("modifier") or ""
    road = step.get("name") or step.get("ref")
    onto = f" onto {road}" if road else ""
    on = f" on {road}" if road else ""
    side = next((side for side in ("left", "right") if modifier.endswith(side)), "")
    toward = f" toward {step['destinations']}" if step.get("destinations") else ""
    exit_number = step.get("exits")
    if kind == "depart":
        bearing = maneuver.get("bearing_after")
        compass = ["north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest"]
        heading = f" {compass[int((bearing + 22.5) // 45) % 8]}" if bearing is not None else ""
        return f"Head{heading}{on}"
    if kind == "arrive":
        return "Arrive at your destination" + (f" on the {side}" if side else "")
    if kind in ("roundabout", "rotary", "roundabout turn"):
        roundabout = step.get("rotary_name") or "the roundabout"
        exit_count = maneuver.get("exit")
        if exit_count:
            return f"At {roundabout}, take exit {exit_count}{onto}"
        if kind == "roundabout turn" and side:
            return f"Turn {side} at {roundabout}{onto}"
        return f"Enter {roundabout}"
    if kind in ("exit roundabout", "exit rotary"):
        return f"Exit the roundabout{onto}"
    if kind in ("on ramp", "off ramp", "on_ramp", "off_ramp", "ramp"):
        ramp = "the ramp" if kind in ("on ramp", "on_ramp", "ramp") else "the exit"
        action = f"Take exit {exit_number}" if exit_number else f"Take {ramp}"
        return action + (f" on the {side}" if side else "") + (toward or onto)
    if kind == "merge":
        return f"Merge{f' {side}' if side else ''}{onto or toward}"
    if kind == "fork":
        return (f"Keep {side} at the fork" if side else "Follow the fork") + (toward or onto)
    if kind == "notification" and step.get("mode") == "ferry":
        return f"Take the ferry{toward or on}"
    if modifier == "uturn":
        return f"Make a U-turn{on}"
    if modifier == "straight" or kind in ("new name", "notification") or not side:
        return f"Continue{on or toward}"
    direction = modifier if modifier in ("sharp left", "sharp right") else side
    if modifier.startswith("slight"):
        return f"Bear {side}{onto}"
    return f"Turn {direction}{onto}"


def route_directions(legs):
    directions = []
    traveled = 0.0
    try:
        for leg in legs:
            for step in leg["steps"]:
                distance = float(step["distance"])
                maneuver = step["maneuver"]
                longitude, latitude = (float(value) for value in maneuver["location"])
                if not (
                    math.isfinite(distance) and distance >= 0
                    and -180 <= longitude <= 180 and -90 <= latitude <= 90
                ):
                    return []
                directions.append({
                    "instruction": _instruction(step, maneuver),
                    "mile_marker": round(traveled / METERS_PER_MILE, 2),
                    "distance_miles": round(distance / METERS_PER_MILE, 3),
                    "latitude": latitude,
                    "longitude": longitude,
                })
                traveled += distance
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        # A missing instruction must not turn a valid route into a broken plan.
        return []
    return directions
