# Private Sigstore Signing Pilot – gated code only

## This repository is not a signing service

This pull request adds only a manually dispatchable GitHub Actions signer,
offline draft-manifest tools, isolated fake fixture and defensive tests.
No tag, GitHub Release, release upload, Sigstore signature, GitHub App, secret
or HA/Unraid installation is created by the PR. **Do not run the workflow**
without a separate express approval for the actual signing event and disclosure.

## Public Rekor disclosure is irreversible

Keyless Sigstore via GitHub OIDC creates a publicly discoverable transparency
log entry. Private repository/workflow identity, ref, source commit and
artifact hash may become public, even if GitHub release contents remain private.
A user entering the dispatch confirmation is not a substitute for obtaining
separate express disclosure approval first.

## Required separate live approvals and ordering

1. Approve merge of this PR *separately*; the new workflow has only
   `workflow_dispatch`, no `push`, `pull_request`, `release` or schedule.
2. Approve tag `v0.0.1` at a reviewed, verified commit, assess tag
   protections and ensure the intended workflow code is pinned by the ref.
3. Approve a **draft-only** GitHub Release with tag `v0.0.1`,
   `target_commitish` set to that exact 40-character commit, and
   `prerelease: false`, `draft: true`.
4. Separately approve uploading the harmless, non-installable
   `tests/fixtures/private-pilot/pilot-card.js` file to the draft.
   Capture the numeric Release and uploaded asset IDs. GitHub must report
   `state: uploaded`, size and `sha256:` digest equal to source bytes.
   No other release assets are permitted during preparation.
5. Obtain explicit public-Sigstore-log privacy approval and permission
   to sign **in this named repository at this named tag**.
6. Only then manually dispatch `private-sigstore-pilot.yml` on tag
   `v0.0.1` with the approved numeric Release/asset IDs and the exact
   confirmation string `I_AUTHORIZE_PUBLIC_SIGSTORE_LOG`.
7. The workflow reads the draft through a read-only GitHub API token,
   verifies the metadata and local asset digest, creates the contract-v1
   JSON manifest and signs the original bytes via GitHub OIDC.
8. It verifies the signature via `SigstoreVerifier.verify()` and
   `workflow_dispatch` issuer/workflow/commit/ref matching, and saves
   only `release-manifest.json` and `release-manifest.sigstore.json`
   as a **one-day private GitHub Actions artifact**. The runner has no
   GitHub Release write permission.
9. Attaching the signed files to the Release needs a **new independent**
   GitHub asset-upload approval. Publishing the Release also needs an
   independent separate publication approval. Do not treat either as
   included in running this workflow.
10. Future GitHub App setup, Bridge access to private Release assets,
    HA or Unraid installers and any host actions each need their own approval.

## Offline validation (safe with no credentials)

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-bridge.lock
.venv/bin/python -m unittest discover -s tests -p "test_*.py" -v
.venv/bin/python -m compileall -q bridge tools tests
```

The existing PR-only workflow runs these tests; it never dispatches the
signing workflow. Tests cover allowed/different tag, commit, ID, asset filename,
asset state, size, actual SHA-256, missing GitHub server digest, duplicates,
unexpected additional assets and default-denied configuration. Synthetic data
in `release-draft.json` is *not* an actual GitHub Release.

## CLI design

Both tools are local-only. They accept an already obtained JSON snapshot
from a protected draft Release and a local copy of the reviewed test fixture.
Run them as Python modules so the existing `bridge` package is importable:

```sh
python -m tools.pilot_prepare_manifest \
  --release-json draft-release.json \
  --artifact tests/fixtures/private-pilot/pilot-card.js \
  --release-id <AUTHORIZED_DRAFT_ID> \
  --asset-id <AUTHORIZED_ASSET_ID> \
  --tag v0.0.1 --commit <ACTUAL_TAG_COMMIT_SHA> \
  --output release-manifest.json

python -m tools.pilot_verify_signed_bundle \
  --manifest release-manifest.json --bundle release-manifest.sigstore.json \
  --release-json draft-release.json \
  --artifact tests/fixtures/private-pilot/pilot-card.js \
  --release-id <AUTHORIZED_DRAFT_ID> \
  --asset-id <AUTHORIZED_ASSET_ID> \
  --tag v0.0.1 --commit <ACTUAL_TAG_COMMIT_SHA>
```

Those are future-use placeholders, **not** commands to execute before
authorizing and creating a private GitHub Release draft and signature.

## Trust boundaries and deployment gap

The test uses `project_id=MCP`, `target=ha_card` only because Release
Contract v1 does not yet offer an isolated `test_fixture` target. The JS file
is **NOT** an HA card, not installable, never part of a production allowlist,
and must never appear as an eligible HA update. The signature fixture accepted
in PR #4 was for a public foreign repository and also is not a private
Release Contract v1 end-to-end proof.

A real signed private manifest must pass the exact signer and digest checks
before any future installation route is developed or enabled. Offline tests
with a mocked verifier only test metadata orchestration; do not count them
as positive private cryptographic verification. No bridge is running in
Home Assistant, Unraid or on a host.
