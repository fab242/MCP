# Offline HA-App-Ausführer: sdui-ha

## Status und Freigabegrenze

Dieser erste Codeumfang implementiert Paketprüfung, Ablaufsteuerung, Journal und
Supervisor-Simulation für `sdui-ha`. Er installiert keine echte App. Der Executor
akzeptiert ausschließlich die konkrete Klasse `SimulatedSupervisor`; es gibt
keinen HTTP-Transport, Supervisor-Token, Download, Container-Build oder Zugriff
auf `/addons/local`. Alle Resultate sind als `simulated: true` gekennzeichnet.
Branch/PR sind freigegeben; Merge, Veröffentlichung und Liveeinrichtung separat.

Festes Ziel: Projekt `sdui-ha`, Quelle `fab242/SDUI`, App `local_sdui_ha`.
Die Simulation startet mit synthetischer Version 1.0.13 und einem Nulldigest.
Das ist kein Herkunftsnachweis für die tatsächlich installierte Version 1.0.13.

## Paketvertrag des Prototyps

Ein Pin enthält `version` (drei numerische Komponenten), `source_commit`
(40 kleine Hexzeichen) und `digest` (`sha256:` plus 64 kleine Hexzeichen).
Das ZIP muss exakt den Digest erfüllen. Kandidat und Pin müssen hinsichtlich
Projekt, Repository, Ziel `ha_app`, Version, Commit und Release-Asset-Digest
übereinstimmen. `candidate_schema` ist 1, `deployment_authorized` bleibt false;
`compatibility.min_ha_version` wird gegen die simulierte Hostversion geprüft.
Diese Teilprüfung ersetzt weder den vollständigen Release Contract noch eine
Signatur-/Attestierungsprüfung. Ein Digest beweist allein keine vertrauenswürdige
Herkunft; Candidate und Pin müssen später aus einer verifizierten Quelle kommen.

Zulässig sind ausschließlich `config.yaml`, `build.yaml`, `Dockerfile`,
`bootstrap.py` und Python-Dateien unter `app/`. Die vier Rootdateien sowie
`app/__init__.py` und `app/main.py` sind Pflicht. Keine Verzeichniseinträge,
Links, Geräte, Verschlüsselung, Pfadwechsel, doppelten Namen (auch bei anderer
Großschreibung) oder Datei/Verzeichnis-Kollisionen. Größenlimits werden vom
bestehenden Integrationsausführer übernommen: 8 MiB ZIP, 400 Einträge,
2 MiB je Datei, 16 MiB insgesamt. Es wird ausschließlich im Speicher geprüft,
kein Paketcode ausgeführt und nichts entpackt.

**Bewusste Paketgrenze:** `config.yaml` und `build.yaml` müssen striktes JSON
enthalten (gültige YAML-Teilmenge). Doppelte Schlüssel und nicht endliche Zahlen
werden abgewiesen. Auch Zahlenüberläufe wie `1e999` werden nach der Umwandlung
auf Endlichkeit geprüft und abgewiesen. Bestehende YAML-Quelldateien sind nicht direkt als
Paket verwendbar. Eine spätere Paketierung muss geprüfte Konfiguration in dieses
Format überführen; der Prototyp führt keine automatische Konvertierung aus.

Die separat vertrauenswürdig bereitgestellte `Policy` bindet Architektur
(`amd64` oder `aarch64`), normalisierte Konfiguration ohne Versionsfeld sowie
bytegenaue Digests von Builddatei und Dockerfile. Sie darf nicht aus einem
ungeprüften Kandidaten abgeleitet werden. Optionen, Schema und Rechte können
somit nicht unbemerkt wechseln. Die Konfiguration hat eine feste Schlüsselliste,
Slug `sdui_ha`, Port 8099→8109 sowie die bestehenden App-API-Schalter. Die
Builddatei erlaubt nur passende Architekturzuordnungen mit GHCR-SHA256-Pins.
Ein freigegebener Dockerfile-Digest ist keine Prüfung seiner Buildsemantik oder
Reproduzierbarkeit; Dockerfile und Basisimages benötigen eigene Prüfung.

## Ablauf und Rücknahme

Python-API: `Executor.check`, `status`, `install` und `rollback`.
`check`/`status` schreiben nichts. Install verlangt `approved=True`; dies ist
im Prototyp ein API-Parameter, keine authentifizierte Freigabeinstanz.

1. Kandidat, Pin, Paket und Policy prüfen.
2. Privates Journal exklusiv sperren; Operation und bisheriges Ziel festhalten.
3. Sicherung simulieren und deren Kennung bestätigen.
4. Quellbereitstellung simulieren.
5. Update simulieren.
6. Version, Paketdigest und Gesundheit gegen das Ziel prüfen.

Jeder Schritt schreibt zuerst seine Absicht atomar ins Journal und fragt dann
seinen stabilen Operationsschlüssel beim Simulator ab. Nur bestätigte Abwesenheit
erlaubt einen neuen Auftrag. `pending` oder `unknown` führt zu `PENDING`, niemals
zu blindem Wiederholen. Fehler stoppen den Ablauf. Wiederholte bestätigte
Installation ergibt `ALREADY_INSTALLED`, sofern der Zielzustand noch passt.

Rücknahme verlangt ausdrücklich `approved=True`, passende Operationskennung und
bestätigte Sicherung. Ein ungeklärter laufender Auftrag blockiert sie. Der
Simulator stellt den vorherigen App- und Quellzustand wieder her; der Executor
prüft den vorherigen Appzustand. Es gibt keine automatische Rücknahme.
Auch eine wiederholte Rücknahme prüft den aktuellen Appzustand erneut gegen
den gesicherten vorherigen Zustand. Abweichungen in Version, Digest oder
Gesundheit führen zu `rolled_back_state_drift`, ohne einen neuen Restore-Auftrag
zu senden oder das Journal zu verändern.

Das Journal liegt in einem bereits vorhandenen, eigenen absoluten Verzeichnis
mit Modus 0700, ohne Symlink-Komponenten. Es enthält keine Zugangsdaten.
Dateisperre, begrenztes Schema, atomarer Austausch und fsync schützen den
simulierten Ablauf. Die Umgebung muss selbst vertrauenswürdig sein; dies ist
keine Produktionshärtung gegen einen Angreifer mit demselben Benutzerkonto.

**Wiederaufnahmegrenze:** Der Simulator hält Aufträge und Sicherungen nur im
Speicher. Wiederaufnahme funktioniert mit derselben Simulatorinstanz, auch nach
einem simulierten Antwortverlust. Ein neues Backend wird anhand seiner Kennung
abgewiesen. Kein behaupteter Wiederanlauf nach echtem Prozess-/Hostneustart.
Pro Journal gibt es genau eine Transaktion; weitere Versionen benötigen eine
neue isolierte Simulation. Eine produktive Transaktionshistorie fehlt noch.

## Offline ausführen

Ab Repositorywurzel, ohne zusätzliche Python-Pakete:

```sh
python -m unittest discover -s tests -p 'test_ha_app_executor.py' -v
python -m tools.ha_app_executor --simulate INPUT.json
```

Die Eingabedatei enthält exakt `pin`, `policy`, `candidate` und `archive`
(lokaler ZIP-Pfad, relativ zum Arbeitsverzeichnis oder absolut). Die Feldformen
stehen oben; vollständige synthetische Fixtures liefert `package()` im Testmodul.
Die CLI simuliert einen vollständigen Installationsdurchlauf in einem temporären
Journal, entfernt dieses anschließend und gibt bereinigtes JSON aus. Sie ist
kein dauerhaft laufender Dienst. Rücknahme und Fehlerfortsetzung werden über die
Python-API getestet. Bestehende Fehlerklasse und Archivlimits werden geteilt;
der vorhandene BridgeClient wird noch nicht angebunden.

Die Tests blockieren Socket-Verbindungen und prüfen Paketmanipulationen,
Freigaben, Parallelzugriff, beschädigte Journale, Antwortverlust nach jedem
Schritt, Abbruch nach jedem Journalschreiben, ungeklärte Aufträge, fehlgeschlagene
Prüfung und explizite Rücknahme. Die vorhandene CI findet das neue Testmodul.

## Vor einer späteren Liveumsetzung

- Verifizierten Release-Contract-/Bridge-Eingang und echte Freigabebindung ergänzen.
- Reale Supervisor-Auftragsabfrage, Sicherungsinhalt, Healthcheck und Wiederanlauf
  nach Prozess-/Hostverlust belegen; Simulator-Schlüssel sind keine Zusicherung
  der Supervisor-API.
- App-Paketierung, Basisimages, Dockerfile und Zielarchitektur praktisch prüfen.
- Supervisor-Manager-Rechte ausdrücklich dokumentieren: sie sind breiter als
  `sdui-ha`. Eine feste Zielprüfung im Code begrenzt nicht die Tokenbefugnisse.
  Dasselbe gilt für Zugriff auf lokale Apps. Dieser PR erteilt keine solchen Rechte.
- Echte Sicherung und Rücknahme von App, Daten und lokalen Quellen erproben;
  Quellbereitstellung allein beweist keinen aktualisierten Container.
- Separat freigegebenen Pilot erst nach Review, Tests und konkretem Rücknahmeplan.
