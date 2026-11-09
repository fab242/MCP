"""Fixed-query HTTPS-only Unraid GraphQL reader. No Docker socket or mutations."""
from __future__ import annotations

import json
import os
import ssl
import stat
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener


class Unavailable(ValueError):
    """A request is unsupported or denied; never retry on uncertainty."""


QUERIES = {
    "version": "query ReadVersion { vars { version } }",
    "containers": "query ReadContainers { docker { containers { id names state status image imageId } } }",
    "networks": "query ReadNetworks { docker { networks { id name driver scope } } }",
}


MAX_CA_FILE = 64 * 1024


def tls_context(ca_file: str | None = None) -> ssl.SSLContext:
    """Default public-CA verification, or trust in exactly one pinned PEM file.

    With ``ca_file`` (e.g. Unraid's own self-signed certificate, public part
    only) the system CA store is NOT loaded: only certificates chaining to the
    pinned file are accepted. Hostname checking is disabled in that mode
    because the exact pinned certificate, not a public-PKI name, is the trust
    anchor (the endpoint may be a LAN IP). Files containing a private key are
    refused so a full Unraid key bundle can never be mounted by mistake.
    """
    if ca_file is None:
        return ssl.create_default_context()
    try:
        if not isinstance(ca_file, str) or not os.path.isabs(ca_file):
            raise ValueError
        info = os.lstat(ca_file)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_CA_FILE:
            raise ValueError
        with open(ca_file, "rb") as handle:
            text = handle.read(MAX_CA_FILE + 1).decode("ascii")
        if ("-----BEGIN CERTIFICATE-----" not in text or "PRIVATE KEY" in text
                or len(text) > MAX_CA_FILE):
            raise ValueError
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.check_hostname = False
        context.verify_mode = ssl.CERT_REQUIRED
        context.load_verify_locations(cadata=text)
        return context
    except (OSError, ValueError, UnicodeError, ssl.SSLError):
        raise Unavailable("Pinned Unraid certificate file is invalid") from None


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


class Reader:
    def __init__(self, endpoint: str, api_key: str, *, opener=None, ca_file: str | None = None):
        parsed = urlsplit(endpoint)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username
                or parsed.password or parsed.query or parsed.fragment
                or parsed.path != "/graphql" or not isinstance(api_key, str)
                or len(api_key) < 12):
            raise Unavailable("A fixed, verified HTTPS /graphql endpoint and read-only API key are required")
        self.endpoint = endpoint
        self._api_key = api_key
        self._opener = opener if opener is not None else build_opener(
            ProxyHandler({}), _NoRedirect(), HTTPSHandler(context=tls_context(ca_file)))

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
