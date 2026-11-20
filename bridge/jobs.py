"""Owner-approved executor jobs read from Git (U8a, building block A).

A job is one small JSON file ``<directory>/<project>.json`` on the default branch
of the control repository (``fab242/MCP``). Merging the pull request that adds or
changes it is the owner's approval. The bridge only reads it through the GitHub
App (``contents: read``) and never trusts it further than this:

* the file must match the strict schema below exactly (no extra keys, no
  duplicate keys, bounded size);
* for ``check`` and ``install`` the bridge resolves the candidate only through
  the existing tag + Sigstore path with a pin built from the job, so a job can at
  most point at another *signed* release of the same project;
* if the operator still keeps a TOML pin for the project, the job must match it.

Nothing here installs anything; executors act on the job themselves.
"""
from __future__ import annotations

import base64
import binascii
import json
import re

JOB_KEYS = frozenset(("job_schema", "job_id", "project_id", "action", "version",
                      "source_commit", "digest", "target", "artifact_name", "operation_id"))
ACTIONS = ("check", "install", "rollback", "resolve", "abandon", "status")
PIN_ACTIONS = ("check", "install")
OPERATION_ACTIONS = ("rollback", "resolve", "abandon")
MAX_JOB_BYTES = 8 * 1024
_JOB_ID = re.compile(r"[a-z0-9][a-z0-9-]{7,63}\Z")
_PROJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_VERSION = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z")
_COMMIT = re.compile(r"[0-9a-f]{40}\Z")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
_OPERATION = re.compile(r"[0-9a-f]{32}\Z")
_DIRECTORY = re.compile(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+){0,3}\Z")


class JobRejected(ValueError):
    """The job file exists but is not a valid, approved job."""


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise JobRejected("duplicate key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise JobRejected("non-finite constant")


def parse_job(data: bytes, project: str) -> dict:
    if type(data) is not bytes or not 0 < len(data) <= MAX_JOB_BYTES:
        raise JobRejected("job size")
    try:
        doc = json.loads(data.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_reject_constant)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise JobRejected("job unreadable") from exc
    return validate_job(doc, project)


def validate_job(doc, project: str) -> dict:
    if type(doc) is not dict or set(doc) != JOB_KEYS:
        raise JobRejected("job fields")
    if type(doc["job_schema"]) is not int or doc["job_schema"] != 1:
        raise JobRejected("job schema")
    if any(type(doc[key]) is not str for key in JOB_KEYS - {"job_schema"}):
        raise JobRejected("job types")
    if (not _JOB_ID.fullmatch(doc["job_id"]) or doc["project_id"] != project
            or not _PROJECT.fullmatch(project) or doc["action"] not in ACTIONS):
        raise JobRejected("job identity")
    if (not _VERSION.fullmatch(doc["version"]) or not _COMMIT.fullmatch(doc["source_commit"])
            or not _DIGEST.fullmatch(doc["digest"])):
        raise JobRejected("job pin")
    # Operation actions may name a transaction (the app executor requires it, the
    # integration executor's rollback has none); other actions leave it empty.
    if doc["operation_id"] != "" and (doc["action"] not in OPERATION_ACTIONS
                                      or not _OPERATION.fullmatch(doc["operation_id"])):
        raise JobRejected("job operation")
    return dict(doc)


def job_policy(job: dict, repository: str):
    """Candidate pin built from an approved job; validated by CandidatePolicy itself."""
    from tools.private_release_candidate import CandidatePolicy

    return CandidatePolicy(project_id=job["project_id"], repository=repository,
                           source_commit=job["source_commit"], version=job["version"],
                           target=job["target"], digest=job["digest"],
                           artifact_name=job["artifact_name"])


def same_pin(a, b) -> bool:
    keys = ("project_id", "repository", "source_commit", "version", "target", "digest", "artifact_name")
    return all(getattr(a, key) == getattr(b, key) for key in keys)


class JobSource:
    """Reads ``<directory>/<project>.json`` from the default branch of one repository."""

    def __init__(self, github, repository: str, directory: str):
        if type(directory) is not str or not _DIRECTORY.fullmatch(directory):
            raise ValueError("invalid job directory")
        self.github, self.repository, self.directory = github, repository, directory

    def load(self, project: str):
        """Return the validated job, or None when no job file exists."""
        if type(project) is not str or not _PROJECT.fullmatch(project):
            raise JobRejected("job identity")
        path = f"/repos/{self.repository}/contents/{self.directory}/{project}.json"
        meta = self.github.get_contents(self.repository, path)
        if meta is None:
            return None
        if (type(meta) is not dict or meta.get("type") != "file" or meta.get("encoding") != "base64"
                or type(meta.get("content")) is not str or type(meta.get("size")) is not int
                or not 0 < meta["size"] <= MAX_JOB_BYTES):
            raise JobRejected("job file")
        try:
            data = base64.b64decode(meta["content"].replace("\n", ""), validate=True)
        except (binascii.Error, ValueError) as exc:
            raise JobRejected("job encoding") from exc
        if len(data) != meta["size"]:
            raise JobRejected("job size")
        return parse_job(data, project)
