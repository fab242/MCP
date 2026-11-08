"""Synthetic, zero-network handoff/issuer/challenge/replay interface tests.

The deterministic signing seed below is PUBLIC TEST MATERIAL. No runtime
signing, real credentials, persistent store, workflow connection or GHCR use.
"""
from __future__ import annotations

import base64
import hashlib
import json
import socket
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools import ghcr_evidence_handoff as handoff
from tools import ghcr_inventory_evidence as evidence

NOW = 1_800_000_000
SHA = "a" * 40
CHALLENGE = "b" * 32
CHALLENGE_2 = "f" * 32
NONCE = "d" * 32
DIGEST = "sha256:" + "c" * 64
KEY_ID = "synthetic-signer-v1"
OTHER_KEY = "synthetic-other-v1"
PRIVATE = Ed25519PrivateKey.from_private_bytes(
    hashlib.sha256(b"public MCP synthetic handoff seed v1").digest()
)
PUBLIC = PRIVATE.public_key().public_bytes(
    encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw
)
ALTERNATE = Ed25519PrivateKey.from_private_bytes(
    hashlib.sha256(b"public MCP synthetic alternate handoff seed v1").digest()
)
ALT_PUBLIC = ALTERNATE.public_key().public_bytes(
    encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw
)


def workflow(**changes):
    data = {
        "repository": evidence.REPOSITORY,
        "path": handoff.WORKFLOW_PATH,
        "ref": handoff.WORKFLOW_REF,
        "workflow_sha": SHA,
        "run_id": 123456789,
        "run_attempt": 2,
    }
    data.update(changes)
    return handoff.WorkflowIdentity(**data)


def grant(*, stage="before", mode="bootstrap", challenge=CHALLENGE,
          issuer=KEY_ID, **changes):
    run = evidence.ExpectedRun(
        source_sha=SHA, mode=mode, stage=stage, run_id=123456789,
        run_attempt=2, challenge=challenge,
        digest=DIGEST if stage == "after" else None,
    )
    data = {
        "challenge": challenge,
        "workflow": workflow(),
        "expected": run,
        "issuer_key_id": issuer,
        "issued_at": NOW - 100,
        "expires_at": NOW + 200,
    }
    data.update(changes)
    return handoff.ChallengeGrant(**data)


def signed(*, stage="before", mode="bootstrap", challenge=CHALLENGE,
           nonce=NONCE, key_id=KEY_ID, signing_key=PRIVATE, **changes):
    claims = {
        "repository": evidence.REPOSITORY,
        "namespace": evidence.NAMESPACE,
        "package": evidence.TARGET,
        "source_sha": SHA,
        "mode": mode,
        "stage": stage,
        "run_id": 123456789,
        "run_attempt": 2,
        "challenge": challenge,
        "nonce": nonce,
        "checked_at": NOW - 30,
        "expires_at": NOW + 180,
        "identity_verified": True,
        "inventory_complete": True,
        "controls": {
            "unraid-docker-authority": "private",
            "unraid-docker-only-mcp": "private",
        },
        "result": "absent" if mode == "bootstrap" and stage == "before" else "private",
        "digest": DIGEST if stage == "after" else None,
    }
    claims.update(changes)
    envelope = {
        "schema_version": 1, "algorithm": "Ed25519",
        "key_id": key_id, "claims": claims,
    }
    sig = signing_key.sign(evidence.SIGNATURE_DOMAIN + evidence._canonical(envelope))
    envelope["signature"] = base64.urlsafe_b64encode(sig).rstrip(b"=").decode("ascii")
    return evidence._canonical(envelope)


class FakeTrustedRegistry:
    """Trusted records injected only by tests, never read from evidence."""

    def __init__(self, *grants):
        self.records = {record.challenge: record for record in grants}

    def lookup(self, challenge):
        return self.records.get(challenge)


class FakeAtomicReplay:
    """Single shared in-memory fake; atomic, but NOT durable across restart."""

    def __init__(self):
        self.seen = set()
        self.lock = threading.Lock()
        self.reservations = []
        self.calls = 0

    def claim_pair_once(self, challenge_key, nonce_key, *, retain_until):
        with self.lock:
            self.calls += 1
            assert len(challenge_key) == 64 and len(nonce_key) == 64
            assert isinstance(retain_until, int) and retain_until > NOW
            if challenge_key in self.seen or nonce_key in self.seen:
                return False
            self.seen.update((challenge_key, nonce_key))
            self.reservations.append((challenge_key, nonce_key, retain_until))
            return True


class HandoffTests(unittest.TestCase):
    def setUp(self):
        blocker = patch.object(socket, "socket", side_effect=AssertionError("network forbidden"))
        blocker.start()
        self.addCleanup(blocker.stop)
        self.backend = FakeAtomicReplay()
        self.registry = FakeTrustedRegistry(grant())

    def verify(self, document=None, *, challenge=CHALLENGE, observed=None,
               registry=None, issuers=None, backend=None, clock=NOW):
        return handoff.verify_handoff(
            signed() if document is None else document,
            challenge=challenge,
            workflow=workflow() if observed is None else observed,
            registry=self.registry if registry is None else registry,
            trusted_issuers={KEY_ID: PUBLIC} if issuers is None else issuers,
            replay_backend=self.backend if backend is None else backend,
            now=clock,
        )

    def denied(self, expected_code, document=None, **kwargs):
        with self.assertRaises(handoff.HandoffDenied) as caught:
            self.verify(document, **kwargs)
        self.assertEqual(str(caught.exception), expected_code)

    def test_bootstrap_before_synthetic_valid_evidence(self):
        self.assertEqual(self.verify(), "ABSENT_PROVISIONAL")
        self.assertEqual(len(self.backend.reservations), 1)
        self.assertEqual(self.backend.reservations[0][2],
                         NOW + 200 + handoff.REPLAY_RETAIN_GRACE_SECONDS)
        self.assertNotIn(CHALLENGE, str(self.backend.reservations))
        self.assertNotIn(NONCE, str(self.backend.reservations))

    def test_bootstrap_after_requires_fresh_challenge_and_pinned_digest(self):
        after = grant(stage="after", challenge=CHALLENGE_2)
        self.registry.records[CHALLENGE_2] = after
        self.assertEqual(self.verify(), "ABSENT_PROVISIONAL")
        self.assertEqual(self.verify(signed(stage="after", challenge=CHALLENGE_2,
                                            nonce="e" * 32),
                                     challenge=CHALLENGE_2), "TARGET_PRIVATE")
        self.assertEqual(len(self.backend.reservations), 2)

    def test_publish_before_and_after_offline(self):
        self.registry.records[CHALLENGE] = grant(mode="publish")
        self.assertEqual(self.verify(signed(mode="publish")), "TARGET_PRIVATE")
        self.registry.records[CHALLENGE_2] = grant(mode="publish", stage="after",
                                                  challenge=CHALLENGE_2)
        self.assertEqual(self.verify(signed(mode="publish", stage="after",
                                            challenge=CHALLENGE_2, nonce="e" * 32),
                                     challenge=CHALLENGE_2), "TARGET_PRIVATE")

    def test_identical_evidence_replay_rejected(self):
        self.verify()
        self.denied("REPLAY_DENIED")
        self.assertEqual(len(self.backend.reservations), 1)

    def test_same_challenge_with_different_valid_nonce_rejected(self):
        self.verify()
        self.denied("REPLAY_DENIED", signed(nonce="e" * 32))
        self.assertEqual(len(self.backend.reservations), 1)

    def test_same_nonce_different_challenge_rejected(self):
        self.verify()
        self.registry.records[CHALLENGE_2] = grant(challenge=CHALLENGE_2)
        self.denied("REPLAY_DENIED", signed(challenge=CHALLENGE_2),
                    challenge=CHALLENGE_2)
        self.assertEqual(len(self.backend.reservations), 1)

    def test_concurrent_verification_only_one_success(self):
        data = signed()
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(self.verify, data) for _ in range(16)]
        accepted = []
        denied = []
        for future in futures:
            try:
                accepted.append(future.result())
            except handoff.HandoffDenied as exc:
                denied.append(str(exc))
        self.assertEqual(accepted, ["ABSENT_PROVISIONAL"])
        self.assertEqual(denied, ["REPLAY_DENIED"] * 15)

    def test_same_fake_shared_between_separate_verifiers(self):
        self.verify()
        independent_registry = FakeTrustedRegistry(grant())
        self.denied("REPLAY_DENIED", registry=independent_registry)
        # A newly allocated FakeAtomicReplay resets state; NOT durability proof.
        self.assertEqual(self.verify(backend=FakeAtomicReplay()), "ABSENT_PROVISIONAL")

    def test_workflow_wrong_repo_path_ref_sha_run_and_attempt(self):
        variants = [
            {"repository": "other/repository"},
            {"path": ".github/workflows/other.yml"},
            {"ref": "refs/heads/untrusted"},
            {"workflow_sha": "e" * 40},
            {"run_id": 7},
            {"run_attempt": 3},
        ]
        for variant in variants:
            with self.subTest(variant=variant):
                code = ("WORKFLOW_MISMATCH" if set(variant) <=
                        {"workflow_sha", "run_id", "run_attempt"} else "INVALID_INPUT")
                self.denied(code, observed=workflow(**variant))
        self.assertEqual(self.backend.calls, 0)

    def test_wrong_grant_workflow_and_source_binding(self):
        for changed in [
            {"workflow": workflow(run_attempt=3)},
            {"expected": replace(grant().expected, source_sha="e" * 40)},
            {"expected": replace(grant().expected, run_id=44)},
            {"expected": replace(grant().expected, challenge=CHALLENGE_2)},
        ]:
            with self.subTest(changed=changed):
                self.denied("WORKFLOW_MISMATCH",
                            registry=FakeTrustedRegistry(grant(**changed)))
        # A misindexed registry must never substitute another challenge.
        misindexed = FakeTrustedRegistry()
        misindexed.records[CHALLENGE] = grant(challenge=CHALLENGE_2)
        self.denied("WORKFLOW_MISMATCH", registry=misindexed)
        self.assertEqual(self.backend.calls, 0)

    def test_unknown_challenge_and_registry_failure(self):
        self.denied("UNKNOWN_CHALLENGE", registry=FakeTrustedRegistry())
        class Down:
            def lookup(self, _):
                raise RuntimeError("private-token-should-not-be-exposed")
        self.denied("CHALLENGE_UNAVAILABLE", registry=Down())
        self.assertEqual(self.backend.calls, 0)

    def test_issuer_restricted_by_trusted_key_and_signed_envelope(self):
        self.denied("UNKNOWN_ISSUER", issuers={})
        self.registry.records[CHALLENGE] = grant(issuer=OTHER_KEY)
        self.denied("UNKNOWN_ISSUER")
        # A second trusted key cannot impersonate this grant's pinned issuer.
        self.registry.records[CHALLENGE] = grant(issuer=KEY_ID)
        self.denied("EVIDENCE_DENIED", signed(key_id=OTHER_KEY,
                                             signing_key=ALTERNATE),
                    issuers={KEY_ID: PUBLIC, OTHER_KEY: ALT_PUBLIC})
        self.assertEqual(self.backend.calls, 0)

    def test_tampering_and_missing_controls_do_not_consume_replay(self):
        doc = json.loads(signed())
        doc["claims"]["result"] = "private"  # Signature no longer valid.
        self.denied("EVIDENCE_DENIED", evidence._canonical(doc))
        self.denied("EVIDENCE_DENIED", signed(controls={
            "unraid-docker-only-mcp": "private"
        }))
        self.assertEqual(self.backend.calls, 0)
        self.assertEqual(self.verify(), "ABSENT_PROVISIONAL")

    def test_challenge_expired_not_yet_issued_and_excessive_lifetime(self):
        for modified in [
            {"issued_at": NOW - 310, "expires_at": NOW - 10},
            {"issued_at": NOW + 31, "expires_at": NOW + 120},
            {"issued_at": NOW - 120, "expires_at": NOW + 200},
            {"issued_at": True},
            {"expires_at": NOW},
        ]:
            with self.subTest(modified=modified):
                self.denied("CHALLENGE_EXPIRED",
                            registry=FakeTrustedRegistry(grant(**modified)))
        self.assertEqual(self.backend.calls, 0)

    def test_evidence_must_be_inside_challenge_window(self):
        self.denied("EVIDENCE_OUTSIDE_CHALLENGE",
                    signed(checked_at=NOW - 101))
        self.denied("EVIDENCE_OUTSIDE_CHALLENGE",
                    signed(expires_at=NOW + 201))
        self.assertEqual(self.backend.calls, 0)

    def test_expired_signed_document_fails_without_reservation(self):
        self.denied("EVIDENCE_DENIED",
                    signed(checked_at=NOW - 50, expires_at=NOW - 1))
        self.assertEqual(self.backend.calls, 0)

    def test_wrong_stage_run_or_digest_in_signed_evidence(self):
        for doc in [
            signed(stage="after"),
            signed(run_attempt=3),
            signed(run_id=7),
            signed(source_sha="e" * 40),
            signed(challenge=CHALLENGE_2),
            signed(mode="publish"),
        ]:
            with self.subTest(doc=doc[:20]):
                self.denied("EVIDENCE_DENIED", doc)
        self.assertEqual(self.backend.calls, 0)

    def test_backend_uncertain_failure_false_and_non_bool_fail_closed(self):
        class Unavailable:
            def claim_pair_once(self, *_args, **_kwargs):
                raise RuntimeError("sensitive backend connection details")
        class UntrustedTruthy:
            def claim_pair_once(self, *_args, **_kwargs):
                return "allowed"
        class AlreadyUsed:
            def claim_pair_once(self, *_args, **_kwargs):
                return False
        self.denied("REPLAY_UNAVAILABLE", backend=Unavailable())
        self.denied("REPLAY_UNAVAILABLE", backend=UntrustedTruthy())
        self.denied("REPLAY_DENIED", backend=AlreadyUsed())

    def test_malformed_documents_and_bad_clocks_fail_closed(self):
        for payload in [b"invalid-json", b"\xff", b"[]" ,
                        b"x" * (evidence.MAX_EVIDENCE_BYTES + 1)]:
            with self.subTest(length=len(payload)):
                self.denied("INVALID_DOCUMENT", payload)
        for clock in (False, "now", 0, -1):
            self.denied("INVALID_INPUT", clock=clock)

    def test_no_network_secrets_real_keys_or_publish_interface(self):
        import inspect
        source = inspect.getsource(handoff)
        for unsafe in ("urllib", "requests", "docker push", "docker build",
                       "GITHUB_TOKEN", "GH_TOKEN", "workflow_dispatch",
                       "private_bytes(", "Ed25519PrivateKey"):
            self.assertNotIn(unsafe, source)
        self.assertEqual(self.backend.calls, 0)


if __name__ == "__main__":
    unittest.main()
