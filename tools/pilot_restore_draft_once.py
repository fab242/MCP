"""Manual-only, single-field restore of one existing MCP pilot release to draft.

No creation, deletion, tag movement, asset upload, publication, or signing.
Only the exact reviewed release ID can be PATCHed, with {"draft": true}.
"""
from __future__ import annotations

import json
import os
import urllib.request

REPOSITORY = "fab242/MCP"
RELEASE_ID = 436177288
TAG = "v0.0.1"
COMMIT = "064dfddae104b959f534459ac0fb3c923961e61e"
TITLE = "MCP v0.0.1 – Private Sigstore Pilot (Test Only)"
API = "https://api.github.com/repos/" + REPOSITORY


class RestoreRejected(RuntimeError):
    """Fail closed without echoing secrets."""


def github(path: str, *, method: str = "GET", payload: dict | None = None) -> dict:
    token = os.environ.get("GH_TOKEN")
    if not token:
        raise RestoreRejected("GitHub Actions token missing")
    if path not in (f"/releases/{RELEASE_ID}", f"/git/ref/tags/{TAG}",
                    "/git/ref/heads/main"):
        raise RestoreRejected("Unapproved GitHub API resource")
    if method == "PATCH" and (path != f"/releases/{RELEASE_ID}"
                              or payload != {"draft": True}):
        raise RestoreRejected("Only the exact draft=true PATCH is permitted")
    if method not in ("GET", "PATCH") or (method == "GET" and payload is not None):
        raise RestoreRejected("Unapproved GitHub API method")
    data = None if payload is None else json.dumps(payload, separators=(",", ":")).encode()
    url = API + path
    request = urllib.request.Request(
        url, data=data, method=method,
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "mcp-restore-pilot-draft-once",
            **({"Content-Type": "application/json"} if data is not None else {}),
        },
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        if response.url != url:
            raise RestoreRejected("GitHub API redirect rejected")
        result = json.load(response)
    if not isinstance(result, dict):
        raise RestoreRejected("Invalid GitHub response")
    return result


def require_release(release: dict, *, draft: bool) -> None:
    if (type(release.get("id")) is not int or release["id"] != RELEASE_ID
            or release.get("tag_name") != TAG
            or release.get("target_commitish") != COMMIT
            or release.get("name") != TITLE
            or not isinstance(release.get("body"), str)
            or not release["body"].startswith("# " + TITLE)
            or release.get("draft") is not draft
            or release.get("prerelease") is not False
            or release.get("assets") != []):
        raise RestoreRejected("Release differs from the approved pilot metadata")
    if not draft and not isinstance(release.get("published_at"), str):
        raise RestoreRejected("Expected an already-published release")


def require_ref(tag: dict, head: dict) -> None:
    if (tag.get("ref") != "refs/tags/" + TAG
            or not isinstance(tag.get("object"), dict)
            or tag["object"].get("type") != "commit"
            or tag["object"].get("sha") != COMMIT
            or not isinstance(head.get("object"), dict)
            or head["object"].get("type") != "commit"
            or head["object"].get("sha") != os.environ.get("GITHUB_SHA")):
        raise RestoreRejected("Protected tag or dispatched main SHA differs")


def run() -> None:
    if (os.environ.get("GITHUB_REPOSITORY") != REPOSITORY
            or os.environ.get("GITHUB_REF") != "refs/heads/main"
            or os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch"):
        raise RestoreRejected("Not the approved repository/main/manual dispatch")

    before = github(f"/releases/{RELEASE_ID}")
    tag = github(f"/git/ref/tags/{TAG}")
    head = github("/git/ref/heads/main")
    require_ref(tag, head)
    if before.get("draft") is True:
        require_release(before, draft=True)
        print("Already draft: no write necessary")
        return
    require_release(before, draft=False)

    # Precisely one authorized write, after live identity and status checks.
    github(f"/releases/{RELEASE_ID}", method="PATCH", payload={"draft": True})

    after = github(f"/releases/{RELEASE_ID}")
    require_release(after, draft=True)
    for key in ("id", "tag_name", "target_commitish", "name", "body",
                "prerelease", "assets", "immutable"):
        if after.get(key) != before.get(key):
            raise RestoreRejected("Unexpected release metadata change after PATCH")
    if github(f"/git/ref/tags/{TAG}") != tag:
        raise RestoreRejected("Protected tag unexpectedly changed")
    print("Verified: existing release is draft, protected tag and metadata preserved")


if __name__ == "__main__":
    run()
