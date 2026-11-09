"""Synthetic, zero-network tests for the strict workflow-run record fetcher.

All GitHub API responses are fabricated in-memory; no token or request is real.
"""
from __future__ import annotations

import io
import json
import socket
import ssl
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from tools import ghcr_run_records as records
from tools.check_readonly_ghcr_package import NoRedirect

TOKEN = "synthetic-token-never-real"
SHA = "a" * 40
NOW = 1_800_000_000  # 2027-01-15T08:00:00Z


def run_json(**changes) -> dict:
    data = {
        "id": 123, "run_attempt": 1,
        "path": ".github/workflows/ghcr-readonly-private-publish.yml",
        "head_sha": SHA, "head_branch": "main", "event": "workflow_dispatch",
        "status": "in_progress", "conclusion": None,
        "created_at": "2027-01-15T07:58:00Z", "updated_at": "2027-01-15T07:59:00Z",
        "repository": {"full_name": "fab242/MCP"}, "pull_requests": [],
    }
    data.update(changes)
    return data


class FakeResponse:
    def __init__(self, body: bytes, status: int = 200):
        self._body, self.status = body, status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, limit=-1):
        return self._body if limit < 0 else self._body[:limit]


class Opener:
    def __init__(self, result):
        self.result, self.requests = result, []

    def __call__(self, request, timeout=None):
        self.requests.append((request, timeout))
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


def ok(payload) -> FakeResponse:
    return FakeResponse(json.dumps(payload).encode())


def http_error(code: int) -> HTTPError:
    return HTTPError("https://api.github.com/x", code, "m", {},
                     io.BytesIO(b'{"message":"secret-detail"}'))


class FetchRunTests(unittest.TestCase):
    def test_fetch_run_is_exact_and_strict(self):
        opener = Opener(ok(run_json()))
        record = records.fetch_run(123, TOKEN, opener)
        self.assertEqual((record.run_id, record.status, record.head_sha), (123, "in_progress", SHA))
        (request, timeout), = opener.requests
        self.assertEqual(request.full_url,
                         "https://api.github.com/repos/fab242/MCP/actions/runs/123"
                         "?exclude_pull_requests=true")
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.get_header("Authorization"), "Bearer " + TOKEN)
        self.assertEqual(timeout, records.TIMEOUT_SECONDS)

    def test_returned_id_must_match_requested_id(self):
        with self.assertRaises(records.RunRecordsDenied) as ctx:
            records.fetch_run(124, TOKEN, Opener(ok(run_json())))
        self.assertEqual(str(ctx.exception), "RUN_ID_MISMATCH")

    def test_invalid_input_is_rejected_before_request(self):
        opener = Opener(ok(run_json()))
        for run_id in (0, -1, True, "123", 1.0, 10 ** 20, None):
            with self.subTest(run_id=run_id):
                with self.assertRaises(records.RunRecordsDenied) as ctx:
                    records.fetch_run(run_id, TOKEN, opener)
                self.assertEqual(str(ctx.exception), "INVALID_RUN_ID")
        for token in ("", None):
            with self.subTest(token=token):
                with self.assertRaises(records.RunRecordsDenied) as ctx:
                    records.fetch_run(123, token, opener)
                self.assertEqual(str(ctx.exception), "MISSING_TOKEN")
        self.assertEqual(opener.requests, [])

    def test_http_and_network_errors_fail_closed_with_fixed_codes(self):
        for code in (301, 400, 401, 403, 404, 422, 500):
            with self.subTest(code=code):
                with self.assertRaises(records.RunRecordsDenied) as ctx:
                    records.fetch_run(123, TOKEN, Opener(http_error(code)))
                self.assertEqual(str(ctx.exception), "RUN_RECORDS_ERROR=HTTP_" + str(code))
                self.assertNotIn("secret-detail", str(ctx.exception))
        for error, code in ((URLError(socket.gaierror("d")), "DNS_ERROR"),
                            (URLError(ssl.SSLError("d")), "TLS_ERROR"),
                            (TimeoutError("d"), "TIMEOUT"),
                            (ConnectionResetError("d"), "NETWORK_ERROR")):
            with self.subTest(code=code):
                with self.assertRaises(records.RunRecordsDenied) as ctx:
                    records.fetch_run(123, TOKEN, Opener(error))
                self.assertEqual(str(ctx.exception), "RUN_RECORDS_ERROR=" + code)

    def test_response_shape_failures(self):
        cases = {
            "UNEXPECTED_STATUS": FakeResponse(json.dumps(run_json()).encode(), status=203),
            "OVERSIZED_RESPONSE": FakeResponse(b" " * (records.MAX_RUN_RESPONSE + 1)),
            "MALFORMED_RESPONSE": FakeResponse(b'{"id":1,"id":2}'),
            "INVALID_RUN_RECORD": ok(run_json(path="")),
        }
        for code, response in cases.items():
            with self.subTest(code=code):
                with self.assertRaises(records.RunRecordsDenied) as ctx:
                    records.fetch_run(123, TOKEN, Opener(response))
                self.assertEqual(str(ctx.exception), code)
        for body in (b"", b"[]", b"{bad", b'{"id": NaN}', b"\xff"):
            with self.subTest(body=body):
                with self.assertRaises(records.RunRecordsDenied) as ctx:
                    records.fetch_run(123, TOKEN, Opener(FakeResponse(body)))
                self.assertIn(str(ctx.exception), ("MALFORMED_RESPONSE", "INVALID_RUN_RECORD"))

    def test_token_never_appears_in_errors(self):
        for result in (http_error(403), FakeResponse(b"bad")):
            with self.subTest(result=type(result).__name__):
                with self.assertRaises(records.RunRecordsDenied) as ctx:
                    records.fetch_run(123, TOKEN, Opener(result))
                self.assertNotIn(TOKEN, str(ctx.exception))
                self.assertIsNone(ctx.exception.__cause__)

    def test_default_opener_has_no_proxy_and_no_redirects(self):
        captured = {}

        def fake_build_opener(*handlers):
            captured["handlers"] = handlers
            return type("O", (), {"open": staticmethod(
                lambda request, timeout=None: ok(run_json()))})()

        with patch.object(records, "build_opener", fake_build_opener):
            records.fetch_run(123, TOKEN)
        proxy, redirect = captured["handlers"]
        self.assertEqual(proxy.proxies, {})
        self.assertIsInstance(redirect, NoRedirect)


class ListingTests(unittest.TestCase):
    def test_listing_url_uses_created_filter_and_parses_completely(self):
        payload = {"total_count": 2, "workflow_runs": [run_json(), run_json(id=124)]}
        opener = Opener(ok(payload))
        result = records.fetch_consumer_listing(NOW - 600, TOKEN, opener)
        self.assertEqual([record.run_id for record in result], [123, 124])
        (request, _), = opener.requests
        self.assertEqual(
            request.full_url,
            "https://api.github.com/repos/fab242/MCP/actions/workflows/"
            "ghcr-readonly-private-publish.yml/runs?per_page=100"
            "&exclude_pull_requests=true&created=%3E%3D2027-01-15T07:50:00Z")

    def test_incomplete_or_invalid_listing_fails_closed(self):
        cases = {
            "INCOMPLETE_LISTING": [{"total_count": 3, "workflow_runs": [run_json()]},
                                   {"total_count": 0, "workflow_runs": []},
                                   {"workflow_runs": [run_json()]}, []],
            "INVALID_RUN_RECORD": [{"total_count": 1, "workflow_runs": [run_json(id=0)]}],
        }
        for code, payloads in cases.items():
            for payload in payloads:
                with self.subTest(code=code, payload=str(payload)[:50]):
                    with self.assertRaises(records.RunRecordsDenied) as ctx:
                        records.fetch_consumer_listing(NOW, TOKEN, Opener(ok(payload)))
                    self.assertEqual(str(ctx.exception), code)

    def test_listing_size_limit_and_invalid_time(self):
        with self.assertRaises(records.RunRecordsDenied) as ctx:
            records.fetch_consumer_listing(NOW, TOKEN, Opener(
                FakeResponse(b" " * (records.MAX_LISTING_RESPONSE + 1))))
        self.assertEqual(str(ctx.exception), "OVERSIZED_RESPONSE")
        opener = Opener(ok({}))
        for value in (0, -5, True, float(NOW), "2027", None):
            with self.subTest(value=value):
                with self.assertRaises(records.RunRecordsDenied) as ctx:
                    records.fetch_consumer_listing(value, TOKEN, opener)
                self.assertEqual(str(ctx.exception), "INVALID_TIME")
        self.assertEqual(opener.requests, [])


if __name__ == "__main__":
    unittest.main()
