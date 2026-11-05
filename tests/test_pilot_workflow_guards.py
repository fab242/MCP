"""Static defense-in-depth guards; the signing workflow is never dispatched by CI."""
import re
import tempfile
import unittest
from pathlib import Path

from bridge.settings import ConfigurationError, load_settings

ROOT=Path(__file__).resolve().parents[1]
WORKFLOW=ROOT/".github/workflows/private-sigstore-pilot.yml"
POLICY=ROOT/"config/private-pilot-policy.example.toml"


class PilotWorkflowGuards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text=WORKFLOW.read_text(encoding="utf-8")

    def test_dispatch_is_only_event(self):
        self.assertEqual(1,len(re.findall(r"(?m)^on:$",self.text)))
        self.assertIn("on:\n  workflow_dispatch:\n",self.text)
        triggers=self.text.split("\non:\n",1)[1].split("\npermissions:",1)[0]
        self.assertNotRegex(triggers,r"(?m)^  (?:push|pull_request|release|schedule|workflow_run):")

    def test_signed_run_requires_tag_and_public_log_ack(self):
        for fragment in (
            "github.event_name == 'workflow_dispatch'",
            "github.repository == 'fab242/MCP'",
            "github.ref_type == 'tag'",
            "github.ref == 'refs/tags/v0.0.1'",
            "inputs.public_log_ack == 'I_AUTHORIZE_PUBLIC_SIGSTORE_LOG'",
        ):
            self.assertIn(fragment,self.text)
        self.assertNotIn("default: I_AUTHORIZE_PUBLIC_SIGSTORE_LOG",self.text)

    def test_permissions_read_only_except_oidc(self):
        self.assertRegex(self.text,r"(?m)^permissions: \{\}$")
        self.assertRegex(self.text,r"(?m)^      contents: read$")
        self.assertRegex(self.text,r"(?m)^      id-token: write$")
        for forbidden in ("contents: write","actions: write","packages: write",
                          "gh release create","gh release upload",
                          "POST https://api.github.com"):
            self.assertNotIn(forbidden,self.text)

    def test_actions_are_pinned(self):
        uses=re.findall(r"(?m)^\s+uses:\s+([^ ]+)",self.text)
        self.assertEqual(9,len(uses))
        for action in uses:
            self.assertRegex(action,r"^[A-Za-z0-9_-]+/[A-Za-z0-9_-]+@[0-9a-f]{40}$")

    def test_github_expressions_not_escaped(self):
        self.assertNotIn(chr(92)+"$"+"{{",self.text)
        self.assertIn("$"+"{{ github.ref }}",self.text)
        self.assertIn("$"+"{{ inputs.asset_id }}",self.text)
        self.assertIn("$"+"{{ github.token }}",self.text)

    def test_github_read_no_credential_redirect(self):
        self.assertIn("persist-credentials: false",self.text)
        self.assertIn("curl --fail --silent --show-error",self.text)
        self.assertNotIn("curl -L",self.text)
        self.assertNotIn(" --location ",self.text)
        self.assertIn("https://api.github.com/repos/fab242/MCP/releases/$PILOT_DRAFT_ID",self.text)

    def test_manual_only_sign_and_verify_without_release_write(self):
        self.assertIn("python -m sigstore sign",self.text)
        self.assertIn("tools.pilot_verify_signed_bundle",self.text)
        self.assertIn("--bundle release-manifest.sigstore.json",self.text)
        self.assertIn("retention-days: 1",self.text)

    def test_example_policy_not_startable_without_secrets(self):
        with self.assertRaises(ConfigurationError): load_settings(POLICY,environ={})

    def test_event_policy_is_explicit(self):
        with tempfile.TemporaryDirectory() as d:
            key=Path(d)/"key.pem"
            clients=Path(d)/"clients.json"
            for item in (key,clients):
                item.write_text("test-only");item.chmod(0o600)
            data=load_settings(POLICY,environ={
                "BRIDGE_GITHUB_APP_PRIVATE_KEY_FILE":str(key),
                "BRIDGE_CLIENTS_FILE":str(clients)})
            self.assertEqual("workflow_dispatch",data.projects["MCP"].event)
            self.assertEqual("fab242/MCP",data.projects["MCP"].repository)

    def test_no_deployment_code(self):
        for forbidden in ("docker push","docker pull","gh release","kubectl",
                          "ssh ","sudo ","scp ","rsync "):
            self.assertNotIn(forbidden,self.text)


    def test_sign_job_requires_independent_successful_authorization(self):
        self.assertIn("  authorize:", self.text)
        self.assertIn("  sign-pilot:", self.text)
        authorization, signer = self.text.split("  sign-pilot:", 1)
        self.assertNotIn("id-token: write", authorization)
        self.assertIn("needs: authorize", signer)
        self.assertIn("needs.authorize.result == 'success'", signer)
        self.assertIn("id-token: write", signer)
        self.assertNotIn("python -m sigstore sign", authorization)

    def test_crypto_gate_rechecked_immediately_before_signing(self):
        authorization, signer = self.text.split("  sign-pilot:", 1)
        self.assertIn("tools.pilot_verify_approval", authorization)
        self.assertIn("tools.pilot_verify_approval", signer)
        self.assertEqual(3, self.text.count("tools.pilot_verify_approval"))
        self.assertLess(signer.index("Mandatory SECOND approval"),
                        signer.index("Sign original manifest bytes"))
        self.assertLess(signer.index("tools.pilot_verify_approval"),
                        signer.index("python -m sigstore sign"))
        self.assertLess(signer.index("Re-fetch draft"),
                        signer.index("Mandatory SECOND approval"))

    def test_signed_proof_inputs_are_mandatory_and_never_trusted_as_keys(self):
        for field in ("approval_payload_b64", "approval_signature_b64",
                      "approval_public_key_b64"):
            self.assertIn(field + ":", self.text)
        for env in ("PILOT_APPROVAL_PAYLOAD_B64", "PILOT_APPROVAL_SIGNATURE_B64",
                    "PILOT_APPROVAL_PUBLIC_KEY_B64"):
            self.assertEqual(3, self.text.count(env + ":"))
        self.assertIn("public_log_ack", self.text)

    def test_live_tag_is_read_twice_and_never_modified(self):
        self.assertEqual(3, self.text.count(
            "https://api.github.com/repos/fab242/MCP/git/ref/tags/v0.0.1"))
        self.assertEqual(3, self.text.count("--tag-ref-json tag-ref.json"))
        self.assertNotIn("git push", self.text)
        self.assertNotIn("git tag -", self.text)

    def test_default_denied_trust_pin_cannot_be_dispatch_override(self):
        from tools import pilot_verify_approval
        import inspect
        script = inspect.getsource(pilot_verify_approval)
        self.assertRegex(script, r'(?m)^TRUSTED_APPROVER_ED25519_PUBLIC_KEY_SHA256 = "[a-f0-9]{64}"
        self.assertNotIn("os.environ.get(\"TRUSTED_APPROVER", script)
        self.assertNotIn("argparse.ArgumentParser(description=\"Allow arbitrary trusted", script)

    def test_no_approval_dispatched_in_pull_request_ci(self):
        check = (ROOT/".github/workflows/release-contract-check.yml").read_text()
        self.assertIn("on:\n  pull_request:", check)
        self.assertNotIn("workflow_dispatch", check)
        self.assertNotIn("sigstore sign", check)

    def test_three_isolated_jobs_only_signer_has_oidc(self):
        preflight, signer_plus = self.text.split("  sign-pilot:", 1)
        signer, verifier = signer_plus.split("  verify-and-store:", 1)
        self.assertIn("  authorize:", preflight)
        self.assertIn("needs: authorize", signer)
        self.assertIn("needs: [authorize, sign-pilot]", verifier)
        self.assertEqual(1, self.text.count("id-token: write"))
        self.assertNotIn("id-token: write", preflight)
        self.assertIn("id-token: write", signer)
        self.assertNotIn("id-token: write", verifier)
        self.assertNotIn("python -m sigstore sign", preflight)
        self.assertNotIn("python -m sigstore sign", verifier)
        self.assertEqual(1, self.text.count("python -m sigstore sign"))
        self.assertEqual(1, self.text.count("tools.pilot_verify_signed_bundle"))

    def test_preparation_is_only_job_permitted_to_download_python_packages(self):
        preflight, signer_plus = self.text.split("  sign-pilot:", 1)
        signer, verifier = signer_plus.split("  verify-and-store:", 1)
        self.assertEqual(1, self.text.count("pip download"))
        self.assertIn("pip download --only-binary=:all: --require-hashes", preflight)
        self.assertNotIn("pip download", signer)
        self.assertNotIn("pip download", verifier)
        self.assertNotIn("pip install -r requirements-bridge.lock", self.text)
        self.assertEqual(3, self.text.count("pip install --no-index"))
        self.assertEqual(3, self.text.count("--require-hashes --only-binary=:all:"))
        self.assertEqual(3, self.text.count("tools.pilot_check_wheelhouse"))
        self.assertIn("cmp --silent preflight/release-manifest.json release-manifest.json", signer)
        self.assertIn("cmp --silent preflight/release-manifest.json signed-evidence/release-manifest.json", verifier)

    def test_signer_uses_only_pinned_shas_and_existing_private_artifacts(self):
        self.assertIn("actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093", self.text)
        self.assertEqual(3, self.text.count("actions/download-artifact@"))
        self.assertEqual(3, self.text.count("actions/upload-artifact@"))
        self.assertIn("mcp-pilot-preflight", self.text)
        self.assertIn("mcp-pilot-signed-unverified", self.text)
        self.assertIn("private-sigstore-pilot-review", self.text)
        self.assertIn("Verify exact wheels with STDLIB before any installation", self.text)
        signer = self.text.split("  sign-pilot:",1)[1].split("  verify-and-store:",1)[0]
        self.assertLess(signer.index("Verify exact wheels with STDLIB"),
                        signer.index("Install strictly local"))
        self.assertLess(signer.index("Mandatory SECOND approval"),
                        signer.index("Sign original manifest bytes"))

    def test_pull_request_ci_verifies_real_hashes_and_installs_offline(self):
        ci = (ROOT / ".github/workflows/release-contract-check.yml").read_text()
        self.assertIn("on:\n  pull_request:", ci)
        self.assertIn("pip download --only-binary=:all: --require-hashes", ci)
        self.assertIn("requirements-pilot-signing.lock", ci)
        self.assertIn("requirements-bridge.lock", ci)
        self.assertIn("tools.pilot_check_wheelhouse", ci)
        self.assertIn("pip install --no-index", ci)
        self.assertNotIn("workflow_dispatch", ci)
        self.assertNotIn("sigstore sign", ci)
)
        self.assertNotIn("os.environ.get(\"TRUSTED_APPROVER", script)
        self.assertNotIn("argparse.ArgumentParser(description=\"Allow arbitrary trusted", script)

    def test_no_approval_dispatched_in_pull_request_ci(self):
        check = (ROOT/".github/workflows/release-contract-check.yml").read_text()
        self.assertIn("on:\n  pull_request:", check)
        self.assertNotIn("workflow_dispatch", check)
        self.assertNotIn("sigstore sign", check)

    def test_three_isolated_jobs_only_signer_has_oidc(self):
        preflight, signer_plus = self.text.split("  sign-pilot:", 1)
        signer, verifier = signer_plus.split("  verify-and-store:", 1)
        self.assertIn("  authorize:", preflight)
        self.assertIn("needs: authorize", signer)
        self.assertIn("needs: [authorize, sign-pilot]", verifier)
        self.assertEqual(1, self.text.count("id-token: write"))
        self.assertNotIn("id-token: write", preflight)
        self.assertIn("id-token: write", signer)
        self.assertNotIn("id-token: write", verifier)
        self.assertNotIn("python -m sigstore sign", preflight)
        self.assertNotIn("python -m sigstore sign", verifier)
        self.assertEqual(1, self.text.count("python -m sigstore sign"))
        self.assertEqual(1, self.text.count("tools.pilot_verify_signed_bundle"))

    def test_preparation_is_only_job_permitted_to_download_python_packages(self):
        preflight, signer_plus = self.text.split("  sign-pilot:", 1)
        signer, verifier = signer_plus.split("  verify-and-store:", 1)
        self.assertEqual(1, self.text.count("pip download"))
        self.assertIn("pip download --only-binary=:all: --require-hashes", preflight)
        self.assertNotIn("pip download", signer)
        self.assertNotIn("pip download", verifier)
        self.assertNotIn("pip install -r requirements-bridge.lock", self.text)
        self.assertEqual(3, self.text.count("pip install --no-index"))
        self.assertEqual(3, self.text.count("--require-hashes --only-binary=:all:"))
        self.assertEqual(3, self.text.count("tools.pilot_check_wheelhouse"))
        self.assertIn("cmp --silent preflight/release-manifest.json release-manifest.json", signer)
        self.assertIn("cmp --silent preflight/release-manifest.json signed-evidence/release-manifest.json", verifier)

    def test_signer_uses_only_pinned_shas_and_existing_private_artifacts(self):
        self.assertIn("actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093", self.text)
        self.assertEqual(3, self.text.count("actions/download-artifact@"))
        self.assertEqual(3, self.text.count("actions/upload-artifact@"))
        self.assertIn("mcp-pilot-preflight", self.text)
        self.assertIn("mcp-pilot-signed-unverified", self.text)
        self.assertIn("private-sigstore-pilot-review", self.text)
        self.assertIn("Verify exact wheels with STDLIB before any installation", self.text)
        signer = self.text.split("  sign-pilot:",1)[1].split("  verify-and-store:",1)[0]
        self.assertLess(signer.index("Verify exact wheels with STDLIB"),
                        signer.index("Install strictly local"))
        self.assertLess(signer.index("Mandatory SECOND approval"),
                        signer.index("Sign original manifest bytes"))

    def test_pull_request_ci_verifies_real_hashes_and_installs_offline(self):
        ci = (ROOT / ".github/workflows/release-contract-check.yml").read_text()
        self.assertIn("on:\n  pull_request:", ci)
        self.assertIn("pip download --only-binary=:all: --require-hashes", ci)
        self.assertIn("requirements-pilot-signing.lock", ci)
        self.assertIn("requirements-bridge.lock", ci)
        self.assertIn("tools.pilot_check_wheelhouse", ci)
        self.assertIn("pip install --no-index", ci)
        self.assertNotIn("workflow_dispatch", ci)
        self.assertNotIn("sigstore sign", ci)
