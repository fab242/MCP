"""Offline-only GHCR evidence handoff and atomic replay *interface*.

This file has no challenge issuer, signer, network transport, production trust
anchor, database, GitHub Actions integration, or publishing capability.
Only a trusted external challenge registry and an independently operated
transactional durable replay backend could satisfy a future production design.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Mapping, Protocol

from tools.ghcr_inventory_evidence import (
    EvidenceDenied, ExpectedRun, MAX_EVIDENCE_BYTES, MAX_AGE_SECONDS,
    MAX_FUTURE_SKEW_SECONDS, OfflineReplayLedger, REPOSITORY, verify_evidence,
)

WORKFLOW_PATH = ".github/workflows/ghcr-readonly-private-publish.yml"
WORKFLOW_REF = "refs/heads/main"
REPLAY_RETAIN_GRACE_SECONDS = 60
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_CHALLENGE = re.compile(r"[0-9a-f]{32}\Z")
_KEY_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}\Z")


class HandoffDenied(ValueError):
    """Fixed-code denial only; never includes API inventory or evidence content."""


@dataclass(frozen=True)
class WorkflowIdentity:
    """Authenticated external workflow identity, NOT from dispatch/evidence JSON."""

    repository: str
    path: str
    ref: str
    workflow_sha: str
    run_id: int
    run_attempt: int


@dataclass(frozen=True)
class ChallengeGrant:
    """Record returned by a *trusted* challenge registry; never user-supplied."""

    challenge: str
    workflow: WorkflowIdentity
    expected: ExpectedRun
    issuer_key_id: str
    issued_at: int
    expires_at: int


class TrustedChallengeRegistry(Protocol):
    """Trusted external authority must bind grants to the real workflow run."""

    def lookup(self, challenge: str) -> ChallengeGrant | None:
        ...


class AtomicDurableReplayBackend(Protocol):
    """Mandatory future backend contract, NOT implemented here.

    claim_pair_once MUST atomically enforce unique challenge AND nonce keys
    across processes/runners, with an all-or-nothing durable transaction.
    Return literal True only when both keys have been newly reserved.
    Return False on any already used key; raise on unavailable/uncertain state.
    Neither key may be dropped before retain_until (Unix seconds), including
    through a backend restart or concurrent verification. Implementations
    must guarantee persistence/atomicity and protect storage access.
    """

    def claim_pair_once(
        self, challenge_key: str, nonce_key: str, *, retain_until: int
    ) -> bool:
        ...


def _identity_valid(identity: WorkflowIdentity) -> bool:
    return (
        isinstance(identity, WorkflowIdentity)
        and identity.repository == REPOSITORY
        and identity.path == WORKFLOW_PATH
        and identity.ref == WORKFLOW_REF
        and isinstance(identity.workflow_sha, str)
        and bool(_SHA.fullmatch(identity.workflow_sha))
        and type(identity.run_id) is int and identity.run_id > 0
        and type(identity.run_attempt) is int and identity.run_attempt > 0
    )


def _claim_window(document: bytes) -> tuple[int, int]:
    """Check an untrusted timestamp window BEFORE core signature verification.

    No claim is trusted at this stage. The original document must pass the
    independently strict signature/schema validation in verify_evidence.
    """
    if not isinstance(document, bytes) or not 1 <= len(document) <= MAX_EVIDENCE_BYTES:
        raise HandoffDenied("INVALID_DOCUMENT")
    try:
        parsed = json.loads(document.decode("utf-8"))
        claims = parsed["claims"]
        checked_at, expires_at = claims["checked_at"], claims["expires_at"]
    except (TypeError, ValueError, UnicodeError, KeyError, RecursionError, OverflowError):
        raise HandoffDenied("INVALID_DOCUMENT") from None
    if type(checked_at) is not int or type(expires_at) is not int:
        raise HandoffDenied("INVALID_DOCUMENT")
    return checked_at, expires_at


def _replay_key(domain: bytes, identity: str) -> str:
    # Fixed domain separation; never log raw nonce/challenge.
    return hashlib.sha256(domain + identity.encode("ascii")).hexdigest()


class _BackendLedger(OfflineReplayLedger):
    """Compatibility adapter: reuses the existing strict Ed25519 verifier."""

    def __init__(self, backend: AtomicDurableReplayBackend, grant: ChallengeGrant):
        # Deliberately do NOT use the parent class's process-local ledger.
        self._backend = backend
        self._challenge = _replay_key(b"mcp:ghcr:challenge:v1\x00", grant.challenge)
        self._retain_until = grant.expires_at + REPLAY_RETAIN_GRACE_SECONDS

    def consume(self, key_id: str, nonce: str) -> bool:
        nonce_key = _replay_key(b"mcp:ghcr:nonce:v1\x00", key_id + ":" + nonce)
        try:
            response = self._backend.claim_pair_once(
                self._challenge, nonce_key, retain_until=self._retain_until
            )
        except Exception:
            raise EvidenceDenied("REPLAY_BACKEND_UNAVAILABLE") from None
        # Non-bool truthy values must NEVER authorize a proof.
        if type(response) is not bool:
            raise EvidenceDenied("REPLAY_BACKEND_UNAVAILABLE")
        return response


def verify_handoff(
    document: bytes,
    *,
    challenge: str,
    workflow: WorkflowIdentity,
    registry: TrustedChallengeRegistry,
    trusted_issuers: Mapping[str, bytes],
    replay_backend: AtomicDurableReplayBackend,
    now: int,
) -> str:
    """Validate a synthetic signed handoff, never authorize a GHCR push.

    Security prerequisites external to this code: an authenticated workflow
    identity, an unforgeable challenge issuance/registry, independently pinned
    issuer public keys, an accurate trusted clock, and an ATOMIC DURABLE replay
    backend. The fake implementations in tests do not satisfy those conditions.
    """
    if (type(now) is not int or now <= 0
            or not isinstance(challenge, str) or not _CHALLENGE.fullmatch(challenge)
            or not _identity_valid(workflow)
            or not isinstance(trusted_issuers, Mapping)):
        raise HandoffDenied("INVALID_INPUT")
    try:
        grant = registry.lookup(challenge)
    except Exception:
        raise HandoffDenied("CHALLENGE_UNAVAILABLE") from None
    if not isinstance(grant, ChallengeGrant):
        raise HandoffDenied("UNKNOWN_CHALLENGE")
    if (not isinstance(grant.challenge, str) or grant.challenge != challenge
            or not _identity_valid(grant.workflow)
            or grant.workflow != workflow
            or not isinstance(grant.expected, ExpectedRun)
            or grant.expected.source_sha != workflow.workflow_sha
            or grant.expected.run_id != workflow.run_id
            or grant.expected.run_attempt != workflow.run_attempt
            or grant.expected.challenge != challenge):
        raise HandoffDenied("WORKFLOW_MISMATCH")
    if (type(grant.issued_at) is not int or type(grant.expires_at) is not int
            or grant.issued_at <= 0
            or not 0 < grant.expires_at - grant.issued_at <= MAX_AGE_SECONDS
            or grant.issued_at > now + MAX_FUTURE_SKEW_SECONDS
            or now >= grant.expires_at):
        raise HandoffDenied("CHALLENGE_EXPIRED")
    if (not isinstance(grant.issuer_key_id, str)
            or not _KEY_ID.fullmatch(grant.issuer_key_id)):
        raise HandoffDenied("UNKNOWN_ISSUER")
    # The issuer key must be pinned independently of both grant and evidence.
    try:
        pubkey = trusted_issuers.get(grant.issuer_key_id)
    except Exception:
        raise HandoffDenied("UNKNOWN_ISSUER") from None
    if not isinstance(pubkey, bytes) or len(pubkey) != 32:
        raise HandoffDenied("UNKNOWN_ISSUER")
    checked_at, expires_at = _claim_window(document)
    if checked_at < grant.issued_at or expires_at > grant.expires_at:
        raise HandoffDenied("EVIDENCE_OUTSIDE_CHALLENGE")
    adapter = _BackendLedger(replay_backend, grant)
    try:
        return verify_evidence(
            document, {grant.issuer_key_id: pubkey}, grant.expected,
            now=now, replay=adapter,
        )
    except EvidenceDenied as exc:
        # Deliberately reduce original error categories to fixed safe codes.
        code = str(exc)
        if code == "REPLAYED_EVIDENCE":
            raise HandoffDenied("REPLAY_DENIED") from None
        if code == "REPLAY_BACKEND_UNAVAILABLE":
            raise HandoffDenied("REPLAY_UNAVAILABLE") from None
        raise HandoffDenied("EVIDENCE_DENIED") from None
    except Exception:
        raise HandoffDenied("VERIFIER_UNAVAILABLE") from None
