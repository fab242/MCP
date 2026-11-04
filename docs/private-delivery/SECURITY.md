# Private Release Contract v1 – Sicherheitsgrenzen

## Vertrauensmodell

Ein formal gültiges Manifest ist nicht automatisch authentisch oder installierbar. Bevor ein späterer Installer ein Paket akzeptiert, muss er unabhängig Projekt-/Repository-Allowlist, Commit- und Release-Herkunft, Manifest-Signatur samt exakter Digest-Bindung, tatsächlichen Paket-Digest, Kompatibilität und Freigabe prüfen.

## Geplante Minimalberechtigungen

- **GitHub App:** Zugriff nur auf ausgewählte private Repositories mit Contents: read; kurzlebige Installationstokens werden durch die Bridge verwaltet. Kein App-Private-Key in Home Assistant.
- **Unraid/GHCR:** separater Registry-Zugang mit read:packages; GitHub-Contents-Recht allein berechtigt nicht zum privaten Image-Pull.
- **Home Assistant:** erst später eingegrenzte Installationsrechte; kein pauschaler Administrator-Token auf GitHub Runnern.
- **Release Bridge:** privater, authentifizierter Transport mit eng begrenzten ACLs; keine frei erreichbaren Installations-APIs.

## Pflichtprüfungen zukünftiger Installer

- Release-Allowlist, unveränderliche Version, Digest nach tatsächlichem Download und kryptografische Signatur mit festem Vertrauensanker verifizieren.
- Fehlende/abgelaufene Berechtigungen, Token-Widerruf und beschädigte Artefakte fail-closed behandeln.
- Keine GitHub-/GHCR-Tokens in Manifest, URL, Logs, Repo oder Testdaten.
- ZIP-Slip, Symlinks, Pfad-Traversal und unsichere Entpackpfade abwehren; sichere atomare Aktivierung vorsehen.
- Vor Live-Eingriffen Backup, Datenmigration und Wiederherstellung sicherstellen. Persistente Containerdaten bleiben außerhalb des Images.

## Explizite PR-1-Grenze

Der Offline-Validator liest nur lokale JSON-Dateien. Kein Netz, keine Installation, keine Secrets, keine Signaturverifikation, kein Supervisor-, Unraid- oder GitHub-Aufruf. Seine Erfolgsmeldung lautet bewusst schema-valid und nicht vertrauenswürdig.
