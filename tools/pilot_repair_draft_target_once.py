"""One-time, manually authorized repair of a *private draft* release target_commitish.

Never creates releases, tags, assets or workflows; never publishes or signs.
Requires GitHub Actions GITHUB_TOKEN with contents:write only at manual dispatch.
"""
from __future__ import annotations

import json
import os
import urllib.request

REPO = "fab242/MCP"
RELEASE_ID = 436177288
TAG = "v0.0.1"
COMMIT = "064dfddae104b959f534459ac0fb3c923961e61e"
API = "https://api.github.com/repos/" + REPO


class RepairRejected(RuntimeError):
    pass


def api(path: str, *, method: str = "GET", data: dict | None = None) -> dict:
    # All destinations are fixed by the script; dispatch inputs cannot change URL.
    token = os.environ.get("GH_TOKEN")
    if not token:
        raise RepairRejected("GitHub Actions token not available")
    body = None if data is None else json.dumps(data, separators=(",", ":")).encode()
    request = urllib.request.Request(
        API + path, data=body, method=method,
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "mcp-private-draft-target-repair",
            **({"Content-Type": "application/json"} if body is not None else {}),
        },
    )
    # urllib follows redirects by default for GET; GitHub API URLs are fixed.
    with urllib.request.urlopen(request, timeout=20) as response:
        if response.url != API + path:
            raise RepairRejected("API redirect not allowed")
        result = json.load(response)
    if not isinstance(result, dict):
        raise RepairRejected("Invalid GitHub API response")
    return result


def validate_release(release: dict, *, expected_target: str) -> None:
    if (type(release.get("id")) is not int or release["id"] != RELEASE_ID
            or release.get("tag_name") != TAG
            or release.get("target_commitish") != expected_target
            or release.get("draft") is not True
            or release.get("prerelease") is not False
            or release.get("published_at") is not None
            or release.get("assets") != []):
        raise RepairRejected("Release is not the exact empty unpublished pilot draft")


def run() -> None:
    if (os.environ.get("GITHUB_REPOSITORY") != REPO
            or os.environ.get("GITHUB_REF") != "refs/heads/main"
            or os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch"):
        raise RepairRejected("Wrong repository, branch or trigger")

    release = api("/releases/" + str(RELEASE_ID))
    tag = api("/git/ref/tags/" + TAG)
    head = api("/git/ref/heads/main")
    if (tag.get("ref") != "refs/tags/" + TAG
            or not isinstance(tag.get("object"), dict)
            or tag["object"].get("type") != "commit"
            or tag["object"].get("sha") != COMMIT
            or not isinstance(head.get("object"), dict)
            or head["object"].get("type") != "commit"
            or head["object"].get("sha") != os.environ.get("GITHUB_SHA")):
        raise RepairRejected("Protected tag or dispatched main commit does not match live GitHub")

    target = release.get("target_commitish")
    if target == COMMIT:
        validate_release(release, expected_target=COMMIT)
        print("Already corrected; no PATCH issued")
        return
    validate_release(release, expected_target="main")

    # This is the ONLY mutation, to the ONE authorized release and field.
    api("/releases/" + str(RELEASE_ID), method="PATCH",
        data={"target_commitish": COMMIT})

    updated = api("/releases/" + str(RELEASE_ID))
    validate_release(updated, expected_target=COMMIT)
    for field in ("name", "body", "tag_name", "draft", "prerelease",
                  "published_at", "assets"):
        if updated.get(field) != release.get(field):
            raise RepairRejected("GitHub changed an unexpected release field")
    again = api("/git/ref/tags/" + TAG)
    if again != tag:
        raise RepairRejected("Git tag changed unexpectedly")
    print("Verified: only draft target_commitish updated; tag unchanged")


if __name__ == "__main__":
    run()
