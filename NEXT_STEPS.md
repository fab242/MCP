# MCP – Nächste Schritte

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
