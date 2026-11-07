# Private GHCR publication: operational boundary

Source runtime: `8f9ac5b749a48cd0c2f4324b8da55adb2c2f69bb` from
`fab242/MCP`. Publish workflow is `.github/workflows/ghcr-private-publish.yml`.

## Deliberate fail-closed requirements

- The workflow only has `workflow_dispatch`. It is **not** triggered by
  pushes, PRs, tags, merges or releases. Merely merging this workflow is
  not a publication approval.
- A separately authorized operator must supply the exact fixed source SHA and
  confirmation phrase for both images. Do **not** manually dispatch this
  workflow until receiving a distinct, target- and scope-specific approval.
- The prerequisite job has `contents:read, packages:read` only. The mode
  `bootstrap` requires **both GHCR container packages to be absent** (HTTP 404)
  and the distinct, exact confirmation phrase
  `AUTHORIZE_FIRST_PRIVATE_GHCR_BOTH_IMAGES_<fixed-source-sha>`.
  `publish` requires **both already present and PRIVATE**. The two statuses
  are checked again before acquiring registry credentials. Mixed states,
  unauthenticated/forbidden/rate-limited API access or unknown visibility
  always refuse to publish.
- GHCR normally creates first-pushed packages as private. However, there is
  **no way to confirm actual visibility until after that first push**. The
  approval must explicitly accept this limited initial-push risk, with both
  outputs checked immediately afterwards. If either package fails post-push
  verification, stop; investigate/contain it under separate permissions.
  A two-image publish is NOT atomic. No script auto-changes visibility.
- The gated publisher alone has `packages:write`, uses the ephemeral
  `GITHUB_TOKEN` and pins the exact immutable checkout commit and base image
  `python:3.12-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df`.
  Builds use the previously CI-tested two targets and 28 SHA256-pinned wheels
  from the original immutable source.
- Two distinct package identities: `ghcr.io/fab242/unraid-docker-only-mcp`
  and `ghcr.io/fab242/unraid-docker-authority`; both `linux/amd64`.
  No `latest` tag. Both have `org.opencontainers.image.source` labels.
- Buildx emits SBOM + SLSA provenance attestations. After publication the job
  checks both package visibilities again, immutable registry digests, one
  linux/amd64 manifest and attached attestation manifests.
- A push can partially succeed (e.g. image #1 published before #2 fails).
  The job must never claim atomic dual-image publication. Operator must
  confirm both digests/private visibilities before using them.
- Default PR CI remains read-only. This workflow is **not exercised** by
  automated CI because it would publish images; the automated
  `tests/test_private_ghcr_publish.py` checks the nonpublication invariants.

## Current unsatisfied items

1. The owner's read-only manual check reports **both GHCR packages absent**.
   First publication therefore requires `bootstrap` mode and a distinct
   publication approval AFTER this code PR is separately merged. GHCR package
   access cannot be inspected with the connected ChatGPT GitHub tool.
2. The manual publishing action, creating private packages, merging the PR,
   building/publishing images, and subsequent Unraid/HA/OpenAI actions all
   require separate explicit approvals. This change does not provide them.
3. No public image, key, release, tag or runtime container is created by
   this code PR. A registry digest cannot be supplied before a real approved
   publish run.
