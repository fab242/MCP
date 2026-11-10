# GHCR-Gate für mehrere Pakete (U2b-4a)

Status: Code und Tests. Es wurde nichts veröffentlicht; jede Veröffentlichung (Challenge-Lauf, Evidenz, Dispatch) braucht eine eigene Freigabe.

## Pakete (feste Tabelle `tools/ghcr_packages.py`)
| Paket | Dockerfile | Lock | Bestätigung bootstrap | Bestätigung publish |
|---|---|---|---|---|
| `unraid-readonly-mcp` (bereits veröffentlicht) | `deploy/unraid-mcp/Dockerfile.ci-readonly` | `deploy/unraid-mcp/requirements.docker-only.lock` | `AUTHORIZE_FIRST_PRIVATE_READONLY_GHCR_<sha>` | `AUTHORIZE_PRIVATE_READONLY_GHCR_<sha>` |
| `mcp-update-planner` | `deploy/update-planner/Dockerfile` | `deploy/unraid-mcp/requirements.docker-only.lock` | `AUTHORIZE_FIRST_PRIVATE_UPDATE_PLANNER_GHCR_<sha>` | `AUTHORIZE_PRIVATE_UPDATE_PLANNER_GHCR_<sha>` |
| `mcp-release-bridge` | `deploy/release-bridge/Dockerfile` | `requirements-bridge.lock` | `AUTHORIZE_FIRST_PRIVATE_RELEASE_BRIDGE_GHCR_<sha>` | `AUTHORIZE_PRIVATE_RELEASE_BRIDGE_GHCR_<sha>` |

Image, Dockerfile, Lock und Titel kommen ausschließlich aus dieser Tabelle im geprüften main-Commit. Das Workflow-Input `package` ist eine feste Auswahlliste (nie Freitext) und erreicht die Shell nur über Step-Env.

## Ablauf je Paket (geändert gegenüber Gate v2 ohne Paket)
1. Challenge-Lauf (`ghcr-readonly-token-preflight.yml`) mit `source_sha`, `mode` und **`package`**; gibt `GHCR_CHALLENGE_PACKAGE=` aus.
2. Lokaler Issuer: `python -m tools.ghcr_issue_evidence … --package <paket>`; Evidenz nennt das Paket im signierten Claim.
3. Publish-Dispatch (`ghcr-readonly-private-publish.yml`) mit demselben `package`, passender Bestätigung (Tabelle), `challenge_run_id`, `evidence`.
Der Dateiname der Workflows bleibt wegen der gepinnten Run-Identität unverändert.

## Bindung des Pakets (mehrfach, unabhängig)
- Bestätigungsprefix je Paket und Modus; Bestätigung eines anderen Pakets wird abgelehnt.
- Signierter Evidenz-Claim `package` muss dem erwarteten Paket entsprechen (kein Cross-Package-Replay); Challenge wird im lokalen Ledger höchstens einmal signiert.
- Step-Env `PACKAGE` muss dem CLI-Argument entsprechen.
- Repo-Sicht: beide Kontrollpakete PRIVATE; bereits veröffentlichte Pakete (`established`) PRIVATE, solange sie nicht Ziel sind; noch nicht veröffentlichte Pakete PRIVATE oder NOT_VISIBLE; Zielpaket bootstrap NOT_VISIBLE (nur Vorbedingung, nie Abwesenheitsbeweis), publish und after PRIVATE. Öffentliche Pakete werden von `observe` abgelehnt.
- Lokale Inventur des Issuers: zusätzlich jedes andere vorhandene Registrierpaket PRIVATE, veröffentlichte Pakete vorhanden.
- Evidenzschema, Issuer-Schlüssel (`tools/ghcr_trust.py`) und Single-Consumer-Regel sind unverändert.

## Zusatzprüfung im Publish-Lauf
Für die neuen Pakete läuft vor dem Push `tools.check_planner_bridge_dockerfiles` (statische Dockerfile-Prüfung).

## Bekannte Grenzen
- Die Challenge ist nicht paketgebunden (der Run-Datensatz kennt die Inputs nicht); die Bindung erfolgt über die signierte Evidenz, den erwarteten Paketnamen im Verbraucher und die Bestätigung.
- Bibliotheksfunktionen haben aus Kompatibilitätsgründen den Default `unraid-readonly-mcp`; das Gate-CLI verlangt `--package` immer ausdrücklich (Test `test_every_gate_call_passes_the_package_from_step_env`).

## Etablierte Pakete (U2b-4d, 2026-11-10)
Alle drei Pakete sind veröffentlicht und privat und in `tools/ghcr_packages.py` als `established` geführt:
- `unraid-readonly-mcp` (bestehend)
- `mcp-update-planner` – erstveröffentlicht 2026-11-10, Digest `sha256:d10c7b2bd02a01f55297c87f1467f31b9ced73c9c31022008add1974b36525f3`
- `mcp-release-bridge` – erstveröffentlicht 2026-11-10, Digest `sha256:9dbc29b45ed247416decdf6caaaec6d5622ed06cb79cc70a393a7a9fd5ee0d9c`

Folgen: Jeder Gate-Lauf für ein Zielpaket verlangt, dass die beiden anderen PRIVATE sichtbar sind (`ESTABLISHED_NOT_VISIBLE`), und die lokale Inventur des Issuers meldet `ESTABLISHED_PACKAGE_MISSING`, wenn eines fehlt. Ein `bootstrap` für ein bereits veröffentlichtes Paket wird abgelehnt (`TARGET_ALREADY_VISIBLE`); weitere Versionen laufen im Modus `publish`. Die Tests `FirstPublication` bilden den Zustand vor der Erstveröffentlichung nach, `EstablishedStateTests` den heutigen.
