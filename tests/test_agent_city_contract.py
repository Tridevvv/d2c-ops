"""Keep every runtime worker represented by the dashboard and Godot scene."""
import re
import unittest
from pathlib import Path

from d2c_ops.runtime import AGENTS


ROOT = Path(__file__).resolve().parents[1]


class AgentCityContractTest(unittest.TestCase):
    def test_every_worker_has_a_dashboard_station_and_godot_district(self):
        dashboard = (ROOT / "apps/dashboard/app/city.tsx").read_text(encoding="utf-8")
        scene = (ROOT / "apps/agent-city/city.gd").read_text(encoding="utf-8")
        stations = dashboard.split("export const stations = {", 1)[1].split("} as const;", 1)[0]
        districts = scene.split("const DISTRICTS = {", 1)[1].split("\n}", 1)[0]
        dashboard_ids = set(re.findall(r"^\s*(\w+):\s*\{\s*name:", stations, re.MULTILINE))
        godot_ids = set(re.findall(r'^\s*"(\w+)":\s*\{', districts, re.MULTILINE))
        expected = set(AGENTS) | {"operator"}
        self.assertEqual(dashboard_ids, expected)
        self.assertEqual(godot_ids, expected)


if __name__ == "__main__":
    unittest.main()
