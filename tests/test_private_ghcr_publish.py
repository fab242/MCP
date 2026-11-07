"""PR-safe guard tests for separately authorized PRIVATE GHCR publication.

This suite NEVER runs a workflow, calls GitHub Packages, or publishes images.
It checks the permission and trigger boundaries in the proposed manual workflow.
"""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/ghcr-private-publish.yml"
SOURCE = "8f9ac5b749a48cd0c2f4324b8da55adb2c2f69bb"
BASE = "sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df"

class PrivateGHCRContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW.read_text(encoding="utf-8")

    def test_only_manual_trigger_and_no_auto_release(self):
        self.assertRegex(self.text, r"(?m)^on:\s*\n\s+workflow_dispatch:\s*$")
        for banned in (r"(?m)^\s{2}(?:push|pull_request|release|schedule|workflow_run|repository_dispatch):",
                       r"(?m)^\s+uses:.*upload-artifact",
                       r"(?m)^\s+uses:.*create-release"):
            self.assertNotRegex(self.text, banned)

    def test_read_only_preflight_and_isolated_publish_permissions(self):
        self.assertIn("permissions: {}", self.text)
        first = self.text.index("  private_package_preflight:")
        second = self.text.index("  ghcr_publish:")
        self.assertLess(first, second)
        preflight = self.text[first:second]
        publish = self.text[second:]
        self.assertIn("packages: read", preflight)
        self.assertNotIn("packages: write", preflight)
        self.assertNotIn("docker/login-action", preflight)
        self.assertNotIn("push: true", preflight)
        self.assertIn("needs: private_package_preflight", publish)
        self.assertIn("packages: write", publish)
        self.assertIn("contents: read", publish)

    def test_exact_sha_guard_and_repository_origin(self):
        self.assertIn("github.repository == 'fab242/MCP'", self.text)
        self.assertIn("github.ref == 'refs/heads/main'", self.text)
        self.assertIn("inputs.source_sha == '" + SOURCE + "'", self.text)
        self.assertIn("AUTHORIZE_PRIVATE_GHCR_BOTH_IMAGES_" + SOURCE, self.text)
        self.assertIn("AUTHORIZE_FIRST_PRIVATE_GHCR_BOTH_IMAGES_" + SOURCE, self.text)
        self.assertIn("inputs.mode == 'bootstrap'", self.text)
        self.assertIn("inputs.mode == 'publish'", self.text)
        self.assertIn("test \"$(git -C source rev-parse HEAD)\" = '" + SOURCE + "'", self.text)

    def test_preflight_checks_both_private_packages_before_any_login(self):
        preflight = self.text[self.text.index("  private_package_preflight:"):
                              self.text.index("  ghcr_publish:")]
        self.assertIn("python3 -m tools.check_ghcr_packages", preflight)
        helper = (ROOT / "tools/check_ghcr_packages.py").read_text(encoding="utf-8")
        self.assertIn('PACKAGES = ("unraid-docker-only-mcp", "unraid-docker-authority")', helper)
        self.assertIn("--mode \"${MODE}\" --stage before", preflight)
        self.assertIn("python3 -m tools.check_ghcr_packages", preflight)
        self.assertIn("PYTHONPATH=recipe python3 -m tools.check_ghcr_packages", self.text)
        self.assertIn("--stage after", self.text)
        self.assertLess(self.text.index("private_package_preflight:"), self.text.index("docker/login-action"))

    def test_hashed_runtime_and_exact_build_context(self):
        self.assertIn(BASE, self.text)
        self.assertIn("context: ./source", self.text)
        self.assertIn("file: ./recipe/deploy/unraid-mcp/Dockerfile.ci-images", self.text)
        self.assertEqual(self.text.count("platforms: linux/amd64"), 2)
        self.assertEqual(self.text.count("push: true"), 2)
        self.assertEqual(self.text.count("sbom: true"), 2)
        self.assertEqual(self.text.count("provenance: mode=max"), 2)
        self.assertEqual(self.text.count("org.opencontainers.image.source=https://github.com/fab242/MCP"), 2)

    def test_distinct_image_destinations_and_digest_verification(self):
        self.assertIn("ghcr.io/fab242/unraid-docker-only-mcp", self.text)
        self.assertIn("ghcr.io/fab242/unraid-docker-authority", self.text)
        self.assertEqual(self.text.count("uses: docker/build-push-action@"), 2)
        self.assertIn("steps.mcp.outputs.digest", self.text)
        self.assertIn("steps.authority.outputs.digest", self.text)
        self.assertIn("docker buildx imagetools inspect --raw", self.text)
        self.assertIn("attestation-manifest", self.text)
        self.assertIn("VERIFIED_PRIVATE_GHCR_IMAGE=", self.text)

    def test_bootstrap_must_be_explicit_and_not_automatic(self):
        self.assertIn("type: choice", self.text)
        self.assertIn("          - bootstrap", self.text)
        self.assertIn("          - publish", self.text)
        self.assertIn("((inputs.mode == 'bootstrap'", self.text)
        self.assertIn("inputs.mode == 'publish'", self.text)
        self.assertNotIn("on:\\n  push:", self.text)
        self.assertIn("github.ref == 'refs/heads/main'", self.text)

    def test_no_untrusted_executable_and_no_unapproved_new_secrets(self):
        self.assertIn("persist-credentials: false", self.text)
        self.assertIn("ref: " + SOURCE, self.text)
        self.assertIn("secrets.GITHUB_TOKEN", self.text)
        self.assertNotIn("secrets.GHCR_PAT", self.text)
        self.assertNotRegex(self.text, r"(?m)^\s+run:\s*docker\s+push")
        self.assertIn("DOCKER_BUILD_RECORD_UPLOAD: \"false\"", self.text)

if __name__ == "__main__":
    unittest.main()
