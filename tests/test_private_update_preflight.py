"""P2 synthetic-only regression tests. No live system or credentials."""
import copy
import unittest
from unittest.mock import patch
from tools.private_release_candidate import CandidatePolicy
from tools.private_update_preflight import review_candidate

SHA = "a" * 40
DIGEST = "sha256:" + "b" * 64
IMAGE = "ghcr.io/fab242/unraid-readonly-mcp"


def fixture(target):
    oci = target == "unraid_container"
    policy = CandidatePolicy(project_id="synthetic-project", repository="fab242/MCP",
                             source_commit=SHA, version="1.2.3", target=target,
                             digest=DIGEST, artifact_name=IMAGE if oci else "synthetic.js")
    candidate = {
        "candidate_schema": 1, "project_id": policy.project_id,
        "source_repository": policy.repository, "source_commit": SHA,
        "version": "1.2.3", "target": target,
        "artifact": ({"type": "oci_image", "image": IMAGE, "digest": DIGEST}
                     if oci else {"type": "release_asset", "asset_id": 31,
                                  "filename": "synthetic.js", "digest": DIGEST}),
        "compatibility": {("min_unraid_version" if oci else "min_ha_version"):
                          ("7.3.4" if oci else "2026.10.0")},
        "activation": {"restart_required": False, "reload_required": False},
        "rollback": {"supported": True, "requires_backup": True,
                     "previous_version": "1.2.2"},
        "pending_checks": (["registry_digest", "image_platform", "host_compatibility",
                            "installation_approval"] if oci else
                           ["host_compatibility", "installation_approval"]),
        "deployment_authorized": False,
    }
    evidence = {"source_commit": SHA, "artifact_digest": DIGEST,
                "host_version": "7.3.4" if oci else "2026.10.1",
                "backup_verified": True, "rollback_verified": True}
    if oci:
        evidence.update(image=IMAGE, platform="linux/amd64")
    else:
        evidence.update(manager="supervisor" if target == "ha_app" else "native_ha",
                        existing_manager="none")
    return policy, candidate, evidence


class TestP2Offline(unittest.TestCase):
    def safe(self, result):
        self.assertFalse(result["deployment_authorized"])
        self.assertFalse(result["evidence_authenticated"])
        self.assertFalse(result["live_checks_complete"])

    def test_every_target_only_reaches_review(self):
        for target in ("ha_app", "ha_integration", "ha_card", "unraid_container"):
            with self.subTest(target=target):
                p, c, e = fixture(target)
                result = review_candidate(c, p, e)
                self.assertEqual("READY_FOR_LIVE_REVIEW", result["status"])
                self.safe(result)

    def test_missing_observations_pending(self):
        p, c, _ = fixture("unraid_container")
        result = review_candidate(c, p)
        self.assertEqual("PENDING", result["status"])
        self.safe(result)

    def test_reject_changed_candidate_identity_and_authorization(self):
        p, c, e = fixture("ha_card")
        for key, bad in (("project_id", "other"), ("source_repository", "fab242/other"),
                         ("source_commit", "c"*40), ("version", "1.2.4"),
                         ("target", "ha_app"), ("candidate_schema", True),
                         ("deployment_authorized", True)):
            with self.subTest(key=key):
                x = copy.deepcopy(c); x[key] = bad
                self.assertEqual("REJECTED", review_candidate(x, p, e)["status"])

    def test_reject_bad_asset_and_pending_checks(self):
        p, c, e = fixture("ha_app")
        for key, bad in (("digest", "sha256:"+"c"*64), ("asset_id", True),
                         ("filename", "../path"), ("type", "oci_image")):
            with self.subTest(key=key):
                x=copy.deepcopy(c); x["artifact"][key]=bad
                self.assertEqual("REJECTED", review_candidate(x,p,e)["status"])
        c["pending_checks"] = []
        self.assertEqual("REJECTED", review_candidate(c,p,e)["status"])

    def test_reject_oci_digest_platform_and_image(self):
        p,c,e=fixture("unraid_container")
        for key,bad in (("artifact_digest", "sha256:"+"c"*64),
                        ("source_commit","c"*40), ("image","ghcr.io/fab242/wrong"),
                        ("platform","linux/arm64")):
            with self.subTest(key=key):
                x=dict(e); x[key]=bad
                self.assertEqual("REJECTED",review_candidate(c,p,x)["status"])

    def test_reject_incompatible_or_malformed_host(self):
        for target, host in (("ha_card","2025.9.0"),("unraid_container","7.2.9"),
                             ("ha_app","latest")):
            p,c,e=fixture(target); e["host_version"]=host
            self.assertEqual("REJECTED",review_candidate(c,p,e)["status"])

    def test_reject_duplicate_ha_ownership(self):
        for target in ("ha_integration","ha_card"):
            for manager in ("hacs","marketplace","supervisor"):
                p,c,e=fixture(target); e["existing_manager"]=manager
                self.assertEqual("REJECTED",review_candidate(c,p,e)["status"])
        p,c,e=fixture("ha_app");e["manager"]="native_ha"
        self.assertEqual("REJECTED",review_candidate(c,p,e)["status"])

    def test_backup_or_rollback_missing_remains_pending(self):
        p,c,e=fixture("unraid_container")
        for key in ("backup_verified","rollback_verified"):
            x=dict(e);x[key]=False
            self.assertEqual("PENDING",review_candidate(c,p,x)["status"])

    def test_deny_extra_evidence_and_integer_boolean(self):
        p,c,e=fixture("ha_card")
        e["backup_verified"]=1
        self.assertEqual("REJECTED",review_candidate(c,p,e)["status"])
        e["backup_verified"]=True;e["install_now"]=True
        self.assertEqual("REJECTED",review_candidate(c,p,e)["status"])

    def test_policy_cannot_be_untrusted_dict(self):
        p,c,e=fixture("unraid_container")
        self.assertEqual("REJECTED",review_candidate(c,{},e)["status"])

    def test_rollback_must_be_stable(self):
        p,c,e=fixture("ha_card")
        c["rollback"]["previous_version"]="1.2.2-rc1"
        self.assertEqual("REJECTED",review_candidate(c,p,e)["status"])

    def test_no_network(self):
        p,c,e=fixture("ha_card")
        with patch("urllib.request.urlopen",side_effect=AssertionError("network")):
            self.assertEqual("READY_FOR_LIVE_REVIEW",review_candidate(c,p,e)["status"])


if __name__ == "__main__":
    unittest.main()
