"""Pinned Ed25519 trust anchors for GHCR evidence issuers - deliberately EMPTY.

While this mapping is empty, every v2 ``preflight``/``push`` gate fails closed
with ``NO_TRUSTED_ISSUER``. Activating an issuer requires a separately approved,
reviewed change that pins the raw 32-byte public key of a key pair generated
outside GitHub, CI and any chat. Never pin test keys; never accept keys from
workflow inputs, environment variables or evidence documents.
"""
from __future__ import annotations

import re
from types import MappingProxyType
from typing import Mapping

_KEY_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}\Z")

# key_id -> raw 32-byte Ed25519 public key. EMPTY ON PURPOSE.
_PINNED: dict[str, bytes] = {}


class TrustDenied(RuntimeError):
    """Fixed-code denial for an invalid pinned trust configuration."""


def trusted_issuers() -> Mapping[str, bytes]:
    """Return an immutable, validated copy of the pinned issuer keys."""
    validated: dict[str, bytes] = {}
    for key_id, public_key in _PINNED.items():
        if (not isinstance(key_id, str) or not _KEY_ID.fullmatch(key_id)
                or not isinstance(public_key, bytes) or len(public_key) != 32):
            raise TrustDenied("INVALID_TRUST_PIN")
        validated[key_id] = public_key
    return MappingProxyType(validated)
