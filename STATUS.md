# MCP – Status

## Aktueller verifizierter Stand (13.11.2026)

- **U7j-3 Unraid-Ausführer für Compose-Dienste (15.11.2026, Draft-PR, nicht gemergt):** neues Ziel `haushaltsplan-dashboard` mit Ablaufart `compose` (Manifest-Ziel bleibt `unraid_container`): genau eine `image:`-Zeile wird auf den Pin gesetzt, Compose (v5.1.2, Prüfsumme im Dockerfile) erzeugt neu; Sicherung per `pg_dump` (Exec mit fester Befehlsliste) und tar von `data/config/secrets`; Gesundheit über Docker-Health, Exec auf `/api/health` und Schema-Abfrage; automatischer Rückweg nur bei unverändertem Schema. Nur Code und Offline-Tests, nichts installiert. Details: `docs/private-delivery/UNRAID_EXECUTOR.md` (Abschnitt Compose).
- **U5f/U2f Aligner (12.11.2026):** `flex-lyrics-aligner` v1.5.0 signiert veröffentlicht (Release Contract v1, `unraid_container`, Digest `sha256:32be9388…eb8af`, Quellstand `512753f…`); Tag-Ruleset `release-tags` aktiv, Freigabeschlüssel mit Delivery geteilt (Freigaben bleiben je Repo gebunden). Bridge und Planer kennen das Projekt (Pin v1.5.0, Planer-Eintrag Container `flex-lyrics-aligner`), nur der Planer-Client darf es abfragen.
- **U4c Pilot Unraid (13.11.2026, erfolgreich):** `flex-lyrics-aligner` v1.5.0 (Pin `sha256:32be9388…eb8af`, Quellcommit `512753f…`) per Unraid-Ausführer aus `main` `6a98cd3` installiert. Zwei frühere `install`-Versuche mit dem Stand `c1a65d1` brachen **vor der Ausfallzeit** ab (`docker_unavailable` beim Anlegen des Klons, `clone_mismatch` wegen `HostConfig.OomKillDisable` `null` → `false`); Korrektur in PR #55 gemergt (bei altem `null` nur „aus/leer“ erlaubt, 600-s-Limit und Aufräumen beim Anlegen, 79 Tests). Rundlauf: `install` (`INSTALLED`, 30 s Ausfall, Datensicherung mit SHA-256, Vorlage auf Digest) → `check` `IDENTICAL`, Port 8770, `/health` 200, Planer-Drift `MATCH` → `rollback` (`ROLLED_BACK`, Vorlage `RESTORED`, bytegleich mit dem Stand davor, 17 s) → `install` erneut (`INSTALLED`, 20 s, `…-prev` bleibt als Rücknahmepunkt). Restart-Regel und Speicherlimit des Containers blieben unverändert. **Noch nicht nachgewiesen:** Planer-Abfrage und `rollback_verified` nach dem zweiten `install` (Planer war nicht erreichbar). Details: `DECISIONS.md`, `docs/private-delivery/UNRAID_EXECUTOR.md`.
- **Aligner-Container Speicherlimit (13.11.2026, umgesetzt):** `flex-lyrics-aligner` läuft mit `--memory=5g --memory-swap=5g --restart=on-failure:3` (ExtraParams der Unraid-Vorlage, Neuanlage per Unraid, Image weiter auf Digest `32be9388…`, `healthy`, `/health` 200). Docker zeigt `MemorySwap=-1`; ohne Swap auf dem Server ohne Wirkung. Begründung: `DECISIONS.md`.
- **U4b Live-Vorbereitung Unraid (13.11.2026, erledigt):** Quellstand `c1a65d1` unter `/mnt/disk1/secure/mcp-unraid-executor/` (Prüfsummen OK), drittes Bridge-Token nur für `flex-lyrics-aligner` (`clients.json` mit 3 Einträgen, Sicherung), Bridge → Planer → Weiterleiter neu gestartet (HA-Weg wieder 401), Zustandsordner, Handsicherung (`/data`, Vorlage, `inspect`), lesender `check` → `DIFFERENT` (Pin passt zum signierten Bridge-Kandidaten). Der Aligner-Container war zuvor durch Speichermangel des Servers beendet worden und wurde mit Freigabe gestartet (gesund).
- **U4a Unraid-Ausführer (Code, gemergt, PR #54, `c1a65d1`, 12.11.2026):** Einmal-Container `tools/unraid_executor` mit `deploy/unraid-executor/Dockerfile`; nur Standardbibliothek, feste Docker-API-Aufrufe für genau einen Container und ein Image, Konfigurationsklon mit Vergleich vor dem Stoppen, Datensicherung mit SHA-256, alter Container bleibt (`…-prev`), Auto-Rollback, Vorlage auf Digest. 73 Offline-Tests, unabhängiges Review eingearbeitet. Details: `docs/private-delivery/UNRAID_EXECUTOR.md`.
- **U3c Pilotlauf Delivery 0.13.3 (12.11.2026, mit Zwischenfall):** HACS-Eintrag Delivery entfernt, Release 0.13.3 per HA-App `install` eingespielt (`INSTALLED`, `check` = `IDENTICAL`, 48 Dateien), HA neu gestartet. **Zwischenfall:** HACS-„Entfernen“ löschte nicht nur den Ordner, sondern auch die 5 Konfigurationseinträge der Integration (Registry-Reste blieben). Wiederherstellung gezielt aus dem verschlüsselten HA-Backup (nur `core.config_entries`, Core gestoppt, Original-IDs): Amazon, GLS, UPS laufen; DHL und Hermes brauchen neue Anmeldung (Tokens nach dem Backup rotiert). Planer danach: `READY_FOR_LIVE_REVIEW`, Drift `UP_TO_DATE`, `existing_manager: none` (mit `manager: native_ha`). Details: Projektdokument „U3c“, DECISIONS.md.
- **U3c Rollback-Rundlauf der HA-App (12.11.2026):** `install` → `ROLLED_BACK` → `install`, jeweils per `diff` gegen Ordnerkopien bestätigt; abschließend `check` = `IDENTICAL` (48 Dateien). Bridge-Token der HA-App rotiert und funktionsgeprüft. Planer mit `rollback_verified: true` → weiter `READY_FOR_LIVE_REVIEW`, `UP_TO_DATE`, `deployment_authorized: false`. Testreste gelöscht. `restart_required` bleibt offen.
- **U3b Live-Vorbereitung (12.11.2026):** Weiterleiter `mcp-bridge-forwarder` auf Unraid (nur `192.168.0.83:8766`, nur zwei Lese-Routen für `Delivery`), zweites Bridge-Client-Token, lokale HA-App „MCP Update Executor“ auf dem Yellow (aarch64) installiert; Test: 401/403/404/200, Artefakt-SHA-256 gleich Release-Digest; `check` → `DIFFERENT` (nur `__init__.py`). Vorher vollständiges HA-Backup.
- **U3a HA-Ausführer (Code, gemergt, PR #50):** Einmal-App `tools/ha_executor` mit App-Paket `deploy/ha-executor` und Weiterleiter `tools/bridge_forwarder`; nur Standardbibliothek, 43 Offline-Tests, unabhängiges Review eingearbeitet. Details: `docs/private-delivery/HA_EXECUTOR.md`.
- **U2d/U2e live (11.11.2026):** GitHub App (nur `Contents: read`, nur `fab242/Delivery`), Bridge und Planer laufen auf Unraid mit den gepinnten Digests, Gateway auf Quellstand `5213ae9` mit `/planner/mcp`, Connector in claude.ai verbunden. Erster echter Sigstore-Positivtest: Delivery v0.13.3 (signiert über `release.yml`, `workflow_dispatch`) wird erkannt und passt zum Pin.
- **Zweite private Veröffentlichung (Modus `publish`):** `ghcr.io/fab242/unraid-readonly-mcp@sha256:4f106ef45254091b87c28f9659e5a8b90ebc5116cd5379c29ec5006838500613` aus `main` `ed09621` (inkl. PR #37 gepinntes Unraid-Zertifikat, PR #38 ID-Format); Challenge-Lauf 42588588000, Publish-Lauf 42589332626; preflight/push `PUBLISH_PRECONDITIONS_MET`, after `TARGET_PRIVATE_REPO_VIEW`.
- **Live auf Unraid (eigene Freigaben, 09.11.2026):** read-only MCP läuft in eigenem Netz ohne Host-Ports mit VIEWER-Key und gepinntem Zertifikat; Test: 401 ohne Bearer, 421 bei falschem Host, genau 4 Werkzeuge, Version/Container/Netzwerke gelesen, Backup `unsupported`. Zusätzlich Tailnet-only-Zugang über Tailscale-Sidecar (Userspace, ohne Capabilities) und Caddy auf `127.0.0.1` (nur `/mcp`, Host-Rewrite); Test über Tailnet 401/404/200. Keine öffentliche Erreichbarkeit.
- **claude.ai-Anbindung live (09.11.2026, eigene Freigaben C2a/C2b):** OAuth-Gateway `tools/mcp_oauth_gateway` (PR #39, `03f2502`) läuft auf Unraid im gepinnten Python-Basisimage mit per SHA-256 geprüftem Quellstand im Netz-Namespace des Tailscale-Sidecars; Test 14/14 (DCR, Passphrase, PKCE, Token, Refresh-Rotation, 4 Werkzeuge). Tailscale Funnel aktiv; claude.ai-Custom-Connector verbunden, `unraid_get_version` aus claude.ai erfolgreich. Der Tailnet-Test-Proxy (Caddy) wurde entfernt.
- **ChatGPT-Fortschritt:** P1 Release-Kandidat (PR #40) und P2 Offline-Preflight (PR #41) – nur Code und synthetische Tests, kein Ausführer.
- **U0 Bestandsaufnahme der Update-Kanäle:** `deploy/UPDATE_CHANNELS_U0.md` (kein Projekt mit signiertem Release Contract v1; Versionsdrift bei sdui-ha, Spotify Flex App, Haushaltsplan; fünf unterschiedliche Kanäle).
- **Private GHCR-Erstveröffentlichung erfolgreich:** `ghcr.io/fab242/unraid-readonly-mcp@sha256:7e9e96818daf8f58fa888de586662738040e3edd026339238081d1e05255a65c` (Tag `sha-2d0d20ee5fff714b2ec212024255844e97f1ae6a`), Publish-Lauf 42579532569 (Versuch 1), Challenge-Lauf 42577743403. Nachher-Prüfung: Repo-Sicht `PRIVATE`, genau linux/amd64, SBOM/Provenance-Attestierung vorhanden. Keine Sichtbarkeitsänderung, Löschung, Wiederholung oder Installation.
- **HTTP-400-Ursache:** Der frühere CI-Preflight nutzte `GET /users/fab242/packages`; dieser Listen-Endpunkt ist laut GitHub-OpenAPI nicht für GitHub-App-Tokens (`GITHUB_TOKEN`) freigegeben.
- **Gate v2 auf `main`** (PR #31–#35): Repo-Sicht über Einzelpaket-GET (`tools/ghcr_repo_view.py`, 404 = `NOT_VISIBLE`, nie Abwesenheit), Übergabevertrag v2 (`tools/ghcr_handoff_v2.py`, Challenge-Lauf getrennt vom Publish-Lauf, Single-Consumer-Regel, Push nur im ersten Versuch), Gate-CLI `tools/ghcr_gate_v2.py` (`challenge`/`preflight`/`push`/`after`), Laufdaten-Abruf, lokaler Aussteller `tools/ghcr_issue_evidence.py`, umgestellte Workflows `ghcr-readonly-token-preflight.yml` (Challenge-Lauf) und `ghcr-readonly-private-publish.yml`.
- **Gepinnter Ausstellerschlüssel** in `tools/ghcr_trust.py`: `fab242-ghcr-issuer-2026-11`, Fingerprint `be146bf55951c0d91ef6a07efc15878fef6782bd5d89d59ebe44c0a9c3b53039`; privater Schlüssel nur lokal beim Eigentümer. Getrennt vom Sigstore-Pilot-Approver (`cfd978f0…`).
- **Nicht nachgewiesen / nicht erfolgt:** ChatGPT-Anbindung an den read-only MCP (der Gateway erlaubt nur den claude.ai-Redirect), Planer-Nachweis `rollback_verified` für den Unraid-Rundlauf (U4c), Anmeldung DHL/Hermes in Delivery nach der Wiederherstellung.
- Die folgenden Abschnitte sind **historische** Stände (04./05.11.2026).

## Nachgewiesener Anfangsstand (04.11.2026)
- Privates Fach-Repository: `fab242/MCP`.
- Ursprüngliches `main`: Initial-Commit mit einer kurzen `README.md`.
- Dokumentationsbasis wird in einem separaten Pull Request vorgeschlagen.
- Welche MCP-Server und verbundenen Berechtigungen real vorliegen, ist in diesem Repository noch **nicht dokumentiert oder verifiziert**.

## Prüfkriterien für weiteres Onboarding
- Zentrale Projektregistrierung auf `main` bestätigt (separater PR).
- Projektdokumentation auf Fach-`main` bestätigt (separater PR).
- ChatGPT-/Claude-Projektanweisung einmalig manuell hinterlegt und aktiven Regelabruf geprüft.

## Sicherheit
Keine produktiven Änderungen, Installationen oder Geheimnisse als Bestandteil dieses dokumentarischen Onboardings.

## Private Release Contract v1 – PR-Vorschlag

- Schema, Beispielmanifeste und lokaler Validator werden in einem separaten PR geprüft; erst nach eigenständiger Merge-Freigabe Teil von main.
- Produktive Release Bridge, HA-Updater, GHCR-Registry-Anmeldung und Unraid-Updateprüfung werden nicht eingerichtet.
- Die lokalen Offline-Tests sind nicht mit einem produktiven End-to-End-Test gleichzusetzen. Den CI-Status des PR separat prüfen.

## Nachweis 04.11.2026 – Phase 1 gemergt; Phase 2 als PR-Vorschlag

- PR #2 ist bereits in main enthalten. Release Contract v1 und GitHub-PR-CI liegen vor; ihre bisherigen Tests liefen erfolgreich.
- Der Phase-2-Code wird **nur** auf einem neuen Branch zur PR-Prüfung vorgeschlagen; weder GitHub-App-Zugang noch Bridge-Service ist eingerichtet.
- Tests der Bridge dürfen ausschließlich offline mit Testdaten laufen. Eine echte positive Sigstore-Integration mit einer autorisierten GitHub-Release-Signatur sowie HA-/Unraid-Live-Tests stehen aus und sind **nicht** als bestanden gemeldet.

## Aktueller Stand 04.11.2026 – nach Merge von PR #3 / PR #4 zum Test vorgeschlagen

- Die vorherigen Abschnitte dokumentieren historische Plan-/PR-Stände. Tatsächlich sind PR #2 (Release Contract v1) und PR #3 (Read-only Bridge v1) auf `main` gemergt und ihre damaligen PR-CI-Läufe erfolgreich.
- PR #4 ergänzt nur den **echten kryptografischen Positiv-/Negativtest** mit öffentlich signiertem Testartefakt. Das erfolgreiche reale Testergebnis muss erst in diesem PR verifiziert werden; es wird nicht vorausgesetzt.
- Kein installierter Bridge-Dienst, keine aktive GitHub App, kein eigener privater Release-Signer und keine installierten HA-/Unraid-Updatekanäle aus diesem Code nachgewiesen.

## Current verified code state – private Sigstore pilot proposal (04.11.2026)

- PR #2 (release contract), PR #3 (read-only bridge) and PR #4 (real public Sigstore positive/negative verification) are merged into main; the PR #4 CI run passed 70 tests.
- This PR #5 proposes *code only*: manually dispatched signer (no automatic trigger), offline draft manifest builder/verifier and synthetic fixture with guard tests.
- No sign run, public Rekor/Fulcio log event, tag, GitHub Release, private GitHub App/secret, installed Bridge, HA or Unraid update is authorized or known to have occurred from this PR.
- Actual private-identity signing, its public log side-effects and complete private Release Bridge E2E verification **remain outstanding**.
