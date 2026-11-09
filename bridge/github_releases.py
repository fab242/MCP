"""Release discovery with fail-closed Sigstore verification."""
from __future__ import annotations
import hashlib
import re
from urllib.parse import quote
from .github_app import GitHubError
from .manifest import parse_manifest, candidate_bundle_name, InvalidManifest
from .signatures import SignatureError

TAG = re.compile(r"^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-[0-9A-Za-z][0-9A-Za-z.-]*)?(?:\+[0-9A-Za-z][0-9A-Za-z.-]*)?$")


class ReleaseError(RuntimeError):
    pass


class ReleaseService:
    def __init__(self, settings, github, verifier, cache):
        self.settings = settings
        self.github = github
        self.verifier = verifier
        self.cache = cache

    @staticmethod
    def _asset(assets, name):
        matches = [x for x in assets if isinstance(x, dict) and x.get("name") == name
                   and type(x.get("id")) is int and x["id"] > 0 and x.get("state", "uploaded") == "uploaded"]
        if len(matches) != 1:
            raise ReleaseError("Expected exactly one uploaded release asset")
        return matches[0]

    def _tag_commit(self, repo, tag):
        escaped = quote(tag, safe="")
        obj = self.github.get_json(repo, f"/repos/{repo}/git/ref/tags/{escaped}")
        for _ in range(3):
            ref = obj.get("object", {})
            if ref.get("type") == "commit":
                sha = ref.get("sha")
                if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
                    raise ReleaseError("Invalid tag commit")
                return sha
            if ref.get("type") != "tag" or not re.fullmatch(r"[0-9a-f]{40}", str(ref.get("sha", ""))):
                break
            obj = self.github.get_json(repo, f"/repos/{repo}/git/tags/{ref['sha']}")
        raise ReleaseError("Tag does not point to a commit")

    def _verify_release(self, project, release):
        policy = self.settings.projects[project]
        repo = policy.repository
        tag = release.get("tag_name", "")
        if (not isinstance(tag, str) or not TAG.fullmatch(tag)
                or release.get("draft") is not False or release.get("prerelease") is not False
                or not isinstance(release.get("assets"), list)):
            raise ReleaseError("Not an approved stable release")
        assets = release["assets"]
        manifest_item = self._asset(assets, "release-manifest.json")
        manifest_bytes = self.github.asset(repo, manifest_item["id"], 1024 * 1024)
        hint = candidate_bundle_name(manifest_bytes)
        bundle_item = self._asset(assets, hint)
        bundle_bytes = self.github.asset(repo, bundle_item["id"], 256 * 1024)
        # Parse structural information before deriving the strict signer identity.
        data = parse_manifest(manifest_bytes)
        if data["project_id"] != project or data["source_repository"] != repo or "v" + data["version"] != tag:
            raise ReleaseError("Manifest project or release mismatch")
        commit = self._tag_commit(repo, tag)
        if commit != data["source_commit"]:
            raise ReleaseError("Signed commit and tag differ")
        self.verifier.verify(manifest_bytes, bundle_bytes, policy=policy,
                             version=data["version"], source_commit=commit)
        artifact = data["artifact"]
        if artifact["type"] == "release_asset":
            self._asset(assets, artifact["filename"])
            actual = self._asset(assets, artifact["filename"])
            if actual["id"] != artifact["asset_id"]:
                raise ReleaseError("Signed asset ID differs from release asset ID")
        return data

    def list_releases(self, project):
        policy = self.settings.projects.get(project)
        if policy is None:
            raise ReleaseError("Project not allowed")
        repo = policy.repository
        collection = self.github.get_json(repo, f"/repos/{repo}/releases?per_page=20")
        if not isinstance(collection, list):
            raise ReleaseError("Invalid GitHub release collection")
        records = []
        for item in collection:
            try:
                data = self._verify_release(project, item)
                # Only expose server-verified, digest-pinned metadata.
                records.append(data)
            except (ReleaseError, GitHubError, SignatureError, InvalidManifest, KeyError, ValueError, TypeError):
                # A bad or unsigned release is never advertised as installable.
                continue
        return records

    def artifact(self, project, version):
        if not isinstance(version, str) or not TAG.fullmatch("v" + version):
            raise ReleaseError("Invalid version")
        matches = [x for x in self.list_releases(project) if x["version"] == version]
        if len(matches) != 1:
            raise ReleaseError("No verified version found")
        data = matches[0]
        asset = data["artifact"]
        if asset["type"] != "release_asset":
            raise ReleaseError("OCI images are not served as release assets")
        digest = asset["digest"]
        cached = self.cache.get(digest)
        if cached is not None:
            return cached
        repo = self.settings.projects[project].repository
        raw = self.github.asset(repo, asset["asset_id"], self.settings.projects[project].max_asset_bytes)
        if hashlib.sha256(raw).hexdigest() != digest.partition(":")[2]:
            raise ReleaseError("Artifact SHA-256 mismatch")
        self.cache.store(digest, raw)
        return raw

    def resolve_candidate(self, project, version, *, policy):
        """Resolve ONLY via the existing tag + Sigstore authenticated release path.

        The policy is trusted local configuration, not caller JSON. HA payloads
        are additionally fetched and hashed using the SAME verified manifest
        to prevent candidate/asset TOCTOU. For OCI this authenticates signed
        metadata only; remote registry digest/platform remain pending checks.
        Does not grant installation authority, dispatch workflows or publish.
        """
        from tools.private_release_candidate import CandidatePolicy, CandidateRejected, project_candidate

        if type(policy) is not CandidatePolicy or type(project) is not str or type(version) is not str:
            raise ReleaseError("Trusted candidate policy required")
        if project != policy.project_id or version != policy.version:
            raise ReleaseError("Candidate request does not match pinned policy")
        repo_policy = self.settings.projects.get(project)
        if repo_policy is None or repo_policy.repository != policy.repository:
            raise ReleaseError("Candidate repository is not allowed")
        matches = [x for x in self.list_releases(project) if x["version"] == version]
        if len(matches) != 1:
            raise ReleaseError("Expected exactly one signed release")
        try:
            candidate = project_candidate(matches[0], policy)
        except CandidateRejected as exc:
            raise ReleaseError("Candidate policy rejected release") from exc
        artifact = candidate["artifact"]
        if artifact["type"] == "release_asset":
            # No second release query: the asset ID and digest are from this
            # very signed manifest. The GitHub client enforces size/host policy.
            raw = self.github.asset(policy.repository, artifact["asset_id"],
                                    repo_policy.max_asset_bytes)
            if hashlib.sha256(raw).hexdigest() != policy.digest.partition(":")[2]:
                raise ReleaseError("Candidate HA asset digest mismatch")
        return candidate
