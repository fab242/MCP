"""Offline security-contract tests for the proposed private Unraid MCP stack.

No Docker, network, secrets, Unraid or OpenAI API are contacted.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "deploy" / "unraid-mcp"
COMPOSE = (ROOT / "compose.yaml").read_text(encoding="utf-8")
EXAMPLE = (ROOT / ".env.example").read_text(encoding="utf-8")
RUNBOOK = (ROOT / "README.md").read_text(encoding="utf-8")


class UnraidMcpDeploymentTests(unittest.TestCase):
    def test_both_images_required_as_external_pinned_values(self):
        for image in ("UNRAID_MCP_IMAGE", "TUNNEL_CLIENT_IMAGE"):
            self.assertIn("image: ${" + image + ":?", COMPOSE)
            self.assertIn(image + "=", EXAMPLE)
        self.assertIn("@sha256:", EXAMPLE)
        self.assertNotIn("image: lemanjo/unraid-mcp:latest", COMPOSE)
        self.assertNotIn("image: ghcr.io/openai/tunnel-client:latest", COMPOSE)

    def test_no_public_or_host_network_access(self):
        self.assertEqual(2, len(re.findall(r"^  (?:unraid-mcp|tunnel-client):$", COMPOSE, re.M)))
        self.assertNotIn("\n    ports:", COMPOSE)
        self.assertNotIn("\n    network_mode:", COMPOSE)
        self.assertNotIn("\n    privileged:", COMPOSE)
        self.assertNotIn("\n    volumes:", COMPOSE)
        self.assertNotIn("/var/run/docker.sock", COMPOSE)
        self.assertNotIn("host.docker.internal", COMPOSE)
        self.assertIn("MCP_SERVER_URL: http://unraid-mcp:3000/mcp", COMPOSE)

    def test_strict_default_write_boundaries(self):
        self.assertIn('UNRAID_ALLOW_MUTATIONS: "false"', COMPOSE)
        self.assertIn('UNRAID_ALLOW_DESTRUCTIVE_MUTATIONS: "false"', COMPOSE)
        self.assertIn('MCP_ALLOW_FILE_WRITES: "false"', COMPOSE)
        self.assertIn('UNRAID_TLS_SKIP_VERIFY: "false"', COMPOSE)
        self.assertNotIn("MCP_WRITABLE_FILE_ROOTS:", COMPOSE)
        self.assertNotIn("MCP_FILE_ROOTS:", COMPOSE)
        self.assertIn("MCP_ALLOWED_HOSTS: unraid-mcp", COMPOSE)
        self.assertIn("DOCKER WRITES ARE BLOCKED", COMPOSE)

    def test_credentials_fail_closed_and_separated(self):
        for var in ("UNRAID_URL", "UNRAID_API_KEY", "MCP_AUTH_TOKEN",
                    "CONTROL_PLANE_API_KEY", "CONTROL_PLANE_TUNNEL_ID"):
            self.assertIn("${" + var + ":?", COMPOSE)
            self.assertIn(var + "=", EXAMPLE)
        self.assertIn("MCP_EXTRA_HEADERS:", COMPOSE)
        self.assertIn("MCP_DISCOVERY_EXTRA_HEADERS:", COMPOSE)
        self.assertNotIn("REPLACE_PRIVATELY", COMPOSE)
        self.assertNotIn("sk-", COMPOSE)

    def test_container_hardening(self):
        self.assertEqual(2, COMPOSE.count("cap_drop:"))
        self.assertEqual(2, COMPOSE.count("read_only: true"))
        self.assertEqual(2, COMPOSE.count("no-new-privileges:true"))
        self.assertIn("internal: false", COMPOSE)
        self.assertIn("does not enforce an egress", RUNBOOK)

    def test_release_and_host_changes_not_automated(self):
        self.assertIn("NOT DEPLOYED", RUNBOOK)
        self.assertIn("separate", RUNBOOK.lower())
        self.assertIn("DOCKER", RUNBOOK)
        self.assertIn("ChatGPT", RUNBOOK)
        self.assertNotIn("workflow_dispatch:", COMPOSE)
        self.assertNotIn("docker compose up -d", COMPOSE)


if __name__ == "__main__":
    unittest.main()
