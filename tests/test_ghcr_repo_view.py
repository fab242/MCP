"""Synthetic, zero-network tests for the repository-scoped GHCR single-package view.

No real token, GitHub API call, workflow connection or GHCR use. All responses
are fabricated in-memory fakes.
"""
from __future__ import annotations

import io
import json
import socket
import ssl
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from tools import ghcr_repo_view as view
from tools.check_readonly_ghcr_package import NoRedirect

TOKEN = "synthetic-token-never-real"


class FakeResponse:
    def __init__(self, body: bytes, status: int = 200):
        self._body = body
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, limit=-1):
        return self._body if limit < 0 else self._body[:limit]


def package_body(name=view.TARGET, **changes) -> bytes:
    data = {
        "id": 1,
        "name": name,
        "package_type": "container",
        "owner": {"login": "fab242", "type": "User"},
        "visibility": "private",
        "repository": {"full_name": "fab242/MCP"},
    }
    data.update(changes)
    data = {key: value for key, value in data.items() if value is not ...}
    return json.dumps(data).encode()


class Opener:
    """Records requests; returns a body or raises a prepared error."""

    def __init__(self, result):
        self.result = result
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append((request, timeout))
        if isinstance(self.result, BaseException):
            raise self.result
        if callable(self.result):
            return self.result(request)
        return self.result


def http_error(code: int, body: bytes = b'{"message":"secret-detail"}') -> HTTPError:
    return HTTPError("https://api.github.com/x", code, "msg", {}, io.BytesIO(body))


class ObserveTests(unittest.TestCase):
    def test_private_package_is_private_and_request_is_exact(self):
        opener = Opener(FakeResponse(package_body()))
        self.assertEqual(view.observe(view.TARGET, TOKEN, opener), view.PRIVATE)
        (request, timeout), = opener.requests
        self.assertEqual(request.full_url,
                         "https://api.github.com/users/fab242/packages/container/unraid-readonly-mcp")
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.get_header("Authorization"), "Bearer " + TOKEN)
        self.assertEqual(request.get_header("X-github-api-version"), "2022-11-28")
        self.assertEqual(timeout, view.TIMEOUT_SECONDS)

    def test_repository_field_is_optional(self):
        opener = Opener(FakeResponse(package_body(repository=...)))
        self.assertEqual(view.observe(view.TARGET, TOKEN, opener), view.PRIVATE)

    def test_404_is_not_visible_never_absent(self):
        result = view.observe(view.TARGET, TOKEN, Opener(http_error(404)))
        self.assertEqual(result, view.NOT_VISIBLE)
        self.assertNotIn("ABSENT", result.upper())

    def test_other_http_codes_fail_closed_with_exact_code_only(self):
        for code in (301, 302, 400, 401, 403, 410, 422, 429, 500, 502):
            with self.subTest(code=code):
                with self.assertRaises(view.RepoViewDenied) as ctx:
                    view.observe(view.TARGET, TOKEN, Opener(http_error(code)))
                self.assertEqual(str(ctx.exception), "REPO_VIEW_ERROR=HTTP_" + str(code))
                self.assertNotIn("secret-detail", str(ctx.exception))

    def test_network_errors_fail_closed_with_type_class_only(self):
        cases = {
            "DNS_ERROR": URLError(socket.gaierror("internal-host-detail")),
            "TLS_ERROR": URLError(ssl.SSLError("tls-detail")),
            "TIMEOUT": TimeoutError("timeout-detail"),
            "NETWORK_ERROR": ConnectionResetError("reset-detail"),
        }
        for code, error in cases.items():
            with self.subTest(code=code):
                with self.assertRaises(view.RepoViewDenied) as ctx:
                    view.observe(view.TARGET, TOKEN, Opener(error))
                self.assertEqual(str(ctx.exception), "REPO_VIEW_ERROR=" + code)
                self.assertNotIn("detail", str(ctx.exception))

    def test_non_200_success_status_is_denied(self):
        for status in (201, 204, 206, None):
            with self.subTest(status=status):
                with self.assertRaises(view.RepoViewDenied):
                    view.observe(view.TARGET, TOKEN,
                                 Opener(FakeResponse(package_body(), status=status)))

    def test_public_or_internal_visibility_is_denied(self):
        for visibility in ("public", "internal"):
            with self.subTest(visibility=visibility):
                with self.assertRaises(view.RepoViewDenied) as ctx:
                    view.observe(view.TARGET, TOKEN, Opener(
                        FakeResponse(package_body(visibility=visibility))))
                self.assertEqual(str(ctx.exception), "NOT_PRIVATE")

    def test_untrustworthy_metadata_is_denied(self):
        bad = {
            "wrong name": package_body(name="unraid-docker-only-mcp"),
            "wrong type": package_body(package_type="npm"),
            "wrong owner": package_body(owner={"login": "someone-else"}),
            "owner not dict": package_body(owner="fab242"),
            "missing owner": package_body(owner=...),
            "unknown visibility": package_body(visibility="secret"),
            "missing visibility": package_body(visibility=...),
            "other repository": package_body(repository={"full_name": "fab242/other"}),
            "repository not dict": package_body(repository="fab242/MCP"),
            "repository null": package_body(repository=None),
        }
        for label, body in bad.items():
            with self.subTest(label=label):
                with self.assertRaises(view.RepoViewDenied) as ctx:
                    view.observe(view.TARGET, TOKEN, Opener(FakeResponse(body)))
                self.assertEqual(str(ctx.exception), "UNTRUSTWORTHY_PACKAGE")

    def test_malformed_bodies_are_denied(self):
        bodies = [
            b"",
            b"not json",
            b"[]",
            b"\xff\xfe",
            b'{"name":"a","name":"b"}',
            b'{"name": NaN}',
            b'{"name": Infinity}',
        ]
        for body in bodies:
            with self.subTest(body=body):
                with self.assertRaises(view.RepoViewDenied) as ctx:
                    view.observe(view.TARGET, TOKEN, Opener(FakeResponse(body)))
                self.assertEqual(str(ctx.exception), "MALFORMED_RESPONSE")

    def test_oversized_body_is_denied(self):
        body = package_body() + b" " * (view.MAX_RESPONSE + 1)
        with self.assertRaises(view.RepoViewDenied) as ctx:
            view.observe(view.TARGET, TOKEN, Opener(FakeResponse(body)))
        self.assertEqual(str(ctx.exception), "OVERSIZED_RESPONSE")

    def test_input_validation_happens_before_any_request(self):
        opener = Opener(FakeResponse(package_body()))
        for package in ("other-package", "", None, "UNRAID-READONLY-MCP",
                        "unraid-readonly-mcp/../x"):
            with self.subTest(package=package):
                with self.assertRaises(view.RepoViewDenied):
                    view.observe(package, TOKEN, opener)
        for token in ("", None, b"bytes-token"):
            with self.subTest(token=token):
                with self.assertRaises(view.RepoViewDenied):
                    view.observe(view.TARGET, token, opener)
        self.assertEqual(opener.requests, [])

    def test_token_never_appears_in_errors(self):
        for result in (http_error(403), URLError("x"), FakeResponse(b"bad"),
                       FakeResponse(package_body(visibility="public"))):
            with self.subTest(result=type(result).__name__):
                with self.assertRaises(view.RepoViewDenied) as ctx:
                    view.observe(view.TARGET, TOKEN, Opener(result))
                self.assertNotIn(TOKEN, str(ctx.exception))
                self.assertIsNone(ctx.exception.__cause__)

    def test_default_opener_has_no_proxy_and_no_redirects(self):
        captured = {}

        def fake_build_opener(*handlers):
            captured["handlers"] = handlers
            return type("O", (), {"open": staticmethod(
                lambda request, timeout=None: FakeResponse(package_body()))})()

        with patch.object(view, "build_opener", fake_build_opener):
            self.assertEqual(view.observe(view.TARGET, TOKEN), view.PRIVATE)
        proxy, redirect = captured["handlers"]
        self.assertEqual(proxy.proxies, {})
        self.assertIsInstance(redirect, NoRedirect)

    def test_observe_all_reads_each_fixed_package_once_in_order(self):
        def respond(request):
            name = request.full_url.rsplit("/", 1)[1]
            if name == view.TARGET or name.startswith("mcp-"):
                raise http_error(404)
            return FakeResponse(package_body(name=name))

        opener = Opener(respond)
        result = view.observe_all(TOKEN, opener)
        self.assertEqual(result, {
            "mcp-release-bridge": view.NOT_VISIBLE,
            "mcp-update-planner": view.NOT_VISIBLE,
            "unraid-docker-authority": view.PRIVATE,
            "unraid-docker-only-mcp": view.PRIVATE,
            "unraid-readonly-mcp": view.NOT_VISIBLE,
        })
        names = [r.full_url.rsplit("/", 1)[1] for r, _ in opener.requests]
        self.assertEqual(names, sorted(view.PACKAGES))


class EvaluateTests(unittest.TestCase):
    def obs(self, target=view.NOT_VISIBLE, **controls):
        data = {name: view.PRIVATE for name in view.CONTROLS}
        data.update({name: view.NOT_VISIBLE for name in view.PACKAGES
                     if name not in view.CONTROLS})
        data.update(controls)
        data[view.TARGET] = target
        return data

    def test_bootstrap_before_returns_precondition_not_absence(self):
        result = view.evaluate("bootstrap", "before", self.obs())
        self.assertEqual(result, view.BOOTSTRAP_PRECONDITION)
        self.assertNotIn("ABSENT", result)

    def test_bootstrap_before_denies_visible_target(self):
        with self.assertRaises(view.RepoViewDenied) as ctx:
            view.evaluate("bootstrap", "before", self.obs(view.PRIVATE))
        self.assertEqual(str(ctx.exception), "TARGET_ALREADY_VISIBLE")

    def test_other_stages_require_private_target(self):
        for mode, stage in (("bootstrap", "after"), ("publish", "before"),
                            ("publish", "after")):
            with self.subTest(mode=mode, stage=stage):
                self.assertEqual(view.evaluate(mode, stage, self.obs(view.PRIVATE)),
                                 view.TARGET_PRIVATE)
                with self.assertRaises(view.RepoViewDenied) as ctx:
                    view.evaluate(mode, stage, self.obs(view.NOT_VISIBLE))
                self.assertEqual(str(ctx.exception), "TARGET_NOT_PRIVATE")

    def test_both_controls_are_mandatory(self):
        for control in view.CONTROLS:
            for mode, stage, target in (("bootstrap", "before", view.NOT_VISIBLE),
                                        ("publish", "before", view.PRIVATE)):
                with self.subTest(control=control, mode=mode):
                    observations = self.obs(target)
                    observations[control] = view.NOT_VISIBLE
                    with self.assertRaises(view.RepoViewDenied) as ctx:
                        view.evaluate(mode, stage, observations)
                    self.assertEqual(str(ctx.exception), "CONTROLS_NOT_VISIBLE")

    def test_invalid_inputs_are_denied(self):
        missing = self.obs()
        del missing["unraid-docker-authority"]
        extra = self.obs()
        extra["another"] = view.PRIVATE
        unknown = self.obs("absent")
        for observations in (missing, extra, unknown, None, [], "PRIVATE"):
            with self.subTest(observations=observations):
                with self.assertRaises(view.RepoViewDenied) as ctx:
                    view.evaluate("bootstrap", "before", observations)
                self.assertEqual(str(ctx.exception), "INVALID_OBSERVATIONS")
        for mode, stage in (("deploy", "before"), ("bootstrap", "during"), (None, None)):
            with self.subTest(mode=mode, stage=stage):
                with self.assertRaises(view.RepoViewDenied) as ctx:
                    view.evaluate(mode, stage, self.obs())
                self.assertEqual(str(ctx.exception), "INVALID_MODE")


if __name__ == "__main__":
    unittest.main()
