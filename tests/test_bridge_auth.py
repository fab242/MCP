import hashlib
import tempfile
import unittest
from pathlib import Path
from bridge.auth import ClientAuthorizer
from bridge.settings import ConfigurationError, protected_file


class TestClientAuth(unittest.TestCase):
    def setUp(self):
        self.token = "client-token-with-at-least-20-chars"
        self.auth = ClientAuthorizer([{"sha256": hashlib.sha256(self.token.encode()).hexdigest(), "projects": ["spotify-flex-flow-card"]}])

    def test_matching_authorization(self):
        self.assertTrue(self.auth.allowed("Bearer " + self.token, "spotify-flex-flow-card"))

    def test_unknown_token_rejected(self):
        self.assertFalse(self.auth.allowed("Bearer " + self.token + "x", "spotify-flex-flow-card"))

    def test_cross_project_rejected(self):
        self.assertFalse(self.auth.allowed("Bearer " + self.token, "haushaltsplan-dashboard"))

    def test_no_bearer_rejected(self):
        for header in (None, "", "Basic abc", "Bearer short", "Bearer " + self.token + "\n"):
            with self.subTest(header=header):
                self.assertFalse(self.auth.allowed(header, "spotify-flex-flow-card"))

    def test_invalid_digest_rejected(self):
        with self.assertRaises(ConfigurationError):
            ClientAuthorizer([{"sha256": "invalid", "projects": ["spotify-flex-flow-card"]}])

    def test_protected_secrets_require_owner_only(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"clients.json"
            path.write_bytes(b"[]")
            path.chmod(0o644)
            with self.assertRaises(ConfigurationError):
                protected_file(path)
            path.chmod(0o600)
            self.assertEqual(b"[]", protected_file(path))
