"""Synthetic Ed25519 GHCR evidence contract tests; offline, no real credentials."""
from __future__ import annotations

import base64
import hashlib
import json
import socket
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools import ghcr_inventory_evidence as evidence

# Deterministic, published TEST-ONLY key material, not a production credential.
FIXTURE_PRIVATE = Ed25519PrivateKey.from_private_bytes(
    hashlib.sha256(b"MCP GHCR offline-only cryptographic test seed v1").digest())
PUBLIC = FIXTURE_PRIVATE.public_key().public_bytes(
    encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)
KEY_ID = "offline-test-ed25519-v1"
NOW = 1_800_000_000
SHA = "a" * 40
CHALLENGE = "b" * 32
DIGEST = "sha256:" + "c" * 64
_UNSET = object()


def fixture(stage="before", mode="bootstrap", **changes):
    claims = {
        "repository": evidence.REPOSITORY, "namespace": evidence.NAMESPACE,
        "package": evidence.TARGET, "source_sha": SHA, "mode": mode, "stage": stage,
        "run_id": 123456789, "run_attempt": 2, "challenge": CHALLENGE,
        "nonce": "d" * 32 if stage == "before" else "e" * 32,
        "checked_at": NOW - 30, "expires_at": NOW + 180,
        "identity_verified": True, "inventory_complete": True,
        "controls": {"unraid-docker-only-mcp": "private", "unraid-docker-authority": "private"},
        "result": "absent" if stage == "before" and mode == "bootstrap" else "private",
        "digest": DIGEST if stage == "after" else None,
    }
    claims.update(changes)
    envelope = {"schema_version": 1, "algorithm": "Ed25519", "key_id": KEY_ID, "claims": claims}
    signature = FIXTURE_PRIVATE.sign(evidence.SIGNATURE_DOMAIN + evidence._canonical(envelope))
    envelope["signature"] = base64.urlsafe_b64encode(signature).rstrip(b"=").decode("ascii")
    return evidence._canonical(envelope)


def expected(stage="before", mode="bootstrap", **changes):
    result = evidence.ExpectedRun(source_sha=SHA, mode=mode, stage=stage,
                                  run_id=123456789, run_attempt=2, challenge=CHALLENGE,
                                  digest=DIGEST if stage == "after" else None)
    return evidence.ExpectedRun(**(vars(result) | changes))


class EvidenceContractTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(socket, "socket", side_effect=AssertionError("no network permitted"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.ledger = evidence.OfflineReplayLedger()

    def verify(self, document, ctx=None, *, clock=NOW, ledger=_UNSET, keys=None):
        return evidence.verify_evidence(document, {KEY_ID: PUBLIC} if keys is None else keys,
                                        expected() if ctx is None else ctx, now=clock,
                                        replay=self.ledger if ledger is _UNSET else ledger)

    def denied(self, document, code, ctx=None, **kwargs):
        with self.assertRaises(evidence.EvidenceDenied) as ex:
            self.verify(document, ctx, **kwargs)
        self.assertEqual(str(ex.exception), code)

    def test_valid_bootstrap_before_and_after_proofs_remain_separate(self):
        self.assertEqual(self.verify(fixture()), "ABSENT_PROVISIONAL")
        self.assertEqual(self.verify(fixture(stage="after"), expected(stage="after")), "TARGET_PRIVATE")

    def test_valid_publish_before_and_after_proofs(self):
        self.assertEqual(self.verify(fixture(mode="publish"), expected(mode="publish")), "TARGET_PRIVATE")
        self.assertEqual(self.verify(fixture(mode="publish", stage="after"),
                                     expected(mode="publish", stage="after")), "TARGET_PRIVATE")

    def test_replay_rejected_and_fresh_ledger_is_not_durable(self):
        document = fixture()
        self.assertEqual(self.verify(document), "ABSENT_PROVISIONAL")
        self.denied(document, "REPLAYED_EVIDENCE")
        # Explicit limitation: a new in-memory ledger has no cross-run state.
        self.assertEqual(self.verify(document, ledger=evidence.OfflineReplayLedger()), "ABSENT_PROVISIONAL")

    def test_parallel_duplicate_nonce_only_one_can_pass(self):
        document = fixture()
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(self.verify, document) for _ in range(12)]
        accepted, replayed = 0, 0
        for future in futures:
            try:
                self.assertEqual(future.result(), "ABSENT_PROVISIONAL")
                accepted += 1
            except evidence.EvidenceDenied as exc:
                self.assertEqual(str(exc), "REPLAYED_EVIDENCE")
                replayed += 1
        self.assertEqual((accepted, replayed), (1, 11))

    def test_duplicate_nonce_across_stages_is_rejected(self):
        self.verify(fixture())
        self.denied(fixture(stage="after", nonce="d" * 32), "REPLAYED_EVIDENCE",
                    ctx=expected(stage="after"))

    def test_tampering_claims_and_signature_is_rejected(self):
        body = json.loads(fixture())
        body["claims"]["result"] = "private"
        self.denied(evidence._canonical(body), "INVALID_SIGNATURE")
        body = json.loads(fixture())
        body["signature"] = "A" * 86
        self.denied(evidence._canonical(body), "INVALID_SIGNATURE")
        self.assertEqual(self.verify(fixture()), "ABSENT_PROVISIONAL")

    def test_unknown_signer_wrong_key_invalid_algorithm_and_signature_encoding(self):
        self.denied(fixture(), "UNKNOWN_SIGNER", keys={})
        self.denied(fixture(), "INVALID_SIGNATURE", keys={KEY_ID: b"z" * 32})
        for altered, error in [(dict(algorithm="none"), "INVALID_ENVELOPE"),
                               (dict(schema_version=2), "INVALID_ENVELOPE"),
                               (dict(key_id="unknown"), "UNKNOWN_SIGNER"),
                               (dict(signature="AAAA"), "INVALID_ENVELOPE")]:
            with self.subTest(altered=altered):
                original = json.loads(fixture())
                original.update(altered)
                self.denied(evidence._canonical(original), error)

    def test_exact_repository_sha_run_attempt_challenge_stage_binding(self):
        variants = [{"source_sha": "f" * 40}, {"mode": "publish"}, {"stage": "after"},
                    {"run_id": 22}, {"run_attempt": 3}, {"challenge": "f" * 32},
                    {"digest": DIGEST}, {"source_sha": "bad"}]
        for changed in variants:
            with self.subTest(changed=changed):
                self.denied(fixture(), "INVALID_INPUT" if "digest" in changed or changed.get("source_sha") == "bad"
                            else "CONTEXT_MISMATCH", ctx=expected(**changed))
        for changed in [{"repository": "other/repo"}, {"namespace": "other"},
                        {"package": "other-image"}, {"run_id": True},
                        {"challenge": "not-a-nonce"}, {"nonce": "bad"}]:
            with self.subTest(changed=changed):
                self.denied(fixture(**changed), "CONTEXT_MISMATCH")

    def test_private_controls_identity_and_inventory_completion_required(self):
        for changed in [{"identity_verified": False}, {"inventory_complete": False},
                        {"identity_verified": 1}, {"controls": {"unraid-docker-only-mcp": "private"}},
                        {"controls": {"unraid-docker-authority": "public", "unraid-docker-only-mcp": "private"}},
                        {"controls": {"unraid-docker-authority": "private", "unraid-docker-only-mcp": "private", "invented": "private"}}]:
            with self.subTest(changed=changed):
                self.denied(fixture(**changed), "UNVERIFIED_INVENTORY")

    def test_expired_future_stale_long_lived_and_boundary(self):
        for changed, clock in [({"checked_at": NOW - 1000, "expires_at": NOW - 800}, NOW),
                               ({"checked_at": NOW + 31, "expires_at": NOW + 300}, NOW),
                               ({"checked_at": NOW - 1, "expires_at": NOW + 300}, NOW),
                               ({"checked_at": NOW - 30, "expires_at": NOW}, NOW),
                               ({"checked_at": True}, NOW),
                               ({"expires_at": "later"}, NOW),
                               ({"expires_at": NOW - 50}, NOW)]:
            with self.subTest(changed=changed):
                self.denied(fixture(**changed), "STALE_EVIDENCE", clock=clock)
        self.assertEqual(self.verify(fixture(checked_at=NOW + 30, expires_at=NOW + 50)),
                         "ABSENT_PROVISIONAL")

    def test_before_after_state_and_digest_fail_closed(self):
        self.denied(fixture(result="private"), "WRONG_PACKAGE_STATE")
        self.denied(fixture(digest=DIGEST), "WRONG_PACKAGE_STATE")
        self.denied(fixture(stage="after", result="absent"), "WRONG_PACKAGE_STATE",
                    ctx=expected(stage="after"))
        self.denied(fixture(stage="after", digest=None), "WRONG_PACKAGE_STATE",
                    ctx=expected(stage="after"))
        self.denied(fixture(stage="after", digest="sha256:" + "d" * 64), "WRONG_PACKAGE_STATE",
                    ctx=expected(stage="after"))
        self.denied(fixture(mode="publish", result="absent"), "WRONG_PACKAGE_STATE",
                    ctx=expected(mode="publish"))

    def test_duplicate_json_keys_nan_malformed_encoding_oversize_and_unknown_fields(self):
        body = fixture().decode("ascii")
        duplicate = body.replace('"algorithm":"Ed25519",', '"algorithm":"Ed25519","algorithm":"none",')
        for malformed in [duplicate.encode(), b"{", b"\xff", b"{\"x\":NaN}",
                          b" " * (evidence.MAX_EVIDENCE_BYTES + 1)]:
            with self.subTest(value=malformed[:20]):
                self.denied(malformed, "INVALID_DOCUMENT" if len(malformed) <= evidence.MAX_EVIDENCE_BYTES
                            else "INVALID_INPUT")
        original = json.loads(body)
        original["claims"]["another"] = True
        self.denied(evidence._canonical(original), "INVALID_CLAIMS")
        original = json.loads(body)
        original["another"] = True
        self.denied(evidence._canonical(original), "INVALID_ENVELOPE")

    def test_unbounded_json_exponent_and_wrong_signature_domain_fail_safely(self):
        body = fixture().replace(b'"checked_at":1799999970', b'"checked_at":1e999')
        self.denied(body, "INVALID_SIGNATURE")
        unsigned = json.loads(fixture())
        unsigned.pop("signature")
        bad_signature = FIXTURE_PRIVATE.sign(evidence._canonical(unsigned))  # Missing domain.
        unsigned["signature"] = base64.urlsafe_b64encode(bad_signature).rstrip(b"=").decode()
        self.denied(evidence._canonical(unsigned), "INVALID_SIGNATURE")

    def test_invalid_expected_context_and_missing_replay_are_fail_closed(self):
        for changes in [{"source_sha": "not-a-sha"}, {"run_id": 0},
                        {"run_attempt": False}, {"challenge": "no"},
                        {"stage": "unknown"}, {"digest": DIGEST}]:
            with self.subTest(changes=changes):
                self.denied(fixture(), "INVALID_INPUT", ctx=expected(**changes))
        self.denied(fixture(), "INVALID_INPUT", ledger=None)

    def test_failed_invalid_signature_does_not_consume_nonce(self):
        tampered = json.loads(fixture())
        tampered["signature"] = "A" * 86
        self.denied(evidence._canonical(tampered), "INVALID_SIGNATURE")
        self.assertEqual(self.verify(fixture()), "ABSENT_PROVISIONAL")

    def test_module_stays_offline_without_publish_interfaces(self):
        import inspect
        source = inspect.getsource(evidence)
        for prohibited in ("urllib.request", "requests", "socket.", "GH_TOKEN",
                           "GITHUB_TOKEN", "docker build", "workflow_dispatch", "build-push-action"):
            self.assertNotIn(prohibited, source)
        self.assertEqual(evidence.CONTROLS, {
            "unraid-docker-only-mcp", "unraid-docker-authority"})


if __name__ == "__main__":
    unittest.main()
