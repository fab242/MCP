"""P1: exact-policy projection of an already verified private Release Contract v1.

SECURITY BOUNDARY: ``project_candidate`` is only structural validation. It MUST
NOT be used to authenticate untrusted input or authorize a deployment. The
trusted entrypoint is ``bridge.github_releases.ReleaseService.resolve_candidate``:
that entrypoint obtains the manifest via its existing GitHub/tag/Sigstore
verification and checks HA asset bytes. The resulting JSON is planning data,
not a bearer, approval, signed attestation, or install instruction.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

_PROJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_REPO = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
_VERSION = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z")
_BASENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,179}\Z")
_IMAGE = re.compile(r"ghcr\.io/[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)+\Z")
_HA = frozenset(("ha_app", "ha_integration", "ha_card"))
_TARGETS = _HA | {"unraid_container"}


class CandidateRejected(ValueError):
    """Fail closed: release data does not satisfy a pre-established policy."""


def _matches(pattern: re.Pattern[str], item: object) -> bool:
    return type(item) is str and pattern.fullmatch(item) is not None


@dataclass(frozen=True, slots=True)
class CandidatePolicy:
    """Trusted exact allowlist, provided by a local/operator policy, never user JSON.

    For HA artifact_name is the release filename; for Unraid it is the exact
    GHCR repository (without tag or digest). Digest and version are pinned.
    """

    project_id: str
    repository: str
    source_commit: str
    version: str
    target: str
    digest: str
    artifact_name: str

    def __post_init__(self) -> None:
        if not (_matches(_PROJECT, self.project_id) and _matches(_REPO, self.repository)
                and _matches(_SHA, self.source_commit) and _matches(_VERSION, self.version)
                and type(self.target) is str and self.target in _TARGETS
                and _matches(_DIGEST, self.digest)):
            raise CandidateRejected("invalid candidate policy identity")
        pattern = _IMAGE if self.target == "unraid_container" else _BASENAME
        if not _matches(pattern, self.artifact_name):
            raise CandidateRejected("invalid candidate policy artifact")


def project_candidate(manifest: dict, policy: CandidatePolicy) -> dict:
    """Validate/strip a verified manifest against exact allowlisted values.

    Caller MUST first cryptographically verify ORIGINAL manifest bytes via
    ReleaseService. This helper itself is never an authentication boundary.
    """
    if type(policy) is not CandidatePolicy or type(manifest) is not dict:
        raise CandidateRejected("verified manifest and trusted policy required")
    if set(manifest) != {"schema_version", "project_id", "source_repository",
                         "source_commit", "version", "target", "artifact",
                         "signature", "compatibility", "activation", "rollback"}:
        raise CandidateRejected("invalid release contract fields")
    expected = {"schema_version": 1, "project_id": policy.project_id,
                "source_repository": policy.repository, "source_commit": policy.source_commit,
                "version": policy.version, "target": policy.target}
    if any(type(manifest.get(k)) is not type(v) or manifest[k] != v
           for k, v in expected.items()):
        raise CandidateRejected("candidate identity or version mismatch")
    sig = manifest["signature"]
    if (type(sig) is not dict or set(sig) != {"type", "artifact"}
            or sig.get("type") != "sigstore_bundle"
            or not _matches(_BASENAME, sig.get("artifact"))):
        raise CandidateRejected("missing release signature reference")
    art = manifest["artifact"]
    if type(art) is not dict or art.get("digest") != policy.digest or not _matches(_DIGEST, art.get("digest")):
        raise CandidateRejected("candidate digest mismatch")
    if policy.target in _HA:
        if (set(art) != {"type", "asset_id", "filename", "digest"}
                or art.get("type") != "release_asset"
                or type(art.get("asset_id")) is not int or art["asset_id"] < 1
                or art.get("filename") != policy.artifact_name):
            raise CandidateRejected("HA asset must match pinned release asset")
        artifact = {"type": "release_asset", "asset_id": art["asset_id"],
                    "filename": policy.artifact_name, "digest": policy.digest}
        min_field = "min_ha_version"
        pending = ["host_compatibility", "installation_approval"]
    else:
        if (set(art) != {"type", "image", "digest"}
                or art.get("type") != "oci_image"
                or art.get("image") != policy.artifact_name):
            raise CandidateRejected("OCI image must match pinned GHCR identity")
        artifact = {"type": "oci_image", "image": policy.artifact_name,
                    "digest": policy.digest}
        min_field = "min_unraid_version"
        pending = ["registry_digest", "image_platform", "host_compatibility",
                   "installation_approval"]
    compat = manifest["compatibility"]
    if (type(compat) is not dict or set(compat) != {min_field}
            or not _matches(re.compile(r"[0-9]+\.[0-9]+\.[0-9]+\Z"), compat.get(min_field))):
        raise CandidateRejected("missing or wrong target compatibility")
    activation = manifest["activation"]
    if (type(activation) is not dict or set(activation) != {"restart_required", "reload_required"}
            or any(type(x) is not bool for x in activation.values())):
        raise CandidateRejected("invalid activation policy")
    rollback = manifest["rollback"]
    if (type(rollback) is not dict or set(rollback) - {"supported", "requires_backup", "previous_version"}
            or not {"supported", "requires_backup"} <= set(rollback)
            or any(type(rollback[k]) is not bool for k in ("supported", "requires_backup"))
            or (rollback["supported"] and not _matches(_VERSION, rollback.get("previous_version")))
            or ("previous_version" in rollback and not _matches(_VERSION, rollback["previous_version"]))):
        raise CandidateRejected("invalid rollback policy")
    return {
        "candidate_schema": 1,
        "project_id": policy.project_id,
        "source_repository": policy.repository,
        "source_commit": policy.source_commit,
        "version": policy.version,
        "target": policy.target,
        "artifact": artifact,
        "compatibility": {min_field: compat[min_field]},
        "activation": dict(activation),
        "rollback": dict(rollback),
        "pending_checks": pending,
        "deployment_authorized": False,
    }
