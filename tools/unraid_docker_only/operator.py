"""Operator-side detached Ed25519 signing, never exposed over MCP or authority HTTP."""
from __future__ import annotations
import json
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from .secure import Permit
from .core import Denied

def sign_permit(permit: Permit, signer: Ed25519PrivateKey, now: int) -> bytes:
    if not isinstance(signer, Ed25519PrivateKey):
        raise Denied('Operator Ed25519 private key is required')
    permit.validate(permit.authority_id, now)
    return json.dumps({'permit': permit.__dict__,
        'signature': signer.sign(permit.canonical()).hex()},
        sort_keys=True, separators=(',', ':')).encode()
