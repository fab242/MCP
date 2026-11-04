# Private Release Contract v1 – Testmatrix

## Offline-PR-Abnahme

| Prüfung | Erwartung |
|---|---|
| Gültige Beispiele für HA-Karte, HA-App und Unraid OCI | Akzeptiert |
| Ungültiger Zieltyp oder inkompatible Ziel-/Artefakt-Kombination | Abgelehnt |
| Fehlender/falscher Digest, ungültiger Git-Commit | Abgelehnt |
| Pfad-Traversal und OCI-Image mit relativen Segmenten | Abgelehnt |
| Fehlende Signatur-Referenz oder unbekannte Schema-Version | Abgelehnt |
| Doppelte JSON-Keys, fehlerhaftes JSON, zusätzliche Felder | Abgelehnt |
| CLI-Exitcodes gültig / ungültig | 0 / ungleich 0 |
| Netzwerk-Sperrtest | Validator bleibt vollständig offline |
| CI-Workflow | Nur pull_request und contents: read; keine Secrets oder Deployments |

## Spätere Pilot-Abnahmen (separate Freigaben erforderlich)

1. Unraid: Registry-Pull mit eingeschränktem Token, GUI-Update-Anzeige, Digest-Pinning, persistente Daten und geprüfter Rollback.
2. HA-App: lokale App-Quelle, App-Store-Refresh, Versionserkennung, Backup, Update und App-Start.
3. HA-Integration/Karte: kein HACS-Verwaltungskonflikt, echte Signaturprüfung, sichere Entpackung, korrekter Restart/Reload, Rollback.
4. Störungen: abgelaufenes Token, ungültige Signatur, fehlerhafter Digest, Offline-Verbindung, Paketabbruch und alte Cache-Daten.

**Offline-Tests beweisen keine Signaturgültigkeit, keine live geprüfte Plattformkompatibilität und keinen vorhandenen Aktualisieren-Button.**
