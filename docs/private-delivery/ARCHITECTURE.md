# Private Release Contract v1 – Architektur

**Stand:** Vertrags- und Offline-Teststufe. Weder Release Bridge noch Installer existieren durch diesen PR.

## Ziele

- Alle Quellcode-Repositories bleiben privat; Paketabruf nur nach Autorisierung.
- Ein Schema für eindeutig versionierte und durch Hash identifizierte Artefakte.
- Zielsysteme installieren nur nach ausdrücklich genehmigter Live-Aktion beziehungsweise bewusster Nutzeraktion.
- Ein PR, Commit oder Merge ist weder ein Release noch ein Deployment.

## Geplanter Datenfluss (noch nicht implementiert)

1. Pull Requests prüfen nur Metadaten und Code offline, ohne Deployment-Berechtigung.
2. Ein unabhängig freigegebener Release-Vorgang erzeugt Artefakte, Digest und kryptografisch prüfbare Attestation.
3. Eine private Release Bridge (späterer PR) verwendet kurzlebige GitHub-App-Installationstokens für ausgewählte Repositories, validiert Herkunft, Artefakt-Digest und Signatur und liefert Pakete ausschließlich an autorisierte Clients aus.
4. Home Assistant verwendet für lokale Apps den Supervisor-Katalog und für eigene Integrationen/Dashboard-Karten einen späteren eigenen Update-Kanal; Unraid verwendet GHCR und eine getrennte Registry-Anmeldung.
5. Download, Aktivierung, Datenmigration, Backup und Rollback sind plattformspezifisch, erfordern gesonderte Freigaben und werden nicht durch diesen PR ausgeführt.

## Vertragsgrenzen

- Ein release_asset enthält GitHub-Asset-ID, Dateiname und SHA-256, aber keine geheime Download-URL.
- Ein oci_image enthält einen taglosen GHCR-Imagenamen und einen unveränderlichen Digest statt latest.
- Das signature-Feld bezeichnet nur eine Attestation-Datei. Dieser Validator prüft **nicht** deren Signatur und autorisiert **keine** Installation.
- Kompatibilitätsfelder sind deklarativ; der spätere Installer muss Zielsystem, Migrationsanforderungen und Berechtigungen selbst prüfen.

## Repository-Grenzen

MCP enthält nur den gemeinsamen Vertrag und Offline-Tests. Release-Workflows in anderen Fach-Repositories, GitHub-App-Einrichtung und Live-Konfigurationen benötigen jeweils eigene ausdrückliche Freigaben.

## Private Release Bridge v1 – konkretisierter Read-only-Prototyp

Die Implementierung unter `bridge/` trennt Einstellungen, GitHub-App-Autorisierung, Release-Abfrage, den bestehenden Manifest-Vertrag, Sigstore-Verifikation, atomaren Content-Cache und localhost-HTTP-API. Die API hat weder Installations- noch Schreib-Endpunkte.

GitHub-Release-Signaturen werden an den exakt erlaubten Workflow, `refs/tags/v<version>`, Trigger, Repository und SHA gebunden. Der tatsächlich vom Tag dereferenzierte Commit muss mit dem signierten Manifest übereinstimmen. Nur stabile, veröffentlichte, signierte GitHub-Releases sind im Katalog sichtbar.

Für `unraid_container` wird ausschließlich OCI-Image-/Digest-Metadaten geliefert. Der spätere authentifizierte GHCR-Pull und die Signaturprüfung des OCI-Images sind nicht Bestandteil des Bridge-Prototyps.

Der Code alleine richtet weder GitHub-App-Credentials noch einen Service ein; ohne geschützte Konfiguration startet die Bridge nicht.
