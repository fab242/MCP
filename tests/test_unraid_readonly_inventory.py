"""Offline tests: no Unraid, Docker, registry, host, or network calls."""
import re
import unittest
from pathlib import Path
from unittest.mock import Mock

from tools.unraid_readonly.graphql import QUERIES, Reader, Unavailable
from tools.unraid_readonly.inventory import Inventory


class Response:
    status = 200

    def __init__(self, document):
        import json
        self.raw = json.dumps(document).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, length):
        return self.raw[:length]


class InventoryTests(unittest.TestCase):
    def test_only_three_fixed_read_queries(self):
        self.assertEqual(set(QUERIES), {"version", "containers", "networks"})
        for query in QUERIES.values():
            self.assertTrue(query.startswith("query "))
            self.assertNotIn("mutation", query)
            self.assertNotIn("__schema", query)

    def test_fixed_query_and_no_arbitrary_execution(self):
        opener = Mock()
        opener.open.return_value = Response({"data": {"vars": {"version": "7.3.4"}}})
        reader = Reader("https://unraid.example/graphql", "read-only-key-123456", opener=opener)
        self.assertEqual(Inventory(reader).version()["data"], {
            "unraid_version": "7.3.4", "api_version": None})
        body = opener.open.call_args.args[0].data.decode()
        self.assertIn(QUERIES["version"], body)
        with self.assertRaises(Unavailable):
            reader.execute("start")
        self.assertEqual(opener.open.call_count, 1)

    def test_strict_url_validation(self):
        for url in ("http://unraid.example/graphql", "https://user:pass@unraid.example/graphql",
                    "https://unraid.example/graphql?x=1", "https://unraid.example/"):
            with self.subTest(url=url), self.assertRaises(Unavailable):
                Reader(url, "read-only-key-123456")

    def test_container_redaction(self):
        fake = Mock()
        fake.execute.return_value = {"docker": {"containers": [{
            "id": "a" * 64 + ":" + "b" * 64, "names": ["/app"], "state": "running",
            "status": "Up", "env": ["SECRET=never"], "mounts": ["/private"]
        }]}}
        result = Inventory(fake).containers()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(set(result["data"][0]), {"id", "names", "state", "status", "image", "image_id"})
        self.assertNotIn("SECRET", str(result))

    def test_network_redaction_and_fail_closed(self):
        fake = Mock()
        fake.execute.return_value = {"docker": {"networks": [{
            "id": "c" * 64, "name": "private", "driver": "bridge",
            "scope": "local", "options": {"token": "never"}
        }]}}
        result = Inventory(fake).networks()
        self.assertEqual(set(result["data"][0]), {"id", "name", "driver", "scope"})
        self.assertNotIn("token", str(result))
        fake.execute.return_value = {"docker": {}}
        with self.assertRaises(Unavailable):
            Inventory(fake).networks()

    def test_backup_remains_unsupported_and_never_calls_unraid(self):
        fake = Mock()
        result = Inventory(fake).backups()
        self.assertEqual(result["status"], "unsupported")
        fake.execute.assert_not_called()

    def test_transport_graphql_errors_fail_closed(self):
        opener = Mock()
        opener.open.return_value = Response({"errors": [{"message": "permission denied"}]})
        reader = Reader("https://unraid.example/graphql", "read-only-key-123456", opener=opener)
        with self.assertRaises(Unavailable):
            reader.execute("version")

    def test_compose_separate_and_unprivileged(self):
        text = (Path(__file__).resolve().parents[1] / "deploy/unraid-mcp/compose.readonly.yaml").read_text()
        # Service-level root filesystems only (the certificate mount is deeper).
        self.assertEqual(len(re.findall(r"^    read_only: true$", text, re.M)), 2)
        self.assertEqual(text.count("    cap_drop: [ALL]"), 2)
        self.assertNotIn("docker-authority:", text)
        for denied in ("AUTHORITY_INTERNAL_TOKEN:", "UNRAID_WRITE_API_KEY:",
                       "AUTHORITY_ENABLE_WRITES:", "    ports:", "    privileged:",
                       "/var/run/docker.sock"):
            self.assertNotIn(denied, text)
        self.assertIn("UNRAID_READONLY_IMAGE:?", text)
        self.assertIn("TUNNEL_CLIENT_IMAGE:?", text)


if __name__ == "__main__":
    unittest.main()
