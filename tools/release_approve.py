"""Owner-terminal helper: one call from release facts to the three signed approval inputs.

Runs on the owner's own terminal (for example Unraid), never in CI and never in a chat session.
It wraps the project's own ``release_tools.cli approval-payload`` and the owner's ``openssl``:

  checkout checks -> payload -> pinned-key check -> owner confirmation -> sign -> verify -> output

Security properties:
- The private key is only ever passed as a path to ``openssl``; this program never reads it,
  never sees the passphrase and never writes either to disk or to the output.
- The project's ``release_tools`` code runs BEFORE the passphrase prompt and only from a clean
  checkout whose HEAD equals the approved commit and whose tag is lightweight on that commit.
- The public key must hash to the fingerprint pinned in the project's ``release_tools/lib.py``.
- Signing needs the owner to retype the tag. Signing IS the consent to the public Sigstore log
  because that consent is part of the signed payload. There is no ``--yes`` option.
- Nothing is uploaded, started or published. The output only contains public values.

Two payload kinds are supported, matching the project's own ``release_tools``:
- container image (no IDs): payload binds ``image_digest``;
- ZIP release (``--release-id`` and ``--asset-id`` given): payload binds ``artifact_sha256``,
  ``draft_release_id`` and ``asset_id``. Both IDs are required together; mixing kinds is refused.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import shutil
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TAG = re.compile(r"v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)")
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
FINGERPRINT = re.compile(r"[0-9a-f]{64}")
ED25519_SPKI_PREFIX = bytes.fromhex("302a300506032b6570032100")
NUMERIC_ID = re.compile(r"[1-9][0-9]{0,14}")
PAYLOAD_KEYS = ("ref", "source_commit", "image_digest", "expires_at")
ZIP_PAYLOAD_KEYS = ("ref", "source_commit", "artifact_sha256", "draft_release_id", "asset_id", "expires_at")
ID_FIELDS = ("draft_release_id", "asset_id")


class ApprovalError(Exception):
    """Any refusal. Nothing was uploaded or published."""


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def check_inputs(tag: str, commit: str, digest: str) -> None:
    if not isinstance(tag, str) or not TAG.fullmatch(tag):
        raise ApprovalError("Tag must look like v1.2.3")
    if not isinstance(commit, str) or not SHA.fullmatch(commit):
        raise ApprovalError("Commit must be 40 lowercase hex characters")
    if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
        raise ApprovalError("Digest must be sha256: plus 64 lowercase hex characters")


def check_ids(release_id, asset_id) -> tuple[int, int] | None:
    """Both IDs or neither. Returns the integers, or None for a container-image approval."""
    if release_id is None and asset_id is None:
        return None
    if release_id is None or asset_id is None:
        raise ApprovalError("--release-id and --asset-id must be given together")
    for name, value in (("Release ID", release_id), ("Asset ID", asset_id)):
        if not isinstance(value, str) or not NUMERIC_ID.fullmatch(value):
            raise ApprovalError(f"{name} must be a positive decimal number without leading zero")
    return int(release_id), int(asset_id)


def _run(cmd: list[str], *, cwd: Path | None = None, interactive: bool = False,
         env: dict | None = None) -> str:
    try:
        if interactive:  # openssl asks for the passphrase on the terminal; do not capture it
            proc = subprocess.run(cmd, cwd=cwd, env=env, check=False)
            out = ""
        else:
            proc = subprocess.run(cmd, cwd=cwd, env=env, check=False, capture_output=True, text=True)
            out = proc.stdout
    except OSError as exc:
        raise ApprovalError(f"Cannot run {cmd[0]}: {exc}") from exc
    if proc.returncode != 0:
        detail = "" if interactive else (proc.stderr or "").strip()[-300:]
        raise ApprovalError(f"{' '.join(cmd[:3])} failed (exit {proc.returncode}) {detail}".strip())
    return out


def _tool_env() -> dict:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"  # keep the checked-out repository clean
    return env


def check_checkout(repo: Path, tag: str, commit: str) -> None:
    """Project code only runs from exactly the approved, clean state."""
    if not (repo / "release_tools" / "cli.py").is_file():
        raise ApprovalError("repo-dir has no release_tools/cli.py")
    head = _run(["git", "-C", str(repo), "rev-parse", "HEAD"]).strip()
    if head != commit:
        raise ApprovalError(f"Checkout HEAD {head[:12]} is not the approved commit {commit[:12]}")
    if _run(["git", "-C", str(repo), "status", "--porcelain"]).strip():
        raise ApprovalError("Checkout is not clean (modified or untracked files)")
    kind = _run(["git", "-C", str(repo), "cat-file", "-t", f"refs/tags/{tag}"]).strip()
    if kind != "commit":
        raise ApprovalError(f"Tag {tag} must be lightweight (object type commit), found {kind}")
    target = _run(["git", "-C", str(repo), "rev-parse", f"refs/tags/{tag}^{{commit}}"]).strip()
    if target != commit:
        raise ApprovalError(f"Tag {tag} points to {target[:12]}, not to {commit[:12]}")


def pinned_fingerprint(repo: Path) -> str:
    code = "from release_tools import lib; print(lib.TRUSTED_APPROVER_ED25519_PUBLIC_KEY_SHA256)"
    value = _run([sys.executable, "-c", code], cwd=repo, env=_tool_env()).strip()
    if not FINGERPRINT.fullmatch(value):
        raise ApprovalError("No valid trusted approver fingerprint is pinned in release_tools/lib.py")
    return value


def public_key_raw(pub_pem: Path) -> bytes:
    der = subprocess.run(["openssl", "pkey", "-pubin", "-in", str(pub_pem), "-outform", "DER"],
                         check=False, capture_output=True)
    if der.returncode != 0:
        raise ApprovalError("openssl could not read the public key file (PEM, Ed25519)")
    raw = der.stdout
    if not raw.startswith(ED25519_SPKI_PREFIX) or len(raw) != len(ED25519_SPKI_PREFIX) + 32:
        raise ApprovalError("Public key is not a raw Ed25519 key")
    return raw[len(ED25519_SPKI_PREFIX):]


def read_payload(path: Path, *, tag: str, commit: str, digest: str,
                 ids: tuple[int, int] | None = None) -> tuple[bytes, dict]:
    raw = path.read_bytes()
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise ApprovalError("Payload is not valid JSON") from exc
    keys = PAYLOAD_KEYS if ids is None else ZIP_PAYLOAD_KEYS
    if not isinstance(doc, dict) or any(key not in doc for key in keys):
        raise ApprovalError("Payload misses expected fields")
    if ids is None:
        if any(key in doc for key in ID_FIELDS) or "artifact_sha256" in doc:
            raise ApprovalError("Payload is a ZIP release approval; pass --release-id and --asset-id")
        digest_ok = doc["image_digest"] == digest
    else:
        if "image_digest" in doc:
            raise ApprovalError("Payload is a container approval; do not pass release or asset IDs")
        digest_ok = (doc["artifact_sha256"] == digest
                     and all(type(doc[k]) is int and doc[k] == v for k, v in zip(ID_FIELDS, ids)))
    if (doc["ref"] != f"refs/tags/{tag}" or doc["source_commit"] != commit
            or not digest_ok or type(doc["expires_at"]) is not int):
        raise ApprovalError("Payload does not match tag, commit, digest or IDs")
    return raw, doc


def confirm(tag: str, commit: str, digest: str, expires_at: int, *, ask=input, out=sys.stderr,
            ids: tuple[int, int] | None = None) -> None:
    left = max(0, expires_at - int(time.time()))
    print("\nYou are about to sign an approval that includes consent to a PUBLIC, "
          "irreversible Sigstore log entry.", file=out)
    print(f"  tag     {tag}\n  commit  {commit}\n  digest  {digest}", file=out)
    if ids is not None:
        print(f"  draft   {ids[0]}\n  asset   {ids[1]}", file=out)
    print(f"  valid   {left // 60} min {left % 60} s", file=out)
    try:
        answer = ask(f"Type the tag ({tag}) to sign, anything else aborts: ")
    except (EOFError, KeyboardInterrupt) as exc:
        raise ApprovalError("Aborted: nothing was signed") from exc
    if answer.strip() != tag:
        raise ApprovalError("Aborted: nothing was signed")


def run(args, *, ask=input, now=time.time) -> dict:
    check_inputs(args.tag, args.commit, args.digest)
    ids = check_ids(getattr(args, "release_id", None), getattr(args, "asset_id", None))
    repo, key, pub = Path(args.repo_dir), Path(args.key), Path(args.pub)
    if not key.is_file() or not pub.is_file():
        raise ApprovalError("Key file or public key file not found "
                            "(create the public key once: openssl pkey -in KEY -pubout -out PUB)")
    check_checkout(repo, args.tag, args.commit)

    pub_raw = public_key_raw(pub)
    if hashlib.sha256(pub_raw).hexdigest() != pinned_fingerprint(repo):
        raise ApprovalError("Public key does not match the fingerprint pinned in release_tools/lib.py")

    work = Path(tempfile.mkdtemp(prefix="release-approve-", dir=args.work_dir))
    work.chmod(0o700)
    payload_file, to_sign, sig_file = work / "approval.json", work / "approval-to-sign.bin", work / "approval.sig"
    id_args = [] if ids is None else ["--release-id", str(ids[0]), "--asset-id", str(ids[1])]
    _run([sys.executable, "-m", "release_tools.cli", "approval-payload", "--tag", args.tag,
          "--commit", args.commit, "--digest", args.digest, *id_args, "--output", str(payload_file),
          "--sign-input", str(to_sign)], cwd=repo, env=_tool_env())
    raw_payload, doc = read_payload(payload_file, tag=args.tag, commit=args.commit, digest=args.digest,
                                    ids=ids)

    if getattr(args, "dry_run", False):
        # Everything above is verified; stop before any prompt, signature or output file.
        shutil.rmtree(work, ignore_errors=True)
        return {"dry_run": True}

    confirm(args.tag, args.commit, args.digest, doc["expires_at"], ask=ask, ids=ids)
    _run(["openssl", "pkeyutl", "-sign", "-inkey", str(key), "-rawin", "-in", str(to_sign),
          "-out", str(sig_file)], interactive=True)
    signature = sig_file.read_bytes()
    if len(signature) != 64:
        raise ApprovalError("Signature has an unexpected length")
    _run(["openssl", "pkeyutl", "-verify", "-pubin", "-inkey", str(pub), "-rawin", "-in", str(to_sign),
          "-sigfile", str(sig_file)])
    remaining = doc["expires_at"] - int(now())
    if remaining <= 0:
        raise ApprovalError("Approval already expired; run again")

    values = {
        "approval_payload_b64": b64url(raw_payload),
        "approval_signature_b64": b64url(signature),
        "approval_public_key_b64": b64url(pub_raw),
    }
    out_file = work / "approval-inputs.txt"
    fd = os.open(out_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as handle:
        for name, value in values.items():
            handle.write(f"{name}={value}\n")
    return {"values": values, "file": out_file, "remaining": remaining, "work_dir": work}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Create and locally verify the three signed approval inputs")
    ap.add_argument("--repo-dir", required=True, help="clean checkout of the project repo at the approved commit")
    ap.add_argument("--tag", required=True)
    ap.add_argument("--commit", required=True)
    ap.add_argument("--digest", required=True)
    ap.add_argument("--release-id", default=None,
                    help="ZIP releases only: numeric ID of the draft release (with --asset-id)")
    ap.add_argument("--asset-id", default=None,
                    help="ZIP releases only: numeric ID of the uploaded ZIP asset (with --release-id)")
    ap.add_argument("--key", required=True, help="encrypted Ed25519 private key (PEM); only passed to openssl")
    ap.add_argument("--pub", required=True, help="matching public key (PEM)")
    ap.add_argument("--work-dir", default=None, help="parent for the temporary folder (default: system temp)")
    ap.add_argument("--dry-run", action="store_true",
                    help="run all checks, then stop: no tag prompt, no passphrase, nothing signed or written")
    args = ap.parse_args(argv)
    try:
        result = run(args, ask=lambda prompt: input(prompt))
    except ApprovalError as exc:
        print(f"release-approve DENIED (nothing uploaded or published): {exc}", file=sys.stderr)
        return 1
    if result.get("dry_run"):
        print("\nDRY RUN OK: all checks passed. Nothing was signed, no approval was created.", file=sys.stderr)
        return 0
    print(f"\nSignature verified locally. Valid for {result['remaining'] // 60} min "
          f"{result['remaining'] % 60} s. Values below are public; they are also in:\n  {result['file']}\n",
          file=sys.stderr)
    for name, value in result["values"].items():
        print(f"{name}={value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
