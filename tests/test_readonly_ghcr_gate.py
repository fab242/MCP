"""Offline package preflight: failures never attempt publication."""
import unittest
from urllib.error import HTTPError
from unittest.mock import Mock

from tools.check_readonly_ghcr_package import GateDenied, approval, check, status, NAME

PIN = "a" * 40


class MockResponse:
    status = 200
    def __init__(self, payload):
        import json
        self.payload = json.dumps(payload).encode()
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def read(self, n): return self.payload[:n]


class ReadonlyPackageGateTests(unittest.TestCase):
    def test_approved_exact_source_and_confirmation(self):
        approval(PIN, PIN, "bootstrap", "AUTHORIZE_FIRST_PRIVATE_READONLY_GHCR_" + PIN)
        approval(PIN, PIN, "publish", "AUTHORIZE_PRIVATE_READONLY_GHCR_" + PIN)
        for args in [
            (PIN, PIN, "bootstrap", ""), (PIN, "b"*40, "bootstrap", "AUTHORIZE_FIRST_PRIVATE_READONLY_GHCR_" + PIN),
            ("bad", PIN, "publish", "AUTHORIZE_PRIVATE_READONLY_GHCR_" + PIN),
            (PIN, PIN, "publish", "AUTHORIZE_FIRST_PRIVATE_READONLY_GHCR_" + PIN)]:
            with self.subTest(args=args), self.assertRaises(GateDenied):
                approval(*args)

    def test_package_identity_and_private_visibility(self):
        op = Mock()
        op.return_value = MockResponse({"name": NAME, "package_type": "container", "visibility": "private"})
        self.assertEqual(status("test-token", opener=op), "private")
        op.return_value = MockResponse({"name": NAME, "package_type": "container", "visibility": "public"})
        with self.assertRaises(GateDenied): status("test-token", opener=op)
        op.return_value = MockResponse({"name": "wrong", "package_type": "container", "visibility": "private"})
        with self.assertRaises(GateDenied): status("test-token", opener=op)

    def test_no_or_denied_permission_fails(self):
        with self.assertRaises(GateDenied): status("")
        for http_code in (401, 403, 429, 500):
            op = Mock(side_effect=HTTPError("https://example.invalid", http_code, "denied", None, None))
            with self.subTest(http_code=http_code), self.assertRaises(GateDenied):
                status("test-token", opener=op)

    def test_strict_bootstrap_publish_pre_and_post(self):
        check("bootstrap", "before", "absent")
        check("bootstrap", "after", "private")
        check("publish", "before", "private")
        check("publish", "after", "private")
        for mode, stage, observed in [
            ("bootstrap", "before", "private"), ("bootstrap", "after", "absent"),
            ("publish", "before", "absent"), ("publish", "after", "public")]:
            with self.subTest(mode=mode, stage=stage), self.assertRaises(GateDenied):
                check(mode, stage, observed)


if __name__ == "__main__":
    unittest.main()
