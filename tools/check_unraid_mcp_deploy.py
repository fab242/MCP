"""Fail-closed, offline validation of a PRIVATE Unraid MCP Compose .env.

Does not fetch or authenticate OCI manifests: full hex syntax != verified digest.
Never print .env contents, API keys or tunnel IDs.
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

EXPECTED_IMAGES = {
    "UNRAID_MCP_IMAGE": "lemanjo/unraid-mcp",
    "TUNNEL_CLIENT_IMAGE": "ghcr.io/openai/tunnel-client",
}
REQUIRED = (
    *EXPECTED_IMAGES,
    "UNRAID_URL",
    "UNRAID_API_KEY",
    "MCP_AUTH_TOKEN",
    "CONTROL_PLANE_API_KEY",
    "CONTROL_PLANE_TUNNEL_ID",
)
DIGEST = re.compile(r"[0-9a-f]{64}\Z")


class PreflightError(Exception):
    """Configuration blocked without echoing secrets."""


def parse_private_env(text: str) -> dict[str, str]:
    """Accept plain KEY=value only; reject ambiguous Compose interpolation."""
    values: dict[str, str] = {}
    for line in text.splitlines():
        clean = line.strip()
        if not clean or clean.startswith("#"):
            continue
        if "=" not in line:
            raise PreflightError("Invalid .env line")
        key, value = line.split("=", 1)
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", key) or key in values:
            raise PreflightError("Invalid or duplicate .env key")
        if value != value.strip() or "\r" in value or "\x00" in value:
            raise PreflightError("Ambiguous .env value")
        # No quotes, dollar expansion, newlines or inline comments:
        # guarantees the checked value is the one Docker Compose sees.
        if value.startswith(("'", '"')) or "$" in value or " #" in value:
            raise PreflightError("Ambiguous .env value")
        if chr(92) in value:
            raise PreflightError("Ambiguous .env escape")
        values[key] = value
    return values


def validate(values: dict[str, str]) -> None:
    for key in REQUIRED:
        value = values.get(key, "")
        if not value or "REPLACE" in value.upper() or "YOUR_" in value.upper():
            raise PreflightError("Required private configuration is unset")
    for variable, repo in EXPECTED_IMAGES.items():
        image = values[variable]
        prefix = repo + "@sha256:"
        if not image.startswith(prefix) or not DIGEST.fullmatch(image[len(prefix):]):
            raise PreflightError("Image must use an exact reviewed sha256 digest")
    if not values["UNRAID_URL"].startswith("https://"):
        raise PreflightError("Unraid API origin must use HTTPS")
    if len(values["MCP_AUTH_TOKEN"].encode("utf-8")) < 32:
        raise PreflightError("Internal bearer token is too short")
    if not re.fullmatch(r"tunnel_[a-z0-9]{32}|tunnel__[a-z0-9]{32}", values["CONTROL_PLANE_TUNNEL_ID"]):
        raise PreflightError("Tunnel identifier syntax is invalid")


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline Unraid MCP deployment preflight")
    parser.add_argument("--env-file", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.env_file.is_symlink():
            raise PreflightError("Refusing symlinked private .env")
        validate(parse_private_env(args.env_file.read_text(encoding="utf-8")))
    except (PreflightError, OSError, UnicodeError) as error:
        print("BLOCKED: private deployment prerequisites not satisfied (" +
              type(error).__name__ + ")")
        return 1
    print("PASS: offline configuration syntax only. Registry digests and live safety NOT verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
