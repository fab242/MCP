"""Pure offline negative/positive tests for the Unraid MCP private .env guard."""
import unittest

from tools.check_unraid_mcp_deploy import PreflightError, parse_private_env, validate


def valid():
    return {
        "UNRAID_MCP_IMAGE": "lemanjo/unraid-mcp@sha256:" + "a" * 64,
        "TUNNEL_CLIENT_IMAGE": "ghcr.io/openai/tunnel-client@sha256:" + "b" * 64,
        "UNRAID_URL": "https://unraid.example.invalid",
        "UNRAID_API_KEY": "test-only-not-a-real-key",
        "MCP_AUTH_TOKEN": "x" * 32,
        "CONTROL_PLANE_API_KEY": "test-only-not-a-real-key",
        "CONTROL_PLANE_TUNNEL_ID": "tunnel_" + "a" * 32,
    }


class DeployPreflightTests(unittest.TestCase):
    def test_valid_syntax_not_registry_authenticity(self):
        validate(valid())

    def test_tags_and_unknown_registries_rejected(self):
        for image in ("lemanjo/unraid-mcp:1.0.1",
                      "evil.example/unraid-mcp@sha256:" + "a" * 64,
                      "lemanjo/unraid-mcp@sha256:" + "a" * 12,
                      "lemanjo/unraid-mcp@sha256:" + "G" * 64):
            with self.subTest(image=image):
                v = valid()
                v["UNRAID_MCP_IMAGE"] = image
                with self.assertRaises(PreflightError):
                    validate(v)

    def test_fail_closed_on_missing_secrets_and_placeholders(self):
        for key in valid():
            with self.subTest(key=key):
                v = valid()
                v[key] = "REPLACE_PRIVATELY"
                with self.assertRaises(PreflightError):
                    validate(v)

    def test_tls_and_bearer_length_required(self):
        for key, value in (("UNRAID_URL", "http://localhost"),
                           ("MCP_AUTH_TOKEN", "short"),
                           ("CONTROL_PLANE_TUNNEL_ID", "tunnel_REPLACE")):
            v = valid()
            v[key] = value
            with self.assertRaises(PreflightError):
                validate(v)

    def test_reject_ambiguous_env_and_duplicates(self):
        for raw in ("A=foo\\nA=bar", "A=\\\"quoted\\\"", "A=$VAR",
                    "A=abc #inline", "INVALID-LINE", "a=foo"):
            with self.subTest(raw=raw):
                with self.assertRaises(PreflightError):
                    parse_private_env(raw.replace("\\n", "\n"))

    def test_plain_env_round_trip(self):
        values = valid()
        raw = "\n".join(k + "=" + v for k, v in values.items())
        self.assertEqual(values, parse_private_env(raw))


if __name__ == "__main__":
    unittest.main()
