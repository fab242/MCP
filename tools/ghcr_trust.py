"""Pinned Ed25519 trust anchors for GHCR evidence issuers.

Exactly one issuer is pinned (R3 approval 09.11.2026): ``fab242-ghcr-issuer-2026-11``.
Its key pair was generated locally by the owner on a private, non-exported
Unraid path, outside GitHub, CI and any chat; only the raw 32-byte PUBLIC key
is stored here. The private key never enters this repository.

Every pinned key must also carry its SHA-256 fingerprint as an independent
second encoding; any mismatch, unknown or malformed entry fails closed with
``INVALID_TRUST_PIN``. An empty mapping fails closed with ``NO_TRUSTED_ISSUER``
in the gate. Never pin test keys; never accept keys from workflow inputs,
environment variables or evidence documents. Rotation or removal requires a
separately approved, reviewed change.

This issuer key is deliberately separate from the Sigstore-pilot approver key
pinned in ``tools/pilot_verify_approval.py`` (fingerprint ``cfd978f0...``).
"""
from __future__ import annotations

import hashlib
import re
from types import MappingProxyType
from typing import Mapping

_KEY_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}\Z")
_FINGERPRINT = re.compile(r"[0-9a-f]{64}\Z")

# key_id -> raw 32-byte Ed25519 public key.
_PINNED: dict[str, bytes] = {
    "fab242-ghcr-issuer-2026-11": bytes.fromhex(
        "7aaf22222dfc9df78b3b3e01f6d50a21721016615b4dee2c7bee1f95e66203be"),
}

# key_id -> SHA-256 of the raw public key (independently computed by the owner).
_PINNED_FINGERPRINTS: dict[str, str] = {
    "fab242-ghcr-issuer-2026-11":
        "be146bf55951c0d91ef6a07efc15878fef6782bd5d89d59ebe44c0a9c3b53039",
}


class TrustDenied(RuntimeError):
    """Fixed-code denial for an invalid pinned trust configuration."""


def trusted_issuers() -> Mapping[str, bytes]:
    """Return an immutable, validated copy of the pinned issuer keys."""
    if set(_PINNED) != set(_PINNED_FINGERPRINTS):
        raise TrustDenied("INVALID_TRUST_PIN")
    validated: dict[str, bytes] = {}
    for key_id, public_key in _PINNED.items():
        fingerprint = _PINNED_FINGERPRINTS.get(key_id)
        if (not isinstance(key_id, str) or not _KEY_ID.fullmatch(key_id)
                or not isinstance(public_key, bytes) or len(public_key) != 32
                or not isinstance(fingerprint, str)
                or not _FINGERPRINT.fullmatch(fingerprint)
                or hashlib.sha256(public_key).hexdigest() != fingerprint):
            raise TrustDenied("INVALID_TRUST_PIN")
        validated[key_id] = public_key
    return MappingProxyType(validated)
