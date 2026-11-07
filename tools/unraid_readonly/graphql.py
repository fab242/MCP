"""Fixed-query HTTPS-only Unraid GraphQL reader. No Docker socket or mutations."""
from __future__ import annotations

import json
import ssl
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener


class Unavailable(ValueError):
    """A request is unsupported or denied; never retry on uncertainty."""


QUERIES = {
    "version": "query ReadVersion { vars { version } }",
    "containers": "query ReadContainers { docker { containers { id names state status } } }",
    "networks": "query ReadNetworks { docker { networks { id name driver scope } } }",
}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


class Reader:
    def __init__(self, endpoint: str, api_key: str, *, opener=None):
        parsed = urlsplit(endpoint)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username
                or parsed.password or parsed.query or parsed.fragment
                or parsed.path != "/graphql" or not isinstance(api_key, str)
                or len(api_key) < 12):
            raise Unavailable("A fixed, verified HTTPS /graphql endpoint and read-only API key are required")
        self.endpoint = endpoint
        self._api_key = api_key
        self._opener = opener if opener is not None else build_opener(
            ProxyHandler({}), _NoRedirect(), HTTPSHandler(context=ssl.create_default_context()))

    def execute(self, operation: str) -> dict:
        if operation not in QUERIES:
            raise Unavailable("Unsupported read operation")
        payload = json.dumps({"query": QUERIES[operation], "variables": {}}).encode()
        request = Request(self.endpoint, data=payload, method="POST", headers={
            "x-api-key": self._api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        })
        try:
            with self._opener.open(request, timeout=10) as response:
                if response.status != 200:
                    raise Unavailable("Unraid API rejected the request")
                raw = response.read(65537)
        except (HTTPError, URLError, OSError, TimeoutError) as exc:
            raise Unavailable("Unraid API unavailable") from exc
        if len(raw) > 65536:
            raise Unavailable("Unraid API response too large")
        try:
            result = json.loads(raw)
        except (ValueError, UnicodeError) as exc:
            raise Unavailable("Invalid Unraid API response") from exc
        if (not isinstance(result, dict) or result.get("errors")
                or not isinstance(result.get("data"), dict)):
            raise Unavailable("Unraid GraphQL rejected the operation")
        return result["data"]
