"""Offline GHCR package bootstrap decisions: absolutely no network, no writes."""
from __future__ import annotations
import io
import json
import unittest
import urllib.error
from unittest.mock import Mock

from tools.check_ghcr_packages import (
    PACKAGES, PackageCheckError, read_status, validate_statuses,
)


class Response:
    status = 200
    def __init__(self, package, visibility="private", kind="container"):
        self.contents = json.dumps({
            "name": package,
            "visibility": visibility,
            "package_type": kind,
        }).encode()
    def __enter__(self): return self
    def __exit__(self, *exc): return None
    def read(self, count): return self.contents


class GHCRBootstrapTests(unittest.TestCase):
    def test_two_absent_only_allowed_for_approved_bootstrap_before(self):
        states = {p: "absent" for p in PACKAGES}
        validate_statuses(states, "bootstrap", "before")
        for mode, stage in [("publish", "before"), ("bootstrap", "after"), ("publish", "after")]:
            with self.subTest(mode=mode, stage=stage), self.assertRaises(PackageCheckError):
                validate_statuses(states, mode, stage)

    def test_private_only_allowed_for_publish_or_after(self):
        states = {p: "private" for p in PACKAGES}
        for mode, stage in [("publish", "before"), ("publish", "after"), ("bootstrap", "after")]:
            validate_statuses(states, mode, stage)
        with self.assertRaises(PackageCheckError):
            validate_statuses(states, "bootstrap", "before")

    def test_mixed_or_incomplete_states_are_denied(self):
        left, right = PACKAGES
        for states in [
            {left: "absent", right: "private"},
            {left: "private", right: "absent"},
            {left: "unknown", right: "absent"},
            {left: "absent"},
        ]:
            for mode in ("bootstrap", "publish"):
                with self.subTest(states=states, mode=mode), self.assertRaises(PackageCheckError):
                    validate_statuses(states, mode, "before")

    def test_http_404_only_is_absent(self):
        def fail(url, timeout):
            raise urllib.error.HTTPError(url.full_url, 404, "missing", {}, None)
        self.assertEqual(read_status(PACKAGES[0], "safe-token", fail), "absent")
        for status in (401, 403, 429, 500):
            def denied(url, timeout):
                raise urllib.error.HTTPError(url.full_url, status, "blocked", {}, None)
            with self.subTest(status=status), self.assertRaises(PackageCheckError):
                read_status(PACKAGES[0], "safe-token", denied)

    def test_nonprivate_rejected_and_private_accepted(self):
        name = PACKAGES[0]
        self.assertEqual(read_status(name, "safe-token", lambda url, timeout: Response(name)), "private")
        for visibility in ("public", "internal", None):
            with self.subTest(visibility=visibility), self.assertRaises(PackageCheckError):
                read_status(name, "safe-token", lambda url, timeout: Response(name, visibility))

    def test_wrong_package_type_and_id_rejected(self):
        package = PACKAGES[0]
        with self.assertRaises(PackageCheckError):
            read_status(package, "safe-token", lambda url, timeout: Response("unexpected"))
        with self.assertRaises(PackageCheckError):
            read_status(package, "safe-token", lambda url, timeout: Response(package, kind="npm"))

    def test_missing_token_invalid_package_and_network_failure_denied(self):
        with self.assertRaises(PackageCheckError):
            read_status(PACKAGES[0], "")
        with self.assertRaises(PackageCheckError):
            read_status("unexpected-package", "safe-token")
        def network_down(url, timeout):
            raise urllib.error.URLError("network down")
        with self.assertRaises(PackageCheckError):
            read_status(PACKAGES[0], "safe-token", network_down)

    def test_bad_modes_and_stages_denied(self):
        states = {p: "private" for p in PACKAGES}
        for mode, stage in [("bad", "before"), ("bootstrap", "unknown")]:
            with self.assertRaises(PackageCheckError):
                validate_statuses(states, mode, stage)


if __name__ == "__main__":
    unittest.main()
