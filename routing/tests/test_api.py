from unittest.mock import patch

from django.test import SimpleTestCase

from routing.services.geometry import haversine_miles, resample_polyline
from routing.services.stations import candidates_along_route, load_stations


class GeometryTests(SimpleTestCase):
    def test_haversine_chicago_to_st_louis(self):
        miles = haversine_miles(41.878, -87.630, 38.627, -90.199)
        self.assertAlmostEqual(miles, 262, delta=5)

    def test_resample_spacing(self):
        coords = [(-87.63, 41.88), (-90.20, 38.63)]
        points, cumulative = resample_polyline(coords, step_miles=10)
        self.assertGreater(len(points), 20)
        self.assertAlmostEqual(cumulative[-1], 262, delta=5)


class StationDataTests(SimpleTestCase):
    def test_dataset_loaded(self):
        stations, _ = load_stations()
        self.assertGreater(len(stations), 5000)
        self.assertTrue(all(2.0 < s.price_per_gallon < 8.0 for s in stations))

    def test_candidates_along_i55_corridor(self):
        # Straight-line approximation of Chicago -> St. Louis.
        coords = [(-87.63, 41.88), (-88.5, 40.5), (-89.5, 39.5), (-90.20, 38.63)]
        candidates = candidates_along_route(coords, 300, max_detour_miles=20)
        self.assertGreater(len(candidates), 0)
        self.assertTrue(all(c.detour_miles <= 20 for c in candidates))
        miles = [c.mile_marker for c in candidates]
        self.assertEqual(miles, sorted(miles))


class ApiTests(SimpleTestCase):
    def test_missing_params(self):
        resp = self.client.get("/api/route/", {"start": "Chicago, IL"})
        self.assertEqual(resp.status_code, 400)

    def test_route_with_coordinates_uses_one_external_call(self):
        fake_geometry = [(-87.63, 41.88), (-88.5, 40.5), (-89.5, 39.5), (-90.20, 38.63)]
        with patch(
            "routing.views.external.fetch_route",
            return_value=(300.0, 4.5 * 3600, fake_geometry),
        ) as mock_route:
            resp = self.client.get(
                "/api/route/",
                {"start": "41.878,-87.630", "finish": "38.627,-90.199"},
            )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(mock_route.call_count, 1)
        self.assertEqual(data["meta"]["geocode_calls"], 0)
        self.assertEqual(data["route"]["geometry"]["type"], "LineString")
        self.assertGreater(data["fuel_plan"]["total_fuel_cost"], 0)
        self.assertAlmostEqual(
            data["fuel_plan"]["total_gallons_bought"], 30.0, delta=3.0
        )

    def test_health(self):
        resp = self.client.get("/api/health/")
        self.assertEqual(resp.status_code, 200)
        self.assertGreater(resp.json()["stations_loaded"], 5000)
