"""P2 offline update preflight: planning only, never installation authority.

Caller MUST first obtain P1 via ReleaseService.resolve_candidate; this
checker cannot authenticate mutable candidate JSON or observation data.
No network, filesystem access, subprocess, token or installation actions.
"""
from __future__ import annotations
import re
from tools.private_release_candidate import CandidatePolicy

_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+\Z")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
_TARGETS = frozenset(("ha_app", "ha_integration", "ha_card", "unraid_container"))


def _version(value):
    if type(value) is not str or not _VERSION.fullmatch(value):
        return None
    return tuple(int(x) for x in value.split("."))


def _result(status, reasons):
    return {"preflight_schema": 1, "status": status,
            "reasons": sorted(set(reasons)), "deployment_authorized": False,
            "evidence_authenticated": False, "live_checks_complete": False}


def review_candidate(candidate, policy: CandidatePolicy, observations=None):
    """Assess synthetic facts only; READY_FOR_LIVE_REVIEW is never permission.

    Observations must NEVER be accepted as cryptographically authenticated.
    A future R3 installer must repeat P1 and verify live artefacts independently.
    """
    if type(policy) is not CandidatePolicy or type(candidate) is not dict:
        return _result("REJECTED", ["invalid_candidate_or_policy"])
    keys = {"candidate_schema", "project_id", "source_repository", "source_commit",
            "version", "target", "artifact", "compatibility", "activation",
            "rollback", "pending_checks", "deployment_authorized"}
    if set(candidate) != keys or type(candidate["candidate_schema"]) is not int or candidate["candidate_schema"] != 1:
        return _result("REJECTED", ["candidate_shape_mismatch"])
    ident = {"project_id": policy.project_id, "source_repository": policy.repository,
             "source_commit": policy.source_commit, "version": policy.version,
             "target": policy.target}
    if any(type(candidate.get(k)) is not str or candidate[k] != val for k, val in ident.items()):
        return _result("REJECTED", ["candidate_identity_mismatch"])
    if candidate.get("deployment_authorized") is not False:
        return _result("REJECTED", ["candidate_claims_installation_permission"])
    if policy.target not in _TARGETS:
        return _result("REJECTED", ["invalid_target"])
    oci = policy.target == "unraid_container"
    artifact = candidate.get("artifact")
    art_keys = {"type", "image", "digest"} if oci else {"type", "asset_id", "filename", "digest"}
    if (type(artifact) is not dict or set(artifact) != art_keys or
            type(artifact.get("digest")) is not str or
            not _DIGEST.fullmatch(artifact["digest"]) or artifact["digest"] != policy.digest):
        return _result("REJECTED", ["candidate_artifact_mismatch"])
    if oci:
        if artifact["type"] != "oci_image" or artifact["image"] != policy.artifact_name:
            return _result("REJECTED", ["candidate_artifact_mismatch"])
    elif (artifact["type"] != "release_asset" or artifact["filename"] != policy.artifact_name or
          type(artifact["asset_id"]) is not int or artifact["asset_id"] < 1):
        return _result("REJECTED", ["candidate_artifact_mismatch"])
    min_field = "min_unraid_version" if oci else "min_ha_version"
    comp = candidate.get("compatibility")
    if type(comp) is not dict or set(comp) != {min_field} or _version(comp[min_field]) is None:
        return _result("REJECTED", ["candidate_compatibility_invalid"])
    activation = candidate.get("activation")
    if (type(activation) is not dict or set(activation) != {"restart_required", "reload_required"}
            or any(type(v) is not bool for v in activation.values())):
        return _result("REJECTED", ["candidate_activation_invalid"])
    rollback = candidate.get("rollback")
    if (type(rollback) is not dict or not {"supported", "requires_backup"} <= set(rollback)
            or set(rollback) - {"supported", "requires_backup", "previous_version"}
            or type(rollback["supported"]) is not bool or type(rollback["requires_backup"]) is not bool
            or ("previous_version" in rollback and _version(rollback["previous_version"]) is None)
            or (rollback["supported"] and "previous_version" not in rollback)):
        return _result("REJECTED", ["candidate_rollback_invalid"])
    pending = (["registry_digest", "image_platform", "host_compatibility", "installation_approval"]
               if oci else ["host_compatibility", "installation_approval"])
    if type(candidate.get("pending_checks")) is not list or candidate["pending_checks"] != pending:
        return _result("REJECTED", ["candidate_pending_checks_mismatch"])
    if observations is None:
        return _result("PENDING", ["observations_missing"])
    fields = ({"source_commit", "artifact_digest", "host_version", "platform", "image",
               "backup_verified", "rollback_verified"} if oci else
              {"source_commit", "artifact_digest", "host_version", "manager",
               "existing_manager", "backup_verified", "rollback_verified"})
    if type(observations) is not dict or set(observations) != fields:
        return _result("REJECTED", ["observations_shape_invalid"])
    if (type(observations["source_commit"]) is not str or
            type(observations["artifact_digest"]) is not str or
            observations["source_commit"] != policy.source_commit or
            observations["artifact_digest"] != policy.digest):
        return _result("REJECTED", ["observations_binding_mismatch"])
    if (type(observations["backup_verified"]) is not bool or
            type(observations["rollback_verified"]) is not bool):
        return _result("REJECTED", ["recovery_evidence_invalid"])
    host = _version(observations["host_version"])
    if host is None:
        return _result("REJECTED", ["host_version_invalid"])
    if host < _version(comp[min_field]):
        return _result("REJECTED", ["host_incompatible"])
    if oci:
        if (type(observations["image"]) is not str or
                observations["image"] != policy.artifact_name or
                observations["platform"] != "linux/amd64"):
            return _result("REJECTED", ["oci_image_or_platform_mismatch"])
    else:
        planned = {"ha_app": "supervisor", "ha_integration": "native_ha",
                   "ha_card": "native_ha"}[policy.target]
        if (type(observations["manager"]) is not str or
                type(observations["existing_manager"]) is not str or
                observations["manager"] != planned or
                observations["existing_manager"] not in ("none", planned)):
            return _result("REJECTED", ["ha_manager_conflict"])
    outstanding = []
    if rollback["requires_backup"] and not observations["backup_verified"]:
        outstanding.append("backup_unverified")
    if rollback["supported"] and not observations["rollback_verified"]:
        outstanding.append("rollback_unverified")
    if outstanding:
        return _result("PENDING", outstanding)
    return _result("READY_FOR_LIVE_REVIEW",
                   ["synthetic_review_only", "independent_live_revalidation_required"])
