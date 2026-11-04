"""Check real keyless signature and local draft/asset binding, with no GitHub writes."""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path
from types import SimpleNamespace

from bridge.manifest import parse_manifest, InvalidManifest
from bridge.signatures import SigstoreVerifier, SignatureError
from tools.pilot_prepare_manifest import (
    ARTIFACT_NAME, BUNDLE_NAME, PROJECT, REPOSITORY, TAG, PilotError,
    check_draft, load_draft
)

POLICY = SimpleNamespace(
    repository=REPOSITORY, workflow=".github/workflows/private-sigstore-pilot.yml",
    event="workflow_dispatch",
)


def verify_signed(
    manifest_bytes: bytes, bundle_bytes: bytes, draft: dict, artifact_bytes: bytes, *,
    release_id: int, asset_id: int, tag: str, commit: str, verifier=None
) -> None:
    # Do not treat a matching digest as proof of signing.
    digest = check_draft(
        draft, artifact_bytes, tag=tag, source_commit=commit,
        release_id=release_id, asset_id=asset_id
    )
    manifest = parse_manifest(manifest_bytes)
    if (manifest.get("project_id") != PROJECT
            or manifest.get("source_repository") != REPOSITORY
            or manifest.get("source_commit") != commit
            or manifest.get("version") != TAG[1:]
            or manifest.get("target") != "ha_card"
            or manifest.get("signature") != {"type": "sigstore_bundle", "artifact": BUNDLE_NAME}
            or manifest.get("artifact") != {
                "type": "release_asset", "asset_id": asset_id,
                "filename": ARTIFACT_NAME, "digest": digest
            }
            or manifest.get("activation") != {"restart_required": False, "reload_required": False}
            or manifest.get("rollback") != {"supported": False, "requires_backup": False}):
        raise PilotError("Signed metadata violates pilot policy")
    # The real Sigstore CLI is called here in the manual workflow.
    (verifier if verifier is not None else SigstoreVerifier(timeout=50)).verify(
        manifest_bytes, bundle_bytes, policy=POLICY, version=TAG[1:], source_commit=commit
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="Verify genuine signature and draft binding")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--release-json", type=Path, required=True)
    parser.add_argument("--artifact", type=Path, required=True)
    parser.add_argument("--release-id", type=int, required=True)
    parser.add_argument("--asset-id", type=int, required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--commit", required=True)
    args = parser.parse_args(argv)
    try:
        if args.artifact.name != ARTIFACT_NAME or not args.artifact.is_file():
            raise PilotError("Only test pilot-card.js is allowed")
        verify_signed(
            args.manifest.read_bytes(), args.bundle.read_bytes(),
            load_draft(args.release_json.read_bytes()),
            args.artifact.read_bytes(), release_id=args.release_id,
            asset_id=args.asset_id, tag=args.tag, commit=args.commit
        )
    except (OSError, PilotError, InvalidManifest, SignatureError, ValueError) as exc:
        print("Signed pilot verification failed closed (no release write): " + str(exc), file=sys.stderr)
        return 1
    print("Cryptographic signature and signed draft/asset metadata verified; NOT published")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
