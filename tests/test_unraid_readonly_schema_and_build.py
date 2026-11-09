"""Offline fail-closed schema, Dockerfile and publication-contract checks."""
from __future__ import annotations
import json
import unittest
from pathlib import Path
from unittest.mock import Mock

from tools.unraid_readonly.graphql import QUERIES, Reader, Unavailable
from tools.unraid_readonly.inventory import Inventory

ROOT = Path(__file__).resolve().parents[1]
DIR = ROOT / "deploy" / "unraid-mcp"


class Response:
    status = 200
    def __init__(self, payload):
        self.body = json.dumps(payload).encode()
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def read(self, length):
        return self.body[:length]


class ContractTests(unittest.TestCase):
    def test_documented_schema_queries_fixed_and_minimal(self):
        # Source: unraid/api api/generated-schema.graphql (public main),
        # NOT a claim that the installed host exposes identical fields.
        self.assertEqual(QUERIES["version"], "query ReadVersion { vars { version } }")
        self.assertEqual(QUERIES["containers"],
                         "query ReadContainers { docker { containers { id names state status image imageId } } }")
        self.assertEqual(QUERIES["networks"],
                         "query ReadNetworks { docker { networks { id name driver scope } } }")
        self.assertEqual(len(QUERIES), 3)
        for query in QUERIES.values():
            self.assertNotIn("mutation", query.lower())
            self.assertNotIn("__schema", query)

    def test_documented_field_mismatch_denies_without_fallback(self):
        opener = Mock()
        opener.open.return_value = Response({"errors": [{"message": "Cannot query field 'networks'"}]})
        reader = Reader("https://host.invalid/graphql", "read-only-credential-123", opener=opener)
        with self.assertRaises(Unavailable):
            Inventory(reader).networks()
        self.assertEqual(opener.open.call_count, 1)

    def test_missing_null_or_wrong_shape_fail_closed(self):
        reader = Mock()
        reader.execute.return_value = {"vars": {"version": None}}
        with self.assertRaises(Unavailable):
            Inventory(reader).version()
        reader.execute.return_value = {"docker": {"containers": None}}
        with self.assertRaises(Unavailable):
            Inventory(reader).containers()
        reader.execute.return_value = {"docker": {"networks": [{"name": "bridge"}]}}
        with self.assertRaises(Unavailable):
            Inventory(reader).networks()

    def test_verified_pinned_wheel_set_reused_no_unpinned_install(self):
        dockerfile = (DIR / "Dockerfile.ci-readonly").read_text()
        old_lock = (DIR / "requirements.docker-only.lock").read_text()
        self.assertIn("mcp==2.0.0 --hash=sha256:", old_lock)
        self.assertIn("uvicorn==0.38.0 --hash=sha256:", old_lock)
        self.assertIn("VERIFIED_PYTHON_BASE", dockerfile)
        self.assertIn("COPY tools/unraid_readonly ", dockerfile)
        self.assertNotIn("COPY tools/unraid_docker_only", dockerfile)
        self.assertIn("--require-hashes", dockerfile)
        self.assertIn("--no-index", dockerfile)
        self.assertIn("USER 10001:10001", dockerfile)

    def test_publish_has_no_automatic_triggers_or_authority(self):
        wf = (ROOT / ".github/workflows/ghcr-readonly-private-publish.yml").read_text()
        self.assertIn("  workflow_dispatch:", wf)
        triggers = wf.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        for forbidden in ("  pull_request:", "  push:", "  schedule:", "  workflow_run:"):
            self.assertNotIn(forbidden, triggers)
        for forbidden in ("unraid-docker-authority", "UNRAID_WRITE_API_KEY"):
            self.assertNotIn(forbidden, wf)
        self.assertIn("permissions: {}", wf)
        self.assertIn("packages: write", wf)
        self.assertIn("private_package_preflight:", wf)
        self.assertIn("github.ref == 'refs/heads/main'", wf)
        self.assertIn("source_sha", wf)
        self.assertIn("Verify PRIVATE and OCI digest", wf)

    def test_backup_still_unsupported(self):
        reader = Mock()
        self.assertEqual(Inventory(reader).backups()["status"], "unsupported")
        reader.execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
