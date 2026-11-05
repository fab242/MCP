"""Genuine Ed25519 approval verification tests; no production approval/key is created.

Test keys are ephemeral and never persisted or allowed by the production CLI.
"""
import base64
import copy
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools import pilot_verify_approval as approval
from tools.pilot_prepare_manifest import PilotError, load_draft

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "private-pilot"
COMMIT = "a" * 40
TAG = "v0.0.1"
DRAFT_ID = 41
ASSET_ID = 99


def b64(value):
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


class ExternalApprovalTests(unittest.TestCase):
    def setUp(self):
        self.priv = Ed25519PrivateKey.generate()  # memory-only test identity
        self.pub = self.priv.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        self.pin = hashlib.sha256(self.pub).hexdigest()
        self.payload = (FIXTURES / "pilot-card.js").read_bytes()
        self.draft = load_draft((FIXTURES / "release-draft.json").read_bytes())
        self.tag_ref = {
            "ref": "refs/tags/v0.0.1",
            "object": {"type": "commit", "sha": COMMIT}
        }
        self.now = 1_800_000_000
        self.fields = {
            "schema_version": 1,
            "purpose": approval.PURPOSE,
            "repository": "fab242/MCP",
            "workflow": ".github/workflows/private-sigstore-pilot.yml",
            "event": "workflow_dispatch",
            "ref": "refs/tags/v0.0.1",
            "source_commit": COMMIT,
            "draft_release_id": DRAFT_ID,
            "asset_id": ASSET_ID,
            "artifact_sha256": "sha256:" + hashlib.sha256(self.payload).hexdigest(),
            "public_log_consent": True,
            "issued_at": self.now - 100,
            "expires_at": self.now + 500,
            "nonce": "f" * 32,
        }

    def make_proof(self, changes=None, raw=None, key=None):
        obj = copy.deepcopy(self.fields)
        if changes:
            obj.update(changes)
        data = raw if raw is not None else json.dumps(
            obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True
        ).encode()
        signing_key = key or self.priv
        return b64(data), b64(signing_key.sign(approval.DOMAIN + data)), b64(self.pub)

    def check(self, proof=None, *, no_pin=False, **changes):
        if proof is None:
            proof = self.make_proof()
        pin = None if no_pin else self.pin
        with patch.object(approval, "TRUSTED_APPROVER_ED25519_PUBLIC_KEY_SHA256", pin):
            return approval.verify_approval(
                *proof, draft=changes.pop("draft", self.draft),
                artifact=changes.pop("artifact", self.payload),
                tag_ref=changes.pop("tag_ref", self.tag_ref),
                tag=changes.pop("tag", TAG), commit=changes.pop("commit", COMMIT),
                release_id=changes.pop("release_id", DRAFT_ID),
                asset_id=changes.pop("asset_id", ASSET_ID),
                now=changes.pop("now", self.now),
            )

    def test_01_pinned_trust_anchor_still_denies_missing_or_invalid_pin(self):
        self.assertEqual(
            "cfd978f03831869739119286ea3243db271683d99420850b5a4284c0915028cd",
            approval.TRUSTED_APPROVER_ED25519_PUBLIC_KEY_SHA256,
        )
        for invalid_pin in (None, "", "0" * 63):
            with self.subTest(pin=invalid_pin):
                with patch.object(approval, "TRUSTED_APPROVER_ED25519_PUBLIC_KEY_SHA256", invalid_pin):
                    with self.assertRaisesRegex(PilotError, "No independent approval"):
                        approval.verify_approval(
                            *self.make_proof(), draft=self.draft, artifact=self.payload,
                            tag_ref=self.tag_ref, tag=TAG, commit=COMMIT,
                            release_id=DRAFT_ID, asset_id=ASSET_ID, now=self.now,
                        )

    def test_02_correct_external_ed25519_signature_accepted_with_test_only_pin(self):
        doc = self.check()
        self.assertEqual(COMMIT, doc["source_commit"])
        self.assertTrue(doc["public_log_consent"])

    def test_03_untrusted_key_rejected_even_with_valid_signature(self):
        other = Ed25519PrivateKey.generate()
        with self.assertRaises(PilotError):
            self.check(self.make_proof(key=other))

    def test_04_wrong_pinned_public_key_rejected(self):
        with patch.object(approval, "TRUSTED_APPROVER_ED25519_PUBLIC_KEY_SHA256", "0" * 64):
            with self.assertRaises(PilotError):
                approval.verify_approval(
                    *self.make_proof(), draft=self.draft, artifact=self.payload,
                    tag_ref=self.tag_ref, tag=TAG, commit=COMMIT,
                    release_id=DRAFT_ID, asset_id=ASSET_ID, now=self.now
                )

    def test_05_tampered_payload_rejected_cryptographically(self):
        original = self.make_proof()
        different = self.make_proof({"nonce": "0" * 32})
        with self.assertRaises(PilotError):
            self.check((different[0], original[1], original[2]))

    def test_06_modified_signature_rejected(self):
        payload, sig, pub = self.make_proof()
        changed = bytearray(approval._decode(sig, limit=64))
        changed[0] ^= 1
        with self.assertRaises(PilotError):
            self.check((payload, b64(changed), pub))

    def test_07_public_log_consent_missing_or_false_rejected(self):
        for flag in (False, None, "true"):
            with self.subTest(flag=flag), self.assertRaises(PilotError):
                self.check(self.make_proof({"public_log_consent": flag}))

    def test_08_cross_repository_workflow_or_trigger_rejected(self):
        for key, value in [
            ("repository", "fab242/other"),
            ("workflow", ".github/workflows/changed.yml"),
            ("event", "push"),
            ("ref", "refs/heads/main"),
            ("purpose", "release-publish"),
        ]:
            with self.subTest(key=key), self.assertRaises(PilotError):
                self.check(self.make_proof({key: value}))

    def test_09_commit_release_asset_and_digest_bound(self):
        for key, value in [
            ("source_commit", "b" * 40),
            ("draft_release_id", 42),
            ("asset_id", 101),
            ("artifact_sha256", "sha256:" + "0" * 64),
            ("asset_id", True),
        ]:
            with self.subTest(key=key), self.assertRaises(PilotError):
                self.check(self.make_proof({key: value}))

    def test_10_expiration_and_long_lived_approval_rejected(self):
        for key, value in [
            ("expires_at", self.now),
            ("issued_at", self.now + 120),
            ("expires_at", self.now + 901),
            ("issued_at", True),
            ("expires_at", "later"),
            ("issued_at", self.now - 901),
        ]:
            with self.subTest(key=key), self.assertRaises(PilotError):
                self.check(self.make_proof({key: value}))

    def test_11_change_in_GitHub_draft_or_actual_asset_fails(self):
        modified = copy.deepcopy(self.draft)
        modified["assets"][0]["id"] = 100
        with self.assertRaises(PilotError):
            self.check(draft=modified)
        with self.assertRaises(PilotError):
            self.check(artifact=self.payload + b"x")

    def test_12_tag_api_ref_changed_or_annotated_fails(self):
        for typ, sha in [("commit", "b" * 40), ("tag", COMMIT)]:
            snapshot = {"ref": "refs/tags/v0.0.1", "object": {"type": typ, "sha": sha}}
            with self.subTest(typ=typ), self.assertRaises(PilotError):
                self.check(tag_ref=snapshot)
        with self.assertRaises(PilotError):
            self.check(tag_ref={})

    def test_13_wrong_runtime_commit_or_ref_fails(self):
        for kwargs in ({"commit": "b" * 40}, {"tag": "v0.0.2"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(PilotError):
                self.check(**kwargs)

    def test_14_reject_uncanonical_json_and_extra_keys(self):
        for data in (
            json.dumps(self.fields, indent=2).encode(),
            json.dumps({**self.fields, "extra": 1}, sort_keys=True, separators=(",", ":")).encode(),
            json.dumps({"schema_version": 1, "schema_version_2": 1}).encode()
        ):
            with self.subTest(data=data[:45]), self.assertRaises(PilotError):
                self.check(self.make_proof(raw=data))

    def test_15_reject_duplicate_json_fields_even_when_signed(self):
        original = json.dumps(self.fields, sort_keys=True, separators=(",", ":")).encode()
        repeated = original[:-1] + b',"nonce":"f"' + b"}"
        with self.assertRaises(PilotError):
            self.check(self.make_proof(raw=repeated))

    def test_16_reject_noncanonical_base64_and_oversize(self):
        p, s, k = self.make_proof()
        for proof in ((p + "=", s, k), (p, s + "=", k),
                      ("!" + p, s, k), (p, s, k + "!"), ("a" * 9000, s, k)):
            with self.subTest(kind=proof[0][:8]), self.assertRaises(PilotError):
                self.check(proof)

    def test_17_invalid_nonce_or_schema_version(self):
        for changes in ({"nonce":"x"}, {"schema_version":True}, {"schema_version":2}):
            with self.subTest(changes=changes), self.assertRaises(PilotError):
                self.check(self.make_proof(changes))

    def test_18_no_production_pin_from_environment_variables(self):
        with patch.dict(os.environ, {
            "PILOT_APPROVAL_TRUST_FINGERPRINT": self.pin,
            "PILOT_APPROVAL_PUBLIC_KEY_B64": b64(self.pub),
        }):
            with self.assertRaises(PilotError):
                self.check(no_pin=True)

    def test_19_cli_is_default_closed_with_real_files_and_test_proof(self):
        from tools.pilot_verify_approval import main
        with tempfile.TemporaryDirectory() as root:
            release = Path(root) / "release.json"
            tag = Path(root) / "tag.json"
            release.write_text(json.dumps(self.draft))
            tag.write_text(json.dumps(self.tag_ref))
            p,s,k = self.make_proof()
            with patch.dict(os.environ,{
                "PILOT_APPROVAL_PAYLOAD_B64": p,
                "PILOT_APPROVAL_SIGNATURE_B64": s,
                "PILOT_APPROVAL_PUBLIC_KEY_B64": k,
            }):
                result = main([
                    "--release-json",str(release), "--tag-ref-json",str(tag),
                    "--artifact",str(FIXTURES/"pilot-card.js"),
                    "--release-id","41", "--asset-id","99",
                    "--tag","v0.0.1","--commit",COMMIT
                ])
            self.assertEqual(1,result)

    def test_20_not_a_stateful_single_use_proof(self):
        # Cryptographic verification alone cannot prevent replay during TTL;
        # real operation still needs GitHub tag protection + separate approval.
        self.assertEqual(self.check()["nonce"], self.check()["nonce"])


if __name__ == "__main__":
    unittest.main()
