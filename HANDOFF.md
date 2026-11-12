# Übergabe – MCP

Stand: 2026-11-12 15:00 · von: Claude · Anlass: Kontingent > 90 %

## Aktuelle Aufgabe
- U5f: signierter Release-Workflow für `fab242/flex-lyrics-aligner` (Voraussetzung für U4 Unraid-Ausführer). R3-Umsetzung freigegeben: Branch + PR, **kein Merge**.

## Zuletzt erledigt (nachgewiesen)
- U3 komplett: Delivery 0.13.3 live, Rollback-Rundlauf install→rollback→install, `check` IDENTICAL; Doku PR #52 gemergt (MCP main `68e92e7`).
- U4-0 Bestandsaufnahme Unraid (nur lesend) + Entscheidungen; R0-Pläne als Claude-Projektdokumente `MCP_U4_…` und `MCP_U5f_…`.
- Entscheidungen U5f: zweistufig (Kandidaten-Lauf → Ed25519-Freigabe über Digest → Sigstore), eigener Aligner-Schlüssel, GHCR-Paket öffentlich lassen, Erstversion 1.5.0, `min_unraid_version` 7.3.0.

## Angefangen, nicht fertig
- Branch `feature/u5f-signed-release` im Aligner-Repo (WIP-Commit `9951466`, kein PR): `release_tools/` (lib.py, registry.py, cli.py, wheelhouse.py, Schema), Lock-Datei. Fingerprint-Anker leer (fail-closed).

## Nächster konkreter Schritt
- Fehlt: `tests_release/` (Muster `fab242/Delivery/tests_release`), `.github/workflows/release-candidate.yml`, `release.yml` (authorize → sign → verify, ohne Draft-Snapshot), `release-checks.yml`; `build.yml` ohne GHCR-Push (+ PR-Trigger, System-Python statt setup-python, Actions per SHA); `Dockerfile` `FROM python:3.12-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df`; Image-Labels revision/version im Kandidaten-Build; `docs/RELEASE.md`, `STATUS.md`, `DECISIONS.md`, `NEXT_STEPS.md`. Dann lokal testen, Manifest gegen MCP `bridge/manifest.py` und `private_update_preflight.py` prüfen, Review, PR.

## Offene Entscheidungen / Freigaben
- Merge U5f-PR, Tag-Ruleset `refs/tags/v*`, neuer Freigabeschlüssel + Pin-PR, Tag/Kandidaten-Lauf, Sigstore-Lauf, Veröffentlichung, Bridge/Planer live: je eigene Freigabe.
- Offen bei Delivery: DHL/Hermes neu anmelden (Nutzer), HA-Neustart (`restart_required`), Aufräumen Sicherungen ab 19.11.

## Relevante Branches, PRs, Commits
- MCP main `68e92e7`; Aligner main `20b4086` (offener fremder PR #4, nicht anfassen); Aligner WIP-Branch `feature/u5f-signed-release`.
- Delivery-Vorlage: `fab242/Delivery` `release_tools/`, `.github/workflows/release.yml`, `tests_release/`.

## Hinweise / Fallstricke
- Aligner-`AGENTS.md` Regel 5: Workflows/Container nur mit Fachauftrag (liegt vor). Push auf main löst heute `build.yml` mit `:latest`-Push aus.
- Ubuntu 24.04: System-`pip install` ist gesperrt (PEP 668) → venv nutzen.
- GHCR-Push kann Index statt Einzel-Manifest erzeugen; `lib.verify_image_documents` akzeptiert beides (genau ein linux/amd64).
