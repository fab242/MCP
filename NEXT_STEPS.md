# MCP – Nächste Schritte

## Aktuell offen (Stand 09.11.2026)

Ziel: **einheitlicher Update-Weg Git → HA/Unraid** für ChatGPT und Claude (Plan in `deploy/UPDATE_CHANNELS_U0.md`). Jede Stufe mit eigener Freigabe:

0. **Stand 24.11.2026:** erledigt: Spotify Flex 1.17.6 neu installiert (von Hand), Auftrag auf `check` umgestellt (PR #112, `f6b2320`), App-Ausführer `AUTO_DONE` mit beiden Zielen `IDENTICAL` (siehe `STATUS.md`). Offen bleiben unverändert (b), (c), (e), (f), (g), (h), (j) aus dem Stand darunter; zu (d): HA-Teilsicherungen `11d9f3ba`/`fd247e6b` ab 27.11. entweder in der HA-Oberfläche (Einstellungen → System → Sicherungen) löschen oder vorher in den HA-MCP-Einstellungen `enable_snapshot_delete` einschalten. (g) Praxisbeweis Auto-Abschluss 0.3.1 steht weiter aus, weil kein `install` lief. Lehre: Vor einem `install`-Auftrag prüfen, dass die Ziel-App installiert und gestartet ist; eine fehlende App braucht erst eine Neuinstallation oder Teilwiederherstellung.
0. **Stand 23.11.2026:** erledigt: `update_overview`-Laufzeit messbar gemacht – Planer-Image `sha256:cd252388…` live (`APPLIED`, PR #107/`2c58395`), Messung im Container 12,9 s statt 42,2 s (PR #109/`87d813f`); Planer-Abfrage zum Unraid-Rundlauf U4c nachgeholt – `update_check` für `flex-lyrics-aligner` liefert `drift: MATCH` (`reference_digest` = `running_digest` = `sha256:32be9388…eb8af`, 6,4 s, 23.11.2026 15:55 lokal). Damit ist U4c vollständig belegt; `rollback_verified` entfällt als offener Punkt, weil der Planer Beobachtungen nur für HA-Ziele annimmt (`HA_TARGETS` in `tools/update_planner/planner.py`) und für `unraid_container` `INVALID_INPUT` antwortet. Offen bleiben aus den Ständen darunter: (b) alte Bridge-Client-Einträge per `clients_remove`, (c) HA-Repository „Spotify Flex“ (`f97c5b11`), (d) HA-Teilsicherungen `11d9f3ba`/`fd247e6b` und ältere sdui-Sicherungen ab 27.11.2026, (e) `dynamics_valid`, (f) `via_device`/`async_get_device`, (g) Praxisbeweis Auto-Abschluss 0.3.1, (h) PAT `unraid-ghcr-read` vor 20.11.2027, (j) Gegenprobe `update_overview` über claude.ai (optional), Drift je Projekt (Punkt 5) und Regel „Update-Kanal“ (Punkt 6).
0. **Stand 20.11.2026 (abends, nach U8):** erledigt: Update-Weg Git → Bridge → Ausführer → HA/Unraid ohne Kopierschritte (U8a–U8h, siehe `STATUS.md`), Spotify Flex 1.17.6 live, Aufräumen A–C und die alten PRs in ha-spotify-flex-app; OpenCode-Anbindung live und Login über `/mcps` für beide Ressourcen belegt (Gateway `9d36dc5` mit `OAUTH_OPENCODE_REDIRECT_URI`, 20.11.2026, 20:14). Offen, je eigene Freigabe: (a) GitHub-Branches: die gemergten MCP-Arbeitsbranches löscht Fab; Einstellung „Automatically delete head branches“ aktivieren (PR #53 bleibt); (b) alte Bridge-Client-Einträge per `clients_remove` (eigener `state.json`-PR); (c) HA-Repository „Spotify Flex“ (`f97c5b11`) in HA entfernen; (d) HA-Teilsicherungen `11d9f3ba` und `fd247e6b` sowie ältere sdui-Sicherungen ab 27.11.2026 löschen; (e) `dynamics_valid` bleibt `false`: prüfen, ob flex-lyrics-aligner ≥ 1.5.0 Dynamikdaten liefert (Fachauftrag, Repos ha-spotify-flex-app/flex-lyrics-aligner); (f) HA-Hinweise `via_device`/`async_get_device` in `custom_components/spotify_flex_app/media_player.py` (ab HA 2027.8 relevant; Fachauftrag); (g) Praxisbeweis des Auto-Abschlusses (Ausführer 0.3.1) beim nächsten App-Update; (h) PAT `unraid-ghcr-read` vor dem 20.11.2027 erneuern; (i) Projektdokumente U8b–U8d sind mit dem Endstand nachgezogen; (j) `update_overview` über den Gateway: **erledigt am 23.11.2026** – Code-Fix gemergt (PR #104, `3a45358`), Image `sha256:cd252388…` veröffentlicht und per `2026-11-23-planner-overview-retry` (PR #107, `2c58395`) live übernommen (`APPLIED`, `docker inspect` bestätigt). Der erste Versuch `2026-11-21-planner-overview` war am GHCR-Token gescheitert (`denied: denied`), behoben durch neues `docker login ghcr.io`. Rest offen: Gegenprobe über claude.ai/OpenCode (nicht mehr Voraussetzung, Laufzeit im Container mit 12,9 s belegt). Hinweis: Befehlsblöcke für interaktive Terminals ohne `set -e` schreiben und bei jedem Block das Terminal (HA/Unraid) am Prompt prüfen. JSON-Ausgaben nicht in die Shell kopieren, sondern `curl -s http://192.168.0.83:8767/status | python3 -m json.tool` nutzen.
0. **Stand 19.11.2026 (abends):** erledigt: Aufräumen aus den Ständen 13.–18.11. – Unraid: alle `*.bak-*` von Bridge und Planer (`clients.json`, `bridge-policy.toml`, `planner-projects.toml`), `MCP-executor-93f0ca3.tar`, Haushaltsplan-Handsicherungen, Vorlagensicherung `u4d-limit-20261113T152542`; `u4c-vorher-20261113`, `/tmp/u7k4b`, `mcp-bridge-forwarder-alt`, lokales Haushaltsplan-Image, `release-approve-*` und `src-c1a65d1` waren bereits entfernt. HA: Delivery-Sicherungen `core.config_entries.bak-u3c-20261112` und `/config/delivery-vor-U3c-20261112`, sdui-ha-Teilsicherungen (`ffa61b8e`, `2bb303c1`, `e6414434`, `pre-U7k5-sdui`), `/share/u7k*` und `mcp_app_executor-*.tgz` bereits entfernt. GitHub: SDUI-Entwurf 449031655 gelöscht (Tag `v1.0.14` und veröffentlichtes Release unverändert). Delivery: DHL und Hermes neu angemeldet, alle fünf Einträge `loaded`. Weiterhin offen, je eigene Freigabe: sdui-ha `install`-Erweiterung (optional), Planer-Abfrage `rollback_verified` Aligner, Drift (Punkt 5), Regel „Update-Kanal“ (Punkt 6), Flow-Card-Ablösung (Punkt 4), PAT `unraid-ghcr-read` erneuern (spätestens Mitte Februar 2027), alte Operationen unter `/data/ops` der Ausführer-App, Entscheidung Gateway für ChatGPT (E6/E7). Hinweis: Ohne die sdui-ha-Teilsicherungen ist ein Rollback auf 1.0.13 nur noch über die Vollsicherungen möglich.
0. **Stand 19.11.2026:** erledigt: sdui-ha (c) Rotation von HA-Langzeittoken und App-Zugängen; aus (b) `/tmp/u7k4b/token` und alle `clients.json.bak-*`; Bridge-Token spotify-flex rotiert (U7l); Flow-Card über manuellen GitHub-Workflow live inklusive Rollback-Test (U7m). Offen, je eigene Freigabe: `/mnt/disk1/secure/u4c-vorher-20261113/` löschen (ab 20.11.); restliches Aufräumen aus den Ständen 13.–18.11.; Flow-Card-Auslieferung später über Bridge/Ausführer ablösen (siehe Punkt 4).
0. **Stand 18.11.2026 (sdui-ha, Welle 2b):** erledigt: Release `v1.0.15`, Bridge-Kandidat 1.0.15, eigener Bridge-Client, HA-App-Ausführer 0.1.1 mit `resolve`, Pilot install → rollback → install auf dem Yellow. Offen, je eigene Freigabe: (a) optional `install` so erweitern, dass ein nicht mehr gelisteter Update-Job mit denselben Belegen wie `resolve` ausgewertet wird (Opus-Review); (b) Aufräumen: `/share/u7k5-aufraeumen-20261118/`, `/share/u7k6-mcp_app_executor-alt-20261118`, `/share/u7k8-mcp_app_executor-0c9d49e`, `/share/mcp_app_executor-*.tgz`, Unraid `/tmp/u7k4b/token` (shred), Container `mcp-bridge-forwarder-alt`, Bridge-Sicherungen `*.bak-vor-sdui-20261117(b)`, `clients.json.bak-vor-u7k4b-20261117`, `bridge-policy.toml.bak-vor-1015-20261118` nach Wartezeit, Draft-Release 449031655 in SDUI, `release-approve/work/release-approve-*`, alte Operationen unter `/data/ops` der Ausführer-App, HA-Teilsicherungen `2bb303c1`/`e6414434` nach Wartezeit; (c) Sicherheit: HA-Langzeittoken und App-Passwörter von sdui-ha rotieren.
0. **Stand 17.11.2026 (sdui-ha, Welle 2b, überholt):** erledigt: Release `v1.0.14` signiert in `fab242/SDUI`, Bridge/Planer-Eintrag (nur Planer). Erledigt außerdem: Coordinator (#72) und App-Paket (U7k-3b). Offen, je eigene Freigabe: **U7k-4b** eigener Bridge-Client für `mcp_app_executor`; **U7k-5** HA-Pilot (HA-Backup, sechs ID-Optionen eintragen, `auto_update` aus, doppelte Ordner bereinigen, `install` 1.0.14 → `rollback` 1.0.13 → `install`). Aufräumen: Unraid `release-approve/work/release-approve-*`, Bridge-Sicherungen `*.bak-vor-sdui-20261117(b)` nach Wartezeit.
0. **Stand 15.11.2026 (haushaltsplan-dashboard, Welle 2a):** erledigt: signierte Releases v1.4.21 und v1.4.22, Ausführer-Ablauf `compose` (PR #67), Pilot mit Rollback-Rundlauf (siehe `STATUS.md`). Offen, je eigene Freigabe: Aufräumen auf Unraid (altes lokales Image `haushaltsplan-dashboard-haushaltsplan-dashboard`, Handsicherungen `…-backup-20261114` und `…-20261115-pre-1421` nach Wartezeit, Bridge-Sicherungen `*.bak-vor-dashboard-20261115` und `bridge-policy.toml.bak-vor-1422-20261115`, Tar `MCP-executor-93f0ca3.tar` in `Download`); PAT `unraid-ghcr-read` spätestens nach 90 Tagen erneuern; danach Welle 2b SDUI (Ausführer `ha_app`, eigener R0-Plan).
0. **Stand 13.11.2026:** U2 (Planer live), U5-Pilot (Delivery v0.13.3 signiert), U3a (Code gemergt), U3b (Live-Vorbereitung) und U3c (Pilotlauf Delivery 0.13.3) sind erledigt (inklusive Bridge-Token-Rotation und Rollback-Rundlauf der HA-App am 12.11.). Offen im Anschluss: DHL und Hermes in Delivery neu anmelden; Aufräumen (Sicherungen `core.config_entries.bak-u3c-20261112` und `/config/delivery-vor-U3c-20261112` nach 7 Tagen); HA-Neustart (`restart_required`, eigene Freigabe); Gateway für ChatGPT öffnen oder bewusst bei claude.ai bleiben (E6/E7). Danach **U4**: U5f/U2f (Aligner v1.5.0 signiert, Bridge/Planer) sind erledigt; **U4a** (gemergt, PR #54) und **U4b** (Live-Vorbereitung, 13.11.) sind erledigt. **U4c** (Pilot Aligner v1.5.0) ist am 13.11. erfolgreich abgeschlossen (siehe `STATUS.md`). Offen: Planer-Abfrage mit `rollback_verified` nachholen (Planer war nach dem zweiten `install` nicht erreichbar); Aufräumen auf Unraid, je einzeln bestätigen: `/mnt/disk1/secure/u4c-vorher-20261113/` (enthält ein Token, löschen ab 20.11.), Quellordner `src-c1a65d1`, ZIPs auf der Netzwerkfreigabe; `flex-lyrics-aligner-prev` bleibt bis zum nächsten Update als Rücknahmepunkt. Speicherlimit und Neustart-Regel des Aligner-Containers sind am 13.11. umgesetzt (5 GiB, `on-failure:3`, siehe `DECISIONS.md`). Offen und getrennt (Repo `flex-lyrics-aligner`, eigener Auftrag): warum einzelne Aufträge mehr als 5 GB Speicher brauchen.
1. **U2 – Planer nur lesend:** P1/P2 als lesende MCP-Werkzeuge hinter dem vorhandenen OAuth-Gateway; read-only MCP zusätzlich mit Image/Digest je Container (R3).
2. **U3 – HA-Ausführer (Pull)**, Pilot Delivery: geprüftes Release-Asset nur in den freigegebenen Projektordner bzw. über Supervisor-App-API; Installationsfreigabe per Passphrase (R3 + HA-Live-Freigabe).
3. **U4 – Unraid-Ausführer**, Pilot Flex Lyrics Aligner: getrennter Dienst, feste Container-Liste, nur exakte Digests, Rollback auf vorherigen Digest (R3 + Unraid-Live-Freigabe).
4. **U5 – signierter Release-Workflow je Projekt-Repository** (Release Contract v1), je Repo eigener PR; danach Push-Workflows mit HA-Secrets in GitHub (Flow Card; seit 19.11. als manueller, auf `main` beschränkter Übergangsweg in Betrieb) und `:latest`-Veröffentlichung (Lyrics Aligner) ablösen.
5. **Drift bereinigen** (je Projekt): sdui-ha (live 1.0.13 > Repo 1.0.8), Spotify Flex App (Repo 1.17.6 > live 1.17.4), Haushaltsplan (package.json vs. Release-Tag), fehlende Add-on-Quellen `vertretungsplan`/`waha`.
6. **Regeln:** `update_target` je `config.yaml` und gemeinsame Regel „Update-Kanal“ in `fab242/ai-project-sync` (eigener PR).
7. **Betrieb:** Image-Updates des read-only MCP weiter über GHCR-Gate v2 (Modus `publish`); Gateway-Updates per neuem geprüftem Quellstand; Ausstellerschlüssel-Rotation nur per Pin-PR.

Die folgenden Abschnitte sind **historische** Planungsstände (04./05.11.2026) und teilweise erledigt oder überholt.

1. **Onboarding-PRs getrennt prüfen und mergen lassen:** Zentralregister und MCP-Fachrepository sind eigenständige Schreibziele mit separater Mergefreigabe.
2. **ChatGPT und Claude einrichten:** Nach zentralem Merge den identischen Bootstrap-Text aus `fab242/ai-project-sync/projects/MCP/PROJECT_BOOTSTRAP.txt` in die KI-Projekte kopieren; aktiven GitHub-Regelabruf überprüfen.
3. **MCP-Infrastruktur lesend inventarisieren:** Tatsächlich verbundene Server, Tools, Authentifizierungsverfahren und Beschränkungen für Home Assistant bzw. Unraid dokumentieren; keine Geheimnisse speichern.
4. **Technische Anforderungen bestimmen:** Welche Aktionen rein lesend, welche produktiv, welche Tests und Update-/Rollback-Wege nötig sind.
5. **Implementierung nur bei gesondertem Auftrag:** Code, Deployment und HA-/Unraid-Live-Änderungen jeweils mit eigenem genehmigten Umfang und erforderlichen Freigaben.

Keine automatische Hintergrundinstallation oder Git-basierte Aktualisierung behaupten.

## Umsetzungspfade nach Prüfung von PR 1

1. Private Release Contract v1 im PR einschließlich aller Offline-Tests prüfen; Merge eigenständig freigeben.
2. Unraid-Version, tatsächlich installierte Container, Registry- und Update-Verhalten lesend prüfen.
3. Nur nach neuer ausdrücklicher Freigabe eine authentifizierte Release Bridge und echte Signaturprüfung in einem weiteren PR entwickeln.
4. HA-App- und Unraid-GHCR-Piloten mit jeweils gesonderter Live-Freigabe und Backup durchführen.
5. Erst nach Piloterfolg HA-Integrations-/Karten-Updater und Migration bestehender HACS-/Marketplace-Verwaltung gesondert planen.

Keine Installation aus einem GitHub-Commit oder Merge ableiten.

## Nächste erforderliche Schritte nach Phase-2-PR

1. Bridge-PR einschließlich Security Review und der tatsächlichen Offline-CI prüfen; Merge eigenständig freigeben.
2. Für einen *echten positiven* Sigstore-Test erst einen dafür gesondert autorisierten Release-Signer/Workflow bereitstellen; ohne den Nachweis keine produktive Auslieferung.
3. GitHub App, Schlüsselspeicher, Client-ACLs, Trust-Root-Aktualisierung und Host-Betrieb nur nach eigenen Freigaben einrichten.
4. Danach je getrennt genehmigtem HA-/Unraid-Pilot die native Update-Erkennung und Rollback verifizieren.

## Aktueller konkreter Arbeitsstand 04.11.2026 – Sigstore-Positivtest

1. PR #4 mit unveränderten öffentlichen Fixtures und echten Offline-Kryptografietests in GitHub Actions prüfen; bei Fehlern Diagnose statt Erfolg behaupten.
2. Erst nach grüner CI den PR gesondert auf Mergefähigkeit prüfen; Merge erfordert eine eigene ausdrückliche Freigabe.
3. Nach erfolgreichem Positivtest den späteren **eigenen privaten** Signier-/Release-Piloten separat lesend planen. Eigene Signatur, Tags, Releases, andere Repositories und Hosts bleiben unabhängig genehmigungspflichtig.
4. Eine erfolgreiche Fremdsignatur-Prüfung darf nicht als funktionierender HA-/Unraid-Updatekanal oder als produktive Release Bridge verstanden werden.

## Private pilot – current pending actions (PR #5)

1. Review PR #5 and verify its PR-only offline tests, workflow permissions, exact 18-file diff and absence of automatic triggers. Merge requires separate explicit approval.
2. Before any signing, independently approve and verify tag v0.0.1 and a draft-only GitHub Release in fab242/MCP. Upload only the noninstallable test fixture under a further explicit asset-upload approval; confirm GitHub-reported numeric asset ID, size and SHA-256.
3. Obtain explicit approval for the public Sigstore disclosure and the **separate** manual signing run. Never trigger it merely because code merged.
4. Review privately stored signed Actions artifacts; uploading manifest/bundle to a Release and making a Release public/published each require separate approvals. Positive private Release Contract verification is still outstanding.
5. GitHub App deployment, HA/Unraid updates, other repositories and live actions remain outside these approvals.

## Nach PR #6 – separate zwingende Schutz- und Pilotfreigaben

1. Code-only PR #6 mit exaktem Acht-Dateien-Diff und PR-CI prüfen;
   Merge nach `main` nur nach gesonderter ausdrücklicher Freigabe.
2. **Vor einer Signierung** den tatsächlichen GitHub-Plan, Tag-Rulesets,
   Workflow-/Branch-Änderungsrechte und vorhandene Bypass-Rollen
   unabhängig prüfen; Änderungen erfordern eigene GitHub-Adminfreigabe.
3. Externen Genehmigungs-Schlüssel sicher **außerhalb** von GitHub,
   ChatGPT/Claude und CI erzeugen und verwahren. Nach gesonderter
   Freigabe nur dessen Ed25519-**Public-Key-Fingerprint** in einer
   neuen Codeänderung per PR pinnen; kein Private Key ins Repository.
4. Schutz- und Key-Pin-Änderungen mit echten Negativ-Tests prüfen,
   einschließlich Re-Run/Stale-Ref/Expiry, und jeweils separat mergen.
5. Tag `v0.0.1`, Draft-Release, Testdatei-Upload, öffentliche Sigstore-
   Offenlegung samt externer signierter Zustimmung und manuelle Signierung
   erfordern jeweils getrennte ausdrückliche Freigaben.
6. Signatur- und private Release-Bridge-End-to-End-Prüfung sowie
   HA-/Unraid-Installationen bleiben eigenständig genehmigungspflichtig.

## PR #7 – supply-chain and OIDC isolation

1. Review PR #7's exact twelve-file scope (three additions and nine
   modified files), actual wheel SHA-256 provenance and GitHub PR-only
   tests; independently authorize any later merge.
2. Check actual tag/branch/workflow rulesets, Actions permissions and
   admin-bypass capabilities. Apply protections only after separate
   GitHub settings approval.
3. Arrange independently stored and controlled Ed25519 approval key.
   Its public-key SHA-256 fingerprint must be reviewed in an
   independently authorized new code PR; the actual default stays
   `TRUSTED_APPROVER_ED25519_PUBLIC_KEY_SHA256 = None`.
4. Tag v0.0.1, GitHub draft, harmless asset upload, public Sigstore
   disclosure, proof creation and manual signing need distinct explicit
   approvals. No step is triggered by the PR or merging code.
5. A real private Sigstore signed-release test, GitHub App/Bridge and
   HA-/Unraid-integration require their own distinct permissions.
