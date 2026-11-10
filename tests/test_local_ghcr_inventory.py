"""Offline synthetic tests: no GitHub auth, network, publish, or credentials."""
from __future__ import annotations

import contextlib
import io
import json
import socket
import ssl
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from tools import check_local_ghcr_inventory as inventory

FAKE_TOKEN = "synthetic-read-packages-token"
ACCOUNT_ID = 4242
UNSET = object()


def user(login="fab242", user_id=ACCOUNT_ID, kind="User"):
    return {"login": login, "id": user_id, "type": kind}


def package(name, visibility="private", owner=None, package_type="container"):
    return {"name": name, "visibility": visibility, "package_type": package_type,
            "owner": user() if owner is None else owner}


def controls(*extra):
    # Planner and bridge are published and private (established) since U2b-4d.
    names = sorted(inventory.PRIVATE_CONTROLS) + ["mcp-release-bridge", "mcp-update-planner"]
    return [package(name) for name in names] + list(extra)


def packages_page(page):
    return f"{inventory.PACKAGES_URL}?package_type=container&per_page=100&page={page}"


def link(page, rel="next"):
    return f'<{packages_page(page)}>; rel="{rel}"'


class Response:
    status = 200

    def __init__(self, body, headers=None, status=200):
        self.body = (body if isinstance(body, bytes) else json.dumps(body).encode())
        self.headers = {} if headers is None else headers
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size):
        return self.body[:size]


class FakeOpen:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []

    def __call__(self, request, timeout):
        self.requests.append((request, timeout))
        result = next(self.responses)
        if isinstance(result, Exception):
            raise result
        return result


def checking(*pages, identity=UNSET):
    fake = FakeOpen(Response(user() if identity is UNSET else identity),
                    *(Response(p) if not isinstance(p, (Response, Exception)) else p for p in pages))
    return fake


class LocalInventoryTests(unittest.TestCase):
    def setUp(self):
        # Any attempt to select a non-injected network transport fails the test.
        guard = patch.object(inventory, "build_opener", side_effect=AssertionError("network prohibited"))
        guard.start()
        self.addCleanup(guard.stop)
        socket_guard = patch("socket.socket", side_effect=AssertionError("network prohibited"))
        socket_guard.start()
        self.addCleanup(socket_guard.stop)

    def assert_denied(self, fake, code=None):
        with self.assertRaises(inventory.InventoryDenied) as caught:
            inventory.observe(FAKE_TOKEN, opener=fake)
        if code is not None:
            self.assertEqual(str(caught.exception), code)

    def test_owner_and_control_packages_prove_provisional_absence(self):
        fake = checking(controls())
        self.assertEqual(inventory.observe(FAKE_TOKEN, opener=fake), "absent")
        self.assertEqual([req.full_url for req, _ in fake.requests],
                         [inventory.IDENTITY_URL, packages_page(1)])
        for req, timeout in fake.requests:
            self.assertEqual(req.get_method(), "GET")
            self.assertEqual(req.get_header("Authorization"), "Bearer " + FAKE_TOKEN)
            self.assertEqual(req.get_header("Accept"), "application/vnd.github+json")
            self.assertEqual(timeout, 10)

    def test_present_target_is_not_absent(self):
        self.assertEqual(inventory.observe(FAKE_TOKEN, opener=checking(
            controls(package(inventory.TARGET)))), "private")
        for state in ("public", "internal", "unknown", None):
            with self.subTest(visibility=state):
                self.assert_denied(checking(controls(package(inventory.TARGET, state))))

    def test_both_private_controls_are_mandatory(self):
        for page in ([], [package("unraid-docker-only-mcp")],
                     [package("unraid-docker-authority")],
                     [package("unraid-docker-only-mcp", "public"), package("unraid-docker-authority")],
                     [package("unraid-docker-only-mcp"), package("unraid-docker-authority", "internal")]):
            with self.subTest(page=page):
                self.assert_denied(checking(page), "PRIVATE_CONTROLS_MISSING")

    def test_authenticated_user_must_match_owner_id_and_type(self):
        for wrong in (user("outsider"), user(kind="Organization"),
                      user(user_id=True), {"login": "fab242"}, [], None):
            with self.subTest(identity=wrong):
                fake = checking(controls(), identity=wrong)
                self.assert_denied(fake, "WRONG_IDENTITY")
                self.assertEqual(len(fake.requests), 1)

    def test_every_package_must_match_authenticated_owner(self):
        bad = [package("extra", owner=user("outsider")),
               package("extra", owner=user(user_id=13)),
               package("extra", owner=user(kind="Organization")),
               package("extra", owner={"login": "fab242"}),
               package("extra", package_type="docker"),
               package("extra", visibility="secret"),
               package(""), {"not": "a package"}, False]
        for record in bad:
            with self.subTest(record=record):
                self.assert_denied(checking(controls(record)), "INVALID_INVENTORY")

    def test_late_target_requires_full_pagination(self):
        first = controls(*(package("filler-" + str(i)) for i in range(96)))
        self.assertEqual(len(first), 100)
        fake = checking(Response(first, {"Link": link(2) + ", " + link(2, "last")}),
                        [package(inventory.TARGET)])
        self.assertEqual(inventory.observe(FAKE_TOKEN, opener=fake), "private")
        self.assertEqual(fake.requests[-1][0].full_url, packages_page(2))
        self.assertEqual(inventory.observe(FAKE_TOKEN, opener=checking(first, [])), "absent")

    def test_short_page_with_next_is_denied(self):
        fake = checking(Response(controls(), {"Link": link(2)}))
        self.assert_denied(fake, "INVALID_PAGINATION")

    def test_full_last_page_without_confirmed_end_denied(self):
        first = controls(*(package("one-" + str(i)) for i in range(96)))
        all_pages = [first] + [[package(f"p{p}-{i}") for i in range(100)]
                               for p in range(2, inventory.MAX_PAGES + 1)]
        self.assert_denied(checking(*all_pages), "PAGINATION_BOUND")

    def test_invalid_next_link_is_never_followed(self):
        first = controls(*(package("filler-" + str(i)) for i in range(96)))
        bad_links = [
            '<https://evil.invalid/user/packages?package_type=container&per_page=100&page=2>; rel="next"',
            '<http://api.github.com/user/packages?package_type=container&per_page=100&page=2>; rel="next"',
            link(3), link(101), link(2) + ", " + link(2),
            link(2, "last"), link(2) + ", " + link(1, "last"), link(2).replace("container", "npm"),
            '<https://api.github.com/user/packages?package_type=container&per_page=100&page=2>; rel="bogus"',
            '<https://api.github.com/user/packages?package_type=container&per_page=100&page=2&token=x>; rel="next"',
            'x' * (inventory.MAX_LINK_LENGTH + 1),
        ]
        for value in bad_links:
            with self.subTest(value=value[:30]):
                fake = checking(Response(first, {"Link": value}))
                self.assert_denied(fake, "INVALID_PAGINATION")
                self.assertEqual(len(fake.requests), 2)

    def test_invalid_json_duplicate_records_and_size_are_denied(self):
        for body, code in [(b"{not-json", "INVALID_JSON"),
                           (b" " * (inventory.MAX_RESPONSE + 1), "OVERSIZED_RESPONSE"),
                           ({"packages": controls()}, "INVALID_INVENTORY"),
                           (controls(package("unraid-docker-authority")), "INVALID_INVENTORY"),
                           ([package(f"p{i}") for i in range(101)], "INVALID_INVENTORY")]:
            with self.subTest(code=code):
                self.assert_denied(checking(body), code)

    def test_duplicate_across_pages_is_denied(self):
        first = controls(*(package("filler-" + str(i)) for i in range(96)))
        self.assert_denied(checking(first, [package("filler-0")]), "INVALID_INVENTORY")

    def test_all_http_errors_are_fail_closed_with_sanitized_diagnostics(self):
        for status in (400, 401, 403, 404, 429, 500, 503, 599):
            with self.subTest(status=status):
                exc = HTTPError("https://host.invalid/secret", status,
                                "sensitive message", {"Authorization": "secret"}, None)
                with self.assertRaises(inventory.InventoryDenied) as raised:
                    inventory.observe(FAKE_TOKEN, opener=checking(exc))
                self.assertEqual(str(raised.exception), "HTTP_" + str(status))
                self.assertNotIn("secret", str(raised.exception))
        for fake_code in (True, "403", 600, None):
            exc = HTTPError("https://host.invalid/secret", fake_code,
                            "secret", {"Authorization": "secret"}, None)
            self.assert_denied(checking(exc), "HTTP_OTHER")

    def test_network_errors_and_redirects_fail_closed(self):
        cases = [(URLError(socket.gaierror(-2, "secret")), "DNS_ERROR"),
                 (URLError(ssl.SSLError("secret")), "TLS_ERROR"),
                 (URLError(TimeoutError("secret")), "TIMEOUT"),
                 (URLError("secret"), "NETWORK_ERROR"),
                 (ConnectionError("secret"), "NETWORK_ERROR"),
                 (Response(controls(), status=302), "UNEXPECTED_HTTP_STATUS")]
        for err, result in cases:
            with self.subTest(result=result):
                self.assert_denied(checking(err), result)
        no_redirect = inventory.NoRedirect()
        self.assertIsNone(no_redirect.redirect_request(None, None, 302, "", {}, "https://evil.invalid"))

    def test_invalid_token_does_not_trigger_any_request(self):
        for invalid in ("", "   ", None, True, "x\nHeader: z", "x\x00z", "x\rz"):
            fake = checking(controls())
            self._assert_bad_token(invalid, fake)
            self.assertEqual(len(fake.requests), 0)

    def _assert_bad_token(self, invalid, fake):
        with self.assertRaises(inventory.InventoryDenied) as raised:
            inventory.observe(invalid, opener=fake)
        self.assertEqual(str(raised.exception), "INVALID_TOKEN")

    def test_cli_prints_only_redacted_observation(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(inventory.getpass, "getpass", return_value=FAKE_TOKEN), \
             patch.object(inventory, "build_opener", return_value=type("Opener", (), {
                 "open": checking(controls())})()), \
             contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            self.assertEqual(inventory.main([]), 0)
        self.assertEqual(stdout.getvalue().strip(), "LOCAL_GHCR_OBSERVATION=ABSENT_PROVISIONAL")
        self.assertEqual(stderr.getvalue(), "")
        self.assertNotIn(FAKE_TOKEN, stdout.getvalue())
        self.assertNotIn("unraid-docker-only-mcp", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
