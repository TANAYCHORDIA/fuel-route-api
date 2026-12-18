from django.test import SimpleTestCase

from routing.services.optimizer import InfeasibleRoute, plan_fuel
from routing.services.stations import Candidate, Station


def cand(mile, price, detour=0.0, name=None):
    station = Station(
        opis_id=str(mile), name=name or f"Station {mile}", address="", city="X",
        state="TX", price_per_gallon=price, latitude=0.0, longitude=0.0,
    )
    return Candidate(station=station, mile_marker=mile, detour_miles=detour)


class OptimizerTests(SimpleTestCase):
    def test_short_trip_pays_for_a_full_tank(self):
        plan = plan_fuel([], 300, start_fuel_price=3.00)
        self.assertEqual(plan.stops, [])
        self.assertAlmostEqual(plan.initial_fill_gallons, 50.0)
        self.assertAlmostEqual(plan.initial_fill_cost, 150.0)
        self.assertAlmostEqual(plan.total_gallons_bought, 50.0)
        self.assertAlmostEqual(plan.total_fuel_cost, 150.0)
        self.assertAlmostEqual(plan.fuel_remaining_gallons, 20.0)

    def test_buys_minimum_at_expensive_station_to_reach_cheap_one(self):
        # Start fuel $4, expensive station at mile 400 ($5), cheap at 800 ($3).
        # Optimal: fill 50 gal at start (reach mile 500), buy only 30 gal at
        # the expensive station to reach mile 800, then 20 gal cheap to finish.
        plan = plan_fuel(
            [cand(400, 5.00), cand(800, 3.00)], 1000, start_fuel_price=4.00
        )
        self.assertEqual(len(plan.stops), 2)
        self.assertAlmostEqual(plan.initial_fill_gallons, 50.0)
        self.assertAlmostEqual(plan.stops[0].gallons_bought, 30.0)
        self.assertAlmostEqual(plan.stops[1].gallons_bought, 20.0)
        self.assertAlmostEqual(plan.total_fuel_cost, 50 * 4 + 30 * 5 + 20 * 3)

    def test_never_exceeds_range_between_stops(self):
        candidates = [cand(m, 3.0 + (m % 7) * 0.1) for m in range(100, 2000, 100)]
        plan = plan_fuel(candidates, 2000, start_fuel_price=3.50)
        miles = [0] + [s.mile_marker for s in plan.stops] + [2000]
        for a, b in zip(miles, miles[1:]):
            self.assertLessEqual(b - a, 500)
        # Fuel bought covers fuel burned (10 mpg), ending near empty.
        self.assertAlmostEqual(
            plan.total_gallons_bought,
            plan.total_distance_driven_miles / 10 + plan.fuel_remaining_gallons,
            places=6,
        )
        self.assertLess(plan.fuel_remaining_gallons, 1.0)

    def test_detour_fuel_is_paid_for(self):
        plan = plan_fuel([cand(400, 3.00, detour=10.0)], 800, start_fuel_price=4.00)
        # Driven = 800 route miles + 20 detour miles = 82 gallons total.
        self.assertAlmostEqual(plan.total_distance_driven_miles, 820.0)
        self.assertAlmostEqual(plan.total_gallons_bought, 82.0)

    def test_infeasible_gap_raises(self):
        with self.assertRaises(InfeasibleRoute):
            plan_fuel([cand(900, 3.00)], 1000, start_fuel_price=4.00)

    def test_later_station_in_same_bucket_keeps_route_feasible(self):
        plan = plan_fuel([cand(481, 3), cand(495, 4)], 995, start_fuel_price=3)
        self.assertIn(495, [stop.mile_marker for stop in plan.stops])

    def test_does_not_round_down_fuel_needed(self):
        with self.assertRaises(InfeasibleRoute):
            plan_fuel([], 500.4, start_fuel_price=3)

    def test_can_top_up_by_a_fraction_to_drive_exact_range(self):
        plan = plan_fuel([cand(499, 4)], 999, start_fuel_price=3)
        self.assertAlmostEqual(plan.stops[0].gallons_bought, 49.9)
        self.assertAlmostEqual(plan.stops[0].fuel_on_departure_gallons, 50)
        self.assertAlmostEqual(plan.fuel_remaining_gallons, 0)

    def test_initial_fill_uses_configured_tank_capacity(self):
        plan = plan_fuel([], 300, range_miles=700, mpg=20, start_fuel_price=3.00)
        self.assertAlmostEqual(plan.initial_fill_gallons, 35.0)
        self.assertAlmostEqual(plan.total_fuel_cost, 105.0)
        self.assertAlmostEqual(plan.fuel_remaining_gallons, 20.0)
