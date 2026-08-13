import json
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import MockEnvironment, calculate_cooking_params


ROOT = Path(__file__).resolve().parents[1]
TABLE = json.loads((ROOT / "data/current/cooking-ingredients-CV06.json").read_text(encoding="utf-8"))


class CookingParamsTest(unittest.TestCase):
    def test_chicken_breast_probe(self):
        result = calculate_cooking_params(TABLE, {
            "ingredientName": "Chicken Breast",
            "state": "fresh",
            "amount": 16,
            "unit": "oz",
            "useProbe": True,
        }, "F")
        self.assertEqual(result["cookingMode"], "bake")
        self.assertEqual(result["temperature"], 350)
        self.assertEqual(result["probeParams"]["temperature"], 165)

    def test_metric_amount_conversion(self):
        result = calculate_cooking_params(TABLE, {
            "ingredientName": "Chicken Breast",
            "state": "fresh",
            "amount": 453.59237,
            "unit": "g",
            "useProbe": False,
        }, "C")
        self.assertEqual(result["temperatureUnit"], "C")
        self.assertGreater(result["timeSeconds"], 0)

    def test_mock_device_never_sends_real_command(self):
        env = MockEnvironment.from_payload(None)
        result = env.execute("set_cooking_params", {"setParams": [{"cookingMode": "bake"}]}, TABLE, "F")
        self.assertTrue(result["success"])
        self.assertFalse(result["data"]["deviceCommandSent"])
        self.assertEqual(env.state["globalStatus"], "cooking")


if __name__ == "__main__":
    unittest.main()

