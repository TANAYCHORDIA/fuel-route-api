from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from django.test import SimpleTestCase

from routing.services.navigation import google_maps_legs
from routing.services.stations import Candidate, Station


START = (41.878, -87.630, "Chicago")
FINISH = (32.776, -96.797, "Dallas")


def fuel_stop(name, address="123 Main St", source="geonames_city_centroid"):
    station = Station("1", name, address, "Springfield", "IL", 3, 39.8, -89.65, source)
    return SimpleNamespace(candidate=Candidate(station, 10, 0))


class GoogleMapsNavigationTests(SimpleTestCase):
    def test_direct_trip_opens_driving_directions(self):
        legs = google_maps_legs(START, FINISH, [])
        self.assertEqual(len(legs), 1)
        url = urlsplit(legs[0]["url"])
        self.assertEqual((url.scheme, url.netloc, url.path), ("https", "www.google.com", "/maps/dir/"))
        self.assertEqual(parse_qs(url.query), {
            "api": ["1"],
            "origin": ["41.878000,-87.630000"],
            "destination": ["32.776000,-96.797000"],
            "travelmode": ["driving"],
            "dir_action": ["navigate"],
        })

    def test_uses_address_for_city_level_pin_and_coordinates_for_verified_station(self):
        stops = [
            fuel_stop("J & J | Fuel", "I-55, Exit 100"),
            fuel_stop("Verified Station", source="verified_station"),
        ]
        leg, = google_maps_legs(START, FINISH, stops)
        waypoints = parse_qs(urlsplit(leg["url"]).query)["waypoints"][0].split("|")
        self.assertEqual(waypoints, [
            "J & J Fuel, I-55, Exit 100, Springfield, IL, USA",
            "39.800000,-89.650000",
        ])

    def test_long_routes_keep_every_stop_in_order_across_mobile_sized_parts(self):
        names = [f"Fuel {number}" for number in range(1, 9)]
        stops = [fuel_stop(name) for name in names]
        legs = google_maps_legs(START, FINISH, stops)
        self.assertEqual(len(legs), 3)
        destinations = []
        previous_destination = None
        for leg in legs:
            params = parse_qs(urlsplit(leg["url"]).query)
            if previous_destination is not None:
                self.assertEqual(params["origin"][0], previous_destination)
            waypoints = params["waypoints"][0].split("|") if "waypoints" in params else []
            self.assertLessEqual(len(waypoints), 3)
            previous_destination = params["destination"][0]
            destinations.extend([*waypoints, previous_destination])
        self.assertEqual([point.split(",", 1)[0] for point in destinations[:-1]], names)
        self.assertEqual(previous_destination, "32.776000,-96.797000")

    def test_overlong_station_data_stays_within_the_url_limit(self):
        stops = [fuel_stop("Café " * 200, "Rue " * 200) for _ in range(6)]
        legs = google_maps_legs(START, FINISH, stops)
        for leg in legs:
            self.assertLessEqual(len(leg["url"]), 2048)
        params = parse_qs(urlsplit(legs[0]["url"]).query)
        self.assertEqual(params["waypoints"][0].split("|"), ["39.800000,-89.650000"] * 3)
