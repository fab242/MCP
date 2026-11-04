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
        self.assertEqual(2,len(uses))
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
