"""Planner logic with synthetic releases only: no network, GitHub, HA or Unraid."""
import copy
import unittest

from tools.private_release_candidate import CandidatePolicy, project_candidate
from tools.update_planner.clients import Unavailable
from tools.update_planner.config import ProjectEntry
from tools.update_planner.planner import Planner

SHA = "a" * 40
SHA2 = "c" * 40
HA_DIGEST = "sha256:" + "1" * 64
OCI_DIGEST = "sha256:" + "2" * 64
OTHER_DIGEST = "sha256:" + "3" * 64
IMAGE = "ghcr.io/fab242/unraid-readonly-mcp"
PROJECTS = {
    "delivery": ProjectEntry("delivery", "ha_integration"),
    "flow-card": ProjectEntry("flow-card", "ha_card"),
    "readonly-mcp": ProjectEntry("readonly-mcp", "unraid_container", "unraid-readonly-mcp"),
    "second-mcp": ProjectEntry("second-mcp", "unraid_container", "second"),
}
OBS = {"installed_version": "1.2.2", "host_version": "2026.10.1", "manager": "native_ha",
       "existing_manager": "none", "backup_verified": True, "rollback_verified": True}


def manifest(project, target, version="1.2.3", commit=SHA, digest=None, requires_backup=False):
    oci = target == "unraid_container"
    return dict(
        schema_version=1, project_id=project, source_repository="fab242/" + project,
        source_commit=commit, version=version, target=target,
        artifact=(dict(type="oci_image", image=IMAGE, digest=digest or OCI_DIGEST) if oci else
                  dict(type="release_asset", asset_id=31, filename=project + ".zip",
                       digest=digest or HA_DIGEST)),
        signature=dict(type="sigstore_bundle", artifact="manifest.sigstore.json"),
        compatibility={("min_unraid_version" if oci else "min_ha_version"): "7.3.4" if oci else "2026.10.0"},
        activation=dict(restart_required=False, reload_required=True),
        rollback=dict(supported=True, requires_backup=requires_backup, previous_version="1.2.2"))


def candidate_of(m):
    art = m["artifact"]
    policy = CandidatePolicy(
        project_id=m["project_id"], repository=m["source_repository"], source_commit=m["source_commit"],
        version=m["version"], target=m["target"], digest=art["digest"],
        artifact_name=art.get("image") or art.get("filename"))
    return project_candidate(m, policy)


class FakeBridge:
    def __init__(self, releases=None, candidates=None, error=None):
        self.releases_by = releases or {}
        self.candidates = candidates or {}
        self.error = error
        self.calls = []

    def releases(self, project):
        self.calls.append(("releases", project))
        if self.error:
            raise self.error
        return copy.deepcopy(self.releases_by.get(project, []))

    def candidate(self, project):
        self.calls.append(("candidate", project))
        if self.error:
            raise self.error
        return copy.deepcopy(self.candidates.get(project))


class FakeUnraid:
    def __init__(self, containers=None, error=None):
        self.containers_value = containers or []
        self.error = error
        self.calls = 0

    def containers(self):
        self.calls += 1
        if self.error:
            raise self.error
        return copy.deepcopy(self.containers_value)


def container(name="unraid-readonly-mcp", image=IMAGE + "@" + OCI_DIGEST, state="RUNNING"):
    return {"names": ["/" + name], "state": state, "image": image}


class PlannerTests(unittest.TestCase):
    def planner(self, releases=None, candidates=None, containers=None, bridge_error=None, unraid_error=None):
        self.bridge = FakeBridge(releases, candidates, bridge_error)
        self.unraid = FakeUnraid(containers, unraid_error)
        return Planner(PROJECTS, self.bridge, self.unraid)

    def safe(self, result):
        self.assertIs(False, result["deployment_authorized"])
        self.assertIs(False, result["evidence_authenticated"])
        self.assertIs(False, result["live_checks_complete"])

    # -- input and discovery ------------------------------------------------
    def test_unknown_or_malformed_project_never_reaches_the_bridge(self):
        p = self.planner()
        for value in ("nope", "../x", {"a": 1}, None, 5, ["delivery"]):
            result = p.check(value)
            self.assertEqual("UNKNOWN_PROJECT", result["status"])
            self.safe(result)
        self.assertEqual([], self.bridge.calls)

    def test_projects_lists_fixed_set_without_network(self):
        p = self.planner()
        listed = p.projects()
        self.assertEqual(sorted(PROJECTS), sorted(r["project_id"] for r in listed["projects"]))
        self.assertEqual("unraid-readonly-mcp",
                         next(r for r in listed["projects"] if r["project_id"] == "readonly-mcp")["container"])
        self.assertEqual([], self.bridge.calls)
        self.safe(listed)

    def test_no_release_means_no_signed_release(self):
        result = self.planner().check("delivery")
        self.assertEqual("NO_SIGNED_RELEASE", result["status"])
        self.safe(result)

    def test_unpinned_reports_highest_semver_not_installation(self):
        rel = [manifest("delivery", "ha_integration", "1.9.0"), manifest("delivery", "ha_integration", "1.10.0"),
               manifest("delivery", "ha_integration", "1.2.0")]
        result = self.planner({"delivery": rel}).check("delivery")
        self.assertEqual("SIGNED_RELEASE_AVAILABLE", result["status"])
        self.assertIn("no_owner_pin", result["reasons"])
        self.assertEqual("1.10.0", result["release"]["version"])
        self.assertEqual("UNKNOWN", result["drift"]["status"])
        self.safe(result)

    def test_unfitting_release_entries_are_ignored(self):
        good = manifest("delivery", "ha_integration", "1.0.0")
        bad = [manifest("other", "ha_integration", "9.0.0"), manifest("delivery", "ha_card", "9.0.0"),
               dict(manifest("delivery", "ha_integration", "9.0.0"), source_commit="xyz"),
               manifest("delivery", "ha_integration", "9.0.0", digest="sha256:short"),
               dict(manifest("delivery", "ha_integration", "9.0.0"), version="9.0"), "text", None]
        result = self.planner({"delivery": bad + [good]}).check("delivery")
        self.assertEqual("1.0.0", result["release"]["version"])
        self.assertEqual("NO_SIGNED_RELEASE", self.planner({"delivery": bad}).check("delivery")["status"])

    # -- Home Assistant pinned --------------------------------------------
    def ha(self, observation=None, **kwargs):
        m = manifest("delivery", "ha_integration", **kwargs)
        p = self.planner({"delivery": [m]}, {"delivery": candidate_of(m)})
        return p.check("delivery", observation)

    def test_ha_pinned_with_observation_reaches_review_only(self):
        result = self.ha(OBS)
        self.assertEqual("READY_FOR_LIVE_REVIEW", result["status"])
        self.assertEqual("UPDATE_AVAILABLE", result["drift"]["status"])
        self.assertIs(False, result["drift"]["authenticated"])
        self.assertEqual("pin", result["drift"]["basis"])
        self.safe(result)
        self.safe(result["review"])

    def test_ha_pinned_without_observation_is_pending(self):
        result = self.ha()
        self.assertEqual("PENDING", result["status"])
        self.assertIn("observations_missing", result["reasons"])
        self.assertEqual("UNKNOWN", result["drift"]["status"])

    def test_ha_drift_states(self):
        for installed, state in ((None, "NOT_INSTALLED"), ("1.2.3", "UP_TO_DATE"),
                                 ("1.2.2", "UPDATE_AVAILABLE"), ("1.3.0", "NEWER_THAN_RELEASE")):
            with self.subTest(installed=installed):
                self.assertEqual(state, self.ha(dict(OBS, installed_version=installed))["drift"]["status"])

    def test_p2_outcomes_pass_through(self):
        self.assertEqual("REJECTED", self.ha(dict(OBS, host_version="2025.1.0"))["status"])
        self.assertIn("host_incompatible", self.ha(dict(OBS, host_version="2025.1.0"))["reasons"])
        pending = self.ha(dict(OBS, backup_verified=False), requires_backup=True)
        self.assertEqual("PENDING", pending["status"])
        self.assertIn("backup_unverified", pending["reasons"])
        conflict = self.ha(dict(OBS, manager="supervisor"))
        self.assertEqual("REJECTED", conflict["status"])

    def test_observation_input_is_strict_and_never_hits_the_bridge(self):
        p = self.planner({"delivery": [manifest("delivery", "ha_integration")]})
        bad = [dict(OBS, extra=1), {k: v for k, v in OBS.items() if k != "manager"},
               dict(OBS, installed_version="1.2"), dict(OBS, host_version="x"),
               dict(OBS, manager="evil"), dict(OBS, existing_manager="evil"),
               dict(OBS, backup_verified="yes"), dict(OBS, rollback_verified=1), "text", []]
        for value in bad:
            result = p.check("delivery", value)
            self.assertEqual("INVALID_INPUT", result["status"], value)
            self.safe(result)
        unraid = p.check("readonly-mcp", OBS)
        self.assertEqual(["observation_only_for_home_assistant"], unraid["reasons"])
        self.assertEqual([], self.bridge.calls)

    # -- consistency and rejection --------------------------------------
    def test_pin_must_match_listed_releases(self):
        m = manifest("delivery", "ha_integration")
        for listed in (manifest("delivery", "ha_integration", commit=SHA2),
                       manifest("delivery", "ha_integration", digest=OTHER_DIGEST),
                       manifest("delivery", "ha_integration", version="1.2.4")):
            result = self.planner({"delivery": [listed]}, {"delivery": candidate_of(m)}).check("delivery", OBS)
            self.assertEqual("REJECTED", result["status"])
            self.assertEqual(["bridge_inconsistent"], result["reasons"])

    def test_invalid_candidates_are_rejected(self):
        m = manifest("delivery", "ha_integration")
        good = candidate_of(m)
        broken = []
        for key, value in (("deployment_authorized", True), ("project_id", "other"),
                           ("target", "ha_card"), ("candidate_schema", 2),
                           ("source_repository", "not a repo"), ("version", "9")):
            broken.append(dict(good, **{key: value}))
        broken.append({k: v for k, v in good.items() if k != "artifact"})
        broken.append(dict(good, artifact="x"))
        for candidate in broken:
            result = self.planner({"delivery": [m]}, {"delivery": candidate}).check("delivery", OBS)
            self.assertEqual("REJECTED", result["status"], candidate)
            self.safe(result)

    def test_newer_release_than_pin_is_flagged_not_selected(self):
        old, new = manifest("delivery", "ha_integration", "1.2.3"), manifest("delivery", "ha_integration", "1.4.0")
        result = self.planner({"delivery": [old, new]}, {"delivery": candidate_of(old)}).check("delivery", OBS)
        self.assertEqual("1.2.3", result["release"]["version"])
        self.assertIs(True, result["newer_release_available"])
        self.assertEqual("1.4.0", result["latest_release_version"])

    def test_bridge_failure_gives_fixed_reason_only(self):
        result = self.planner(bridge_error=Unavailable("bridge_forbidden")).check("delivery")
        self.assertEqual("UNAVAILABLE", result["status"])
        self.assertEqual(["bridge_forbidden"], result["reasons"])
        self.safe(result)

    # -- Unraid -------------------------------------------------------------
    def oci(self, containers, error=None):
        m = manifest("readonly-mcp", "unraid_container")
        return self.planner({"readonly-mcp": [m]}, {"readonly-mcp": candidate_of(m)},
                            containers, unraid_error=error).check("readonly-mcp")

    def test_unraid_pinned_stays_pending_without_registry_check(self):
        result = self.oci([container()])
        self.assertEqual("PENDING", result["status"])
        self.assertIn("registry_digest_unchecked", result["reasons"])
        self.assertEqual("MATCH", result["drift"]["status"])
        self.assertEqual(OCI_DIGEST, result["drift"]["running_digest"])
        self.safe(result)

    def test_unraid_drift_states(self):
        cases = (
            ([container(image=IMAGE + "@" + OTHER_DIGEST)], "DIFFERS"),
            ([container(image=IMAGE + ":latest")], "TAG_ONLY"),
            ([container(image=None)], "TAG_ONLY"),
            ([container(image="ghcr.io/fab242/other@" + OCI_DIGEST)], "IMAGE_MISMATCH"),
            ([container(image=IMAGE + ":1.0@" + OCI_DIGEST)], "MATCH"),
            ([container(name="somebody-else")], "NOT_FOUND"),
            ([], "NOT_FOUND"),
        )
        for containers, state in cases:
            with self.subTest(state=state, containers=containers):
                self.assertEqual(state, self.oci(containers)["drift"]["status"])

    def test_unraid_state_is_reported_and_outage_is_contained(self):
        stopped = self.oci([container(state="EXITED")])
        self.assertEqual("EXITED", stopped["drift"]["state"])
        down = self.oci([], Unavailable("unraid_mcp_unavailable"))
        self.assertEqual("UNAVAILABLE", down["drift"]["status"])
        self.assertEqual("PENDING", down["status"])

    def test_unpinned_unraid_drift_uses_latest_release(self):
        m = manifest("readonly-mcp", "unraid_container")
        result = self.planner({"readonly-mcp": [m]}, containers=[container()]).check("readonly-mcp")
        self.assertEqual("SIGNED_RELEASE_AVAILABLE", result["status"])
        self.assertEqual(("MATCH", "latest_release"), (result["drift"]["status"], result["drift"]["basis"]))

    # -- overview -----------------------------------------------------------
    def test_overview_reads_unraid_once_and_isolates_failures(self):
        m1, m2 = manifest("readonly-mcp", "unraid_container"), manifest("second-mcp", "unraid_container")
        p = self.planner({"readonly-mcp": [m1], "second-mcp": [m2]},
                         {"readonly-mcp": candidate_of(m1)}, [container()])
        view = p.overview()
        self.assertEqual(1, self.unraid.calls)
        rows = {r["project_id"]: r for r in view["projects"]}
        self.assertEqual(sorted(PROJECTS), sorted(rows))
        self.assertEqual("PENDING", rows["readonly-mcp"]["status"])
        self.assertEqual("SIGNED_RELEASE_AVAILABLE", rows["second-mcp"]["status"])
        self.assertEqual("NO_SIGNED_RELEASE", rows["delivery"]["status"])
        self.safe(view)

    def test_overview_preserves_project_order(self):
        m1, m2 = manifest("readonly-mcp", "unraid_container"), manifest("second-mcp", "unraid_container")
        p = self.planner({"readonly-mcp": [m1], "second-mcp": [m2]},
                         {"readonly-mcp": candidate_of(m1)}, [container()])
        view = p.overview()
        self.assertEqual(list(PROJECTS), [r["project_id"] for r in view["projects"]])
        self.assertEqual(1, self.unraid.calls)
        self.safe(view)

    def test_overview_with_bridge_down_still_answers_every_project(self):
        view = self.planner(bridge_error=Unavailable("bridge_unavailable")).overview()
        self.assertEqual({"UNAVAILABLE"}, {r["status"] for r in view["projects"]})
        self.safe(view)


if __name__ == "__main__":
    unittest.main()
