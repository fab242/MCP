"""Local GHCR evidence issuer for the handoff v2 - runs ONLY on the user's machine.

Never run this in GitHub Actions, CI or on a shared host. It

1. derives the v2 challenge from the challenge run P identity typed in by the
   user (run id, attempt, source SHA). It needs no Actions access: a wrong
   value only produces evidence that the consumer rejects,
2. performs the complete owner-namespace observation of PR #27
   (``check_local_ghcr_inventory.observe``) with a classic PAT
   (``read:packages`` only) that is read via ``getpass`` - never from argv,
   environment variables or files - and is never printed or stored,
3. refuses unless the observation matches the mode (``bootstrap`` needs the
   target absent, ``publish`` needs it private; both controls private),
4. reserves (challenge, nonce) in the local SQLite ledger of PR #30 BEFORE
   signing, so every challenge is signed at most once (a crash only burns it),
5. signs the unchanged v1 evidence schema with a local Ed25519 key from a
   private (0600/0400, owned, non-symlink) PKCS#8 PEM file and self-verifies
   the document with the unchanged verifier before printing it.

stdout carries only the evidence document (non-secret). stderr carries the
derived challenge so it can be compared with the challenge run's output.
Every denial is a fixed code. No key generation, no network beyond the
read-only GitHub API calls of the observation, no workflow dispatch.
"""
from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import os
import re
import secrets
import stat
import sys
import time
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools import check_local_ghcr_inventory as inventory
from tools import ghcr_packages
from tools import ghcr_inventory_evidence as evidence
from tools.ghcr_replay_sqlite import ReplayStoreUnavailable, SQLiteAtomicReplay
from tools.ghcr_run_identity import (
    CHALLENGE_WORKFLOW_PATH, REPOSITORY, WORKFLOW_BRANCH, WORKFLOW_EVENT,
    RunRecord, derive_challenge,
)

MODES = ("bootstrap", "publish")
VALIDITY_SECONDS = evidence.MAX_AGE_SECONDS
LEDGER_GRACE_SECONDS = 60
MAX_KEY_FILE = 16 * 1024
ISSUE_CHALLENGE_DOMAIN = b"mcp:ghcr:issuer:challenge:v1\x00"
ISSUE_NONCE_DOMAIN = b"mcp:ghcr:issuer:nonce:v1\x00"
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_KEY_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}\Z")
_NONCE = re.compile(r"[0-9a-f]{32}\Z")
_MAX_RUN_ID = 10 ** 20 - 1


class IssueDenied(RuntimeError):
    """Fixed-code denial; never contains tokens, key material or inventory."""


def load_signing_key(path: str | os.PathLike[str], passphrase_prompt=getpass.getpass
                     ) -> Ed25519PrivateKey:
    """Load a private Ed25519 PKCS#8 PEM key from a strictly private file."""
    try:
        key_path = Path(path)
        if not key_path.is_absolute():
            raise IssueDenied("KEY_PATH_NOT_ABSOLUTE")
        info = key_path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) & 0o077 or info.st_nlink != 1
                or not 0 < info.st_size <= MAX_KEY_FILE):
            raise IssueDenied("UNSAFE_KEY_FILE")
        fd = os.open(key_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_CLOEXEC", 0))
        try:
            data = os.read(fd, MAX_KEY_FILE + 1)
        finally:
            os.close(fd)
    except IssueDenied:
        raise
    except (OSError, ValueError, TypeError):
        raise IssueDenied("KEY_UNAVAILABLE") from None
    if len(data) > MAX_KEY_FILE:
        raise IssueDenied("UNSAFE_KEY_FILE")
    try:
        try:
            key = serialization.load_pem_private_key(data, password=None)
        except TypeError:
            # Encrypted key: ask for the passphrase interactively, never via argv.
            passphrase = passphrase_prompt("Issuer key passphrase (not displayed): ")
            key = serialization.load_pem_private_key(
                data, password=passphrase.encode("utf-8"))
    except IssueDenied:
        raise
    except (ValueError, TypeError, UnicodeError, EOFError, KeyboardInterrupt):
        raise IssueDenied("KEY_UNAVAILABLE") from None
    if not isinstance(key, Ed25519PrivateKey):
        raise IssueDenied("WRONG_KEY_TYPE")
    return key


def _hash_key(domain: bytes, value: str) -> str:
    return hashlib.sha256(domain + value.encode("ascii")).hexdigest()


def challenge_for(run_id: int, run_attempt: int, source_sha: str) -> str:
    if (type(run_id) is not int or not 0 < run_id <= _MAX_RUN_ID
            or type(run_attempt) is not int or not 0 < run_attempt <= 9999
            or not isinstance(source_sha, str) or not _SHA.fullmatch(source_sha)):
        raise IssueDenied("INVALID_CHALLENGE_RUN")
    return derive_challenge(RunRecord(
        repository=REPOSITORY, path=CHALLENGE_WORKFLOW_PATH, run_id=run_id,
        run_attempt=run_attempt, head_sha=source_sha, head_branch=WORKFLOW_BRANCH,
        event=WORKFLOW_EVENT, status="completed", conclusion="success",
        created_at=0, updated_at=0,
    ))


def issue(*, challenge_run_id: int, challenge_run_attempt: int, source_sha: str,
          mode: str, key_id: str, signing_key: Ed25519PrivateKey, ledger, token: str,
          opener=None, now: int | None = None, nonce: str | None = None,
          package: str = ghcr_packages.LEGACY) -> bytes:
    """Observe, reserve, sign and self-verify one evidence document."""
    if mode not in MODES:
        raise IssueDenied("INVALID_MODE")
    if not isinstance(package, str) or package not in ghcr_packages.PACKAGES:
        raise IssueDenied("INVALID_PACKAGE")
    if not isinstance(key_id, str) or not _KEY_ID.fullmatch(key_id):
        raise IssueDenied("INVALID_KEY_ID")
    if not isinstance(signing_key, Ed25519PrivateKey):
        raise IssueDenied("WRONG_KEY_TYPE")
    challenge = challenge_for(challenge_run_id, challenge_run_attempt, source_sha)
    now = int(time.time()) if now is None else now
    nonce = secrets.token_hex(16) if nonce is None else nonce
    if type(now) is not int or now <= 0 or not isinstance(nonce, str) or not _NONCE.fullmatch(nonce):
        raise IssueDenied("INVALID_INPUT")
    try:
        outcome = inventory.observe(token, opener, package)
    except inventory.InventoryDenied as exc:
        raise IssueDenied("INVENTORY_" + str(exc)) from None
    if outcome != ("absent" if mode == "bootstrap" else "private"):
        raise IssueDenied("STATE_MISMATCH")
    # Reserve BEFORE signing: a crash afterwards only burns this challenge.
    try:
        reserved = ledger.claim_pair_once(
            _hash_key(ISSUE_CHALLENGE_DOMAIN, challenge),
            _hash_key(ISSUE_NONCE_DOMAIN, key_id + ":" + nonce),
            retain_until=now + VALIDITY_SECONDS + LEDGER_GRACE_SECONDS,
        )
    except ReplayStoreUnavailable:
        raise IssueDenied("LEDGER_UNAVAILABLE") from None
    except Exception:
        raise IssueDenied("LEDGER_UNAVAILABLE") from None
    if reserved is not True:
        raise IssueDenied("ALREADY_ISSUED")
    claims = {
        "repository": REPOSITORY, "namespace": evidence.NAMESPACE,
        "package": package, "source_sha": source_sha, "mode": mode,
        "stage": "before", "run_id": challenge_run_id,
        "run_attempt": challenge_run_attempt, "challenge": challenge, "nonce": nonce,
        "checked_at": now, "expires_at": now + VALIDITY_SECONDS,
        "identity_verified": True, "inventory_complete": True,
        "controls": {name: "private" for name in sorted(evidence.CONTROLS)},
        "result": outcome, "digest": None,
    }
    envelope = {"schema_version": evidence.SCHEMA_VERSION, "algorithm": "Ed25519",
                "key_id": key_id, "claims": claims}
    signature = signing_key.sign(evidence.SIGNATURE_DOMAIN + evidence._canonical(envelope))
    envelope["signature"] = base64.urlsafe_b64encode(signature).rstrip(b"=").decode("ascii")
    document = evidence._canonical(envelope)
    public_key = signing_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)
    try:
        evidence.verify_evidence(
            document, {key_id: public_key},
            evidence.ExpectedRun(source_sha=source_sha, mode=mode, stage="before",
                                 run_id=challenge_run_id,
                                 run_attempt=challenge_run_attempt,
                                 challenge=challenge, digest=None,
                                 package=package),
            now=now, replay=evidence.OfflineReplayLedger(),
        )
    except evidence.EvidenceDenied:
        raise IssueDenied("SELF_CHECK_FAILED") from None
    return document


def _positive(text: str, limit: int) -> int:
    if not re.fullmatch(r"[1-9][0-9]*", text or "") or int(text) > limit:
        raise argparse.ArgumentTypeError("invalid positive integer")
    return int(text)


def main(argv=None, *, prompt=getpass.getpass, opener=None, clock=time.time) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.ghcr_issue_evidence")
    parser.add_argument("--challenge-run-id", required=True,
                        type=lambda v: _positive(v, _MAX_RUN_ID))
    parser.add_argument("--challenge-run-attempt", required=True,
                        type=lambda v: _positive(v, 9999))
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--mode", choices=MODES, required=True)
    parser.add_argument("--package", choices=ghcr_packages.NAMES, required=True)
    parser.add_argument("--key-id", required=True)
    parser.add_argument("--key-file", required=True)
    parser.add_argument("--ledger", required=True,
                        help="absolute path inside a private 0700 directory")
    args = parser.parse_args(argv)
    token = ""
    try:
        challenge = challenge_for(args.challenge_run_id, args.challenge_run_attempt,
                                  args.source_sha)
        key = load_signing_key(args.key_file, prompt)
        try:
            ledger = SQLiteAtomicReplay(args.ledger)
        except ReplayStoreUnavailable:
            raise IssueDenied("LEDGER_UNAVAILABLE") from None
        print("ISSUER_CHALLENGE=" + challenge
              + "  (must equal GHCR_CHALLENGE of the challenge run)", file=sys.stderr)
        token = prompt("GitHub classic PAT (read:packages; not displayed): ")
        document = issue(
            challenge_run_id=args.challenge_run_id,
            challenge_run_attempt=args.challenge_run_attempt,
            source_sha=args.source_sha, mode=args.mode, key_id=args.key_id,
            signing_key=key, ledger=ledger, token=token, opener=opener,
            now=int(clock()), package=args.package,
        )
    except IssueDenied as exc:
        print("GHCR issuer denied: " + str(exc), file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("GHCR issuer denied: INPUT_UNAVAILABLE", file=sys.stderr)
        return 1
    finally:
        token = ""
    print(document.decode("ascii"))
    print("Evidence is valid for " + str(VALIDITY_SECONDS)
          + " seconds; dispatch the publish workflow now.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
