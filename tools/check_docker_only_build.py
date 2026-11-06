"""Offline-only reproducible build prerequisite validator.

Hex-shaped OCI digests are NOT registry verification. Never contact network,
Docker, Unraid or OpenAI. Keep launch and publishing separately authorized.
"""
from __future__ import annotations
import argparse
import re
from pathlib import Path

WHEEL_LINE = re.compile(
    r'([A-Za-z0-9_.-]+)==([A-Za-z0-9_.+]+) --hash=sha256:([0-9a-f]{64}) # ([A-Za-z0-9_.+\-]+\.whl)\Z')
DIGEST = re.compile(r'[0-9a-f]{64}\Z')
REQUIRED = {'mcp':'2.0.0', 'mcp-types':'2.0.0', 'cryptography':'50.0.2',
            'uvicorn':'0.38.0', 'starlette':'1.10.0'}
IMAGE_PREFIXES = {
    'python_base': 'python:3.12-slim@sha256:',
    'docker_only_mcp': 'ghcr.io/fab242/unraid-docker-only@sha256:',
    'docker_authority': 'ghcr.io/fab242/unraid-docker-only@sha256:',
    'tunnel': 'ghcr.io/openai/tunnel-client@sha256:',
}

class PreflightError(ValueError):
    pass

def validate_lock(path: Path) -> int:
    lines = Path(path).read_text(encoding='utf-8').splitlines()
    packages = {}
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        match = WHEEL_LINE.fullmatch(line)
        if match is None:
            raise PreflightError('Dependency is missing exact wheel SHA256')
        package, version, sha, filename = match.groups()
        if package in packages:
            raise PreflightError('Duplicate requirement')
        norm = package.lower().replace('-', '_')
        if not filename.lower().startswith(norm + '-' + version + '-'):
            raise PreflightError('Wheel filename mismatches pinned version')
        packages[package] = version
    if len(packages) != 28 or any(packages.get(k) != v for k, v in REQUIRED.items()):
        raise PreflightError('Incomplete SDK2 Python 3.12 x86_64 lock')
    return len(packages)

def validate_image_syntax(image: str, kind: str) -> None:
    prefix = IMAGE_PREFIXES[kind]
    if not image.startswith(prefix) or not DIGEST.fullmatch(image[len(prefix):]):
        raise PreflightError('Image must use approved registry/name and full sha256 digest')

def main() -> int:
    parser = argparse.ArgumentParser(description='Only offline build prerequisite checks')
    parser.add_argument('--lock', type=Path, required=True)
    parser.add_argument('--python-base')
    parser.add_argument('--docker-only-mcp')
    parser.add_argument('--docker-authority')
    parser.add_argument('--tunnel')
    args = parser.parse_args()
    try:
        count = validate_lock(args.lock)
        for kind in IMAGE_PREFIXES:
            supplied = getattr(args, kind)
            if supplied is not None:
                validate_image_syntax(supplied, kind)
    except (PreflightError, OSError, UnicodeError) as exc:
        print('BLOCKED: ' + type(exc).__name__)
        return 1
    print(f'PASS: {count} hashed wheels; digest SYNTAX only (not registry authenticity).')
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
