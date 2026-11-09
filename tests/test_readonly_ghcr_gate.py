"""Offline authenticated private GHCR inventory guard and publication safety tests."""
from __future__ import annotations

import json
import socket
import ssl
import unittest
from pathlib import Path
from urllib.error import HTTPError, URLError
from unittest.mock import Mock

from tools.check_readonly_ghcr_package import (
    GateDenied, KNOWN_PRIVATE, MAX_RESPONSE, NAME, approval, check, status,
)

PIN = "a" * 40
ROOT = Path(__file__).resolve().parents[1]


def item(name: str, visibility: str = "private", owner: str = "fab242"):
    return {"name": name, "package_type": "container", "visibility": visibility,
            "owner": {"login": owner}}


def controls(*extra):
    return [item(x) for x in sorted(KNOWN_PRIVATE)] + list(extra)


class MockResponse:
    status = 200

    def __init__(self, payload):
        self.payload = json.dumps(payload).encode() if not isinstance(payload, bytes) else payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, n):
        return self.payload[:n]


class ReadonlyPackageGateTests(unittest.TestCase):
    def test_approved_exact_source_and_confirmation(self):
        approval(PIN, PIN, "bootstrap", "AUTHORIZE_FIRST_PRIVATE_READONLY_GHCR_" + PIN)
        approval(PIN, PIN, "publish", "AUTHORIZE_PRIVATE_READONLY_GHCR_" + PIN)
        for args in [
            (PIN, PIN, "bootstrap", ""),
            (PIN, "b" * 40, "bootstrap", "AUTHORIZE_FIRST_PRIVATE_READONLY_GHCR_" + PIN),
            ("bad", PIN, "publish", "AUTHORIZE_PRIVATE_READONLY_GHCR_" + PIN),
            (PIN, PIN, "publish", "AUTHORIZE_FIRST_PRIVATE_READONLY_GHCR_" + PIN),
        ]:
            with self.subTest(args=args), self.assertRaises(GateDenied):
                approval(*args)

    def test_known_private_controls_required_for_absent(self):
        op = Mock(return_value=MockResponse(controls()))
        self.assertEqual(status("test-token", opener=op), "absent")
        self.assertEqual(op.call_count, 1)
        request = op.call_args.args[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.full_url,
                         "https://api.github.com/users/fab242/packages?package_type=container&per_page=100&page=1")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-token")
        for incomplete in ([], [item("unraid-docker-only-mcp")],
                           [item("unraid-docker-authority", "public")],
                           [item("unraid-docker-only-mcp", owner="other"), item("unraid-docker-authority")]):
            with self.subTest(incomplete=incomplete), self.assertRaises(GateDenied):
                status("test-token", opener=Mock(return_value=MockResponse(incomplete)))

    def test_target_requires_private_status_and_controls(self):
        op = Mock(return_value=MockResponse(controls(item(NAME))))
        self.assertEqual(status("test-token", opener=op), "private")
        for visibility in ("public", "internal", None):
            with self.subTest(visibility=visibility), self.assertRaises(GateDenied):
                status("test-token", opener=Mock(return_value=MockResponse(
                    controls(item(NAME, visibility)))))

    def test_complete_pagination_and_late_target(self):
        first = controls(*(item("filler-" + str(n)) for n in range(98)))
        self.assertEqual(len(first), 100)
        second = [item(NAME)]
        op = Mock(side_effect=[MockResponse(first), MockResponse(second)])
        self.assertEqual(status("test-token", opener=op), "private")
        self.assertEqual(op.call_count, 2)
        self.assertIn("page=2", op.call_args.args[0].full_url)
        op = Mock(side_effect=[MockResponse(first), MockResponse([])])
        self.assertEqual(status("test-token", opener=op), "absent")

    def test_incomplete_or_duplicate_inventory_is_denied(self):
        for records in (
            {"packages": controls()},
            controls(item("broken", owner="other")),
            controls(item("broken", visibility="secret")),
            controls(item("unraid-docker-only-mcp")),
            controls(item("broken")) + [False],
        ):
            with self.subTest(records=records), self.assertRaises(GateDenied):
                status("test-token", opener=Mock(return_value=MockResponse(records)))

    def test_all_http_failures_including_404_fail_closed(self):
        with self.assertRaises(GateDenied):
            status("")
        expected = {100: "HTTP_100", 199: "HTTP_199", 200: "HTTP_200",
                    301: "HTTP_301", 399: "HTTP_399",
                    400: "HTTP_400", 401: "HTTP_401", 403: "HTTP_403",
                    404: "HTTP_404", 422: "HTTP_422", 429: "HTTP_429",
                    500: "HTTP_500", 503: "HTTP_503", 599: "HTTP_599"}
        for code, classification in expected.items():
            # Deliberately dangerous fake header/message: must never surface.
            error = HTTPError("https://example.invalid/token-in-url", code,
                              "secret HTTP message", {"Authorization": "secret-header"}, None)
            with self.subTest(code=code), self.assertRaises(GateDenied) as raised:
                status("test-token", opener=Mock(side_effect=error))
            self.assertEqual(str(raised.exception), "GHCR_PREFLIGHT_ERROR=" + classification)
            for secret in ("secret", "token-in-url", "example.invalid", "Authorization"):
                self.assertNotIn(secret, str(raised.exception))

    def test_non_integer_or_out_of_range_http_codes_fail_closed_without_echo(self):
        class UnsafeCode:
            def __str__(self):
                raise AssertionError("Untrusted code must not be formatted")

        for code in (99, 600, -1, 0, None, "403", "secret-header",
                     403.0, True, False, UnsafeCode()):
            error = HTTPError("https://example.invalid/token-path", code,
                              "secret message", {"Authorization": "secret-header"}, None)
            with self.subTest(code_type=type(code).__name__), self.assertRaises(GateDenied) as raised:
                status("secret-test-token", opener=Mock(side_effect=error))
            self.assertEqual(str(raised.exception), "GHCR_PREFLIGHT_ERROR=HTTP_OTHER")
            with self.assertRaises(GateDenied):
                check("bootstrap", "before", "HTTP_OTHER")

    def test_network_error_types_are_safe_and_fail_closed(self):
        scenarios = (
            (URLError(socket.gaierror(-2, "secret-dns-address")), "DNS_ERROR"),
            (URLError(ssl.SSLCertVerificationError("secret-cert-path")), "TLS_ERROR"),
            (URLError(TimeoutError("secret-timeout-url")), "TIMEOUT"),
            (URLError("secret-network-details"), "NETWORK_ERROR"),
            (TimeoutError("secret-direct-timeout"), "TIMEOUT"),
            (ConnectionError("secret-endpoint"), "NETWORK_ERROR"),
        )
        for cause, classification in scenarios:
            with self.subTest(kind=classification), self.assertRaises(GateDenied) as raised:
                status("test-token", opener=Mock(side_effect=cause))
            self.assertEqual(str(raised.exception), "GHCR_PREFLIGHT_ERROR=" + classification)
            self.assertNotIn("secret", str(raised.exception))

    def test_diagnostics_cannot_grant_bootstrap_on_http_404(self):
        error = HTTPError("https://example.invalid", 404, "not found", None, None)
        with self.assertRaises(GateDenied) as raised:
            status("test-token", opener=Mock(side_effect=error))
        self.assertEqual(str(raised.exception), "GHCR_PREFLIGHT_ERROR=HTTP_404")
        with self.assertRaises(GateDenied):
            check("bootstrap", "before", "GHCR_PREFLIGHT_ERROR=HTTP_404")

    def test_invalid_json_and_oversize_denied(self):
        for raw in (b"{bad", b" " * (MAX_RESPONSE + 1)):
            with self.subTest(size=len(raw)), self.assertRaises(GateDenied):
                status("test-token", opener=Mock(return_value=MockResponse(raw)))

    def test_strict_bootstrap_publish_pre_and_post(self):
        for mode, stage, observed in (
            ("bootstrap", "before", "absent"), ("bootstrap", "after", "private"),
            ("publish", "before", "private"), ("publish", "after", "private"),
        ):
            check(mode, stage, observed)
        for mode, stage, observed in (
            ("bootstrap", "before", "private"), ("bootstrap", "after", "absent"),
            ("publish", "before", "absent"), ("publish", "after", "public"),
        ):
            with self.subTest(mode=mode, stage=stage), self.assertRaises(GateDenied):
                check(mode, stage, observed)

    def test_publisher_remains_manual_and_permission_scoped(self):
        wf = (ROOT / ".github/workflows/ghcr-readonly-private-publish.yml").read_text()
        triggers = wf.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertIn("workflow_dispatch:", triggers)
        for forbidden in ("  push:", "  pull_request:", "  schedule:", "  workflow_run:"):
            self.assertNotIn(forbidden, triggers)
        self.assertIn("packages: read", wf)
        self.assertIn("packages: write", wf)
        self.assertIn("inputs.source_sha == github.sha", wf)
        self.assertIn("Repeat private package gate before GHCR login", wf)
        self.assertIn("Verify PRIVATE and OCI digest", wf)
        self.assertNotIn("unraid-docker-authority:sha-", wf)


    def test_manual_token_preflight_is_strictly_read_only(self):
        wf = (ROOT / ".github/workflows/ghcr-readonly-token-preflight.yml").read_text()
        self.assertIn("\non:\n  workflow_dispatch:", wf)
        triggers = wf.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertIn("source_sha:", triggers)
        for forbidden in ("  push:", "  pull_request:", "  schedule:", "  workflow_run:"):
            self.assertNotIn(forbidden, triggers)
        self.assertIn("permissions: {}", wf)
        self.assertEqual(wf.count("packages: read"), 1)
        self.assertEqual(wf.count("contents: read"), 1)
        self.assertNotIn("packages: write", wf)
        self.assertNotIn("id-token: write", wf)
        self.assertIn("inputs.source_sha == github.sha", wf)
        self.assertIn("github.ref == 'refs/heads/main'", wf)
        self.assertIn("github.repository == 'fab242/MCP'", wf)
        self.assertIn("persist-credentials: false", wf)
        self.assertIn("actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683", wf)

    def test_manual_challenge_run_uses_only_repo_view_challenge(self):
        # Handoff v2 phase 1: the list endpoint is not enabled for GitHub App
        # tokens (CI HTTP 400); the workflow uses the single-package repo view.
        wf = (ROOT / ".github/workflows/ghcr-readonly-token-preflight.yml").read_text()
        self.assertIn('python3 -m tools.ghcr_gate_v2 challenge --mode "${MODE}"', wf)
        self.assertEqual(wf.count("tools.ghcr_gate_v2"), 1)
        self.assertIn('test "$(git rev-parse HEAD)" = "${WORKFLOW_SHA}"', wf)
        self.assertIn('test "${SOURCE_SHA}" = "${WORKFLOW_SHA}"', wf)
        self.assertIn("MODE: ${{ inputs.mode }}", wf)
        triggers = wf.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertIn("mode:", triggers)
        self.assertIn("type: choice", triggers)
        # Inputs reach the shell only through env, never via direct expansion.
        run_block = wf.split("run: |", 1)[1]
        self.assertNotIn("${{", run_block)
        for forbidden in (
            "check_readonly_ghcr_package", "/users/fab242/packages?",
            "docker/login-action@", "docker/build-push-action@", "docker build",
            "docker push", "gh api", "curl ", "upload-artifact@",
            "secrets.", "write-all", "packages: write", "actions: read",
            "actions: write", "id-token", "environment:", "pip install",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, wf)


if __name__ == "__main__":
    unittest.main()
