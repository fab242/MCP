# Read-only MCP: isolated local OCI build verification

**PR-only artifact test. No GHCR login, no push, no dispatch, no release or live host.**

The workflow `.github/workflows/read-only-oci-build-check.yml` runs
only when the selected verification recipe, validator, tests, or Dockerfile
changes in a pull request. It checks out the pull-request verifier in one
directory and checks out the **independent exact reviewed main source**
`7be64ecb4e209652fe3ef7d0c4f92ebaf401ac90` into another. If
the Dockerfile or SHA256 lock diverges from the reviewed main version, it
fails closed rather than silently using a changed build recipe.

Build recipe `deploy/unraid-mcp/Dockerfile.ci-readonly` copies only
`tools/unraid_readonly` and the reviewed complete Python 3.12 x86_64
28-package SDK-v2 hashed lock. The base image is pinned to
`python:3.12-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df`.
The OCI output is a temporary runner-local tar file, with local SBOM and
SLSA provenance attestations, deleted after validation.

Validator `tools/check_readonly_oci.py` checks:
- OCI layout, descriptor content and size SHA256 integrity;
- exactly one linux/amd64 image with fixed Python `-m` read-only
  server command and the declared **non-root UID:GID 10001:10001**;
- local SPDX SBOM and SLSA provenance attestation types;
- inclusion of exactly the expected isolated read-only source modules
  in the application tree; no Docker Authority/source tree copied there.

Limitations: OCI user/command metadata proves the image is *configured*
to run as non-root; it is **not** a runtime start test. Live credentials
and Unraid/GraphQL connectivity are deliberately never provided. A local
OCI digest is **not** a remote registry digest; successful CI does not
prove a private GHCR package, runtime container health, OpenAI tunnel,
or vulnerability-free image. The build may read public container/Python
sources but never authenticates to any registry or pushes/upload artifacts.

Later publication still requires a **distinct explicit R3 approval** after
independently verifying package absence/private state, current source SHA,
effective GHCR token permissions and absence of surprising build changes.
This PR has no merge approval.
