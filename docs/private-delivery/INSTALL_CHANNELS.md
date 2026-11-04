# Geplante private Installationskanäle (nicht implementiert)

| Ziel | Geplante Quelle | Zuständiger Installer | Abnahme nach gesonderter Live-Freigabe |
|---|---|---|---|
| ha_app | Signiertes Release-Asset mit SHA-256 | Lokale HA-App-Quelle und Supervisor | Quelle/Katalog aktualisiert, echte neue Version sichtbar, App-Daten erhalten |
| ha_integration | Signiertes Release-Asset mit HA-Anforderung | Spätere eigene Update-Integration | Kein Konflikt mit HACS/Marketplace, Neustartbedarf und Rollback geprüft |
| ha_card | JS-Asset, Digest, Ressourcen-Referenz | Späterer Karten-Updater | Neue Lovelace-Ressource aktiv; vorherige Ressource wiederherstellbar |
| unraid_container | Privates GHCR-OCI-Image mit festem Digest | Unraid Docker und Registry-Anmeldung | Pull authentifiziert, native Update-Anzeige geprüft, appdata persistent |

## Grenzen

- Private Repositories nicht als direkt HACS-/Marketplace-installierbar unterstellen.
- Ein lokaler HA-App-Ordner kann ein Supervisor-Update liefern; Paketkopie, Version und Katalog-Neuladen müssen am Live-System geprüft werden.
- Ein privater Unraid-Image-Pull beweist noch **nicht**, dass Unraids GUI ein Update erkennt.
- Für dieselben Dateien darf es nicht gleichzeitig zwei Update-Verantwortliche geben.
- Kein Installations- oder Update-Button wird durch diesen Dokumentations-PR geschaffen.

## Phase 2 – Bridge-API und Installer bleiben getrennt

Die Bridge kann nach ausdrücklich gesonderter Einrichtung verifizierte HA-Release-Assets und signierte OCI-Referenzen bereitstellen. Sie aktiviert keine Ressourcen, ändert keine lokale App-Quelle und startet keine Docker-Container. Der genaue Installationsschritt bleibt Aufgabe des jeweiligen künftigen HA- beziehungsweise Unraid-Kanals und benötigt eine eigene produktive Genehmigung.
