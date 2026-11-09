"""Synthetic, zero-network tests for the offline GHCR handoff contract v2.

The deterministic signing seeds below are PUBLIC TEST MATERIAL. No real key,
token, GitHub API call, workflow connection, run record or GHCR use.
"""
from __future__ import annotations

import base64
import hashlib
import socket
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools import ghcr_handoff_v2 as v2
from tools import ghcr_inventory_evidence as evidence
from tools import ghcr_repo_view as view

NOW = 1_800_000_000
SHA = "a" * 40
OTHER_SHA = "e" * 40
NONCE = "d" * 32
KEY_ID = "synthetic-v2-signer"
PRIVATE_KEY = Ed25519PrivateKey.from_private_bytes(
    hashlib.sha256(b"public MCP synthetic handoff v2 seed").digest())
PUBLIC_KEY = PRIVATE_KEY.public_key().public_bytes(
    encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)
ROGUE_KEY = Ed25519PrivateKey.from_private_bytes(
    hashlib.sha256(b"public MCP synthetic rogue v2 seed").digest())
TRUSTED = {KEY_ID: PUBLIC_KEY}

P_ID, Q_ID = 1_000_001, 2_000_002


def iso(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run_json(**changes) -> dict:
    data = {
        "id": Q_ID, "run_attempt": 1, "path": v2.CONSUMER_WORKFLOW_PATH,
        "head_sha": SHA, "head_branch": "main", "event": "workflow_dispatch",
        "status": "in_progress", "conclusion": None,
        "created_at": iso(NOW - 120), "updated_at": iso(NOW - 60),
        "repository": {"full_name": "fab242/MCP"},
        "name": "ignored extra field", "html_url": "https://example.invalid/ignored",
    }
    data.update(changes)
    return data


def consumer(**changes) -> v2.RunRecord:
    return v2.parse_run_record(run_json(**changes))


def challenge_run(**changes) -> v2.RunRecord:
    data = {
        "id": P_ID, "path": v2.CHALLENGE_WORKFLOW_PATH, "status": "completed",
        "conclusion": "success", "created_at": iso(NOW - 600),
        "updated_at": iso(NOW - 540),
    }
    data.update(changes)
    return v2.parse_run_record(run_json(**data))


def observations(target=view.NOT_VISIBLE, **controls) -> dict:
    data = {name: view.PRIVATE for name in view.CONTROLS}
    data.update({name: view.NOT_VISIBLE for name in view.PACKAGES
                 if name not in view.CONTROLS})
    data.update(controls)
    data[view.TARGET] = target
    return data


def signed(*, p=None, mode="bootstrap", key=PRIVATE_KEY, key_id=KEY_ID, **changes) -> bytes:
    p = p or challenge_run()
    claims = {
        "repository": "fab242/MCP", "namespace": "fab242",
        "package": "unraid-readonly-mcp", "source_sha": SHA, "mode": mode,
        "stage": "before", "run_id": p.run_id, "run_attempt": p.run_attempt,
        "challenge": v2.derive_challenge(p), "nonce": NONCE,
        "checked_at": NOW - 30, "expires_at": NOW + 200,
        "identity_verified": True, "inventory_complete": True,
        "controls": {"unraid-docker-authority": "private",
                     "unraid-docker-only-mcp": "private"},
        "result": "absent" if mode == "bootstrap" else "private",
        "digest": None,
    }
    claims.update(changes)
    envelope = {"schema_version": 1, "algorithm": "Ed25519",
                "key_id": key_id, "claims": claims}
    signature = key.sign(evidence.SIGNATURE_DOMAIN + evidence._canonical(envelope))
    envelope["signature"] = base64.urlsafe_b64encode(signature).rstrip(b"=").decode("ascii")
    return evidence._canonical(envelope)


def verify(document=None, *, purpose="preflight", mode="bootstrap", q=None, p=None,
           listing=None, obs=None, trusted=None, now=NOW):
    q = q or consumer()
    p = p or challenge_run()
    if document is None:
        document = signed(p=p, mode=mode)
    if obs is None:
        obs = observations(view.NOT_VISIBLE if mode == "bootstrap" else view.PRIVATE)
    return v2.verify_handoff_v2(
        document, purpose=purpose, mode=mode, consumer=q, challenge_run=p,
        consumer_listing=(q,) if listing is None else listing,
        repo_view_observations=obs,
        trusted_issuers=TRUSTED if trusted is None else trusted, now=now,
    )


class DeniedMixin:
    def assertDenied(self, code, func, *args, **kwargs):
        with self.assertRaises(v2.HandoffV2Denied) as ctx:
            func(*args, **kwargs)
        self.assertEqual(str(ctx.exception), code)
        self.assertNotIn(NONCE, str(ctx.exception))
        return ctx.exception


class HappyPathTests(DeniedMixin, unittest.TestCase):
    def test_bootstrap_and_publish_for_both_purposes(self):
        for mode, expected in (("bootstrap", v2.BOOTSTRAP_OK), ("publish", v2.PUBLISH_OK)):
            for purpose in v2.PURPOSES:
                with self.subTest(mode=mode, purpose=purpose):
                    self.assertEqual(verify(purpose=purpose, mode=mode), expected)

    def test_same_document_verifies_in_preflight_and_push_job_of_one_run(self):
        document = signed()
        self.assertEqual(verify(document, purpose="preflight"), v2.BOOTSTRAP_OK)
        self.assertEqual(verify(document, purpose="preflight"), v2.BOOTSTRAP_OK)
        self.assertEqual(verify(document, purpose="push"), v2.BOOTSTRAP_OK)

    def test_preflight_may_be_reattempted_but_push_may_not(self):
        q2 = consumer(run_attempt=2)
        self.assertEqual(verify(purpose="preflight", q=q2), v2.BOOTSTRAP_OK)
        self.assertDenied("CONSUMER_REATTEMPT_DENIED", verify, purpose="push", q=q2)

    def test_challenge_run_reattempt_is_bound_into_evidence(self):
        p2 = challenge_run(run_attempt=2)
        self.assertEqual(verify(signed(p=p2), p=p2), v2.BOOTSTRAP_OK)
        self.assertDenied("EVIDENCE_DENIED", verify, signed(p=challenge_run()), p=p2)

    def test_no_network_access(self):
        def forbidden(*_args, **_kwargs):
            raise AssertionError("network access attempted")

        with patch.object(socket, "socket", forbidden), \
                patch.object(socket, "create_connection", forbidden):
            self.assertEqual(verify(purpose="push"), v2.BOOTSTRAP_OK)


class SingleConsumerTests(DeniedMixin, unittest.TestCase):
    def test_any_second_consumer_since_challenge_denies_all_regardless_of_order(self):
        q = consumer()
        earlier_id = consumer(id=Q_ID - 5, created_at=iso(NOW - 200))
        later_id = consumer(id=Q_ID + 5, created_at=iso(NOW - 100))
        for other in (earlier_id, later_id):
            for purpose in v2.PURPOSES:
                with self.subTest(other=other.run_id, purpose=purpose):
                    self.assertDenied("SECOND_CONSUMER", verify, purpose=purpose,
                                      q=q, listing=(q, other))
                    self.assertDenied("SECOND_CONSUMER", verify, purpose=purpose,
                                      q=other, listing=(q, other))

    def test_replay_into_later_consumer_after_first_is_denied(self):
        document = signed()
        first = consumer()
        self.assertEqual(verify(document, purpose="push", q=first), v2.BOOTSTRAP_OK)
        second = consumer(id=Q_ID + 1, created_at=iso(NOW - 10), updated_at=iso(NOW - 5))
        self.assertDenied("SECOND_CONSUMER", verify, document, purpose="push",
                          q=second, listing=(first, second), now=NOW + 5)

    def test_completed_or_failed_other_consumers_since_challenge_also_count(self):
        q = consumer()
        failed = consumer(id=Q_ID - 1, created_at=iso(NOW - 500),
                          status="completed", conclusion="failure")
        self.assertDenied("SECOND_CONSUMER", verify, q=q, listing=(q, failed))

    def test_consumers_created_before_challenge_run_are_ignored(self):
        q = consumer()
        old = consumer(id=Q_ID - 100, created_at=iso(NOW - 5000),
                       updated_at=iso(NOW - 4000), status="completed",
                       conclusion="success")
        self.assertEqual(verify(q=q, listing=(old, q)), v2.BOOTSTRAP_OK)

    def test_consumer_must_be_listed_exactly(self):
        q = consumer()
        self.assertDenied("CONSUMER_NOT_LISTED", verify, q=q, listing=())
        stale_self = consumer(created_at=iso(NOW - 110))
        self.assertDenied("CONSUMER_NOT_LISTED", verify, q=q, listing=(stale_self,))

    def test_listing_must_contain_only_consumer_workflow_records(self):
        q = consumer()
        self.assertDenied("INCOMPLETE_LISTING", verify, q=q,
                          listing=(q, challenge_run()))
        foreign = replace(consumer(id=Q_ID + 9), repository="fab242/other")
        self.assertDenied("INCOMPLETE_LISTING", verify, q=q, listing=(q, foreign))
        self.assertDenied("INCOMPLETE_LISTING", verify, q=q, listing=[run_json()])
        self.assertDenied("INCOMPLETE_LISTING", verify, q=q, listing="not a listing")

    def test_parse_consumer_listing_requires_complete_single_page(self):
        good = {"total_count": 1, "workflow_runs": [run_json()]}
        self.assertEqual(v2.parse_consumer_listing(good), (consumer(),))
        bad = [
            None, [], {"workflow_runs": [run_json()]},
            {"total_count": 2, "workflow_runs": [run_json()]},
            {"total_count": True, "workflow_runs": [run_json()]},
            {"total_count": 0, "workflow_runs": []},
            {"total_count": 101, "workflow_runs": [run_json(id=i + 1) for i in range(101)]},
            {"total_count": 2, "workflow_runs": [run_json(), run_json()]},
            {"total_count": 1, "workflow_runs": "x"},
        ]
        for value in bad:
            with self.subTest(value=str(value)[:60]):
                self.assertDenied("INCOMPLETE_LISTING", v2.parse_consumer_listing, value)
        self.assertDenied("INVALID_RUN_RECORD", v2.parse_consumer_listing,
                          {"total_count": 1, "workflow_runs": [{"id": 1}]})


class RunBindingTests(DeniedMixin, unittest.TestCase):
    def test_consumer_identity_is_strict(self):
        cases = {
            "path": {"path": v2.CHALLENGE_WORKFLOW_PATH},
            "branch": {"head_branch": "feature"},
            "event": {"event": "push"},
            "completed": {"status": "completed", "conclusion": "success"},
            "queued": {"status": "queued"},
            "conclusion": {"conclusion": "success"},
            "future": {"created_at": iso(NOW + 120), "updated_at": iso(NOW + 120)},
        }
        for label, change in cases.items():
            with self.subTest(label=label):
                q = consumer(**change)
                self.assertDenied("CONSUMER_MISMATCH", verify, q=q, listing=(q,))
        q = replace(consumer(), repository="fab242/other")
        self.assertDenied("CONSUMER_MISMATCH", verify, q=q, listing=(q,))

    def test_challenge_run_identity_is_strict(self):
        cases = {
            "consumer workflow": {"path": v2.CONSUMER_WORKFLOW_PATH},
            "branch": {"head_branch": "feature"},
            "event": {"event": "schedule"},
            "in progress": {"status": "in_progress", "conclusion": None},
            "failed": {"conclusion": "failure"},
            "cancelled": {"conclusion": "cancelled"},
            "other sha": {"head_sha": OTHER_SHA},
            "same run": {"id": Q_ID},
        }
        for label, change in cases.items():
            with self.subTest(label=label):
                p = challenge_run(**change)
                self.assertDenied("CHALLENGE_RUN_MISMATCH", verify, signed(p=p), p=p)
        p = replace(challenge_run(), repository="fab242/other")
        self.assertDenied("CHALLENGE_RUN_MISMATCH", verify, signed(), p=p)

    def test_challenge_run_freshness_and_order(self):
        too_old = challenge_run(created_at=iso(NOW - v2.CHALLENGE_RUN_MAX_AGE_SECONDS - 1),
                                updated_at=iso(NOW - 1700))
        finished_after_consumer = challenge_run(updated_at=iso(NOW - 119))
        future = challenge_run(created_at=iso(NOW + 300), updated_at=iso(NOW + 301))
        for label, p in (("too old", too_old), ("order", finished_after_consumer),
                         ("future", future)):
            with self.subTest(label=label):
                self.assertDenied("CHALLENGE_RUN_STALE", verify, signed(p=p), p=p)

    def test_evidence_must_be_bound_to_challenge_run_not_consumer(self):
        q = consumer()
        v1_style = signed(run_id=q.run_id, run_attempt=q.run_attempt)
        self.assertDenied("EVIDENCE_DENIED", verify, v1_style)
        other_p = challenge_run(id=P_ID + 1)
        self.assertDenied("EVIDENCE_DENIED", verify, signed(p=other_p))
        self.assertDenied("EVIDENCE_DENIED", verify, signed(challenge="b" * 32))

    def test_evidence_must_postdate_challenge_run(self):
        p = challenge_run()
        early = signed(p=p, checked_at=p.created_at - 1, expires_at=NOW + 100)
        self.assertDenied("EVIDENCE_BEFORE_CHALLENGE", verify, early, p=p)


class EvidenceTests(DeniedMixin, unittest.TestCase):
    def test_signature_key_and_content_failures_are_denied(self):
        documents = {
            "rogue key": signed(key=ROGUE_KEY),
            "unknown key id": signed(key_id="synthetic-unknown"),
            "wrong sha": signed(source_sha=OTHER_SHA),
            "wrong mode": signed(mode="publish"),
            "after stage": signed(stage="after"),
            "expired": signed(checked_at=NOW - 400, expires_at=NOW - 1),
            "window too long": signed(expires_at=NOW + 400),
            "incomplete inventory": signed(inventory_complete=False),
            "identity unverified": signed(identity_verified=False),
            "control public": signed(controls={"unraid-docker-authority": "public",
                                               "unraid-docker-only-mcp": "private"}),
            "wrong result": signed(result="private"),
        }
        for label, document in documents.items():
            with self.subTest(label=label):
                self.assertDenied("EVIDENCE_DENIED", verify, document)

    def test_tampered_document_is_denied(self):
        document = signed().replace(b'"checked_at":' + str(NOW - 30).encode(),
                                    b'"checked_at":' + str(NOW - 31).encode())
        self.assertDenied("EVIDENCE_DENIED", verify, document)

    def test_malformed_documents_are_denied_before_signature(self):
        for document in (b"", b"{", b"[]", b'{"claims":{}}',
                         b'{"claims":{"checked_at":"1"}}', "text",
                         b"x" * (evidence.MAX_EVIDENCE_BYTES + 1)):
            with self.subTest(document=str(document)[:40]):
                self.assertDenied("INVALID_DOCUMENT", verify, document)

    def test_trusted_issuers_must_be_pinned_mapping(self):
        self.assertDenied("INVALID_INPUT", verify, trusted={})
        self.assertDenied("INVALID_INPUT", verify, trusted=[(KEY_ID, PUBLIC_KEY)])
        self.assertDenied("EVIDENCE_DENIED", verify, trusted={KEY_ID: b"short"})

    def test_verifier_failure_is_reduced_to_fixed_code(self):
        with patch.object(v2, "verify_evidence", side_effect=RuntimeError("detail")):
            exc = self.assertDenied("VERIFIER_UNAVAILABLE", verify)
        self.assertIsNone(exc.__cause__)


class RepoViewConsistencyTests(DeniedMixin, unittest.TestCase):
    def test_bootstrap_requires_target_not_visible_and_controls_private(self):
        self.assertDenied("REPO_VIEW_DENIED", verify, obs=observations(view.PRIVATE))
        self.assertDenied("REPO_VIEW_DENIED", verify, obs=observations(
            **{"unraid-docker-only-mcp": view.NOT_VISIBLE}))

    def test_publish_requires_target_private(self):
        self.assertDenied("REPO_VIEW_DENIED", verify, mode="publish",
                          obs=observations(view.NOT_VISIBLE))

    def test_invalid_observations_are_denied(self):
        for obs in ({}, {"x": "y"}, observations("absent")):
            with self.subTest(obs=obs):
                self.assertDenied("REPO_VIEW_DENIED", verify, obs=obs)

    def test_state_mismatch_between_evidence_and_view_is_denied(self):
        with patch.object(v2.repo_view, "evaluate",
                          return_value=view.TARGET_PRIVATE):
            self.assertDenied("STATE_MISMATCH", verify, mode="bootstrap")
        with patch.object(v2.repo_view, "evaluate",
                          return_value=view.BOOTSTRAP_PRECONDITION):
            self.assertDenied("STATE_MISMATCH", verify, mode="publish")


class ParsingAndChallengeTests(DeniedMixin, unittest.TestCase):
    def test_parse_run_record_is_strict(self):
        bad = {
            "missing field": {k: v for k, v in run_json().items() if k != "event"},
            "bool id": run_json(id=True),
            "zero attempt": run_json(run_attempt=0),
            "string id": run_json(id="1"),
            "short sha": run_json(head_sha="a" * 39),
            "upper sha": run_json(head_sha="A" * 40),
            "empty path": run_json(path=""),
            "repo not mapping": run_json(repository="fab242/MCP"),
            "repo missing name": run_json(repository={}),
            "empty conclusion": run_json(conclusion=""),
            "bad time": run_json(created_at="2026-11-08 12:00:00"),
            "offset time": run_json(created_at="2026-11-08T12:00:00+01:00"),
            "impossible date": run_json(created_at="2026-02-30T12:00:00Z"),
            "updated before created": run_json(updated_at=iso(NOW - 500)),
        }
        for label, value in bad.items():
            with self.subTest(label=label):
                self.assertDenied("INVALID_RUN_RECORD", v2.parse_run_record, value)
        self.assertDenied("INVALID_RUN_RECORD", v2.parse_run_record, None)

    def test_parse_run_record_normalizes_utc_timestamps(self):
        record = consumer()
        self.assertEqual(record.created_at, NOW - 120)
        self.assertEqual(record.repository, "fab242/MCP")
        self.assertEqual(record.run_id, Q_ID)

    def test_derive_challenge_is_deterministic_and_identity_bound(self):
        p = challenge_run()
        value = v2.derive_challenge(p)
        self.assertRegex(value, r"\A[0-9a-f]{32}\Z")
        self.assertEqual(value, v2.derive_challenge(challenge_run()))
        variants = [replace(p, run_id=p.run_id + 1), replace(p, run_attempt=2),
                    replace(p, head_sha=OTHER_SHA), replace(p, path="x"),
                    replace(p, repository="fab242/other")]
        self.assertEqual(len({v2.derive_challenge(item) for item in variants} | {value}), 6)
        # Timestamps/status are not identity and must not change the challenge.
        self.assertEqual(value, v2.derive_challenge(replace(p, updated_at=p.updated_at + 1)))
        self.assertDenied("INVALID_INPUT", v2.derive_challenge, run_json())

    def test_invalid_top_level_inputs(self):
        cases = [
            {"purpose": "consume"}, {"purpose": None}, {"mode": "deploy"},
            {"now": 0}, {"now": True}, {"now": float(NOW)},
        ]
        for change in cases:
            with self.subTest(change=change):
                self.assertDenied("INVALID_INPUT", verify, **change)
        self.assertDenied("INVALID_INPUT", v2.verify_handoff_v2, signed(),
                          purpose="push", mode="bootstrap", consumer=run_json(),
                          challenge_run=challenge_run(), consumer_listing=(),
                          repo_view_observations=observations(),
                          trusted_issuers=TRUSTED, now=NOW)


if __name__ == "__main__":
    unittest.main()
