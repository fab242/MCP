"""Verify one locally built read-only OCI archive; no registry access or image execution.

A local manifest digest is NOT a GHCR manifest digest. The image must be
explicitly approved before any independent publish workflow.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import tarfile
from pathlib import Path

SOURCE = "7be64ecb4e209652fe3ef7d0c4f92ebaf401ac90"
BASE = "python:3.12-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df"
COMMAND = ["python", "-m", "tools.unraid_readonly.server"]
USER = "10001:10001"
SAFE_ROOT = "opt/unraid-readonly/tools/unraid_readonly/"


class OciError(ValueError):
    pass


def _json(raw: bytes):
    try:
        return json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise OciError("Malformed OCI JSON") from exc


def verify(archive: Path, source: str) -> str:
    if source != SOURCE:
        raise OciError("Unreviewed source commit")
    try:
        with tarfile.open(archive, "r:*") as tar:
            members = {m.name: m for m in tar.getmembers() if m.isfile()}
            if "index.json" not in members or "oci-layout" not in members:
                raise OciError("Missing OCI layout")
            if _json(tar.extractfile(members["oci-layout"]).read()).get("imageLayoutVersion") != "1.0.0":
                raise OciError("Incorrect OCI layout version")

            def read(name: str, limit: int = 512 * 1024 * 1024) -> bytes:
                member = members.get(name)
                if member is None or member.size > limit:
                    raise OciError("Missing/oversized OCI blob")
                stream = tar.extractfile(member)
                if stream is None:
                    raise OciError("Unreadable OCI blob")
                return stream.read()

            index = _json(read("index.json", 1_000_000))
            descriptors = index.get("manifests", [])
            if not isinstance(descriptors, list) or not descriptors:
                raise OciError("Missing OCI descriptors")
            visited = set()

            def blob(descriptor: dict) -> bytes:
                digest = descriptor.get("digest", "")
                if (not isinstance(digest, str) or len(digest) != 71
                        or not digest.startswith("sha256:")
                        or any(c not in "0123456789abcdef" for c in digest[7:])):
                    raise OciError("Invalid SHA256 descriptor")
                if digest in visited:
                    raise OciError("Repeated content descriptor")
                visited.add(digest)
                data = read("blobs/sha256/" + digest[7:])
                if hashlib.sha256(data).hexdigest() != digest[7:]:
                    raise OciError("OCI content digest mismatch")
                if descriptor.get("size") != len(data):
                    raise OciError("OCI descriptor size mismatch")
                return data

            images = []
            attestations = set()

            def walk(descriptor: dict, depth: int = 0):
                if depth > 3:
                    raise OciError("Excessive OCI nesting")
                manifest = _json(blob(descriptor))
                if isinstance(manifest.get("manifests"), list):
                    for child in manifest["manifests"]:
                        walk(child, depth + 1)
                    return
                config_descriptor = manifest.get("config", {})
                if not isinstance(config_descriptor, dict):
                    raise OciError("Invalid image config")
                layers = manifest.get("layers")
                if not isinstance(layers, list):
                    raise OciError("Invalid layers")
                image_layers = []
                for layer in layers:
                    raw = blob(layer)
                    predicate = (layer.get("annotations") or {}).get("in-toto.io/predicate-type")
                    if predicate:
                        if _json(raw).get("predicateType") != predicate:
                            raise OciError("Attestation type mismatch")
                        attestations.add(predicate)
                    else:
                        image_layers.append(raw)
                if config_descriptor.get("mediaType") in (
                    "application/vnd.oci.image.config.v1+json",
                    "application/vnd.docker.container.image.v1+json",
                ):
                    cfg = _json(blob(config_descriptor))
                    images.append((descriptor, cfg, image_layers))

            for descriptor in descriptors:
                walk(descriptor)
            if len(images) != 1:
                raise OciError("Expected exactly one real image")
            descriptor, cfg, image_layers = images[0]
            settings = cfg.get("config", {})
            if (cfg.get("os") != "linux" or cfg.get("architecture") != "amd64"
                    or descriptor.get("platform", {}).get("os") != "linux"
                    or descriptor.get("platform", {}).get("architecture") != "amd64"
                    or settings.get("User") != USER or settings.get("Cmd") != COMMAND):
                raise OciError("Wrong runtime user, command or platform")
            if any(x not in ("https://spdx.dev/Document", "https://slsa.dev/provenance/v1")
                   for x in attestations):
                raise OciError("Unexpected attestation type")
            if not {"https://spdx.dev/Document", "https://slsa.dev/provenance/v1"} <= attestations:
                raise OciError("Required local SBOM/provenance missing")
            permitted = set()
            for layer in image_layers:
                try:
                    with tarfile.open(fileobj=io.BytesIO(layer), mode="r:*") as inner:
                        for entry in inner:
                            name = entry.name.lstrip("./")
                            if name.startswith("opt/unraid-readonly/"):
                                if (not name.startswith(SAFE_ROOT)
                                        and name not in ("opt/unraid-readonly/tools/",
                                                         "opt/unraid-readonly/tools",
                                                         "opt/unraid-readonly/tools/unraid_readonly",
                                                         "opt/unraid-readonly/",
                                                         "opt/unraid-readonly")
                                        and name != "tmp/requirements.lock"):
                                    raise OciError("Unexpected application artifact in image")
                                if entry.isfile() and name.startswith(SAFE_ROOT):
                                    permitted.add(name)
                except tarfile.TarError as exc:
                    raise OciError("Cannot inspect uncompressed image layer") from exc
            expected = {"opt/unraid-readonly/tools/unraid_readonly/server.py",
                        "opt/unraid-readonly/tools/unraid_readonly/graphql.py",
                        "opt/unraid-readonly/tools/unraid_readonly/inventory.py"}
            if not expected <= permitted:
                raise OciError("Read-only runtime code missing")
            digest = descriptor["digest"]
            print("VERIFIED_LOCAL_READONLY_OCI_DIGEST=" + digest)
            print("VERIFIED_RUNTIME_USER=" + USER)
            print("WARNING: local OCI only; no registry or live runtime attestation")
            return digest
    except (OSError, tarfile.TarError, KeyError, TypeError, AttributeError) as exc:
        raise OciError("Invalid/unreadable OCI layout") from exc


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    parser.add_argument("--source", required=True)
    args = parser.parse_args()
    try:
        verify(args.archive, args.source)
    except OciError as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
