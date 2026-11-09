# MCP – Nächste Schritte

## Aktuell offen (Stand 09.11.2026)

1. **Unraid-Installation des privaten Images** `ghcr.io/fab242/unraid-readonly-mcp@sha256:7e9e9681…` zuerst lesend planen (GHCR-Pull-Zugang auf Unraid, `compose.readonly.yaml`, Rechte, Rollback); Ausführung nur mit eigener Live-Freigabe.
2. **Spätere Updates** über denselben Ablauf im Modus `publish`: frischer Challenge-Lauf → lokaler Aussteller → Publish-Lauf; jeweils eigene produktive Freigabe.
3. **Schlüsselpflege:** Rotation oder Widerruf des Ausstellerschlüssels nur per eigenem, freigegebenem Pin-PR.
4. Optional: Archivierung der historischen Abschnitte in STATUS/NEXT_STEPS nach gesonderter Freigabe.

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
