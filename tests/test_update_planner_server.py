"""Planner server source and configuration checks (no SDK needed; protocol tests live in
test_unraid_update_planner_v2_protocol.py)."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

from tools.update_planner import server
from tools.update_planner.config import ConfigurationError


class PlannerSourceTests(unittest.TestCase):
    def test_exactly_three_tools_and_no_write_capability_in_source(self):
        source = Path(server.__file__).read_text(encoding="utf-8")
        self.assertEqual(3, source.count("@mcp.tool()"))
        for directory in (Path(server.__file__).parent,):
            text = "\n".join(p.read_text(encoding="utf-8") for p in directory.glob("*.py"))
            for prohibited in ("docker_start", "docker_stop", "UNRAID_WRITE_API_KEY", "/var/run/docker.sock",
                               "subprocess", "os.system", "ha_call_write", "HA_TOKEN", "method=\"PUT\"",
                               "method=\"DELETE\"", "method=\"PATCH\""):
                self.assertNotIn(prohibited, text)

    def test_only_fixed_read_requests(self):
        text = (Path(server.__file__).parent / "clients.py").read_text(encoding="utf-8")
        self.assertIn('"GET"', text)
        self.assertEqual(1, text.count('"POST"'))
        self.assertEqual(["unraid_list_containers"], re.findall(r'"name": "(unraid_[a-z_]+)"', text))

    def test_environment_builder_validates_everything(self):
        env = {"PLANNER_PROJECTS_FILE": "/nonexistent", "PLANNER_BRIDGE_URL": "http://bridge:8765",
               "PLANNER_BRIDGE_TOKEN": "b" * 30, "PLANNER_UNRAID_MCP_URL": "http://unraid-readonly-mcp:3000/mcp",
               "PLANNER_UNRAID_MCP_TOKEN": "u" * 40}
        with self.assertRaises(ConfigurationError):
            server.build_planner_from_env(env)
        for key in env:
            with self.assertRaises((KeyError, ConfigurationError)):
                server.build_planner_from_env({k: v for k, v in env.items() if k != key})


if __name__ == "__main__":
    unittest.main()
