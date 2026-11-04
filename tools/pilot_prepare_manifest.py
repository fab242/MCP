"""Build a test-only Release Contract v1 manifest from a verified draft snapshot.

Reads local files, never connects to GitHub or signs, uploads or publishes data.
This test artifact must never be installed as a Home Assistant resource.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

from bridge.manifest import parse_manifest

REPOSITORY = "fab242/MCP"
PROJECT = "MCP"
TAG = "v0.0.1"
ARTIFACT_NAME = "pilot-card.js"
BUNDLE_NAME = "release-manifest.sigstore.json"
MAX_ASSET = 1024 * 1024
SHA = re.compile(r"[0-9a-f]{40}")


class PilotError(ValueError):
    """Safe, generic validation failure; no credentials in messages."""


def _unique_keys(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise PilotError("Duplicate JSON key")
        result[k] = v
    return result


def load_draft(raw: bytes) -> dict:
    if not isinstance(raw, bytes) or len(raw) > MAX_ASSET:
        raise PilotError("Draft JSON absent or too large")
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise PilotError("Invalid draft JSON") from exc
    if not isinstance(obj, dict):
        raise PilotError("Draft metadata must be an object")
    return obj


def _int_id(value):
    return type(value) is int and 1 <= value <= 999_999_999_999_999


def check_draft(
    draft: dict, payload: bytes, *,
    tag: str, source_commit: str, release_id: int, asset_id: int
) -> str:
    if (not isinstance(draft, dict) or tag != TAG or not isinstance(source_commit, str)
            or not SHA.fullmatch(source_commit) or not _int_id(release_id)
            or not _int_id(asset_id)):
        raise PilotError("Unexpected pilot ref, commit or ID")
    if (type(draft.get("id")) is not int or draft["id"] != release_id
            or draft.get("tag_name") != TAG
            or draft.get("target_commitish") != source_commit
            or draft.get("draft") is not True
            or draft.get("prerelease") is not False):
        raise PilotError("Expected exactly the approved unpublished draft at the signed commit")
    if not isinstance(payload, bytes) or not 0 < len(payload) <= MAX_ASSET:
        raise PilotError("Invalid test-only artifact")
    if not isinstance(draft.get("assets"), list) or len(draft["assets"]) != 1:
        raise PilotError("Draft must contain exactly one uploaded pilot artifact")
    asset = draft["assets"][0]
    if (not isinstance(asset, dict) or type(asset.get("id")) is not int
            or asset["id"] != asset_id or asset.get("name") != ARTIFACT_NAME
            or asset.get("state") != "uploaded"
            or type(asset.get("size")) is not int or asset["size"] != len(payload)):
        raise PilotError("Draft asset ID, name, state or size mismatch")
    digest = "sha256:" + hashlib.sha256(payload).hexdigest()
    if asset.get("digest") != digest:
        raise PilotError("Actual uploaded asset digest differs from local artifact")
    # Require GitHub's server-side digest; no optional/missing digest bypass.
    return digest


def build_manifest(
    draft: dict, payload: bytes, *,
    tag: str, source_commit: str, release_id: int, asset_id: int
) -> bytes:
    digest = check_draft(
        draft, payload, tag=tag, source_commit=source_commit,
        release_id=release_id, asset_id=asset_id
    )
    manifest = {
        "schema_version": 1,
        "project_id": PROJECT,
        "source_repository": REPOSITORY,
        "source_commit": source_commit,
        "version": "0.0.1",
        "target": "ha_card",
        "artifact": {
            "type": "release_asset", "asset_id": asset_id,
            "filename": ARTIFACT_NAME, "digest": digest
        },
        "signature": {"type": "sigstore_bundle", "artifact": BUNDLE_NAME},
        "compatibility": {"min_ha_version": "2026.10.0"},
        "activation": {"restart_required": False, "reload_required": False},
        "rollback": {"supported": False, "requires_backup": False},
    }
    raw = (json.dumps(manifest, sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode("utf-8")
    parse_manifest(raw)  # Release Contract v1 schema is the final structural check.
    return raw


def main(argv=None):
    parser = argparse.ArgumentParser(description="Offline test-manifest preparation; NEVER publish or install")
    parser.add_argument("--release-json", type=Path, required=True)
    parser.add_argument("--artifact", type=Path, required=True)
    parser.add_argument("--release-id", type=int, required=True)
    parser.add_argument("--asset-id", type=int, required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.artifact.name != ARTIFACT_NAME or not args.artifact.is_file():
            raise PilotError("Only test pilot-card.js is allowed")
        data = build_manifest(
            load_draft(args.release_json.read_bytes()),
            args.artifact.read_bytes(), tag=args.tag, source_commit=args.commit,
            release_id=args.release_id, asset_id=args.asset_id
        )
        args.output.write_bytes(data)
    except (OSError, PilotError, ValueError) as exc:
        print("Pilot manifest rejected (no GitHub action taken): " + str(exc), file=sys.stderr)
        return 1
    print("Test-only draft manifest structurally valid; NOT signed or installable")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
