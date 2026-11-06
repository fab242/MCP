"""Out-of-band operator approval signer; never exposed as an MCP tool."""
from __future__ import annotations
import argparse
import os
import secrets
import stat
import time
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .core import ApprovalStore, Denied, load_targets

def issue(config: Path, database: Path, signing_key: Path, name: str,
          action: str, ttl: int = 60, now: int | None = None) -> None:
    targets = load_targets(config)
    if name not in targets or action not in ('start', 'stop') or not (1 <= ttl <= 120):
        raise Denied('Invalid operator approval')
    if signing_key.is_symlink() or stat.S_IMODE(signing_key.stat().st_mode) != 0o600:
        raise Denied('Operator signing key must be an unlinked 0600 file')
    signer = serialization.load_pem_private_key(signing_key.read_bytes(), password=None)
    if not isinstance(signer, Ed25519PrivateKey):
        raise Denied('Expected Ed25519 key')
    issued = int(time.time()) if now is None else now
    expires = issued + ttl
    nonce = secrets.token_hex(32)
    cid = targets[name]
    signature = signer.sign(ApprovalStore.message(name, cid, action, issued, expires, nonce))
    store = ApprovalStore(database, signer.public_key())
    with store._open() as db:
        db.execute('INSERT INTO approvals(name,cid,action,issued,expires,nonce,signature) VALUES(?,?,?,?,?,?,?)',
                   (name, cid, action, issued, expires, nonce, signature))

def main() -> None:
    parser = argparse.ArgumentParser(description='Grant one signed local Docker action')
    parser.add_argument('--allowlist', type=Path, required=True)
    parser.add_argument('--database', type=Path, required=True)
    parser.add_argument('--signing-key', type=Path, required=True)
    parser.add_argument('--container', required=True)
    parser.add_argument('--action', choices=('start', 'stop'), required=True)
    parser.add_argument('--ttl', type=int, default=60)
    args = parser.parse_args()
    issue(args.allowlist, args.database, args.signing_key, args.container, args.action, args.ttl)
    print('One signed operator approval recorded; no credential printed.')

if __name__ == '__main__':
    main()
