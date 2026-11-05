"""Offline external Ed25519 approval gate for the manual private Sigstore pilot.

No signing ability and no production trust anchor is distributed in this PR.
An independent future PR must pin the public-key fingerprint. Never read a
trust fingerprint from dispatch inputs, env vars, repository variables or draft.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from tools.pilot_prepare_manifest import (
    REPOSITORY, TAG, PilotError, check_draft, load_draft,
)

# FAIL CLOSED. Set only by a separately authorized code PR that pins an
# independently approved PUBLIC key fingerprint. No private key is stored here.
TRUSTED_APPROVER_ED25519_PUBLIC_KEY_SHA256 = "cfd978f03831869739119286ea3243db271683d99420850b5a4284c0915028cd"
DOMAIN = b"MCP-SIGSTORE-PILOT-EXTERNAL-APPROVAL-V1\x00"
PURPOSE = "private-sigstore-pilot-public-log-and-signature-v1"
WORKFLOW = ".github/workflows/private-sigstore-pilot.yml"
FIELDS = frozenset({
    "schema_version", "purpose", "repository", "workflow", "event", "ref",
    "source_commit", "draft_release_id", "asset_id", "artifact_sha256",
    "public_log_consent", "issued_at", "expires_at", "nonce",
})
SHA = re.compile(r"[a-f0-9]{40}")
DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
NONCE = re.compile(r"[a-f0-9]{32}")
B64URL = re.compile(r"[A-Za-z0-9_-]+")


def _reject(message="Invalid external signing approval"):
    raise PilotError(message)


def _decode(value: str, *, limit: int) -> bytes:
    if not isinstance(value, str) or not 1 <= len(value) <= limit * 2:
        _reject()
    if not B64URL.fullmatch(value):
        _reject()
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (ValueError, base64.binascii.Error):
        _reject()
    if not 1 <= len(raw) <= limit or base64.urlsafe_b64encode(raw).decode().rstrip("=") != value:
        _reject()
    return raw


def _no_duplicates(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            _reject("Duplicate approval JSON key")
        out[key] = value
    return out


def _strict_json(raw: bytes) -> dict:
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicates,
                         parse_constant=lambda _value: _reject())
    except (ValueError, UnicodeError, json.JSONDecodeError):
        _reject()
    if not isinstance(obj, dict) or set(obj) != FIELDS:
        _reject()
    # Sign the one exact unambiguous JSON representation, not rewritten data.
    canonical = json.dumps(obj, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=True, allow_nan=False).encode("utf-8")
    if canonical != raw:
        _reject("Noncanonical approval payload")
    return obj


def verify_approval(
    payload_b64: str, signature_b64: str, public_key_b64: str, *,
    draft: dict, artifact: bytes, tag_ref: dict,
    tag: str, commit: str, release_id: int, asset_id: int, now: int | None = None
) -> dict:
    # 1. No configured independent trusted signer -> reject even valid signatures.
    fingerprint = TRUSTED_APPROVER_ED25519_PUBLIC_KEY_SHA256
    if not isinstance(fingerprint, str) or not re.fullmatch(r"[a-f0-9]{64}", fingerprint):
        _reject("No independent approval trust anchor is pinned")
    public_key = _decode(public_key_b64, limit=32)
    signature = _decode(signature_b64, limit=64)
    if len(public_key) != 32 or len(signature) != 64:
        _reject()
    if hashlib.sha256(public_key).hexdigest() != fingerprint:
        _reject("Untrusted approval key")

    # 2. The signature validates raw canonical bytes with protocol separation.
    raw = _decode(payload_b64, limit=4096)
    try:
        Ed25519PublicKey.from_public_bytes(public_key).verify(signature, DOMAIN + raw)
    except (ValueError, InvalidSignature):
        _reject("Invalid external approval signature")
    doc = _strict_json(raw)

    # 3. Check object type, immutable scope, the public-log disclosure consent,
    #    and a short expiry window. Python bool is an int subclass: reject it.
    if type(doc["schema_version"]) is not int or doc["schema_version"] != 1:
        _reject()
    if (doc["purpose"] != PURPOSE or doc["repository"] != REPOSITORY
            or doc["workflow"] != WORKFLOW or doc["event"] != "workflow_dispatch"
            or doc["ref"] != "refs/tags/" + TAG or doc["ref"] != "refs/tags/" + tag
            or doc["source_commit"] != commit or not isinstance(commit, str)
            or not SHA.fullmatch(commit)
            or type(doc["draft_release_id"]) is not int
            or doc["draft_release_id"] != release_id
            or type(doc["asset_id"]) is not int or doc["asset_id"] != asset_id
            or doc["public_log_consent"] is not True
            or not isinstance(doc["nonce"], str) or not NONCE.fullmatch(doc["nonce"])):
        _reject("Approval scope does not match the requested operation")
    issued, expires = doc["issued_at"], doc["expires_at"]
    moment = int(time.time()) if now is None else now
    if (type(issued) is not int or type(expires) is not int
            or type(moment) is not int or expires <= issued or expires - issued > 900
            or issued > moment + 60 or moment < issued - 60 or moment >= expires):
        _reject("Approval expired or outside allowed time window")

    # 4. Verify external GitHub tag snapshot is a LIGHTWEIGHT commit tag. This
    #    is a read-only independent API response, not draft.target_commitish.
    if (not isinstance(tag_ref, dict) or tag_ref.get("ref") != "refs/tags/" + TAG
            or not isinstance(tag_ref.get("object"), dict)
            or tag_ref["object"].get("type") != "commit"
            or tag_ref["object"].get("sha") != commit):
        _reject("Current GitHub tag does not bind to the approved commit")

    # 5. Re-check GitHub server-provided SHA-256, size, ID, commit and draft.
    digest = check_draft(draft, artifact, tag=tag, source_commit=commit,
                         release_id=release_id, asset_id=asset_id)
    if doc["artifact_sha256"] != digest or not DIGEST.fullmatch(doc["artifact_sha256"]):
        _reject("Approved digest does not match actual uploaded artifact")
    return doc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Read-only external approval gate; no OIDC or signing")
    ap.add_argument("--release-json", type=Path, required=True)
    ap.add_argument("--tag-ref-json", type=Path, required=True)
    ap.add_argument("--artifact", type=Path, required=True)
    ap.add_argument("--release-id", type=int, required=True)
    ap.add_argument("--asset-id", type=int, required=True)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--commit", required=True)
    args = ap.parse_args(argv)
    try:
        if args.artifact.name != "pilot-card.js":
            _reject("Only the inert pilot fixture may be approved")
        snapshot = load_draft(args.release_json.read_bytes())
        tag_snapshot = json.loads(args.tag_ref_json.read_bytes(), object_pairs_hook=_no_duplicates)
        verify_approval(
            os.environ.get("PILOT_APPROVAL_PAYLOAD_B64", ""),
            os.environ.get("PILOT_APPROVAL_SIGNATURE_B64", ""),
            os.environ.get("PILOT_APPROVAL_PUBLIC_KEY_B64", ""),
            draft=snapshot, artifact=args.artifact.read_bytes(),
            tag_ref=tag_snapshot, tag=args.tag, commit=args.commit,
            release_id=args.release_id, asset_id=args.asset_id
        )
    except (PilotError, ValueError, OSError, UnicodeError, KeyError) as exc:
        # Avoid logging raw proofs/keys/other sensitive context.
        print("External approval gate DENIED: " + str(exc), file=sys.stderr)
        return 1
    print("External independent Ed25519 signing approval verified; no signing was performed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
