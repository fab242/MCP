"""Offline dual-MCP architecture and deny-by-default module contract checks.

No Docker, Unraid, OpenAI, GHCR, host resources, secrets or network access.
"""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

from tools.unraid_capabilities.contracts import (
    CATALOG, EXPECTED, InvalidCapabilityContract, review_catalog, validate_contract,
)

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "deploy" / "unraid-mcp" / "compose.combined-proposal.yaml"
READONLY_SERVER = ROOT / "tools" / "unraid_readonly" / "server.py"
DOCKER_SERVER = ROOT / "tools" / "unraid_docker_only" / "server.py"
DOCKER_AUTHORITY = ROOT / "tools" / "unraid_docker_only" / "authority.py"
DOCKER_FACADE = ROOT / "tools" / "unraid_docker_only" / "proxy.py"


class CombinedArchitectureTests(unittest.TestCase):
    def setUp(self):
        self.compose = COMPOSE.read_text(encoding="utf-8")
        self.catalog = json.loads(CATALOG.read_text(encoding="utf-8"))

    def test_five_distinct_source_services_and_tunnels(self):
        service_names = (
            "unraid-readonly-mcp", "readonly-tunnel-client", "docker-only-mcp",
            "docker-tunnel-client", "docker-authority",
        )
        for name in service_names:
            self.assertEqual(self.compose.count("\n  " + name + ":\n"), 1, name)
        self.assertEqual(sum(line == "    read_only: true" for line in self.compose.splitlines()), 5)
        self.assertEqual(self.compose.count('    cap_drop: [ALL]'), 5)
        self.assertEqual(self.compose.count('    security_opt: ["no-new-privileges:true"]'), 5)
        self.assertEqual(self.compose.count('    image: ${'), 5)

    def test_dedicated_tunnel_routes_not_interchangeable(self):
        self.assertIn('MCP_SERVER_URL: http://unraid-readonly-mcp:3000/mcp', self.compose)
        self.assertIn('MCP_SERVER_URL: http://docker-only-mcp:3000/mcp', self.compose)
        for key in (
            'READONLY_CONTROL_PLANE_API_KEY', 'DOCKER_CONTROL_PLANE_API_KEY',
            'READONLY_CONTROL_PLANE_TUNNEL_ID', 'DOCKER_CONTROL_PLANE_TUNNEL_ID',
            'READONLY_MCP_BEARER', 'DOCKER_MCP_BEARER',
            'UNRAID_INVENTORY_READ_KEY', 'UNRAID_DOCKER_READ_KEY',
        ):
            self.assertIn('${' + key + ':?', self.compose)
        self.assertIn('readonly_tunnel_link:\n    driver: bridge\n    internal: true', self.compose)
        self.assertIn('docker_tunnel_link:\n    driver: bridge\n    internal: true', self.compose)
        self.assertIn('authority_link:\n    driver: bridge\n    internal: true', self.compose)

    def test_writer_locked_and_explicit_human_signing_boundary(self):
        self.assertIn('AUTHORITY_ENABLE_WRITES: "disabled"', self.compose)
        self.assertIn("AUTHORITY_ENABLE_WRITES') != 'yes-after-separate-live-approval'",
                      DOCKER_AUTHORITY.read_text(encoding="utf-8"))
        self.assertIn('ANCHOR_URL:', self.compose)
        self.assertIn('ANCHOR_TOKEN:', self.compose)
        self.assertIn('PRIVATE_OPERATOR_INBOX:', self.compose)
        self.assertIn('PRIVATE_OPERATOR_PUBLIC_KEY:', self.compose)
        self.assertIn('AUTHORITY_INTERNAL_BEARER:', self.compose)
        self.assertNotIn('UNRAID_DOCKER_WRITE_KEY:', self.compose.split('  docker-only-mcp:')[1].split('  docker-tunnel-client:')[0])
        self.assertNotIn('UNRAID_DOCKER_WRITE_KEY:', self.compose.split('  unraid-readonly-mcp:')[1].split('  readonly-tunnel-client:')[0])

    def test_no_unsafe_host_access_or_live_commands(self):
        for unsafe in (
            '/var/run/docker.sock', 'network_mode: host', '    privileged:',
            '\n    ports:', 'docker compose up', 'AUTHORITY_ENABLE_WRITES: "yes',
            '    devices:', '    pid: host',
        ):
            self.assertNotIn(unsafe, self.compose)
        self.assertNotIn('image: ghcr.io/fab242/unraid-docker-authority:latest', self.compose)

    def test_future_contracts_disabled_and_not_registered(self):
        self.assertEqual(set(review_catalog()), EXPECTED)
        for module in self.catalog['future_modules']:
            self.assertEqual(module['default_state'], 'disabled')
            self.assertEqual(module['registration'], 'none')
            self.assertEqual(module['credential_scope'], 'none')
        old_source = READONLY_SERVER.read_text(encoding="utf-8")
        docker_source = DOCKER_SERVER.read_text(encoding="utf-8")
        self.assertEqual(old_source.count('@mcp.tool()'), 4)
        self.assertEqual(docker_source.count('@mcp.tool()'), 4)
        self.assertNotIn('unraid_capabilities', old_source + docker_source +
                         DOCKER_FACADE.read_text(encoding="utf-8"))

    def test_no_automatic_module_activation_even_on_tampered_input(self):
        for field, value in (
            ('default_state', 'enabled'), ('registration', 'mcp'),
            ('credential_scope', 'admin'),
        ):
            tampered = copy.deepcopy(self.catalog)
            tampered['future_modules'][0][field] = value
            with self.subTest(field=field), self.assertRaises(InvalidCapabilityContract):
                validate_contract(tampered)
        missing = copy.deepcopy(self.catalog)
        missing['future_modules'].pop()
        with self.assertRaises(InvalidCapabilityContract):
            validate_contract(missing)
        duplicate = copy.deepcopy(self.catalog)
        duplicate['future_modules'][1]['id'] = duplicate['future_modules'][0]['id']
        with self.assertRaises(InvalidCapabilityContract):
            validate_contract(duplicate)
        lost_guard = copy.deepcopy(self.catalog)
        lost_guard['invariants']['independent_operator_signing'] = False
        with self.assertRaises(InvalidCapabilityContract):
            validate_contract(lost_guard)

    def test_no_general_writer_operations_appeared(self):
        original = DOCKER_SERVER.read_text(encoding="utf-8")
        self.assertEqual(original.count('@mcp.tool()'), 4)
        self.assertIn('def docker_start_allowed(', original)
        self.assertIn('def docker_stop_allowed(', original)
        for fn in ('docker_create', 'docker_delete', 'unraid_restore', 'user_delete'):
            self.assertNotIn('def ' + fn, original)


if __name__ == "__main__":
    unittest.main()
, self.compose, re.M)), 5)
        self.assertEqual(self.compose.count('    cap_drop: [ALL]'), 5)
        self.assertEqual(self.compose.count('    security_opt: ["no-new-privileges:true"]'), 5)
        self.assertEqual(self.compose.count('    image: ${'), 5)

    def test_dedicated_tunnel_routes_not_interchangeable(self):
        self.assertIn('MCP_SERVER_URL: http://unraid-readonly-mcp:3000/mcp', self.compose)
        self.assertIn('MCP_SERVER_URL: http://docker-only-mcp:3000/mcp', self.compose)
        for key in (
            'READONLY_CONTROL_PLANE_API_KEY', 'DOCKER_CONTROL_PLANE_API_KEY',
            'READONLY_CONTROL_PLANE_TUNNEL_ID', 'DOCKER_CONTROL_PLANE_TUNNEL_ID',
            'READONLY_MCP_BEARER', 'DOCKER_MCP_BEARER',
            'UNRAID_INVENTORY_READ_KEY', 'UNRAID_DOCKER_READ_KEY',
        ):
            self.assertIn('${' + key + ':?', self.compose)
        self.assertIn('readonly_tunnel_link:\n    driver: bridge\n    internal: true', self.compose)
        self.assertIn('docker_tunnel_link:\n    driver: bridge\n    internal: true', self.compose)
        self.assertIn('authority_link:\n    driver: bridge\n    internal: true', self.compose)

    def test_writer_locked_and_explicit_human_signing_boundary(self):
        self.assertIn('AUTHORITY_ENABLE_WRITES: "disabled"', self.compose)
        self.assertIn("AUTHORITY_ENABLE_WRITES') != 'yes-after-separate-live-approval'",
                      DOCKER_AUTHORITY.read_text(encoding="utf-8"))
        self.assertIn('ANCHOR_URL:', self.compose)
        self.assertIn('ANCHOR_TOKEN:', self.compose)
        self.assertIn('PRIVATE_OPERATOR_INBOX:', self.compose)
        self.assertIn('PRIVATE_OPERATOR_PUBLIC_KEY:', self.compose)
        self.assertIn('AUTHORITY_INTERNAL_BEARER:', self.compose)
        self.assertNotIn('UNRAID_DOCKER_WRITE_KEY:', self.compose.split('  docker-only-mcp:')[1].split('  docker-tunnel-client:')[0])
        self.assertNotIn('UNRAID_DOCKER_WRITE_KEY:', self.compose.split('  unraid-readonly-mcp:')[1].split('  readonly-tunnel-client:')[0])

    def test_no_unsafe_host_access_or_live_commands(self):
        for unsafe in (
            '/var/run/docker.sock', 'network_mode: host', '    privileged:',
            '\n    ports:', 'docker compose up', 'AUTHORITY_ENABLE_WRITES: "yes',
            '    devices:', '    pid: host',
        ):
            self.assertNotIn(unsafe, self.compose)
        self.assertNotIn('image: ghcr.io/fab242/unraid-docker-authority:latest', self.compose)

    def test_future_contracts_disabled_and_not_registered(self):
        self.assertEqual(set(review_catalog()), EXPECTED)
        for module in self.catalog['future_modules']:
            self.assertEqual(module['default_state'], 'disabled')
            self.assertEqual(module['registration'], 'none')
            self.assertEqual(module['credential_scope'], 'none')
        old_source = READONLY_SERVER.read_text(encoding="utf-8")
        docker_source = DOCKER_SERVER.read_text(encoding="utf-8")
        self.assertEqual(old_source.count('@mcp.tool()'), 4)
        self.assertEqual(docker_source.count('@mcp.tool()'), 4)
        self.assertNotIn('unraid_capabilities', old_source + docker_source +
                         DOCKER_FACADE.read_text(encoding="utf-8"))

    def test_no_automatic_module_activation_even_on_tampered_input(self):
        for field, value in (
            ('default_state', 'enabled'), ('registration', 'mcp'),
            ('credential_scope', 'admin'),
        ):
            tampered = copy.deepcopy(self.catalog)
            tampered['future_modules'][0][field] = value
            with self.subTest(field=field), self.assertRaises(InvalidCapabilityContract):
                validate_contract(tampered)
        missing = copy.deepcopy(self.catalog)
        missing['future_modules'].pop()
        with self.assertRaises(InvalidCapabilityContract):
            validate_contract(missing)
        duplicate = copy.deepcopy(self.catalog)
        duplicate['future_modules'][1]['id'] = duplicate['future_modules'][0]['id']
        with self.assertRaises(InvalidCapabilityContract):
            validate_contract(duplicate)
        lost_guard = copy.deepcopy(self.catalog)
        lost_guard['invariants']['independent_operator_signing'] = False
        with self.assertRaises(InvalidCapabilityContract):
            validate_contract(lost_guard)

    def test_no_general_writer_operations_appeared(self):
        original = DOCKER_SERVER.read_text(encoding="utf-8")
        self.assertEqual(original.count('@mcp.tool()'), 4)
        self.assertIn('def docker_start_allowed(', original)
        self.assertIn('def docker_stop_allowed(', original)
        for fn in ('docker_create', 'docker_delete', 'unraid_restore', 'user_delete'):
            self.assertNotIn('def ' + fn, original)


if __name__ == "__main__":
    unittest.main()
