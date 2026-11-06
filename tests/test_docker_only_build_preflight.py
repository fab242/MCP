"""Strictly offline build-lock and digest-syntax contract tests."""
import tempfile
import unittest
from pathlib import Path
from tools.check_docker_only_build import (
    PreflightError, validate_lock, validate_image_syntax)

LOCK = Path(__file__).resolve().parents[1] / 'deploy/unraid-mcp/requirements.docker-only.lock'

class DockerBuildPreflightTests(unittest.TestCase):
    def test_actual_committed_runtime_lock_has_28_hashed_wheels(self):
        self.assertEqual(validate_lock(LOCK), 28)

    def test_lock_rejects_missing_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'lock'
            path.write_text('mcp==2.0.0\n')
            with self.assertRaises(PreflightError):
                validate_lock(path)

    def test_lock_rejects_wrong_wheel_filename(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'lock'
            path.write_text('mcp==2.0.0 --hash=sha256:' + 'a'*64 + ' # other-2.0.0-py3-none-any.whl\n')
            with self.assertRaises(PreflightError):
                validate_lock(path)

    def test_full_digest_syntax_is_required(self):
        for kind, value in (
            ('tunnel', 'ghcr.io/openai/tunnel-client:latest'),
            ('tunnel', 'ghcr.io/openai/tunnel-client@sha256:REPLACE'),
            ('docker_only_mcp', 'ghcr.io/fab242/unraid-docker-only:latest'),
            ('python_base', 'python:3.12-slim'),
        ):
            with self.subTest(kind=kind), self.assertRaises(PreflightError):
                validate_image_syntax(value, kind)

    def test_digest_syntax_does_not_claim_registry_verification(self):
        # Test-only arbitrary hex values; never usable as verified registry data.
        validate_image_syntax('python:3.12-slim@sha256:' + 'a'*64, 'python_base')
        validate_image_syntax('ghcr.io/openai/tunnel-client@sha256:' + 'b'*64, 'tunnel')

if __name__ == '__main__':
    unittest.main()
