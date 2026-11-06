"""Out-of-band operator permit issuer. NEVER run inside MCP/authority containers.

Consumes a PREEXISTING operator Ed25519 private key (no key generation).
Creates a single immutable signed request file in a private operator folder.
The file must be transferred to the authority's read-only inbox using a
separately approved, authenticated out-of-band channel; no HTTP upload here.
"""
from __future__ import annotations
import argparse
import os
import re
import secrets
import stat
import time
from pathlib import Path
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from .core import Denied, load_targets
from .operator import sign_permit
from .secure import Permit

REQUEST = re.compile(r'[0-9a-f]{32}\Z')

def issue(*, signing_key: Path, output_dir: Path, allowlist: Path,
          authority_id: str, request_id: str, name: str, action: str,
          ttl: int = 60, now: int | None = None) -> Path:
    if not isinstance(request_id, str) or not REQUEST.fullmatch(request_id):
        raise Denied('A precise 128-bit request ID is required')
    if action not in ('start', 'stop') or type(ttl) is not int or not 1 <= ttl <= 120:
        raise Denied('Invalid operation or TTL')
    if not authority_id or len(authority_id) > 128:
        raise Denied('Invalid authority identity')
    signing_key, output_dir = Path(signing_key), Path(output_dir)
    if (signing_key.is_symlink() or output_dir.is_symlink()
            or not signing_key.is_file() or not output_dir.is_dir()):
        raise Denied('Operator paths must exist and not be symlinks')
    key_info, dir_info = signing_key.stat(), output_dir.stat()
    if (stat.S_IMODE(key_info.st_mode) != 0o600
            or stat.S_IMODE(dir_info.st_mode) != 0o700
            or key_info.st_uid != os.getuid() or dir_info.st_uid != os.getuid()):
        raise Denied('Signing key must be owned 0600; output directory owned 0700')
    targets = load_targets(Path(allowlist))
    if name not in targets:
        raise Denied('Operator target not allowlisted')
    signer = serialization.load_pem_private_key(signing_key.read_bytes(), password=None)
    if not isinstance(signer, Ed25519PrivateKey):
        raise Denied('Operator key must be Ed25519')
    issued = int(time.time()) if now is None else now
    permit = Permit(authority_id, request_id, name, targets[name], action,
                    issued, issued + ttl, secrets.token_hex(32))
    signed = sign_permit(permit, signer, issued)
    if len(signed) > 4096:
        raise Denied('Signed envelope too large')
    directory_fd = os.open(output_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    fd = None
    created = False
    filename = request_id + '.json'
    try:
        fd = os.open(filename, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=directory_fd)
        created = True
        os.write(fd, signed)
        os.fsync(fd)
        os.close(fd)
        fd = None
        os.fsync(directory_fd)
    except Exception:
        if fd is not None:
            os.close(fd)
        if created:
            try:
                os.unlink(filename, dir_fd=directory_fd)
            except FileNotFoundError:
                pass
        raise
    finally:
        os.close(directory_fd)
    return output_dir / filename


def main() -> None:
    parser = argparse.ArgumentParser(description='Sign one separate operator Docker action')
    parser.add_argument('--signing-key', required=True, type=Path)
    parser.add_argument('--output-dir', required=True, type=Path)
    parser.add_argument('--allowlist', required=True, type=Path)
    parser.add_argument('--authority-id', required=True)
    parser.add_argument('--request-id', required=True)
    parser.add_argument('--container', required=True)
    parser.add_argument('--action', required=True, choices=('start','stop'))
    parser.add_argument('--ttl', type=int, default=60)
    args = parser.parse_args()
    issue(signing_key=args.signing_key, output_dir=args.output_dir,
          allowlist=args.allowlist, authority_id=args.authority_id,
          request_id=args.request_id, name=args.container,
          action=args.action, ttl=args.ttl)
    print('Signed permit created locally; no key or permit body printed.')

if __name__ == '__main__':
    main()
