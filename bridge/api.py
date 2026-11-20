"""Loopback-only read API. Never accepts installation commands."""
from __future__ import annotations
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from .auth import ClientAuthorizer
from .cache import VerifiedCache
from .github_app import GitHubAppClient
from .github_releases import ReleaseService
from .jobs import PIN_ACTIONS, JobRejected, JobSource, job_policy, same_pin
from .signatures import SigstoreVerifier

PROJECT_PATH = re.compile(r"^/v1/projects/([A-Za-z0-9][A-Za-z0-9_-]{0,63})/releases$")
CANDIDATE_PATH = re.compile(r"^/v1/projects/([A-Za-z0-9][A-Za-z0-9_-]{0,63})/candidate$")
JOB_PATH = re.compile(r"^/v1/projects/([A-Za-z0-9][A-Za-z0-9_-]{0,63})/job$")
ARTIFACT_PATH = re.compile(r"^/v1/projects/([A-Za-z0-9][A-Za-z0-9_-]{0,63})/releases/([0-9A-Za-z.+_-]{1,96})/artifact$")


class BridgeHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, settings, authorizer=None, service=None, jobs=None):
        if settings.bind_host != "127.0.0.1":
            raise ValueError("Bridge binds to loopback only; reverse proxy is a later approval")
        self.candidates = dict(settings.candidates)
        self.authorizer = authorizer or ClientAuthorizer.from_file(settings.clients_file)
        jobs_policy = getattr(settings, "jobs", None)
        github = None
        if service is None or (jobs is None and jobs_policy is not None):
            github = GitHubAppClient(settings)
        self.service = service or ReleaseService(settings, github, SigstoreVerifier(), VerifiedCache(settings.cache_dir))
        self.repositories = {key: value.repository for key, value in settings.projects.items()}
        if jobs is None and jobs_policy is not None:
            jobs = JobSource(github, jobs_policy.repository, jobs_policy.directory)
        self.jobs = jobs
        super().__init__((settings.bind_host, settings.bind_port), BridgeHandler)


class BridgeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        # Do not log URI or Authorization content.
        return

    def _respond(self, status, data, media_type="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, status, value):
        self._respond(status, json.dumps(value, sort_keys=True).encode("utf-8"))

    def do_GET(self):
        if len(self.path) > 300 or "%" in self.path or "?" in self.path or "#" in self.path:
            return self._json(400, {"error":"bad_request"})
        if self.path == "/v1/health":
            return self._json(200, {"status":"running"})
        m, artifact, candidate, job = PROJECT_PATH.fullmatch(self.path), False, False, False
        if m is None:
            m = JOB_PATH.fullmatch(self.path)
            job = m is not None
        if m is None:
            m = ARTIFACT_PATH.fullmatch(self.path)
            artifact = m is not None
        if m is None:
            m = CANDIDATE_PATH.fullmatch(self.path)
            candidate = m is not None
        if m is None:
            return self._json(404, {"error":"not_found"})
        project = m.group(1)
        if not self.server.authorizer.allowed(self.headers.get("Authorization"), project):
            return self._json(403, {"error":"forbidden"})
        try:
            if job:
                return self._job(project)
            if candidate:
                # Planning data only: checked against the operator pin, never an
                # installation permission. Without a pin there is nothing approved.
                pin = (getattr(self.server, "candidates", None) or {}).get(project)
                if pin is None:
                    return self._json(404, {"error":"no_pinned_candidate"})
                data = self.server.service.resolve_candidate(project, pin.version, policy=pin)
                return self._json(200, {"candidate":data})
            if artifact:
                result = self.server.service.artifact(project, m.group(2))
                return self._respond(200, result, "application/octet-stream")
            data = self.server.service.list_releases(project)
            return self._json(200, {"releases":data})
        except Exception:
            # Never leak tokens, internal endpoints, or private release metadata.
            return self._json(502, {"error":"release_unavailable"})

    def _job(self, project):
        """Owner-approved job from Git plus, for check/install, the verified candidate."""
        source = getattr(self.server, "jobs", None)
        if source is None:
            return self._json(404, {"error":"jobs_disabled"})
        repository = (getattr(self.server, "repositories", None) or {}).get(project)
        if repository is None:
            return self._json(404, {"error":"not_found"})
        try:
            approved = source.load(project)
        except JobRejected:
            return self._json(409, {"error":"job_invalid"})
        if approved is None:
            return self._json(404, {"error":"no_job"})
        if approved["action"] not in PIN_ACTIONS:
            return self._json(200, {"job":approved, "candidate":None})
        try:
            pin = job_policy(approved, repository)
        except Exception:
            return self._json(409, {"error":"job_invalid"})
        operator_pin = (getattr(self.server, "candidates", None) or {}).get(project)
        if operator_pin is not None and not same_pin(pin, operator_pin):
            return self._json(409, {"error":"job_pin_conflict"})
        data = self.server.service.resolve_candidate(project, pin.version, policy=pin)
        return self._json(200, {"job":approved, "candidate":data})

    def do_POST(self):
        return self._json(405, {"error":"method_not_allowed"})
    do_PUT = do_POST
    do_PATCH = do_POST
    do_DELETE = do_POST
