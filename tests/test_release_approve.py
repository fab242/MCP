"""Offline tests for tools/release_approve.py.

Everything is synthetic: an ephemeral Ed25519 key made by openssl, a throw-away git repository with a
stub ``release_tools`` package, no network, no real approval key, no passphrase.
"""
import argparse
import base64
import hashlib
import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from tools import release_approve as ra

HAVE_TOOLS = bool(shutil.which("openssl") and shutil.which("git"))
DIGEST = "sha256:" + "a" * 64
SPKI_PREFIX = bytes.fromhex("302a300506032b6570032100")
DOMAIN = b"TEST-DOMAIN\x00"

STUB_CLI = '''
import argparse, base64, json, os, time
ap = argparse.ArgumentParser()
sub = ap.add_subparsers(dest="c", required=True)
p = sub.add_parser("approval-payload")
for name in ("tag", "commit", "digest", "output", "sign-input"):
    p.add_argument("--" + name, required=True)
a = ap.parse_args()
doc = {"ref": "refs/tags/" + a.tag, "source_commit": a.commit,
       "image_digest": os.environ.get("STUB_DIGEST") or a.digest,
       "expires_at": int(time.time()) + 900, "nonce": "0" * 32}
raw = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()
open(a.output, "wb").write(raw)
open(a.sign_input, "wb").write(b"TEST-DOMAIN\\x00" + raw)
print(base64.urlsafe_b64encode(raw).decode().rstrip("="))
'''


def sh(cmd, cwd=None):
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True,
                          env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}).stdout


@unittest.skipUnless(HAVE_TOOLS, "openssl and git required")
class ReleaseApproveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="test-release-approve-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.key, self.pub = self.tmp / "key.pem", self.tmp / "pub.pem"
        sh(["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(self.key)])
        sh(["openssl", "pkey", "-in", str(self.key), "-pubout", "-out", str(self.pub)])
        der = subprocess.run(["openssl", "pkey", "-pubin", "-in", str(self.pub), "-outform", "DER"],
                             check=True, capture_output=True).stdout
        self.pub_raw = der[len(SPKI_PREFIX):]
        self.fingerprint = hashlib.sha256(self.pub_raw).hexdigest()
        self.repo = self.tmp / "repo"
        self.make_repo(self.fingerprint)

    def make_repo(self, fingerprint):
        shutil.rmtree(self.repo, ignore_errors=True)
        (self.repo / "release_tools").mkdir(parents=True)
        (self.repo / "release_tools" / "__init__.py").write_text("")
        (self.repo / "release_tools" / "cli.py").write_text(STUB_CLI)
        (self.repo / "release_tools" / "lib.py").write_text(
            f'TRUSTED_APPROVER_ED25519_PUBLIC_KEY_SHA256 = "{fingerprint}"\n')
        sh(["git", "init", "-q", "-b", "main"], self.repo)
        sh(["git", "add", "."], self.repo)
        sh(["git", "commit", "-q", "-m", "init"], self.repo)
        self.commit = sh(["git", "rev-parse", "HEAD"], self.repo).strip()
        sh(["git", "tag", "v1.2.3"], self.repo)

    def args(self, **over):
        base = dict(repo_dir=str(self.repo), tag="v1.2.3", commit=self.commit, digest=DIGEST,
                    key=str(self.key), pub=str(self.pub), work_dir=str(self.tmp))
        base.update(over)
        return argparse.Namespace(**base)

    def run_ok(self, **over):
        return ra.run(self.args(**over), ask=lambda _p: "v1.2.3")

    def test_success_outputs_verifiable_public_values(self):
        result = self.run_ok()
        values = result["values"]
        self.assertEqual(set(values), {"approval_payload_b64", "approval_signature_b64",
                                       "approval_public_key_b64"})

        def dec(v):
            return base64.urlsafe_b64decode(v + "=" * (-len(v) % 4))
        payload, signature, public = (dec(values[k]) for k in
                                      ("approval_payload_b64", "approval_signature_b64",
                                       "approval_public_key_b64"))
        self.assertEqual(public, self.pub_raw)
        self.assertEqual(len(signature), 64)
        doc = json.loads(payload)
        self.assertEqual((doc["ref"], doc["source_commit"], doc["image_digest"]),
                         ("refs/tags/v1.2.3", self.commit, DIGEST))
        Ed25519PublicKey.from_public_bytes(public).verify(signature, DOMAIN + payload)
        self.assertGreater(result["remaining"], 800)
        for value in values.values():
            self.assertNotIn("=", value)

    def test_output_file_private_and_contains_no_key_material(self):
        result = self.run_ok()
        mode = stat.S_IMODE(result["file"].stat().st_mode)
        self.assertEqual(mode, 0o600)
        self.assertEqual(stat.S_IMODE(result["work_dir"].stat().st_mode), 0o700)
        key_text = self.key.read_text()
        for path in result["work_dir"].iterdir():
            data = path.read_bytes()
            self.assertNotIn(b"PRIVATE KEY", data)
            self.assertNotIn(key_text.encode(), data)

    def test_checkout_not_dirtied(self):
        self.run_ok()
        self.assertEqual(sh(["git", "status", "--porcelain"], self.repo).strip(), "")

    def test_input_formats(self):
        for over in ({"tag": "1.2.3"}, {"tag": "v1.2"}, {"tag": "v1.2.3-rc1"}, {"commit": "abc"},
                     {"commit": "A" * 40}, {"digest": "sha256:abc"}, {"digest": "a" * 64}):
            with self.subTest(over=over), self.assertRaises(ra.ApprovalError):
                ra.run(self.args(**over), ask=lambda _p: "v1.2.3")

    def test_head_must_equal_commit(self):
        with self.assertRaisesRegex(ra.ApprovalError, "not the approved commit"):
            self.run_ok(commit="b" * 40)

    def test_dirty_checkout_refused(self):
        (self.repo / "untracked.py").write_text("x = 1\n")
        with self.assertRaisesRegex(ra.ApprovalError, "not clean"):
            self.run_ok()

    def test_modified_tracked_file_refused(self):
        (self.repo / "release_tools" / "cli.py").write_text("raise SystemExit(0)\n")
        with self.assertRaisesRegex(ra.ApprovalError, "not clean"):
            self.run_ok()

    def test_annotated_tag_refused(self):
        sh(["git", "tag", "-a", "v1.2.4", "-m", "annotated"], self.repo)
        with self.assertRaisesRegex(ra.ApprovalError, "lightweight"):
            self.run_ok(tag="v1.2.4")

    def test_missing_tag_refused(self):
        with self.assertRaises(ra.ApprovalError):
            self.run_ok(tag="v9.9.9")

    def test_tag_on_other_commit_refused(self):
        sh(["git", "commit", "-q", "--allow-empty", "-m", "second"], self.repo)
        new_head = sh(["git", "rev-parse", "HEAD"], self.repo).strip()
        with self.assertRaisesRegex(ra.ApprovalError, "points to"):
            self.run_ok(commit=new_head)

    def test_wrong_pinned_fingerprint_refused_before_any_signing(self):
        self.make_repo("0" * 64)
        with mock.patch.object(ra, "_run", wraps=ra._run) as spy, \
                self.assertRaisesRegex(ra.ApprovalError, "fingerprint pinned"):
            self.run_ok()
        self.assertFalse(any(call.args[0][:2] == ["openssl", "pkeyutl"] for call in spy.call_args_list))

    def test_no_pinned_fingerprint_refused(self):
        self.make_repo("not-a-fingerprint")
        with self.assertRaisesRegex(ra.ApprovalError, "No valid trusted approver"):
            self.run_ok()

    def test_other_public_key_refused(self):
        other_key, other_pub = self.tmp / "other.pem", self.tmp / "other-pub.pem"
        sh(["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(other_key)])
        sh(["openssl", "pkey", "-in", str(other_key), "-pubout", "-out", str(other_pub)])
        with self.assertRaisesRegex(ra.ApprovalError, "fingerprint pinned"):
            self.run_ok(key=str(other_key), pub=str(other_pub))

    def test_confirmation_required_and_no_signing_without_it(self):
        for answer in ("", "yes", "v1.2.4", "y"):
            with self.subTest(answer=answer), mock.patch.object(ra, "_run", wraps=ra._run) as spy, \
                    self.assertRaisesRegex(ra.ApprovalError, "Aborted"):
                ra.run(self.args(), ask=lambda _p, a=answer: a)
            self.assertFalse(any(call.args[0][:2] == ["openssl", "pkeyutl"] for call in spy.call_args_list))

    def test_payload_must_match_inputs(self):
        with mock.patch.dict(os.environ, {"STUB_DIGEST": "sha256:" + "b" * 64}), \
                self.assertRaisesRegex(ra.ApprovalError, "does not match"):
            self.run_ok()

    def test_expired_approval_refused(self):
        with self.assertRaisesRegex(ra.ApprovalError, "expired"):
            ra.run(self.args(), ask=lambda _p: "v1.2.3", now=lambda: 4_000_000_000)

    def test_missing_key_files(self):
        with self.assertRaisesRegex(ra.ApprovalError, "not found"):
            self.run_ok(pub=str(self.tmp / "missing.pem"))

    def test_non_ed25519_public_key_refused(self):
        rsa_key, rsa_pub = self.tmp / "rsa.pem", self.tmp / "rsa-pub.pem"
        sh(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(rsa_key)])
        sh(["openssl", "pkey", "-in", str(rsa_key), "-pubout", "-out", str(rsa_pub)])
        with self.assertRaisesRegex(ra.ApprovalError, "raw Ed25519"):
            self.run_ok(key=str(rsa_key), pub=str(rsa_pub))

    def test_cli_exit_codes_and_no_secret_output(self):
        argv = ["--repo-dir", str(self.repo), "--tag", "v1.2.3", "--commit", self.commit,
                "--digest", DIGEST, "--key", str(self.key), "--pub", str(self.pub),
                "--work-dir", str(self.tmp)]
        with mock.patch("builtins.input", return_value="no"):
            self.assertEqual(ra.main(argv), 1)
        with mock.patch("builtins.input", return_value="v1.2.3"), \
                mock.patch("sys.stdout") as out:
            self.assertEqual(ra.main(argv), 0)
        printed = "".join(call.args[0] for call in out.write.call_args_list)
        self.assertIn("approval_payload_b64=", printed)
        self.assertNotIn("PRIVATE KEY", printed)


class PureFunctionTests(unittest.TestCase):
    def test_b64url_has_no_padding(self):
        self.assertEqual(ra.b64url(b"\xff\xfe"), "__4")
        self.assertNotIn("=", ra.b64url(b"a"))

    def test_check_inputs_accepts_valid(self):
        ra.check_inputs("v0.0.1", "0" * 40, "sha256:" + "f" * 64)


if __name__ == "__main__":
    unittest.main()
