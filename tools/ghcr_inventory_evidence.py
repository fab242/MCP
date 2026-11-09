"""Offline GHCR inventory-evidence contract verifier (NOT a publication gate).

This module intentionally does not fetch GHCR data, sign statements, generate
keys, persist replay state, or integrate with GitHub Actions. Trusted signer
keys, a run challenge and a replay ledger must come from outside the evidence.
All evidence values are claims, not independent proof of GHCR state.
"""
from __future__ import annotations

import base64
import json
import re
import threading
from dataclasses import dataclass
from typing import Mapping

from tools import ghcr_packages
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

REPOSITORY = "fab242/MCP"
NAMESPACE = "fab242"
TARGET = ghcr_packages.LEGACY  # default package; the expected package is explicit
CONTROLS = frozenset({"unraid-docker-authority", "unraid-docker-only-mcp"})
SCHEMA_VERSION = 1
MAX_EVIDENCE_BYTES = 8192
MAX_AGE_SECONDS = 300
MAX_FUTURE_SKEW_SECONDS = 30
SIGNATURE_DOMAIN = b"MCP-GHCR-INVENTORY-EVIDENCE-V1\x00"
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
_HEX_128 = re.compile(r"[0-9a-f]{32}\Z")
_KEY_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}\Z")
_SIGNATURE = re.compile(r"[A-Za-z0-9_-]{86}\Z")
_CLAIMS_FIELDS = frozenset({
    "repository", "namespace", "package", "source_sha", "mode", "stage",
    "run_id", "run_attempt", "challenge", "nonce", "checked_at", "expires_at",
    "identity_verified", "inventory_complete", "controls", "result", "digest",
})
_ENVELOPE_FIELDS = frozenset({"schema_version", "algorithm", "key_id", "claims", "signature"})


class EvidenceDenied(ValueError):
    """Fixed-code rejection; never includes untrusted document or key content."""


@dataclass(frozen=True)
class ExpectedRun:
    """Trusted external context, NOT loaded from untrusted evidence or dispatch input."""

    source_sha: str
    mode: str
    stage: str
    run_id: int
    run_attempt: int
    challenge: str
    digest: str | None = None
    package: str = ghcr_packages.LEGACY


class OfflineReplayLedger:
    """Thread-safe TEST ledger. Process-local only: NOT durable replay protection."""

    def __init__(self) -> None:
        self._seen: set[tuple[str, str]] = set()
        self._lock = threading.Lock()

    def consume(self, key_id: str, nonce: str) -> bool:
        with self._lock:
            item = key_id, nonce
            if item in self._seen:
                return False
            self._seen.add(item)
            return True


def _object_no_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj: dict[str, object] = {}
    for name, value in pairs:
        if name in obj:
            raise EvidenceDenied("INVALID_DOCUMENT")
        obj[name] = value
    return obj


def _reject_constant(_value: str) -> None:
    raise EvidenceDenied("INVALID_DOCUMENT")


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def _expected_valid(expected: ExpectedRun) -> bool:
    if not isinstance(expected, ExpectedRun):
        return False
    return (isinstance(expected.package, str) and expected.package in ghcr_packages.PACKAGES
            and isinstance(expected.source_sha, str) and bool(_SHA.fullmatch(expected.source_sha))
            and expected.mode in ("bootstrap", "publish")
            and expected.stage in ("before", "after")
            and type(expected.run_id) is int and expected.run_id > 0
            and type(expected.run_attempt) is int and expected.run_attempt > 0
            and isinstance(expected.challenge, str) and bool(_HEX_128.fullmatch(expected.challenge))
            and (expected.digest is None if expected.stage == "before"
                 else isinstance(expected.digest, str) and bool(_DIGEST.fullmatch(expected.digest))))


def verify_evidence(
    document: bytes,
    trusted_keys: Mapping[str, bytes],
    expected: ExpectedRun,
    *,
    now: int,
    replay: OfflineReplayLedger,
) -> str:
    """Verify a synthetic claim envelope; returns ABSENT_PROVISIONAL or TARGET_PRIVATE.

    Callers must independently establish the trust of signer keys, challenge,
    clock, source commit, and an atomic durable replay store before *any*
    real-world integration. This function cannot authorize a GHCR push.
    """
    if (not isinstance(document, bytes) or not 1 <= len(document) <= MAX_EVIDENCE_BYTES
            or not _expected_valid(expected) or type(now) is not int or now <= 0
            or not isinstance(replay, OfflineReplayLedger)
            or not isinstance(trusted_keys, Mapping)):
        raise EvidenceDenied("INVALID_INPUT")
    try:
        envelope = json.loads(document.decode("utf-8"),
                              object_pairs_hook=_object_no_duplicates,
                              parse_constant=_reject_constant)
    except (UnicodeError, ValueError, TypeError, RecursionError):
        raise EvidenceDenied("INVALID_DOCUMENT") from None
    if (not isinstance(envelope, dict) or envelope.keys() != _ENVELOPE_FIELDS
            or type(envelope["schema_version"]) is not int
            or envelope["schema_version"] != SCHEMA_VERSION
            or envelope["algorithm"] != "Ed25519"
            or not isinstance(envelope["key_id"], str)
            or not _KEY_ID.fullmatch(envelope["key_id"])
            or not isinstance(envelope["signature"], str)
            or not _SIGNATURE.fullmatch(envelope["signature"])):
        raise EvidenceDenied("INVALID_ENVELOPE")
    key_id = envelope["key_id"]
    public_key = trusted_keys.get(key_id)
    if not isinstance(public_key, bytes) or len(public_key) != 32:
        raise EvidenceDenied("UNKNOWN_SIGNER")
    claims = envelope["claims"]
    if not isinstance(claims, dict) or claims.keys() != _CLAIMS_FIELDS:
        raise EvidenceDenied("INVALID_CLAIMS")
    unsigned = {key: envelope[key] for key in ("schema_version", "algorithm", "key_id", "claims")}
    try:
        signature = base64.urlsafe_b64decode(envelope["signature"] + "==")
        if (len(signature) != 64
                or base64.urlsafe_b64encode(signature).rstrip(b"=").decode("ascii") != envelope["signature"]):
            raise EvidenceDenied("INVALID_SIGNATURE")
        Ed25519PublicKey.from_public_bytes(public_key).verify(
            signature, SIGNATURE_DOMAIN + _canonical(unsigned))
    except (ValueError, InvalidSignature, TypeError, OverflowError, RecursionError):
        raise EvidenceDenied("INVALID_SIGNATURE") from None
    if (claims["repository"] != REPOSITORY or claims["namespace"] != NAMESPACE
            or claims["package"] != expected.package
            or claims["source_sha"] != expected.source_sha
            or claims["mode"] != expected.mode or claims["stage"] != expected.stage
            or type(claims["run_id"]) is not int or claims["run_id"] != expected.run_id
            or type(claims["run_attempt"]) is not int or claims["run_attempt"] != expected.run_attempt
            or claims["challenge"] != expected.challenge
            or not isinstance(claims["nonce"], str) or not _HEX_128.fullmatch(claims["nonce"])):
        raise EvidenceDenied("CONTEXT_MISMATCH")
    controls = claims["controls"]
    if (claims["identity_verified"] is not True or claims["inventory_complete"] is not True
            or not isinstance(controls, dict) or controls.keys() != CONTROLS
            or any(visibility != "private" for visibility in controls.values())):
        raise EvidenceDenied("UNVERIFIED_INVENTORY")
    if (type(claims["checked_at"]) is not int or type(claims["expires_at"]) is not int
            or claims["checked_at"] <= 0
            or not 0 < claims["expires_at"] - claims["checked_at"] <= MAX_AGE_SECONDS
            or claims["checked_at"] > now + MAX_FUTURE_SKEW_SECONDS
            or now >= claims["expires_at"]):
        raise EvidenceDenied("STALE_EVIDENCE")
    if expected.mode == "bootstrap" and expected.stage == "before":
        if claims["result"] != "absent" or claims["digest"] is not None:
            raise EvidenceDenied("WRONG_PACKAGE_STATE")
        result = "ABSENT_PROVISIONAL"
    else:
        if (claims["result"] != "private"
                or (claims["digest"] is not None if expected.stage == "before"
                    else claims["digest"] != expected.digest)):
            raise EvidenceDenied("WRONG_PACKAGE_STATE")
        result = "TARGET_PRIVATE"
    if not replay.consume(key_id, claims["nonce"]):
        raise EvidenceDenied("REPLAYED_EVIDENCE")
    return result
