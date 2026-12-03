"""The learner's rule language: what the validator admits and what it refuses, without Godot or a model."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments" / "cairnfall"))
import campaign  # noqa: E402

ACTIONS = {"reserve_30", "reserve_90", "basic_attack"}
SIGNALS = ["player_hurt", "perfect_dodge"]


def controller(**rule):
    return {"rules": [{"id": "r", "when": "boss_hp > 0", "do": {"aim": ["boss_position_x", "boss_position_z"]}, **rule}]}


class Expressions(unittest.TestCase):
    def test_variables_are_reported(self):
        names = campaign.check_expression("abs(it_position_x - player_position_x) < 2 and since_dodge > 12")
        self.assertEqual(names, {"it_position_x", "player_position_x", "since_dodge"})

    def test_rejects_attribute_index_and_unknown_calls(self):
        for text in ("os.system(1)", "hazards[0]", '__import__("os")', "eval(1)", "a % 2"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                campaign.check_expression(text)

    def test_whitelisted_functions(self):
        campaign.check_expression("clamp(fmod(tick, 60), 0, 30) > sqrt(4) or atan2(1, 2) != 0")


class Controllers(unittest.TestCase):
    def test_valid_controller_gets_defaults(self):
        checked = campaign.validate_controller(controller(), ACTIONS, SIGNALS)
        rule = checked["rules"][0]
        self.assertEqual((rule["priority"], rule["hold"], rule["cooldown"]), (0, 1, 0))
        self.assertEqual(checked["telemetry"], campaign.TELEMETRY)

    def test_one_offensive_input_per_rule(self):
        with self.assertRaises(ValueError):
            campaign.validate_controller(controller(do={"attack": True, "skill": 1}), ACTIONS, SIGNALS)

    def test_hints_must_recommend_an_offered_action(self):
        spec = {"hints": [{"id": "h", "when": "reserve_left <= 0", "recommend": "self_destruct"}]}
        with self.assertRaises(ValueError):
            campaign.validate_controller(spec, ACTIONS, SIGNALS)
        spec["hints"][0]["recommend"] = "reserve_90"
        self.assertEqual(campaign.validate_controller(spec, ACTIONS, SIGNALS)["hints"][0]["recommend"], "reserve_90")

    def test_bounds(self):
        for bad in ({"priority": 101}, {"hold": 0}, {"cooldown": 601}, {"do": {"skill": 4}}, {"for_each": "a b"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                campaign.validate_controller(controller(**bad), ACTIONS, SIGNALS)

    def test_unknown_fields_are_refused(self):
        with self.assertRaises(ValueError):
            campaign.validate_controller({"rules": [], "script": "print(1)"}, ACTIONS, SIGNALS)


if __name__ == "__main__":
    unittest.main()
