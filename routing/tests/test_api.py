import csv
import io
import tempfile
import zipfile
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from django.core.cache import cache
from django.test import SimpleTestCase, override_settings

from routing.services.geometry import haversine_miles, resample_polyline
from routing.services.stations import (
    InitialFuelQuote,
    Station,
    candidates_along_route,
    initial_fuel_quote,
    load_stations,
)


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
    def test_enrichment_uses_verified_station_coordinates(self):
        from scripts.enrich_stations import main

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "US.zip"
            with zipfile.ZipFile(archive, "w") as source:
                source.writestr("US.txt", "1\tChicago\tChicago\t\t41.88\t-87.63\tP\tPPL\t"
                                "US\t\tIL\t\t\t\t1000\n")
            station_prices = root / "prices.csv"
            station_prices.write_text(
                "OPIS Truckstop ID,Truckstop Name,Address,City,State,Retail Price\n"
                "1,Example,Test Road,Chicago,IL,3.00\n"
            )
            verified = root / "verified.csv"
            verified.write_text("opis_id,latitude,longitude\n1,41.89,-87.66\n")
            output = root / "stations.csv"
            with patch("sys.argv", [
                "enrich_stations.py", "--geonames", str(archive), "--input", str(station_prices),
                "--output", str(output), "--station-coordinates", str(verified),
            ]), patch("sys.stderr", new=io.StringIO()):
                self.assertEqual(main(), 0)
            with output.open(newline="") as source:
                station = next(csv.DictReader(source))
        self.assertEqual(station["coordinate_source"], "verified_station")
        self.assertEqual(float(station["latitude"]), 41.89)
        self.assertEqual(float(station["longitude"]), -87.66)

    def test_initial_price_names_its_source_and_flags_nearest_fallback(self):
        near = Station("1", "Nearby", "", "A", "IL", 4, 0, 0.25, "manual_override")
        cheap = Station("2", "Cheaper", "", "B", "IL", 3, 0, 0.3)
        with patch("routing.services.stations.stations_near_point", return_value=[near, cheap]):
            quote = initial_fuel_quote(0, 0)
        self.assertEqual(quote.station, cheap)
        self.assertFalse(quote.used_nearest_fallback)
        with (
            patch("routing.services.stations.stations_near_point", return_value=[]),
            patch("routing.services.stations.load_stations", return_value=([near, cheap], {})),
        ):
            quote = initial_fuel_quote(0, -1)
        self.assertEqual(quote.station, near)
        self.assertGreater(quote.distance_miles, 25)
        self.assertTrue(quote.used_nearest_fallback)

    def test_keeps_two_stations_at_different_positions_in_same_bucket(self):
        stations = [
            Station("1", "First", "", "", "IL", 3, 0, 0.15),
            Station("2", "Second", "", "", "IL", 4, 0, 0.2),
        ]
        with patch("routing.services.stations.stations_near_point", return_value=stations):
            candidates = candidates_along_route([(0, 0), (1, 0)], 69, max_detour_miles=1)
        self.assertEqual([c.station.name for c in candidates], ["First", "Second"])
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
    def setUp(self):
        cache.clear()

    def test_map_uses_openfreemap_for_its_background(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "https://tiles.openfreemap.org/styles/liberty")
        self.assertNotContains(response, "tile.openstreetmap.org")

    def test_missing_params(self):
        resp = self.client.get("/api/route/", {"start": "Chicago, IL"})
        self.assertEqual(resp.status_code, 400)

    def test_route_with_coordinates_uses_one_external_call(self):
        station = Station("1", "Example", "", "Chicago", "IL", 3, 41.88, -87.63)
        fake_geometry = [
            (-87.63, 41.88), (-87.63, 41.879), (-87.632, 41.879),
            (-88.5, 40.5), (-89.5, 39.5), (-90.20, 38.63),
        ]
        with (
            patch(
                "routing.views.external.fetch_route",
                return_value=(300.0, 4.5 * 3600, fake_geometry, []),
            ) as mock_route,
            patch("routing.views.stations.initial_fuel_quote",
                  return_value=InitialFuelQuote(station, 0.2, False)),
        ):
            resp = self.client.get(
                "/api/route/",
                {"start": "41.878,-87.630", "finish": "38.627,-90.199"},
            )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(mock_route.call_count, 1)
        self.assertEqual(data["meta"]["geocode_calls"], 0)
        self.assertEqual(data["route"]["geometry"]["type"], "LineString")
        self.assertEqual(data["route"]["geometry"]["coordinates"], [list(point) for point in fake_geometry])
        self.assertEqual(data["vehicle"]["initial_fuel_gallons"], 50.0)
        self.assertEqual(data["fuel_plan"]["initial_fill_gallons"], 50.0)
        self.assertEqual(data["fuel_plan"]["initial_fill_cost"], 150.0)
        self.assertEqual(data["fuel_plan"]["initial_fill_price_source"]["station_name"], "Example")
        self.assertEqual(data["fuel_plan"]["initial_fill_price_source"]["distance_miles"], 0.2)
        self.assertEqual(data["fuel_plan"]["total_gallons_bought"], 50.0)
        self.assertEqual(data["fuel_plan"]["total_fuel_cost"], 150.0)
        navigation = data["navigation"]["google_maps_legs"]
        self.assertEqual(len(navigation), 1)
        self.assertTrue(navigation[0]["url"].startswith("https://www.google.com/maps/dir/?"))

    def test_health(self):
        resp = self.client.get("/api/health/")
        self.assertEqual(resp.status_code, 200)
        self.assertGreater(resp.json()["stations_loaded"], 5000)

    def test_zero_distance_route_preserves_both_line_points(self):
        location = "41.878,-87.630"
        point = (-87.63, 41.878)
        with patch("routing.views.external.fetch_route", return_value=(0, 0, [point, point], [])):
            response = self.client.get("/api/route/", {"start": location, "finish": location})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["route"]["geometry"]["coordinates"], [list(point)] * 2)

    def test_missing_station_data_fails_health_and_skips_external_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "missing.csv"
            load_stations.cache_clear()
            with override_settings(FUEL_STATIONS_CSV=missing):
                response = self.client.get("/api/health/")
                self.assertEqual(response.status_code, 503)
                with patch("routing.views.external.geocode") as geocode:
                    response = self.client.get("/api/route/", {"start": "Chicago", "finish": "St. Louis"})
                self.assertEqual(response.status_code, 503)
                geocode.assert_not_called()

    def test_post_requires_an_object(self):
        response = self.client.post("/api/route/", "[]", content_type="application/json")
        self.assertEqual(response.status_code, 400)

    def test_validates_option_values_before_calling_providers(self):
        for value in ("NaN", "Infinity"):
            with self.subTest(value=value), patch("routing.views.external.geocode") as geocode:
                response = self.client.get("/api/route/", {
                    "start": "Chicago", "finish": "Dallas", "mpg": value,
                })
                self.assertEqual(response.status_code, 400)
                geocode.assert_not_called()

    def test_rejects_coordinates_outside_the_us(self):
        for location in ("43.653,-79.383", "19.433,-99.133"):
            with self.subTest(location=location), patch("routing.views.external.fetch_route") as route:
                response = self.client.get("/api/route/", {
                    "start": location, "finish": "38.627,-90.199",
                })
                self.assertEqual(response.status_code, 422)
                route.assert_not_called()

    def test_osrm_no_route_is_a_422(self):
        error = HTTPError("https://example.test", 400, "Bad Request", {},
                          io.BytesIO(b'{"code":"NoRoute"}'))
        with patch("routing.services.external.urllib.request.urlopen", side_effect=error):
            response = self.client.get("/api/route/", {
                "start": "41.878,-87.630", "finish": "19.707,-155.089",
            })
        self.assertEqual(response.status_code, 422)
        self.assertIn("No driving route", response.json()["error"])

    def test_unusable_route_response_is_a_502(self):
        with patch("routing.services.external._get_json", return_value={"code": "Ok"}):
            response = self.client.get("/api/route/", {
                "start": "41.878,-87.630", "finish": "38.627,-90.199",
            })
        self.assertEqual(response.status_code, 502)

    @override_settings(NOMINATIM_BASE_URL="https://geocoder.example.test")
    def test_post_with_place_names_then_repeat_uses_three_calls_then_zero(self):
        places = [
            [{"lat": "41.88", "lon": "-87.63", "display_name": "Chicago",
              "address": {"country_code": "us"}}],
            [{"lat": "38.63", "lon": "-90.20", "display_name": "St. Louis",
              "address": {"country_code": "us"}}],
        ]
        route = {"code": "Ok", "routes": [{
            "distance": 300 * 1609.344, "duration": 16000,
            "geometry": {"coordinates": [[-87.63, 41.88], [-90.20, 38.63]]},
            "legs": [{"steps": [
                {"distance": 1000, "name": "South Street",
                 "maneuver": {"type": "depart", "bearing_after": 180, "location": [-87.63, 41.88]}},
                {"distance": 0, "maneuver": {"type": "arrive", "location": [-90.2, 38.63]}},
            ]}],
        }]}
        params = {"start": "Chicago", "finish": "St. Louis"}
        with patch("routing.services.external._get_json", side_effect=[*places, route]) as upstream:
            first = self.client.post("/api/route/", params, content_type="application/json")
            second = self.client.get("/api/route/", params)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json()["meta"]["external_calls"], 3)
        self.assertEqual(second.json()["meta"]["external_calls"], 0)
        self.assertEqual(second.json()["meta"]["cache_hits"], 3)
        self.assertEqual(upstream.call_count, 3)
        self.assertIn("steps=true", upstream.call_args.args[0])
        self.assertEqual(first.json()["route"]["directions"][0]["instruction"], "Head south on South Street")
        self.assertEqual(second.json()["route"]["directions"], first.json()["route"]["directions"])

    def test_public_geocoding_returns_retryable_error_when_rate_slot_is_busy(self):
        with (
            patch("routing.services.external.cache.add", return_value=False),
            patch("routing.services.external.time.monotonic", side_effect=[0, 4]),
            patch("routing.services.external._get_json") as upstream,
        ):
            response = self.client.get("/api/route/", {"start": "Chicago", "finish": "St. Louis"})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers["Retry-After"], "1")
        upstream.assert_not_called()
