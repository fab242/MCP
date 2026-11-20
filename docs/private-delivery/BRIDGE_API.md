# Private Release Bridge v1 – REST API (local prototype)

**No installed bridge and no production authorization.** The Python server binds only to 127.0.0.1 and does not install software.

## GET /v1/health

Returns `{"status":"running"}`; no repository or credential information. Only locally reachable by default.

## GET /v1/projects/{project_id}/releases

Requires `Authorization: Bearer <client-token>` and project ACL. Returns `{"releases":[<signed release-contract-v1 manifest>, ...]}`. Unsigned, unreleased, damaged or insufficiently verified releases are omitted. Empty list is not an installation/update status.

## GET /v1/projects/{project_id}/releases/{version}/artifact

Requires same scoped authorization. Returns `application/octet-stream` only for verified release assets (Home Assistant use case). Signed OCI manifests are discoverable but their images MUST be separately authenticated and verified by the future Unraid installer.

## GET /v1/projects/{project_id}/candidate

Requires same scoped authorization. Takes **no parameters**: a query string is rejected with 400, extra path segments return 404. The caller can neither choose the version nor the pin.

The candidate is projected from the **operator pin** in the bridge policy file (`[candidates.<project_id>]` with `version`, `source_commit`, `target`, `digest`, `artifact_name`; the repository always comes from `[projects]`). A pin is the owner's approval of exactly one candidate and is never derived from a release. Returns `{"candidate":{...,"deployment_authorized":false}}` via `ReleaseService.resolve_candidate` (tag, Sigstore, pinned digest). Without a pin it returns 404 `no_pinned_candidate` and nothing is resolved. Authorization is checked first, so an unauthorized client learns nothing about pins.

The result is planning data only. It is not an approval, not an attestation and not installation authority. Discovery of newer releases stays with `/releases`.

## GET /v1/projects/{project_id}/job

Requires same scoped authorization; only active if the policy file has a `[jobs]` section (`repository`, `directory`), otherwise 404 `jobs_disabled`. Reads `<directory>/<project_id>.json` from the default branch of that repository through the GitHub App (`contents: read`). **Merging that file is the owner's approval** (U8a, see `ops/jobs/README.md`).

- No file: 404 `no_job`. Invalid file (schema, size, duplicate keys): 409 `job_invalid`.
- `check`/`install`: the candidate is resolved through the same tag + Sigstore path as `/candidate`, with a pin built from the job (repository from `[projects]`). If the operator still keeps a TOML pin for the project and it differs: 409 `job_pin_conflict`. Returns `{"job":{...},"candidate":{...}}`.
- `rollback`/`resolve`/`abandon`/`status`: returns `{"job":{...},"candidate":null}`; nothing is resolved.

A job can only point at another signed release of the same project. It is still not installation authority by itself; executors verify pin, digest and package again.

All five operations are read-only. Unsupported write methods return 405, invalid project/auth returns 403/404, upstream/sigstore failure returns 502. Metadata responses carry `Cache-Control: no-store`.

## Publication contract

The relevant private GitHub Release must include:
1. Exactly one asset named `release-manifest.json`, conforming to `schemas/release-manifest-v1.schema.json`.
2. Exactly one Sigstore bundle with the exact filename referenced in `signature.artifact`.
3. For release assets, an asset whose `name` and numeric `id` equal the signed manifest.
4. A `v<semver>` tag resolving to the manifest's `source_commit` (Git tags may be annotated).

The signature is verified on the **original raw manifest bytes**. Signer identity is pinned to the project's configured GitHub Actions workflow at `refs/tags/v<version>` with the configured event, repository, ref and source SHA. Historical unsigned releases are excluded.
