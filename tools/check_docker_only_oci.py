"""Verify OCI archives built on a CI runner. Never publish or contact a registry.

Checks every referenced content-addressed blob; validates the selected
linux/amd64 image config and the separate local SBOM/provenance attestations.
A local OCI descriptor digest is NOT a GHCR package digest.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import tarfile
from pathlib import Path

SOURCE = "32d54917936518c82c018f43ff0827751b44393e"
COMMANDS = {
    "docker-only-mcp": ["python", "-m", "tools.unraid_docker_only.server"],
    "docker-authority": ["python", "-m", "tools.unraid_docker_only.authority"],
}
USERS = {"docker-only-mcp": "10001:10001", "docker-authority": "10002:10002"}

class OCIError(ValueError):
    pass

def parse_json(raw: bytes, what: str):
    try:
        return json.loads(raw)
    except (UnicodeError, ValueError) as exc:
        raise OCIError(f"Invalid JSON: {what}") from exc

def verify(archive: Path, target: str, source: str) -> str:
    if target not in COMMANDS or source != SOURCE:
        raise OCIError("Unexpected image target or source SHA")
    try:
        with tarfile.open(archive, "r:*") as tar:
            members = {m.name: m for m in tar.getmembers() if m.isfile()}
            if "index.json" not in members or "oci-layout" not in members:
                raise OCIError("OCI index/layout missing")
            def read(name: str) -> bytes:
                member = members.get(name)
                if member is None or member.size > 512 * 1024 * 1024:
                    raise OCIError(f"Missing or oversized OCI entry {name}")
                stream = tar.extractfile(member)
                if stream is None:
                    raise OCIError("Unreadable OCI entry")
                return stream.read()

            if parse_json(read("oci-layout"), "layout").get("imageLayoutVersion") != "1.0.0":
                raise OCIError("Unsupported OCI layout")
            index = parse_json(read("index.json"), "index")
            manifests = index.get("manifests")
            if not isinstance(manifests, list) or not manifests:
                raise OCIError("Empty manifest index")

            def blob(desc: dict) -> bytes:
                digest = desc.get("digest", "")
                if (not isinstance(digest, str) or not digest.startswith("sha256:")
                        or len(digest) != 71 or
                        any(ch not in "0123456789abcdef" for ch in digest[7:])):
                    raise OCIError("Invalid SHA256 descriptor")
                value = read("blobs/sha256/" + digest[7:])
                if hashlib.sha256(value).hexdigest() != digest[7:]:
                    raise OCIError("OCI blob integrity failure")
                return value

            images = []
            attestation_types = set()
            visited = set()

            def walk(descriptor: dict, depth: int = 0) -> None:
                if depth > 4:
                    raise OCIError("OCI index nesting too deep")
                digest = descriptor.get("digest", "")
                if digest in visited:
                    raise OCIError("Repeated/cyclic OCI descriptor")
                visited.add(digest)
                document = parse_json(blob(descriptor), "manifest or nested index")
                if isinstance(document.get("manifests"), list):
                    entries = document["manifests"]
                    if not entries:
                        raise OCIError("Nested index has no manifests")
                    for entry in entries:
                        walk(entry, depth + 1)
                    return
                config = document.get("config", {})
                layers = document.get("layers", [])
                if not isinstance(layers, list):
                    raise OCIError("Missing manifest layers")
                for layer in layers:
                    payload = blob(layer)
                    annotations = layer.get("annotations") or {}
                    pred_type = annotations.get("in-toto.io/predicate-type", "")
                    if pred_type:
                        statement = parse_json(payload, "attestation")
                        if statement.get("predicateType") != pred_type:
                            raise OCIError("Attestation predicate mismatch")
                        attestation_types.add(pred_type)
                if config.get("mediaType") in (
                        "application/vnd.oci.image.config.v1+json",
                        "application/vnd.docker.container.image.v1+json"):
                    parsed = parse_json(blob(config), "image config")
                    images.append((descriptor, parsed))

            for descriptor in manifests:
                walk(descriptor)

            valid = [
                (desc, cfg) for desc, cfg in images
                if cfg.get("architecture") == "amd64"
                and cfg.get("os") == "linux"
                and cfg.get("config", {}).get("Cmd") == COMMANDS[target]
                and cfg.get("config", {}).get("User") == USERS[target]
            ]
            if len(valid) != 1:
                summary = [{"os": c.get("os"), "architecture": c.get("architecture"), "cmd": c.get("config", {}).get("Cmd"), "user": c.get("config", {}).get("User"), "descriptor_platform": d.get("platform")} for d, c in images]
                print("OCI_CONFIG_SUMMARY=" + json.dumps(summary, sort_keys=True))
                raise OCIError("Exactly one linux/amd64 image with correct command/user required")
            if not any("spdx.dev" in x for x in attestation_types):
                raise OCIError("Signed-off SBOM attestation missing")
            if not any("slsa.dev/provenance" in x for x in attestation_types):
                raise OCIError("Build provenance attestation missing")
            digest = valid[0][0]["digest"]
            print("VERIFIED_LOCAL_OCI_MANIFEST_DIGEST=" + digest)
            print("VERIFIED_ATTESTATION_TYPES=" + ",".join(sorted(attestation_types)))
            print("WARNING: local archive only; no GHCR upload or registry digest")
            return digest
    except (OSError, tarfile.TarError, KeyError, TypeError) as exc:
        raise OCIError("Unreadable/invalid OCI archive") from exc

def main() -> int:
    parser = argparse.ArgumentParser(description="Verify local OCI image and attestations")
    parser.add_argument("archive", type=Path)
    parser.add_argument("--target", choices=sorted(COMMANDS), required=True)
    parser.add_argument("--source", required=True)
    args = parser.parse_args()
    try:
        verify(args.archive, args.target, args.source)
    except OCIError as exc:
        parser.error(str(exc))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
