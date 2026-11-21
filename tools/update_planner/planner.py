"""Planning logic: signed releases, owner pin (via bridge), P2 review and drift.

Trust boundary: the bridge verifies tag and Sigstore signature and checks the
pin (``resolve_candidate``). This module re-checks the candidate for internal
consistency against the independently listed releases and reuses P2
(``review_candidate``). Nothing here is an installation permission; every
answer says so.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from tools.private_release_candidate import CandidatePolicy, CandidateRejected
from tools.private_update_preflight import review_candidate

from .clients import Unavailable

_SEMVER = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\Z")
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
_IMAGE_DIGEST = re.compile(r"(?P<ref>[^@\s]+)@(?P<digest>sha256:[0-9a-f]{64})\Z")
HA_TARGETS = ("ha_app", "ha_integration", "ha_card")
MANAGERS = frozenset(("supervisor", "native_ha", "hacs", "manual", "none"))
OBSERVATION_KEYS = frozenset(("installed_version", "host_version", "manager",
                              "existing_manager", "backup_verified", "rollback_verified"))
FLAGS = {"deployment_authorized": False, "evidence_authenticated": False,
         "live_checks_complete": False}


def _version(value):
    if type(value) is not str:
        return None
    m = _SEMVER.fullmatch(value)
    return tuple(int(x) for x in m.groups()) if m else None


def _now():
    return datetime.now(timezone.utc).isoformat()


def validate_observation(value):
    """Return a normalized HA observation or None when it is not acceptable."""
    if type(value) is not dict or set(value) != OBSERVATION_KEYS:
        return None
    installed = value["installed_version"]
    if installed is not None and _version(installed) is None:
        return None
    if _version(value["host_version"]) is None:
        return None
    if value["manager"] not in MANAGERS or value["existing_manager"] not in MANAGERS:
        return None
    if type(value["backup_verified"]) is not bool or type(value["rollback_verified"]) is not bool:
        return None
    return dict(value)


def _artifact_name(art):
    return art.get("image") if art.get("type") == "oci_image" else art.get("filename")


def _summary(manifest, entry):
    """Strict projection of one release manifest, or None if it does not fit."""
    if type(manifest) is not dict:
        return None
    art = manifest.get("artifact")
    if (manifest.get("project_id") != entry.project_id or manifest.get("target") != entry.target
            or _version(manifest.get("version")) is None or type(art) is not dict
            or type(manifest.get("source_commit")) is not str
            or not _SHA.fullmatch(manifest["source_commit"])
            or type(art.get("digest")) is not str or not _DIGEST.fullmatch(art["digest"])
            or type(_artifact_name(art)) is not str):
        return None
    expected = "oci_image" if entry.target == "unraid_container" else "release_asset"
    if art.get("type") != expected:
        return None
    return {"version": manifest["version"], "source_commit": manifest["source_commit"],
            "artifact_digest": art["digest"], "artifact_name": _artifact_name(art)}


def _reference_repo(image: str):
    """Repository without tag or digest for comparison."""
    ref = image.split("@", 1)[0]
    head, sep, last = ref.rpartition("/")
    last = last.split(":", 1)[0]
    return head + sep + last


class Planner:
    def __init__(self, projects, bridge, unraid):
        self._projects = projects
        self._bridge = bridge
        self._unraid = unraid

    # -- tools -------------------------------------------------------------
    def projects(self):
        return {"planner_schema": 1, "projects": [
            {"project_id": p.project_id, "target": p.target,
             **({"container": p.container} if p.container else {})}
            for p in self._projects.values()], **FLAGS}

    def check(self, project, ha_observation=None):
        entry = self._projects.get(project) if type(project) is str else None
        if entry is None:
            return self._base(None, "UNKNOWN_PROJECT", ["project_not_in_list"])
        observation = None
        if ha_observation is not None:
            if entry.target not in HA_TARGETS:
                return self._base(entry, "INVALID_INPUT", ["observation_only_for_home_assistant"])
            observation = validate_observation(ha_observation)
            if observation is None:
                return self._base(entry, "INVALID_INPUT", ["observation_shape_invalid"])
        return self._assess(entry, observation, {})

    def overview(self):
        entries = list(self._projects.values())
        # Fetch the container inventory once up front (thread-safely) so the
        # per-project assessments below can run concurrently without racing on
        # the shared drift cache.
        cache = ({"containers": self._containers_snapshot()}
                 if any(e.target == "unraid_container" for e in entries) else {})

        def assess(entry):
            return self._assess(entry, None, cache)

        if len(entries) > 1:
            with ThreadPoolExecutor(max_workers=min(len(entries), 8)) as pool:
                results = list(pool.map(assess, entries))
        else:
            results = [assess(e) for e in entries]

        rows = []
        for entry, result in zip(entries, results):
            row = {"project_id": entry.project_id, "target": entry.target,
                   "status": result["status"],
                   "version": (result.get("release") or {}).get("version"),
                   "drift": result["drift"]["status"], "reasons": result["reasons"]}
            if result.get("newer_release_available"):
                row["newer_release_available"] = True
            rows.append(row)
        return {"planner_schema": 1, "observed_at": _now(), "projects": rows, **FLAGS}

    # -- internals ---------------------------------------------------------
    def _base(self, entry, status, reasons):
        return {"planner_schema": 1, "observed_at": _now(),
                "project_id": entry.project_id if entry else None,
                "target": entry.target if entry else None,
                "status": status, "reasons": sorted(set(reasons)), "release": None,
                "pin": None, "review": None, "drift": {"status": "NO_REFERENCE"}, **FLAGS}

    def _assess(self, entry, observation, cache):
        try:
            raw_releases = self._bridge.releases(entry.project_id)
            candidate = self._bridge.candidate(entry.project_id)
        except Unavailable as exc:
            return self._base(entry, "UNAVAILABLE", [exc.code])
        releases = [s for s in (_summary(m, entry) for m in raw_releases) if s]
        if not releases:
            return self._base(entry, "NO_SIGNED_RELEASE", ["no_verified_release"])
        latest = max(releases, key=lambda s: _version(s["version"]))
        if candidate is None:
            result = self._base(entry, "SIGNED_RELEASE_AVAILABLE", ["no_owner_pin"])
            result["release"] = latest
            result["drift"] = self._drift(entry, latest, "latest_release", observation, cache)
            return result
        return self._assess_pinned(entry, candidate, releases, latest, observation, cache)

    def _assess_pinned(self, entry, candidate, releases, latest, observation, cache):
        try:
            art = candidate["artifact"]
            pinned = {"version": candidate["version"], "source_commit": candidate["source_commit"],
                      "artifact_digest": art["digest"], "artifact_name": _artifact_name(art)}
            match = [s for s in releases if s == pinned]
            if (candidate.get("candidate_schema") != 1 or candidate.get("project_id") != entry.project_id
                    or candidate.get("target") != entry.target
                    or candidate.get("deployment_authorized") is not False):
                raise ValueError
            policy = CandidatePolicy(
                project_id=entry.project_id, repository=candidate["source_repository"],
                source_commit=pinned["source_commit"], version=pinned["version"],
                target=entry.target, digest=pinned["artifact_digest"],
                artifact_name=pinned["artifact_name"])
        except (KeyError, TypeError, ValueError, AttributeError, CandidateRejected):
            return self._base(entry, "REJECTED", ["candidate_invalid"])
        if len(match) != 1:
            # The pin must appear, identically, in the independently listed releases.
            return self._base(entry, "REJECTED", ["bridge_inconsistent"])
        extra = ["registry_digest_unchecked"] if entry.target == "unraid_container" else []
        observations = None
        if observation is not None:
            observations = {"source_commit": policy.source_commit, "artifact_digest": policy.digest,
                            **{k: observation[k] for k in
                               ("host_version", "manager", "existing_manager",
                                "backup_verified", "rollback_verified")}}
        review = review_candidate(candidate, policy, observations)
        result = self._base(entry, review["status"], list(review["reasons"]) + extra)
        result["release"] = pinned
        result["pin"] = {"version": pinned["version"], "source_commit": pinned["source_commit"],
                         "artifact_digest": pinned["artifact_digest"]}
        result["review"] = review
        if _version(latest["version"]) > _version(pinned["version"]):
            result["newer_release_available"] = True
            result["latest_release_version"] = latest["version"]
        result["drift"] = self._drift(entry, pinned, "pin", observation, cache)
        return result

    def _drift(self, entry, reference, basis, observation, cache):
        if entry.target == "unraid_container":
            return self._unraid_drift(entry, reference, basis, cache)
        if observation is None:
            return {"status": "UNKNOWN", "basis": basis, "reasons": ["ha_observation_missing"]}
        installed = observation["installed_version"]
        if installed is None:
            state = "NOT_INSTALLED"
        else:
            have, want = _version(installed), _version(reference["version"])
            state = "UP_TO_DATE" if have == want else (
                "UPDATE_AVAILABLE" if have < want else "NEWER_THAN_RELEASE")
        return {"status": state, "basis": basis, "installed_version": installed,
                "reference_version": reference["version"], "authenticated": False}

    def _containers_snapshot(self):
        try:
            return self._unraid.containers()
        except Unavailable as exc:
            return exc

    def _unraid_drift(self, entry, reference, basis, cache):
        if "containers" not in cache:
            cache["containers"] = self._containers_snapshot()
        containers = cache["containers"]
        if isinstance(containers, Unavailable):
            return {"status": "UNAVAILABLE", "basis": basis, "reasons": [containers.code]}
        wanted = "/" + entry.container
        found = next((c for c in containers if wanted in c["names"]), None)
        if found is None:
            return {"status": "NOT_FOUND", "basis": basis, "container": entry.container}
        out = {"basis": basis, "container": entry.container, "state": found["state"],
               "reference_digest": reference["artifact_digest"], "running_digest": None}
        image = found["image"]
        if image is None:
            out["status"] = "TAG_ONLY"
            return out
        if _reference_repo(image) != reference["artifact_name"]:
            out["status"] = "IMAGE_MISMATCH"
            return out
        m = _IMAGE_DIGEST.fullmatch(image)
        if m is None:
            out["status"] = "TAG_ONLY"
            return out
        out["running_digest"] = m.group("digest")
        out["status"] = "MATCH" if m.group("digest") == reference["artifact_digest"] else "DIFFERS"
        return out
