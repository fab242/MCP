"""Fetch the needed files of ``fab242/MCP`` ``main`` via the GitHub App (U8a, D).

Read-only: the installation token is scoped to one repository with
``contents: read`` (bridge.github_app). The tarball of the exact ``main`` commit is
downloaded (redirect only to codeload.github.com, credentials never sent there),
size-limited and read in memory. Only regular files below the allowed prefixes are
kept; links, devices, absolute or ``..`` paths and oversize members are refused.
"""
from __future__ import annotations

import io
import re
import tarfile
from urllib.parse import urlparse

API_ROOT = "https://api.github.com"
TARBALL_HOSTS = frozenset({"codeload.github.com"})
MAX_TARBALL = 64 * 1024 * 1024
MAX_MEMBER = 2 * 1024 * 1024
MAX_FILES = 2000
PREFIXES = ("deploy/ha-executor/", "deploy/ha-app-executor/", "tools/ha_executor/",
            "tools/ha_app_executor/", "ops/unraid/")
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_REPO = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9][A-Za-z0-9._-]*\Z")


class SnapshotError(RuntimeError):
    pass


def head_commit(github, repository: str) -> str:
    data = github.get_json(repository, f"/repos/{repository}/commits/main")
    sha = data.get("sha") if isinstance(data, dict) else None
    if not isinstance(sha, str) or not _SHA.fullmatch(sha):
        raise SnapshotError("invalid head commit")
    return sha


def download_tarball(github, session, repository: str, sha: str) -> bytes:
    if not _REPO.fullmatch(repository) or not _SHA.fullmatch(sha):
        raise SnapshotError("invalid request")
    headers = {"Authorization": "Bearer " + github.token(repository),
               "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    first = session.get(f"{API_ROOT}/repos/{repository}/tarball/{sha}", headers=headers,
                        timeout=(5, 30), allow_redirects=False, stream=True)
    try:
        if first.status_code not in (301, 302, 303, 307, 308):
            raise SnapshotError("unexpected tarball response")
        location = first.headers.get("Location", "")
    finally:
        first.close()
    parsed = urlparse(location)
    if (parsed.scheme != "https" or parsed.hostname not in TARBALL_HOSTS or parsed.username
            or parsed.password or parsed.port not in (None, 443) or parsed.fragment):
        raise SnapshotError("untrusted tarball redirect")
    second = session.get(location, timeout=(5, 60), allow_redirects=False, stream=True)
    try:
        if second.status_code != 200:
            raise SnapshotError("tarball unavailable")
        chunks, total = [], 0
        for chunk in second.iter_content(65536):
            total += len(chunk)
            if total > MAX_TARBALL:
                raise SnapshotError("tarball too large")
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        second.close()


def extract(data: bytes, prefixes=PREFIXES) -> dict:
    """Relative path -> bytes for regular files under the allowed prefixes."""
    files = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            for member in archive:
                name = member.name
                parts = name.split("/")
                if len(parts) < 2 or name.startswith("/") or ".." in parts or "" in parts[1:]:
                    if member.isdir() and name.count("/") == 0:
                        continue  # the top-level "<owner>-<repo>-<sha>" folder
                    raise SnapshotError("unsafe tar member")
                relative = "/".join(parts[1:])
                if not relative.startswith(prefixes):
                    continue
                if member.isdir():
                    continue
                if not member.isreg():
                    raise SnapshotError("non-regular file in allowed path")
                if member.size > MAX_MEMBER or len(files) >= MAX_FILES:
                    raise SnapshotError("tar member too large")
                handle = archive.extractfile(member)
                content = handle.read(MAX_MEMBER + 1) if handle else b""
                if len(content) != member.size:
                    raise SnapshotError("tar member size mismatch")
                if relative in files:
                    raise SnapshotError("duplicate tar member")
                files[relative] = content
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise SnapshotError("unreadable tarball") from exc
    return files
