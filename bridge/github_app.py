"""Read-only GitHub App client with explicit asset redirect allowlist."""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse
import requests
import jwt
from .settings import protected_file

API_ROOT = "https://api.github.com"
ASSET_REDIRECT_HOSTS = frozenset({"release-assets.githubusercontent.com", "objects.githubusercontent.com"})


class GitHubError(RuntimeError):
    pass


class GitHubAppClient:
    def __init__(self, settings, session=None):
        self.settings = settings
        self.session = session or requests.Session()
        self._tokens = {}

    def _app_jwt(self):
        now = int(datetime.now(timezone.utc).timestamp())
        private_key = protected_file(self.settings.private_key_file)
        return jwt.encode({"iat": now - 60, "exp": now + 540, "iss": str(self.settings.app_id)}, private_key, algorithm="RS256")

    def token(self, repository):
        now = datetime.now(timezone.utc)
        cached = self._tokens.get(repository)
        if cached and cached[1] > now + timedelta(seconds=90):
            return cached[0]
        owner, name = repository.split("/")
        try:
            response = self.session.post(
                API_ROOT + f"/app/installations/{self.settings.installation_id}/access_tokens",
                json={"repositories": [name], "permissions": {"contents": "read"}},
                headers={"Authorization": "Bearer " + self._app_jwt(),
                         "Accept": "application/vnd.github+json"},
                timeout=10, allow_redirects=False)
            if response.status_code != 201:
                raise GitHubError("GitHub installation token request failed")
            obj = response.json()
            token = obj["token"]
            expires = datetime.fromisoformat(obj["expires_at"].replace("Z", "+00:00"))
            if not isinstance(token, str) or not token or expires <= now + timedelta(seconds=90):
                raise GitHubError("GitHub supplied unusable installation token")
            self._tokens[repository] = token, expires
            return token
        except (requests.RequestException, KeyError, TypeError, ValueError) as exc:
            raise GitHubError("GitHub installation authorization unavailable") from exc

    def _api(self, repository, path, accept):
        if (not path.startswith("/repos/") or "//" in path or "#" in path
                or ("?" in path and not path.endswith("?per_page=20"))):
            raise GitHubError("Invalid API path")
        try:
            response = self.session.get(
                API_ROOT + path,
                headers={"Authorization": "Bearer " + self.token(repository),
                         "Accept": accept, "X-GitHub-Api-Version": "2022-11-28"},
                timeout=(5, 20), allow_redirects=False, stream=True)
            return response
        except requests.RequestException as exc:
            raise GitHubError("GitHub API unavailable") from exc

    def get_json(self, repository, path):
        response = self._api(repository, path, "application/vnd.github+json")
        try:
            if response.status_code != 200:
                raise GitHubError("GitHub metadata unavailable")
            content = response.content
            if len(content) > 1024 * 1024:
                raise GitHubError("GitHub metadata too large")
            return response.json()
        except (ValueError, requests.RequestException) as exc:
            raise GitHubError("Invalid GitHub metadata") from exc
        finally:
            response.close()

    def get_contents(self, repository, path):
        """Metadata of one repository file on the default branch; None if it does not exist."""
        if not path.startswith(f"/repos/{repository}/contents/") or "?" in path:
            raise GitHubError("Invalid contents path")
        response = self._api(repository, path, "application/vnd.github+json")
        try:
            if response.status_code == 404:
                return None
            if response.status_code != 200:
                raise GitHubError("GitHub contents unavailable")
            content = response.content
            if len(content) > 64 * 1024:
                raise GitHubError("GitHub contents too large")
            return response.json()
        except (ValueError, requests.RequestException) as exc:
            raise GitHubError("Invalid GitHub contents") from exc
        finally:
            response.close()

    def asset(self, repository, asset_id, maximum_bytes):
        if type(asset_id) is not int or asset_id < 1:
            raise GitHubError("Invalid asset ID")
        path = f"/repos/{repository}/releases/assets/{asset_id}"
        response = self._api(repository, path, "application/octet-stream")
        try:
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("Location", "")
                parsed = urlparse(location)
                if (parsed.scheme != "https" or parsed.hostname not in ASSET_REDIRECT_HOSTS
                        or parsed.username or parsed.password or parsed.port not in (None, 443)
                        or parsed.fragment):
                    raise GitHubError("Untrusted asset redirect")
                response.close()
                try:
                    # Never send GitHub credentials to the redirect target.
                    response = self.session.get(location,
                        headers={"Accept": "application/octet-stream"},
                        timeout=(5, 30), allow_redirects=False, stream=True)
                except requests.RequestException as exc:
                    raise GitHubError("GitHub asset redirect unavailable") from exc
            if response.status_code != 200:
                raise GitHubError("GitHub asset unavailable")
            length = response.headers.get("Content-Length")
            if length is not None and (not length.isdigit() or int(length) > maximum_bytes):
                raise GitHubError("GitHub asset exceeds size limit")
            chunks, count = [], 0
            for chunk in response.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                count += len(chunk)
                if count > maximum_bytes:
                    raise GitHubError("GitHub asset exceeds size limit")
                chunks.append(chunk)
            return b"".join(chunks)
        except requests.RequestException as exc:
            raise GitHubError("GitHub asset download failed") from exc
        finally:
            response.close()
