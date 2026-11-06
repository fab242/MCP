"""Negative and positive offline tests for manual-only draft restoration."""
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import pilot_restore_draft_once as restore

ROOT = Path(__file__).resolve().parents[1]
MAIN_SHA = "b" * 40
WORKFLOW = ROOT / ".github/workflows/restore-private-pilot-draft-once.yml"


def release(draft=False):
    return {
        "id": restore.RELEASE_ID, "tag_name": restore.TAG,
        "target_commitish": restore.COMMIT, "name": restore.TITLE,
        "body": "# " + restore.TITLE + "\nPrivate pilot only",
        "draft": draft, "prerelease": False,
        "assets": [], "published_at": None if draft else "2026-11-06T08:05:09Z",
        "immutable": False,
    }


def tag():
    return {"ref": "refs/tags/" + restore.TAG,
            "object": {"type": "commit", "sha": restore.COMMIT}}


def head():
    return {"object": {"type": "commit", "sha": MAIN_SHA}}


class RestoreTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "GITHUB_REPOSITORY": restore.REPOSITORY,
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_SHA": MAIN_SHA,
        })
        self.env.start()
        self.addCleanup(self.env.stop)

    def calls(self, before=None, after=None, tag_ref=None, live_head=None):
        before = release() if before is None else before
        after = release(True) if after is None else after
        responses = [
            before, tag() if tag_ref is None else tag_ref,
            head() if live_head is None else live_head,
            after, after, tag() if tag_ref is None else tag_ref,
        ]
        with patch.object(restore, "github", side_effect=responses) as mock:
            restore.run()
            return mock.call_args_list

    def test_one_patch_only_draft_true(self):
        calls = self.calls()
        writes = [c for c in calls if c.kwargs.get("method") == "PATCH"]
        self.assertEqual(1, len(writes))
        self.assertEqual("/releases/436177288", writes[0].args[0])
        self.assertEqual({"draft": True}, writes[0].kwargs["payload"])

    def test_already_draft_does_not_write(self):
        with patch.object(restore, "github", side_effect=[
            release(True), tag(), head(),
        ]) as mock:
            restore.run()
        self.assertEqual(3, mock.call_count)

    def test_any_different_release_identity_rejected_before_patch(self):
        for key, value in [
            ("id", 1), ("tag_name", "untagged-old"), ("target_commitish", MAIN_SHA),
            ("name", "other"), ("body", "different"), ("prerelease", True),
            ("assets", [{"id": 1}]), ("published_at", None),
        ]:
            current = release()
            current[key] = value
            with self.subTest(key=key):
                with patch.object(restore, "github", side_effect=[
                    current, tag(), head(),
                ]) as mock, self.assertRaises(restore.RestoreRejected):
                    restore.run()
                self.assertFalse(any(c.kwargs.get("method") == "PATCH"
                                     for c in mock.call_args_list))

    def test_protected_tag_or_live_head_mismatch_rejected(self):
        invalid = [
            ({"ref": "refs/tags/v0.0.1", "object": {"type": "tag",
                                                   "sha": restore.COMMIT}}, head()),
            ({"ref": "refs/tags/v0.0.1", "object": {"type": "commit",
                                                   "sha": MAIN_SHA}}, head()),
            (tag(), {"object": {"type": "commit", "sha": "c" * 40}}),
        ]
        for ref, current_head in invalid:
            with self.subTest(ref=ref, head=current_head):
                with patch.object(restore, "github", side_effect=[
                    release(), ref, current_head
                ]) as mock, self.assertRaises(restore.RestoreRejected):
                    restore.run()
                self.assertFalse(any(c.kwargs.get("method") == "PATCH"
                                     for c in mock.call_args_list))

    def test_wrong_runtime_context_rejected(self):
        for key, value in [
            ("GITHUB_REPOSITORY", "other/repo"),
            ("GITHUB_REF", "refs/tags/v0.0.1"),
            ("GITHUB_EVENT_NAME", "push"),
        ]:
            with self.subTest(key=key), patch.dict(os.environ, {key: value}):
                with patch.object(restore, "github") as mock, self.assertRaises(
                    restore.RestoreRejected
                ):
                    restore.run()
                mock.assert_not_called()

    def test_wrong_dispatch_sha_rejected(self):
        with patch.dict(os.environ, {"GITHUB_SHA": "c" * 40}):
            with patch.object(restore, "github", side_effect=[
                release(), tag(), head()
            ]) as mock, self.assertRaises(restore.RestoreRejected):
                restore.run()
            self.assertFalse(any(c.kwargs.get("method") == "PATCH"
                                 for c in mock.call_args_list))

    def test_patch_ignored_fails_closed(self):
        with self.assertRaises(restore.RestoreRejected):
            self.calls(after=release())

    def test_unexpected_other_metadata_change_fails_closed(self):
        candidate = release(True)
        candidate["name"] = "Changed by GitHub"
        with self.assertRaises(restore.RestoreRejected):
            self.calls(after=candidate)

    def test_github_function_limits_mutation(self):
        with patch.dict(os.environ, {"GH_TOKEN": "fake-token"}):
            for path, method, payload in [
                ("/releases/1", "PATCH", {"draft": True}),
                (f"/releases/{restore.RELEASE_ID}", "PATCH", {"draft": False}),
                (f"/releases/{restore.RELEASE_ID}", "PATCH", {"tag_name": restore.TAG}),
                ("/git/ref/tags/v0.0.1", "PATCH", {"draft": True}),
            ]:
                with self.subTest(path=path, payload=payload):
                    with self.assertRaises(restore.RestoreRejected):
                        restore.github(path, method=method, payload=payload)

    def test_new_workflow_is_manual_only(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("on:\n  workflow_dispatch:", text)
        self.assertIn("inputs.confirmation == 'RESTORE_DRAFT_436177288'", text)
        self.assertIn("github.ref == 'refs/heads/main'", text)
        self.assertIn("persist-credentials: false", text)
        self.assertIn("contents: write", text)
        self.assertNotIn("id-token: write", text)
        for forbidden in ("pull_request:", "push:", "schedule:", "release:"):
            self.assertNotIn(forbidden, text)


if __name__ == "__main__":
    unittest.main()
