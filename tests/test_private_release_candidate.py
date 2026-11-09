"""Synthetic P1 candidates only: no real signing, GitHub, GHCR, HA or Unraid."""
import copy
import hashlib
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tools.private_release_candidate import (
    CandidatePolicy, CandidateRejected, project_candidate,
)
from bridge.github_releases import ReleaseError, ReleaseService
from bridge.signatures import SignatureError

SHA = "a" * 40
REPO = "fab242/spotify-flex-flow-card"
IMAGE = "ghcr.io/fab242/unraid-readonly-mcp"
PAYLOAD = b"synthetic JavaScript fixture, not installable"
HA_DIGEST = "sha256:" + hashlib.sha256(PAYLOAD).hexdigest()
OCI_DIGEST = "sha256:" + "b" * 64


def policy_ha(**overrides):
    values = dict(project_id="spotify-flex-flow-card", repository=REPO,
                  source_commit=SHA, version="1.2.3", target="ha_card",
                  digest=HA_DIGEST, artifact_name="synthetic-card.js")
    values.update(overrides)
    return CandidatePolicy(**values)


def policy_oci(**overrides):
    values = dict(project_id="unraid-readonly", repository="fab242/MCP",
                  source_commit=SHA, version="1.2.3", target="unraid_container",
                  digest=OCI_DIGEST, artifact_name=IMAGE)
    values.update(overrides)
    return CandidatePolicy(**values)


def ha_manifest():
    return dict(schema_version=1, project_id="spotify-flex-flow-card",
                source_repository=REPO, source_commit=SHA, version="1.2.3",
                target="ha_card",
                artifact=dict(type="release_asset", asset_id=31,
                              filename="synthetic-card.js", digest=HA_DIGEST),
                signature=dict(type="sigstore_bundle", artifact="manifest.sigstore.json"),
                compatibility=dict(min_ha_version="2026.10.0"),
                activation=dict(restart_required=False, reload_required=True),
                rollback=dict(supported=True, requires_backup=False,
                              previous_version="1.2.2"))


def oci_manifest():
    value = ha_manifest()
    value.update(project_id="unraid-readonly", source_repository="fab242/MCP",
                 target="unraid_container", artifact=dict(type="oci_image",
                    image=IMAGE, digest=OCI_DIGEST),
                 compatibility=dict(min_unraid_version="7.3.4"))
    return value


class TestPolicyAndProjection(unittest.TestCase):
    def test_ha_positive_exact_bound_candidate(self):
        result = project_candidate(ha_manifest(), policy_ha())
        self.assertEqual("spotify-flex-flow-card", result["project_id"])
        self.assertEqual(31, result["artifact"]["asset_id"])
        self.assertEqual(HA_DIGEST, result["artifact"]["digest"])
        self.assertFalse(result["deployment_authorized"])
        self.assertIn("installation_approval", result["pending_checks"])
        self.assertNotIn("token", str(result))

    def test_oci_positive_but_registry_platform_unverified(self):
        result = project_candidate(oci_manifest(), policy_oci())
        self.assertEqual(IMAGE, result["artifact"]["image"])
        self.assertEqual(OCI_DIGEST, result["artifact"]["digest"])
        self.assertIn("registry_digest", result["pending_checks"])
        self.assertIn("image_platform", result["pending_checks"])
        self.assertFalse(result["deployment_authorized"])

    def test_ha_app_and_integration_target_are_supported(self):
        for target in ("ha_app", "ha_integration"):
            with self.subTest(target=target):
                manifest = ha_manifest()
                manifest["target"] = target
                self.assertEqual(target, project_candidate(manifest,
                    policy_ha(target=target))["target"])

    def test_wrong_manifest_identities_and_policy_bindings(self):
        values = {"schema_version": 2, "project_id": "other",
                  "source_repository": "fab242/other", "source_commit": "b"*40,
                  "version": "1.2.4", "target": "ha_integration"}
        for key, value in values.items():
            with self.subTest(key=key):
                item = ha_manifest()
                item[key] = value
                with self.assertRaises(CandidateRejected):
                    project_candidate(item, policy_ha())

    def test_extra_or_missing_manifest_field_denied(self):
        for remove in (False, True):
            item = ha_manifest()
            if remove:
                del item["signature"]
            else:
                item["install_now"] = True
            with self.assertRaises(CandidateRejected):
                project_candidate(item, policy_ha())

    def test_ha_asset_id_name_and_digest_denied(self):
        changes = [("asset_id", 0), ("asset_id", True), ("asset_id", "31"),
                   ("filename", "other.js"), ("digest", "sha256:"+"c"*64),
                   ("type", "oci_image")]
        for key, value in changes:
            with self.subTest(key=key,value=value):
                item = ha_manifest()
                item["artifact"][key] = value
                with self.assertRaises(CandidateRejected):
                    project_candidate(item, policy_ha())

    def test_extra_ha_asset_field_denied(self):
        item = ha_manifest()
        item["artifact"]["install"] = True
        with self.assertRaises(CandidateRejected):
            project_candidate(item, policy_ha())

    def test_oci_image_name_digest_and_type_denied(self):
        for key, value in (("image", "ghcr.io/fab242/other"),
                           ("image", IMAGE+":latest"),
                           ("digest", "sha256:"+"c"*64),
                           ("type", "release_asset")):
            with self.subTest(key=key):
                item = oci_manifest()
                item["artifact"][key] = value
                with self.assertRaises(CandidateRejected):
                    project_candidate(item, policy_oci())

    def test_fake_signature_metadata_denied(self):
        for variant in (None, {}, {"type":"none", "artifact":"manifest.sigstore.json"},
                        {"type":"sigstore_bundle", "artifact":"../wrong"}):
            item = ha_manifest()
            item["signature"] = variant
            with self.assertRaises(CandidateRejected):
                project_candidate(item, policy_ha())

    def test_compatibility_and_flags_fail_closed(self):
        variants = [dict(min_unraid_version="7.3.4"), {},
                    dict(min_ha_version="unknown"),
                    dict(min_ha_version="2026.10.0", arbitrary=True)]
        for compat in variants:
            item = ha_manifest()
            item["compatibility"] = compat
            with self.assertRaises(CandidateRejected):
                project_candidate(item, policy_ha())
        item = ha_manifest()
        item["activation"]["reload_required"] = 1
        with self.assertRaises(CandidateRejected):
            project_candidate(item, policy_ha())
        item = ha_manifest()
        item["rollback"]["previous_version"] = "1.2.3-rc1"
        with self.assertRaises(CandidateRejected):
            project_candidate(item, policy_ha())

    def test_policy_refuses_wildcards_tags_paths_and_invalid_types(self):
        invalid = [dict(project_id="*"), dict(repository="*/*"),
                   dict(source_commit="b"*39), dict(source_commit="A"*40),
                   dict(version="latest"), dict(version="1.2.3-beta"),
                   dict(target="docker_write"), dict(digest="sha256:latest"),
                   dict(digest=True), dict(artifact_name="../card.js"),
                   dict(artifact_name="ghcr.io/private/x")]
        for kw in invalid:
            with self.subTest(kw=kw):
                with self.assertRaises(CandidateRejected):
                    policy_ha(**kw)
        with self.assertRaises(CandidateRejected):
            policy_oci(artifact_name=IMAGE+":latest")

    def test_untrusted_dict_cannot_act_as_policy(self):
        with self.assertRaises(CandidateRejected):
            project_candidate(ha_manifest(), vars(SimpleNamespace(**{
                "project_id":"spotify-flex-flow-card"})))

    def test_pure_helper_never_fetches_credential_or_registry(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("network")):
            project_candidate(ha_manifest(), policy_ha())
            project_candidate(oci_manifest(), policy_oci())


class TestVerifiedBridgeEntryPoint(unittest.TestCase):
    def setUp(self):
        self.github = Mock()
        self.verifier = Mock()
        self.release = dict(tag_name="v1.2.3", draft=False, prerelease=False,
                            assets=[dict(name="release-manifest.json", id=11),
                                    dict(name="manifest.sigstore.json", id=12),
                                    dict(name="synthetic-card.js", id=31)])
        self.document = ha_manifest()
        self.github.get_json.side_effect = self.lookup
        self.github.asset.side_effect = self.asset
        self.settings = SimpleNamespace(projects={
            "spotify-flex-flow-card": SimpleNamespace(repository=REPO,
                workflow=".github/workflows/release.yml", event="push",
                max_asset_bytes=1024),
            "unraid-readonly": SimpleNamespace(repository="fab242/MCP",
                workflow=".github/workflows/release.yml", event="push",
                max_asset_bytes=1024)})
        self.service = ReleaseService(self.settings, self.github, self.verifier, Mock())

    def lookup(self, repo, path):
        if "/releases?" in path:
            return [self.release]
        if "/git/ref/tags/" in path:
            return {"object": {"type": "commit", "sha": SHA}}
        raise AssertionError("unexpected GitHub endpoint: "+path)

    def asset(self, repo, asset_id, limit):
        if asset_id == 11:
            return json.dumps(self.document, sort_keys=True).encode()
        if asset_id == 12:
            return b"fake-offline-bundle"
        if asset_id == 31:
            return PAYLOAD
        raise AssertionError("unexpected asset id")

    def resolve(self, policy=None):
        # The real parse_manifest is exercised in the full repository CI.
        # These tests isolate the same control flow with synthetic objects and
        # a mocked signature verifier; no positive cryptographic claim.
        with patch("bridge.github_releases.parse_manifest", return_value=self.document), \
             patch("bridge.github_releases.candidate_bundle_name", return_value="manifest.sigstore.json"):
            return self.service.resolve_candidate(self.document["project_id"],
                self.document["version"], policy=policy or policy_ha())

    def test_ha_calls_existing_signer_on_original_bytes_then_checks_asset(self):
        candidate = self.resolve()
        self.assertFalse(candidate["deployment_authorized"])
        self.verifier.verify.assert_called_once()
        original = self.verifier.verify.call_args.args[0]
        self.assertEqual(json.dumps(self.document, sort_keys=True).encode(), original)
        self.assertEqual(SHA, self.verifier.verify.call_args.kwargs["source_commit"])
        self.assertEqual(".github/workflows/release.yml", self.verifier.verify.call_args.kwargs["policy"].workflow)
        self.assertEqual(2, len([x for x in self.github.asset.call_args_list if x.args[1] == 31]) + 1)

    def test_oci_signed_metadata_does_not_contact_registry(self):
        self.document = oci_manifest()
        self.release["assets"] = self.release["assets"][:2]
        candidate = self.resolve(policy_oci())
        self.assertEqual("oci_image", candidate["artifact"]["type"])
        self.verifier.verify.assert_called_once()
        self.assertNotIn("asset_id", candidate["artifact"])
        self.assertEqual({11, 12}, {x.args[1] for x in self.github.asset.call_args_list})

    def test_refuse_unsigned_even_with_matching_policy(self):
        self.verifier.verify.side_effect = SignatureError("synthetic bad signer")
        with self.assertRaises(ReleaseError):
            self.resolve()

    def test_refuse_wrong_tag_commit(self):
        self.github.get_json.side_effect = lambda repo, path: (
            [self.release] if "/releases?" in path else
            {"object": {"type": "commit", "sha": "b"*40}})
        with self.assertRaises(ReleaseError):
            self.resolve()
        self.verifier.verify.assert_not_called()

    def test_refuse_bad_ha_payload_digest(self):
        old = self.github.asset.side_effect
        self.github.asset.side_effect = lambda repo, asset_id, limit: (
            b"bad content" if asset_id == 31 else old(repo, asset_id, limit))
        with self.assertRaises(ReleaseError):
            self.resolve()

    def test_refuse_asset_id_mismatch(self):
        self.release["assets"][2]["id"] = 42
        with self.assertRaises(ReleaseError):
            self.resolve()

    def test_refuse_duplicate_release_version(self):
        self.github.get_json.side_effect = lambda repo, path: (
            [self.release, self.release] if "/releases?" in path else
            {"object": {"type": "commit", "sha": SHA}})
        with self.assertRaises(ReleaseError):
            self.resolve()

    def test_refuse_draft_prerelease(self):
        for k in ("draft", "prerelease"):
            self.release[k] = True
            with self.assertRaises(ReleaseError):
                self.resolve()
            self.release[k] = False

    def test_refuse_other_repo_and_project_or_dict_policy_before_fetch(self):
        with self.assertRaises(ReleaseError):
            self.service.resolve_candidate("spotify-flex-flow-card", "1.2.3",
                                           policy=policy_ha(repository="fab242/other"))
        with self.assertRaises(ReleaseError):
            self.service.resolve_candidate("spotify-flex-flow-card", "1.2.3",
                                           policy=dict(project_id="spotify-flex-flow-card"))
        self.github.get_json.assert_not_called()

    def test_refuse_mismatched_version_and_digest_after_verification(self):
        with self.assertRaises(ReleaseError):
            self.resolve(policy_ha(digest="sha256:"+"c"*64))
        with self.assertRaises(ReleaseError):
            self.service.resolve_candidate("spotify-flex-flow-card", "1.2.4",
                                           policy=policy_ha())

    def test_missing_release_and_unknown_project(self):
        self.github.get_json.side_effect = lambda repo, path: []
        with self.assertRaises(ReleaseError):
            self.resolve()
        with self.assertRaises(ReleaseError):
            self.service.resolve_candidate("unknown", "1.2.3", policy=policy_ha())


if __name__ == "__main__":
    unittest.main()
