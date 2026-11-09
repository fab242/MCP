# Planner- und Bridge-Images (U2b-3)

Status: nur Bauen und Prüfen. Kein Push, keine Registry, kein Deployment. Veröffentlichung (GHCR-Gate für zwei neue Pakete) ist U2b-4 und braucht eine eigene Freigabe.

| Image | Dockerfile | Lock | Inhalt | Start |
|---|---|---|---|---|
| Planer | `deploy/update-planner/Dockerfile` | `deploy/unraid-mcp/requirements.docker-only.lock` (MCP SDK) | `tools/update_planner`, `tools/private_update_preflight.py`, `tools/private_release_candidate.py` | `python -m tools.update_planner.server` (Port 3000) |
| Bridge | `deploy/release-bridge/Dockerfile` | `requirements-bridge.lock` (sigstore) | `bridge/`, `tools/private_release_candidate.py`, `schemas/release-manifest-v1.schema.json` | `python -m bridge` (127.0.0.1:8765) |

Die Locks sind nicht mischbar (jsonschema, pydantic, pydantic-core, pyjwt). Beide Images: Basis `python:3.12-slim-bookworm@sha256:935c3c5b…` über `VERIFIED_PYTHON_BASE`, Wheels erst mit `--require-hashes --only-binary` laden, dann offline installieren, Nutzer 10001:10001, keine Secrets, kein ADD/curl.

## Laufzeitvorgaben (für U2e, hier nur dokumentiert)
- Empfohlen: Bridge bindet nur 127.0.0.1; der Planer läuft mit `--network container:<bridge>`. Der Bridge-Container trägt den Alias `mcp-update-planner` und hängt zusätzlich an `mcp-readonly-net`. Restrisiko: gemeinsames Netzwerk-Namespace (Bridge hat GitHub-Egress); die Bridge hält weder Unraid- noch Planer-Token.
- Härtung je Container: `--read-only --init --cap-drop ALL --security-opt no-new-privileges --pids-limit 64`, Speicherlimit, `--restart no`, Secrets nur per read-only Mount.
- Bridge: tmpfs `/tmp:rw,noexec,nosuid,size=300m`. `sigstore --offline` kopiert die im gepinnten Paket eingebettete Trust Root nach `HOME` (`/tmp/home`); Cache liegt ebenfalls dort. Schlüsselrotation bei Sigstore ⇒ Image mit neuem Lock bauen (kein stilles Update).

## Prüfungen
- `tools/check_planner_bridge_dockerfiles.py` + `tests/test_planner_bridge_dockerfiles.py` (offline, Mutationstests).
- `.github/workflows/planner-bridge-oci-build-check.yml` (nur PR): baut beide Images lokal, prüft Nutzer, `pip check`, Imports ohne Netz, Trust Root unter read-only Root-FS und dass die Bridge ohne Policy nicht startet.
