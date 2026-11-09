"""Real SHA256-locked SDK2/ASGI protocol tests for the planner (file name matches the
sdk2_runtime CI pattern). Never contacts Bridge, Unraid or GitHub."""
from __future__ import annotations

import unittest

try:
    from starlette.testclient import TestClient
    from mcp.server.mcpserver import MCPServer  # noqa: F401
except ImportError:
    TestClient = None

from tools.update_planner import server
from tools.update_planner.config import ConfigurationError

HOST = "mcp-update-planner:3000"
TOKEN = "p" * 40
TOOLS = ["update_check", "update_overview", "update_projects"]


class FakePlanner:
    def __init__(self):
        self.called = []

    def projects(self):
        self.called.append("projects")
        return {"planner_schema": 1, "projects": [], "deployment_authorized": False}

    def check(self, project, ha_observation=None):
        self.called.append(("check", project, ha_observation))
        return {"planner_schema": 1, "project_id": project, "status": "NO_SIGNED_RELEASE",
                "deployment_authorized": False}

    def overview(self):
        self.called.append("overview")
        return {"planner_schema": 1, "projects": [], "deployment_authorized": False}


@unittest.skipUnless(TestClient is not None, "SDK v2 tests run in locked sdk2_runtime job")
class PlannerMcpTests(unittest.TestCase):
    def setUp(self):
        self.planner = FakePlanner()
        self.app = server.build_application(planner=self.planner, environ={"PLANNER_MCP_TOKEN": TOKEN})
        self.headers = {"Authorization": "Bearer " + TOKEN, "Host": HOST,
                        "Content-Type": "application/json",
                        "Accept": "application/json, text/event-stream",
                        "MCP-Protocol-Version": "2025-11-25"}

    def _post(self, client, method, ident, params=None):
        return client.post("/mcp", json={"jsonrpc": "2.0", "id": ident, "method": method,
                                         "params": params or {}}, headers=self.headers)

    def _initialize(self, client):
        response = self._post(client, "initialize", 1, {
            "protocolVersion": "2025-11-25", "capabilities": {},
            "clientInfo": {"name": "offline-planner-ci", "version": "1.0"}})
        self.assertEqual(response.status_code, 200, response.text[:300])
        notice = client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                             headers=self.headers)
        self.assertIn(notice.status_code, (200, 202, 204))

    def test_bearer_and_host_rejection(self):
        with TestClient(self.app) as client:
            self.assertEqual(401, client.post("/mcp", json={}, headers={"Host": HOST}).status_code)
            self.assertEqual(401, client.post("/mcp", json={}, headers={
                **self.headers, "Authorization": "Bearer " + "x" * 40}).status_code)
            self.assertEqual(421, client.post("/mcp", json={}, headers={
                **self.headers, "Host": "evil.invalid"}).status_code)
        self.assertEqual([], self.planner.called)

    def test_exactly_three_tools_and_invocation(self):
        with TestClient(self.app) as client:
            self._initialize(client)
            listing = self._post(client, "tools/list", 2)
            self.assertEqual(200, listing.status_code, listing.text[:300])
            self.assertEqual(TOOLS, sorted(t["name"] for t in listing.json()["result"]["tools"]))
            obs = {"installed_version": None}
            calls = (("update_projects", {}), ("update_check", {"project": "delivery", "ha_observation": obs}),
                     ("update_overview", {}))
            for i, (name, args) in enumerate(calls, start=3):
                call = self._post(client, "tools/call", i, {"name": name, "arguments": args})
                self.assertEqual(200, call.status_code, call.text[:300])
                self.assertNotIn("error", call.json(), call.text[:300])
                self.assertFalse(call.json()["result"].get("isError"), call.text[:300])
            self.assertEqual(["projects", ("check", "delivery", obs), "overview"], self.planner.called)

    def test_unknown_tool_cannot_execute(self):
        with TestClient(self.app) as client:
            self._initialize(client)
            response = self._post(client, "tools/call", 9, {"name": "docker_start", "arguments": {}})
            self.assertTrue(response.json().get("error") or response.json().get("result", {}).get("isError"))
        self.assertEqual([], self.planner.called)

    def test_check_requires_project_argument(self):
        with TestClient(self.app) as client:
            self._initialize(client)
            response = self._post(client, "tools/call", 9, {"name": "update_check", "arguments": {}})
            self.assertTrue(response.json().get("error") or response.json().get("result", {}).get("isError"))
        self.assertEqual([], self.planner.called)

    def test_planner_token_is_required_and_strong(self):
        for env in ({}, {"PLANNER_MCP_TOKEN": "short"}):
            with self.assertRaises((KeyError, ConfigurationError)):
                server.build_application(planner=FakePlanner(), environ=env)


if __name__ == "__main__":
    unittest.main()
