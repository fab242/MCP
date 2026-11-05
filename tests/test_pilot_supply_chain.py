"""Offline negative tests for hash-locked, wheel-only, Python 3.12 supply chain.

No installation, downloads, signatures or GitHub API calls are made here.
"""
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.pilot_check_wheelhouse import (
    WheelhouseError, assert_runner, check_wheelhouse, parse_lock
)

ROOT = Path(__file__).resolve().parents[1]
PILOT = ROOT / "requirements-pilot-signing.lock"
BRIDGE = ROOT / "requirements-bridge.lock"
FILENAME = "example_pkg-1.0.0-py3-none-any.whl"
SAMPLE = b"safe-wheel-test-bytes"
HASH = hashlib.sha256(SAMPLE).hexdigest()
REQUIREMENT = f"example-pkg==1.0.0 --hash=sha256:{HASH} # {FILENAME}\n"


class WheelhouseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "wheelhouse"
        self.path.mkdir()
        (self.path / FILENAME).write_bytes(SAMPLE)

    def check(self, lock=REQUIREMENT):
        return check_wheelhouse(lock, self.path, require_runner=False)

    def test_01_matching_real_sha_is_accepted(self):
        self.assertEqual(1, self.check()["wheel_count"])

    def test_02_sha_of_payload_is_checked_not_just_name(self):
        (self.path / FILENAME).write_bytes(SAMPLE + b"-tampered")
        with self.assertRaises(WheelhouseError):
            self.check()

    def test_03_missing_wheel_fails(self):
        (self.path / FILENAME).unlink()
        with self.assertRaises(WheelhouseError):
            self.check()

    def test_04_extra_whl_fails(self):
        (self.path / "other-1.0.0-py3-none-any.whl").write_bytes(b"data")
        with self.assertRaises(WheelhouseError):
            self.check()

    def test_05_source_archives_and_junk_fail(self):
        (self.path / "extra-1.0.tar.gz").write_bytes(b"data")
        with self.assertRaises(WheelhouseError):
            self.check()

    def test_06_symlink_wheel_fails(self):
        extra = self.path / "fake-1.0-py3-none-any.whl"
        extra.symlink_to(self.path / FILENAME)
        with self.assertRaises(WheelhouseError):
            self.check()

    def test_07_symlinked_wheelhouse_fails(self):
        link = Path(self.tmp.name) / "link"
        link.symlink_to(self.path, target_is_directory=True)
        with self.assertRaises(WheelhouseError):
            check_wheelhouse(REQUIREMENT, link, require_runner=False)

    def test_08_directory_with_whl_suffix_fails(self):
        (self.path / "extra-1.0-py3-none-any.whl").mkdir()
        with self.assertRaises(WheelhouseError):
            self.check()

    def test_09_missing_digest_fails(self):
        with self.assertRaises(WheelhouseError):
            self.check(f"example-pkg==1.0.0 # {FILENAME}")

    def test_10_wrong_version_fails(self):
        with self.assertRaises(WheelhouseError):
            self.check(REQUIREMENT.replace("==1.0.0", "==1.0.1"))

    def test_11_wrong_package_name_fails(self):
        with self.assertRaises(WheelhouseError):
            self.check(REQUIREMENT.replace("example-pkg", "other"))

    def test_12_index_url_and_wildcard_fails(self):
        for item in ("--index-url https://pypi.org/simple\n", "example-pkg>=1.0\n",
                     "--extra-index-url https://evil.invalid\n", "-r another.lock\n"):
            with self.subTest(item=item), self.assertRaises(WheelhouseError):
                self.check(REQUIREMENT + item)

    def test_13_duplicate_package_fails(self):
        with self.assertRaises(WheelhouseError):
            parse_lock(REQUIREMENT + REQUIREMENT)

    def test_14_wrong_digest_fails(self):
        with self.assertRaises(WheelhouseError):
            self.check(REQUIREMENT.replace(HASH, "0" * 64))

    def test_15_filename_case_is_checked(self):
        with self.assertRaises(WheelhouseError):
            self.check(REQUIREMENT.replace(FILENAME, FILENAME.upper()))

    def test_16_require_exactly_one_wheel_per_package(self):
        another = "example-pkg==1.0.0 --hash=sha256:" + HASH + \
                  " # example_pkg-1.0.0-cp312-cp312-manylinux_2_17_x86_64.whl\n"
        with self.assertRaises(WheelhouseError):
            self.check(REQUIREMENT + another)

    def test_17_empty_lock_fails(self):
        with self.assertRaises(WheelhouseError):
            parse_lock("# no wheels\n")

    def test_18_actual_locks_are_complete_not_placeholder(self):
        bridge = parse_lock(BRIDGE.read_text())
        pilot = parse_lock(PILOT.read_text())
        self.assertEqual(34, len(bridge))
        self.assertEqual(34, len(pilot))
        self.assertEqual("sigstore", next(n for n in pilot if n == "sigstore"))
        self.assertIn("jsonschema", pilot)
        self.assertIn("cryptography", pilot)
        self.assertIn("requests", bridge)
        self.assertIn("pyjwt", bridge)
        self.assertNotEqual(bridge["pyjwt"], pilot["pyjwt"])

    def test_19_actual_locks_never_accept_source_packages(self):
        for path in (PILOT, BRIDGE):
            with self.subTest(file=path.name):
                raw = path.read_text()
                self.assertNotIn("https://", raw.split("# Bridge +")[-1] if path == BRIDGE else raw.split("# Minimal actual")[-1])
                self.assertEqual(34, raw.count(" --hash=sha256:"))
                self.assertNotIn(".tar.gz", raw)
                self.assertNotIn("--extra-index-url", raw)
                self.assertNotIn("--index-url", raw)

    def test_20_runner_compatibility_is_enforced(self):
        with patch("tools.pilot_check_wheelhouse.platform.machine", return_value="aarch64"):
            with self.assertRaises(WheelhouseError):
                assert_runner()


if __name__ == "__main__":
    unittest.main()
