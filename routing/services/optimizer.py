"""Minimize fuel purchases along a fixed route with estimated station detours."""
from dataclasses import dataclass, field

EPSILON = 1e-9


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
class _Arrival:
    fuel_range: float
    cost: float
    stop_count: int = 0
    previous: "_Arrival | None" = None
    purchase_at: object = None
    purchased_miles: float = 0.0

    @property
    def rank(self):
        return self.cost, self.stop_count


def plan_fuel(
    candidates,
    route_distance_miles,
    *,
    start_fuel_price,
    range_miles=500.0,
    mpg=10.0,
):
    if range_miles <= 0 or mpg <= 0:
        raise ValueError("range_miles and mpg must be positive")

    # A cost-minimizing purchase either fills the tank or buys just enough to
    # reach the next purchase (or destination). With linear fuel prices, any
    # intermediate purchase can shift between consecutive stops until one of
    # those boundaries is reached. Drive directly past stations with no purchase.
    stations = sorted(
        (c for c in candidates if 0 <= c.mile_marker <= route_distance_miles),
        key=lambda c: (c.mile_marker, c.detour_miles),
    )
    mile_markers = [0.0, *(c.mile_marker for c in stations), route_distance_miles]
    detours = [0.0, *(c.detour_miles for c in stations), 0.0]
    arrivals = [[] for _ in mile_markers]
    arrivals[0].append(_Arrival(range_miles, 0.0))

    for index, options in enumerate(arrivals[:-1]):
        if not options:
            continue
        if index == 0:
            for target in range(1, len(mile_markers)):
                miles = mile_markers[target] + detours[target]
                if miles <= range_miles + EPSILON:
                    arrivals[target].append(_Arrival(max(0.0, range_miles - miles), 0.0))
            continue

        station = stations[index - 1]
        price_per_mile = station.station.price_per_gallon / mpg
        reachable = []
        for target in range(index + 1, len(mile_markers)):
            base_miles = mile_markers[target] - mile_markers[index] + detours[index]
            if base_miles > range_miles + EPSILON:
                break
            miles = base_miles + detours[target]
            if miles <= range_miles + EPSILON:
                reachable.append((miles, target))

        # For a given departure range, minimize arrival cost minus the value
        # of fuel on arrival. Scan arrivals once as required range increases.
        options.sort(key=lambda arrival: arrival.fuel_range)
        best = None
        next_option = 0
        for departure, target in sorted(reachable + [(range_miles, None)], key=lambda pair: pair[0]):
            while next_option < len(options) and options[next_option].fuel_range <= departure + EPSILON:
                arrival = options[next_option]
                rank = (arrival.cost - arrival.fuel_range * price_per_mile, arrival.stop_count)
                if best is None or rank < best[0]:
                    best = (rank, arrival)
                next_option += 1
            if best is None:
                continue
            previous = best[1]
            purchased = max(0.0, departure - previous.fuel_range)
            if purchased <= EPSILON:
                continue  # Skipping this detour is at least as good.
            cost = previous.cost + purchased * price_per_mile
            if target is None:
                targets = reachable
            else:
                targets = [(departure, target)]
            for miles, next_index in targets:
                arrivals[next_index].append(
                    _Arrival(
                        max(0.0, departure - miles), cost, previous.stop_count + 1,
                        previous, station, purchased,
                    )
                )

    if not arrivals[-1]:
        raise InfeasibleRoute(
            f"No chain of fuel stations within {range_miles:g}-mile range covers "
            "this route; try increasing max_detour_miles."
        )

    goal = min(arrivals[-1], key=lambda arrival: arrival.rank)
    tank_gallons = range_miles / mpg
    initial_fill_cost = tank_gallons * start_fuel_price
    plan = FuelPlan(
        total_gallons_bought=tank_gallons,
        total_fuel_cost=initial_fill_cost + goal.cost,
        total_distance_driven_miles=route_distance_miles,
        initial_fill_gallons=tank_gallons,
        initial_fill_cost=initial_fill_cost,
        fuel_remaining_gallons=goal.fuel_range / mpg,
    )
    arrival = goal
    while arrival.previous is not None:
        station = arrival.purchase_at
        gallons = arrival.purchased_miles / mpg
        price = station.station.price_per_gallon
        fuel_before = arrival.previous.fuel_range / mpg
        plan.stops.append(
            Stop(station, station.mile_marker, station.detour_miles, price, gallons,
                 gallons * price, fuel_before, fuel_before + gallons)
        )
        plan.total_gallons_bought += gallons
        plan.total_distance_driven_miles += 2 * station.detour_miles
        arrival = arrival.previous
    plan.stops.reverse()
    return plan
