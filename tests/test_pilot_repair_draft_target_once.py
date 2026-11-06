"""Offline fail-closed checks for the optional, manual-only draft metadata repair."""
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import pilot_repair_draft_target_once as repair

ROOT = Path(__file__).resolve().parents[1]
MAIN_SHA = "b" * 40  # Main advances after the immutable v0.0.1 pilot tag
WORKFLOW = ROOT / ".github/workflows/repair-private-draft-target-once.yml"


def release(target="main"):
    return {
        "id": repair.RELEASE_ID, "tag_name": repair.TAG,
        "target_commitish": target, "draft": True,
        "prerelease": False, "published_at": None,
        "assets": [], "name": "Private test draft", "body": "Test only",
    }


def tag():
    return {"ref": "refs/tags/" + repair.TAG,
            "object": {"type": "commit", "sha": repair.COMMIT}}


def head():
    return {"object": {"type": "commit", "sha": MAIN_SHA}}


class DraftTargetRepairTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "GITHUB_REPOSITORY": repair.REPO,
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_SHA": MAIN_SHA,
        })
        self.env.start()
        self.addCleanup(self.env.stop)

    def run_api(self, before=None, after=None, ref=None, branch=None):
        before = release() if before is None else before
        after = release(repair.COMMIT) if after is None else after
        responses = [before, tag() if ref is None else ref,
                     head() if branch is None else branch,
                     after, after, tag() if ref is None else ref]
        with patch.object(repair, "api", side_effect=responses) as mock:
            repair.run()
            return mock.call_args_list

    def test_only_one_field_patch_to_exact_release(self):
        calls = self.run_api()
        patches = [c for c in calls if c.kwargs.get("method") == "PATCH"]
        self.assertEqual(1, len(patches))
        self.assertEqual("/releases/436177288", patches[0].args[0])
        self.assertEqual({"target_commitish": repair.COMMIT}, patches[0].kwargs["data"])

    def test_already_correct_is_read_only(self):
        with patch.object(repair, "api", side_effect=[
            release(repair.COMMIT), tag(), head()
        ]) as mock:
            repair.run()
            self.assertEqual(3, mock.call_count)

    def test_changed_or_published_or_asset_containing_draft_rejected_before_patch(self):
        for field, value in [
            ("id", 1), ("draft", False), ("prerelease", True),
            ("published_at", "some-date"), ("assets", [{"id": 1}]),
            ("tag_name", "v0.0.2"), ("target_commitish", "other"),
        ]:
            candidate = release()
            candidate[field] = value
            with self.subTest(field=field):
                with patch.object(repair, "api", side_effect=[
                    candidate, tag(), head()
                ]) as mock, self.assertRaises(repair.RepairRejected):
                    repair.run()
                self.assertFalse(any(
                    c.kwargs.get("method") == "PATCH" for c in mock.call_args_list
                ))

    def test_bad_tag_or_wrong_head_rejected_before_patch(self):
        for ref, branch in [
            ({"ref": "refs/tags/v0.0.1",
              "object": {"type": "tag", "sha": repair.COMMIT}}, head()),
            (tag(), {"object": {"type": "commit", "sha": "c" * 40}}),
        ]:
            with patch.object(repair, "api", side_effect=[
                release(), ref, branch
            ]) as mock, self.assertRaises(repair.RepairRejected):
                repair.run()
            self.assertFalse(any(
                c.kwargs.get("method") == "PATCH" for c in mock.call_args_list
            ))

    def test_main_advanced_since_tag_still_requires_matching_dispatch_sha(self):
        self.assertNotEqual(MAIN_SHA, repair.COMMIT)
        calls = self.run_api()
        self.assertEqual(1, sum(c.kwargs.get("method") == "PATCH" for c in calls))

    def test_missing_or_incorrect_dispatch_sha_rejected_before_patch(self):
        for value in ("", repair.COMMIT, "c" * 40):
            with self.subTest(sha=value), patch.dict(os.environ, {"GITHUB_SHA": value}):
                with patch.object(repair, "api", side_effect=[
                    release(), tag(), head()
                ]) as mock, self.assertRaises(repair.RepairRejected):
                    repair.run()
                self.assertFalse(any(c.kwargs.get("method") == "PATCH"
                                     for c in mock.call_args_list))

    def test_wrong_tag_sha_rejected_before_patch(self):
        bad = {"ref": "refs/tags/v0.0.1",
               "object": {"type": "commit", "sha": MAIN_SHA}}
        with patch.object(repair, "api", side_effect=[
            release(), bad, head()
        ]) as mock, self.assertRaises(repair.RepairRejected):
            repair.run()
        self.assertFalse(any(c.kwargs.get("method") == "PATCH"
                             for c in mock.call_args_list))

    def test_wrong_runtime_context_never_calls_api(self):
        with patch.dict(os.environ, {"GITHUB_REF": "refs/tags/v0.0.1"}):
            with patch.object(repair, "api") as mock, self.assertRaises(
                repair.RepairRejected
            ):
                repair.run()
            mock.assert_not_called()

    def test_api_ignores_patch_fails_closed(self):
        with self.assertRaises(repair.RepairRejected):
            self.run_api(after=release())

    def test_unexpected_updated_field_fails_closed(self):
        candidate = release(repair.COMMIT)
        candidate["name"] = "Changed"
        with self.assertRaises(repair.RepairRejected):
            self.run_api(after=candidate)

    def test_manual_workflow_has_no_auto_triggers(self):
        text = WORKFLOW.read_text()
        self.assertIn("on:\n  workflow_dispatch:", text)
        for trigger in ("push:", "pull_request:", "release:", "schedule:"):
            self.assertNotIn(trigger, text)
        self.assertIn("inputs.confirmation == 'REPAIR_DRAFT_436177288'", text)
        self.assertIn("github.ref == 'refs/heads/main'", text)
        self.assertIn("contents: write", text)
        self.assertIn("persist-credentials: false", text)
        self.assertNotIn("id-token: write", text)


if __name__ == "__main__":
    unittest.main()
