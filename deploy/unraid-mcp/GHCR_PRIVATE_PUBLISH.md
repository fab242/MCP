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
- The prerequisite job has `contents:read, packages:read` only. It refuses
  to proceed unless **both packages already exist and have
  `visibility: private`**. This intentionally excludes publishing to newly
  created packages where privacy and repository access have not been proven.
  Provisioning and linking these two private packages in the GitHub UI is
  a distinct operation, not authorized by the code PR.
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

1. Existing GHCR private packages and their Actions access have not been
   verified by the connected GitHub tool; GitHub Packages endpoints are not
   exposed there. An approved authenticated GitHub Actions run would check.
2. The manual publishing action, creating private packages, merging the PR,
   building/publishing images, and subsequent Unraid/HA/OpenAI actions all
   require separate explicit approvals. This change does not provide them.
3. No public image, key, release, tag or runtime container is created by
   this code PR. A registry digest cannot be supplied before a real approved
   publish run.
