"""Cost-optimal fuel-stop planning via Dijkstra over (place, fuel) states.

Model
-----
* Tank capacity is derived from range and economy: 500 miles at 10 mpg is a
  50-gallon tank.
* The vehicle starts with ``initial_fuel_gallons`` (default 0). Fuel bought
  before departure is priced at ``start_fuel_price`` (the cheapest station
  near the start), so the reported total is the cost of all fuel the trip
  consumes, not just en-route top-ups. Set ``initial_fuel_gallons`` to the
  tank size to model starting on a free full tank instead.
* Stopping at a station adds a round-trip detour of ``2 * detour_miles`` to
  the distance driven, and that fuel is paid for too. Passing a station
  without stopping costs no detour.

Algorithm
---------
Dijkstra search where a state is (node, fuel on board). Nodes are the start,
each candidate station (reached by a detour edge from its route projection),
and the destination. Edges are "drive to the next node" (burns fuel, free)
and "buy 0.5 gallon here" (costs the station's price). Fuel is tracked in
0.1-gallon units, so the first time the destination is popped from the
priority queue the plan is cost-optimal within that discretisation
(<= ~0.5 gallon of rounding). A dominance rule (at the same node, more fuel
for less money always wins) keeps the explored state count small, so this
runs in milliseconds even cross-country.
"""
import heapq
import itertools
from dataclasses import dataclass, field

FUEL_UNIT_GALLONS = 0.1
BUY_STEP_UNITS = 5  # buy in 0.5-gallon increments


class InfeasibleRoute(Exception):
    """No chain of stations within range can cover the route."""


@dataclass
class Stop:
    candidate: object
    mile_marker: float
    detour_miles: float
    price_per_gallon: float
    gallons_bought: float
    cost: float
    fuel_on_arrival_gallons: float
    fuel_on_departure_gallons: float


@dataclass
class FuelPlan:
    stops: list = field(default_factory=list)
    total_gallons_bought: float = 0.0
    total_fuel_cost: float = 0.0
    total_distance_driven_miles: float = 0.0
    initial_fill_gallons: float = 0.0
    initial_fill_cost: float = 0.0
    fuel_remaining_gallons: float = 0.0


@dataclass
class _Node:
    kind: str  # "start", "route", "station", "destination"
    mile_marker: float
    price_per_gallon: float = float("inf")
    candidate: object = None


def plan_fuel(
    candidates,
    route_distance_miles,
    *,
    range_miles=500.0,
    mpg=10.0,
    initial_fuel_gallons=0.0,
    start_fuel_price=None,
):
    if range_miles <= 0 or mpg <= 0:
        raise ValueError("range_miles and mpg must be positive")
    tank_gallons = range_miles / mpg
    if not 0 <= initial_fuel_gallons <= tank_gallons:
        raise ValueError("initial_fuel_gallons must be between 0 and tank capacity")
    if start_fuel_price is None:
        start_fuel_price = float("inf")

    usable = sorted(
        (c for c in candidates if 1.0 < c.mile_marker < route_distance_miles - 1.0),
        key=lambda c: c.mile_marker,
    )

    # Node layout: start, (route_i, station_i) per candidate, destination.
    nodes = [_Node("start", 0.0, start_fuel_price)]
    for cand in usable:
        nodes.append(_Node("route", cand.mile_marker, candidate=cand))
        nodes.append(
            _Node("station", cand.mile_marker, cand.station.price_per_gallon, candidate=cand)
        )
    nodes.append(_Node("destination", route_distance_miles))
    dest_idx = len(nodes) - 1

    def consumption_units(miles):
        return int(round(miles / mpg / FUEL_UNIT_GALLONS))

    # Drive edges: node -> [(next_node, miles), ...]
    drive_edges = [[] for _ in nodes]
    route_node_indices = [0] + list(range(1, dest_idx, 2)) + [dest_idx]
    for a, b in zip(route_node_indices, route_node_indices[1:]):
        drive_edges[a].append((b, nodes[b].mile_marker - nodes[a].mile_marker))
    for i, cand in enumerate(usable):
        route_idx, station_idx = 1 + 2 * i, 2 + 2 * i
        drive_edges[route_idx].append((station_idx, cand.detour_miles))
        drive_edges[station_idx].append((route_idx, cand.detour_miles))

    tank_units = int(tank_gallons / FUEL_UNIT_GALLONS)
    start_units = int(round(initial_fuel_gallons / FUEL_UNIT_GALLONS))

    # Precompute flat lists for the hot loop.
    buy_cost = [
        BUY_STEP_UNITS * FUEL_UNIT_GALLONS * node.price_per_gallon
        if node.kind in ("start", "station") else None
        for node in nodes
    ]
    drive = [
        [(next_idx, consumption_units(miles), miles) for next_idx, miles in edges]
        for edges in drive_edges
    ]

    # Dijkstra. State = (node_idx, fuel_units); parent[state] = (prev_state, action)
    counter = itertools.count()
    heap = [(0.0, next(counter), 0, start_units)]
    best_cost = {(0, start_units): 0.0}
    parent = {}
    best_fuel_popped = {}
    goal_state = None
    goal_cost = None
    heappop, heappush = heapq.heappop, heapq.heappush

    while heap:
        cost, _, node_idx, fuel = heappop(heap)
        state = (node_idx, fuel)
        if cost > best_cost.get(state, float("inf")) + 1e-9:
            continue
        if fuel <= best_fuel_popped.get(node_idx, -1):
            continue  # dominated: reached here before with >= fuel for <= money
        best_fuel_popped[node_idx] = fuel
        if node_idx == dest_idx:
            goal_state, goal_cost = state, cost
            break

        step_cost = buy_cost[node_idx]
        if step_cost is not None and fuel + BUY_STEP_UNITS <= tank_units:
            new_fuel = fuel + BUY_STEP_UNITS
            new_state = (node_idx, new_fuel)
            new_cost = cost + step_cost
            if new_cost < best_cost.get(new_state, float("inf")) - 1e-9:
                best_cost[new_state] = new_cost
                parent[new_state] = (state, "buy")
                heappush(heap, (new_cost, next(counter), node_idx, new_fuel))
        for next_idx, needed, miles in drive[node_idx]:
            if fuel < needed:
                continue
            new_state = (next_idx, fuel - needed)
            if cost < best_cost.get(new_state, float("inf")) - 1e-9:
                best_cost[new_state] = cost
                parent[new_state] = (state, miles)
                heappush(heap, (cost, next(counter), next_idx, fuel - needed))

    if goal_state is None:
        raise InfeasibleRoute(
            f"No chain of fuel stations within {range_miles:.0f}-mile range covers "
            "this route; try increasing max_detour_miles."
        )

    # Reconstruct the path.
    path = []
    state = goal_state
    while state in parent:
        prev_state, action = parent[state]
        path.append((prev_state, action, state))
        state = prev_state
    path.reverse()

    plan = FuelPlan(total_fuel_cost=goal_cost)
    buys = {}  # node_idx -> gallons
    arrival_fuel = {}
    departure_fuel = {}
    for (node_idx, fuel), action, _next_state in path:
        if action == "buy":
            buys[node_idx] = buys.get(node_idx, 0.0) + BUY_STEP_UNITS * FUEL_UNIT_GALLONS
        else:
            plan.total_distance_driven_miles += action
            departure_fuel[node_idx] = fuel * FUEL_UNIT_GALLONS
    for (node_idx, fuel), _action, _next_state in path:
        arrival_fuel.setdefault(node_idx, fuel * FUEL_UNIT_GALLONS)

    for node_idx in sorted(buys):
        gallons = buys[node_idx]
        node = nodes[node_idx]
        plan.total_gallons_bought += gallons
        if node.kind == "start":
            plan.initial_fill_gallons = gallons
            plan.initial_fill_cost = gallons * node.price_per_gallon
        else:
            cand = node.candidate
            plan.stops.append(
                Stop(
                    candidate=cand,
                    mile_marker=cand.mile_marker,
                    detour_miles=cand.detour_miles,
                    price_per_gallon=node.price_per_gallon,
                    gallons_bought=gallons,
                    cost=gallons * node.price_per_gallon,
                    fuel_on_arrival_gallons=arrival_fuel.get(node_idx, 0.0),
                    fuel_on_departure_gallons=departure_fuel.get(
                        node_idx, arrival_fuel.get(node_idx, 0.0) + gallons
                    ),
                )
            )
    plan.stops.sort(key=lambda s: s.mile_marker)
    plan.fuel_remaining_gallons = goal_state[1] * FUEL_UNIT_GALLONS
    return plan
