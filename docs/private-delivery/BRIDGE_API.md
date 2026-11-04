# Private Release Bridge v1 – REST API (local prototype)

**No installed bridge and no production authorization.** The Python server binds only to 127.0.0.1 and does not install software.

## GET /v1/health

Returns `{"status":"running"}`; no repository or credential information. Only locally reachable by default.

## GET /v1/projects/{project_id}/releases

Requires `Authorization: Bearer <client-token>` and project ACL. Returns `{"releases":[<signed release-contract-v1 manifest>, ...]}`. Unsigned, unreleased, damaged or insufficiently verified releases are omitted. Empty list is not an installation/update status.

## GET /v1/projects/{project_id}/releases/{version}/artifact

Requires same scoped authorization. Returns `application/octet-stream` only for verified release assets (Home Assistant use case). Signed OCI manifests are discoverable but their images MUST be separately authenticated and verified by the future Unraid installer.

All three operations are read-only. Unsupported write methods return 405, invalid project/auth returns 403/404, upstream/sigstore failure returns 502. Metadata responses carry `Cache-Control: no-store`.

## Publication contract

The relevant private GitHub Release must include:
1. Exactly one asset named `release-manifest.json`, conforming to `schemas/release-manifest-v1.schema.json`.
2. Exactly one Sigstore bundle with the exact filename referenced in `signature.artifact`.
3. For release assets, an asset whose `name` and numeric `id` equal the signed manifest.
4. A `v<semver>` tag resolving to the manifest's `source_commit` (Git tags may be annotated).

The signature is verified on the **original raw manifest bytes**. Signer identity is pinned to the project's configured GitHub Actions workflow at `refs/tags/v<version>` with the configured event, repository, ref and source SHA. Historical unsigned releases are excluded.
