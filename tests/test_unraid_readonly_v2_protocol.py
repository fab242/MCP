"""Real SHA256-locked SDK2/ASGI protocol tests; never contact Unraid or OpenAI."""
from __future__ import annotations

import json
import os
import unittest
from unittest import mock

try:
    from starlette.testclient import TestClient
    from mcp.server.mcpserver import MCPServer
except ImportError:
    TestClient = None

from tools.unraid_readonly import server

HOST = "unraid-readonly-mcp:3000"
TOKEN = "r" * 40


class OfflineInventory:
    def __init__(self):
        self.called = []

    def version(self):
        self.called.append("version")
        return {"status": "ok", "data": {"unraid_version": "7.3.4"}}

    def containers(self):
        self.called.append("containers")
        return {"status": "ok", "data": []}

    def networks(self):
        self.called.append("networks")
        return {"status": "ok", "data": []}

    def backups(self):
        self.called.append("backups")
        return {"status": "unsupported", "data": None,
                "reason": "No independently verified backup metadata source"}


@unittest.skipUnless(TestClient is not None, "SDK v2 tests run in locked sdk2_runtime job")
class ReadOnlyMcpHttpTests(unittest.TestCase):
    def setUp(self):
        self.inventory = OfflineInventory()
        with mock.patch.dict(os.environ, {"UNRAID_READONLY_MCP_TOKEN": TOKEN}):
            self.app = server.build_application(inventory=self.inventory)
        self.headers = {
            "Authorization": "Bearer " + TOKEN,
            "Host": HOST,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-11-25",
        }

    def _post(self, client, method, ident, params=None):
        return client.post("/mcp", json={"jsonrpc": "2.0", "id": ident,
                           "method": method, "params": params or {}}, headers=self.headers)

    def _initialize(self, client):
        response = self._post(client, "initialize", 1, {
            "protocolVersion": "2025-11-25", "capabilities": {},
            "clientInfo": {"name": "offline-readonly-ci", "version": "1.0"}})
        self.assertEqual(response.status_code, 200, response.text[:300])
        self.assertIn("result", response.json())
        notice = client.post("/mcp", json={"jsonrpc": "2.0",
            "method": "notifications/initialized"}, headers=self.headers)
        self.assertIn(notice.status_code, (200, 202, 204))

    def test_bearer_and_host_rejection(self):
        with TestClient(self.app) as client:
            self.assertEqual(client.post("/mcp", json={}, headers={"Host": HOST}).status_code, 401)
            self.assertEqual(client.post("/mcp", json={}, headers={
                **self.headers, "Authorization": "Bearer " + "x"*40}).status_code, 401)
            self.assertEqual(client.post("/mcp", json={}, headers={
                **self.headers, "Host": "evil.invalid"}).status_code, 421)
        self.assertEqual(self.inventory.called, [])

    def test_initialize_exact_four_tools_and_invocation(self):
        names = ["unraid_get_version", "unraid_list_containers",
                 "unraid_list_networks", "unraid_get_backup_status"]
        with TestClient(self.app) as client:
            self._initialize(client)
            listing = self._post(client, "tools/list", 2)
            self.assertEqual(listing.status_code, 200, listing.text[:300])
            discovered = sorted(t["name"] for t in listing.json()["result"]["tools"])
            self.assertEqual(discovered, sorted(names))
            for i, name in enumerate(names, start=3):
                call = self._post(client, "tools/call", i,
                                  {"name": name, "arguments": {}})
                self.assertEqual(call.status_code, 200, call.text[:300])
                self.assertIn("result", call.json())
                self.assertNotIn("error", call.json())
            self.assertEqual(self.inventory.called, ["version", "containers", "networks", "backups"])

    def test_unknown_write_tool_cannot_execute(self):
        with TestClient(self.app) as client:
            self._initialize(client)
            response = self._post(client, "tools/call", 9, {
                "name": "docker_start_allowed", "arguments": {"name": "app"}})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json().get("error") or
                            response.json().get("result", {}).get("isError"),
                            response.text[:300])
        self.assertEqual(self.inventory.called, [])

    def test_exact_four_tools_no_authority_source(self):
        from pathlib import Path
        source = Path(server.__file__).read_text(encoding="utf-8")
        self.assertEqual(source.count("@mcp.tool()"), 4)
        for prohibited in ("AUTHORITY_URL", "UNRAID_WRITE_API_KEY", "AuthorityClient",
                           "docker_start_allowed", "docker_stop_allowed"):
            self.assertNotIn(prohibited, source)


if __name__ == "__main__":
    unittest.main()
