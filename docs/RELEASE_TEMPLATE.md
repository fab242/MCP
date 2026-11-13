# Release-Vorlage (Platzhalter)

Nur Dokumentation. Diese Vorlage beschreibt den Ablauf für ein Fach-Repo, ohne Workflow und ohne Eingriff in ein Repo.

Platzhalter: `<repo>` (Repo-Name), `<zielart>` (`ha_integration` | `unraid_container` | `ha_frontend`), `<pin>` (Digest- oder Versions-Pin), `<VERSION>`, `<SHA>`.

## 1. Vorbedingungen
- Freigabe-Schlüssel: ein gemeinsamer Schlüssel für alle Projekte (Beschluss 13.11.2026).
- Ein Probelauf mit Testversion ist abgeschlossen, bevor ein echter Release erstellt wird.
- Repo-Variable `R` = `<repo>`.
- Deploy-Key-Paar liegt auf dem Unraid-Host im Ordner für Tag-Schlüssel, Passphrase gesetzt.

## 2. Tag-Verfahren (T1)
- Ruleset `refs/tags/v*`: creation, update, deletion und non_fast_forward eingeschränkt. Bypass nur für den Deploy-Key.
- Tag mit `git tag v<VERSION> <SHA>` setzen und per Deploy-Key pushen. Erwartete Meldung: „Bypassed rule violations … creations being restricted“.

## 3. Freigabe
- `release_approve.py` mit Fingerprint-Prüfung starten, Eingaben bestätigen, Tag nur am Bestätigungsschritt eingeben.
- Das Zeitfenster beträgt 15 Minuten zwischen Freigabe und Lauf.

## 4. Release-Lauf
- Workflow je Zielart:
  - `ha_integration`: `release.yml` mit ZIP-Asset, Manifest und Checksumme.
  - `unraid_container`: `release-candidate.yml`, danach `release.yml`, Digest-Pin `<pin>`.
  - `ha_frontend`: noch nicht festgelegt.

## 5. Nachkontrolle
- Release-Assets und Signatur prüfen.
- Ruleset `main-protection` bleibt unverändert: PR-Pflicht, Pflicht-Check je Repo, Bypass leer.

## 6. Häufige Fehler
- `umask` vor dem Arbeiten auf `077` setzen.
- `GIT_PAGER=cat PAGER=cat` setzen, damit Befehlszeilen nicht im Pager verschwinden.
- Fingerprint nicht mit `tail | sha256sum` berechnen; Python-Befehl aus der Checkliste verwenden.
- 403 bei GitHub bedeutet: Repo fehlt im Token.

## 7. Nicht in dieser Vorlage
- Workflow-Anpassungen, Deploy-Keys, Rulesets und Probeläufe sind pro Projekt eigene Aufträge (R3).
- Bridge-Policy-Eintrag: eigener Auftrag.
