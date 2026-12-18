from django.test import SimpleTestCase

from routing.services.directions import route_directions


def _step(kind, distance=1609.344, modifier=None, **fields):
    maneuver = {"type": kind, "location": [-87.63, 41.88]}
    if modifier is not None:
        maneuver["modifier"] = modifier
    return {"distance": distance, "maneuver": maneuver, **fields}


class RouteDirectionsTests(SimpleTestCase):
    def test_instructions_include_exit_details_and_accumulate_mileage(self):
        roundabout = _step("roundabout", name="Main St")
        roundabout["maneuver"]["exit"] = 2
        directions = route_directions([{"steps": [
            _step("turn", modifier="slight right", ref="IL 53"),
            _step("off ramp", modifier="right", exits="13A", destinations="Springfield"),
            roundabout,
            _step("arrive", distance=0, modifier="left"),
        ]}])
        self.assertEqual([step["instruction"] for step in directions], [
            "Bear right onto IL 53",
            "Take exit 13A on the right toward Springfield",
            "At the roundabout, take exit 2 onto Main St",
            "Arrive at your destination on the left",
        ])
        self.assertEqual([step["mile_marker"] for step in directions], [0, 1, 2, 3])
        self.assertEqual(directions[0]["longitude"], -87.63)
        self.assertEqual(directions[0]["latitude"], 41.88)

    def test_malformed_steps_are_treated_as_unavailable(self):
        broken = _step("turn", distance=-1, modifier="right")
        self.assertEqual(route_directions([{"steps": [_step("depart"), broken]}]), [])
