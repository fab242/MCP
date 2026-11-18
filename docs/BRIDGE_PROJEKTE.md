# Bridge-Projekte: Statusliste

Lesbare Übersicht über die Anbindung der Fachprojekte an die Bridge. Single Source of Truth bleibt `bridge-policy.toml` und `planner-projects.toml` auf Unraid; diese Liste ist eine Doku-Kopie und muss bei Änderungen nachgezogen werden.

Stand: 18.11.2026. Die vier Ebenen je Projekt: **A** GitHub-App-Zugriff, **B** Release-Workflow und Tag-Ruleset, **C** Bridge-Policy und Planer-Eintrag, **D** Ausführer je Zielart.

| Projekt | Zielart | Welle | A | B | C | D | Stand / Notiz |
|---|---|---|---|---|---|---|---|
| Delivery | ha_integration | – | ja | ja | ja | ja (native HA-App) | angebunden (U3c); Bridge-Policy-Eintrag und HA-Schritte je Freigabe |
| flex-lyrics-aligner | unraid_container | – | ja | ja | ja | ja (U4c-Pilot) | angebunden; Aligner-Hinweise zu `create-tag-once` offen |
| spotify-flex | ha_integration | 1 | ja | ja (v1.0.2 signiert, 14.11.2026) | ja (Policy, Planer, Weiterleiter, 14.11.2026) | ja (HA-App 0.2.0; `check` = IDENTICAL) | angebunden; Pilot Welle 1. `v1.0.2` per HA-App installiert (14.11.2026), Rollback-Rundlauf und HA-Neustart offen |
| ha-spotify-flex-app | ha_app | zurückgestellt | ja | nein | nein | nein | nicht in Welle 1; Zielart noch zu prüfen |
| spotify-flex-flow-card | ha_frontend | zurückgestellt | ja | nein | nein | nein | nicht in Welle 1; Deploy-Workflow ist manuell und live |
| haushaltsplan-dashboard | unraid_container | 2 | ja | ja (v1.4.22 signiert, 15.11.2026) | ja (Policy, Planer, Ausführer-Client, 15.11.2026) | ja (Compose-Ausführer `check` = IDENTICAL) | angebunden; Pilot Welle 2a. `v1.4.22` per Ausführer installiert, Rollback-Rundlauf bestanden (15.11.2026) |
| SDUI (`sdui-ha`) | ha_app | 2b | ja | ja (v1.0.15 signiert, 18.11.2026) | ja (Policy, Pin 1.0.15, Planer, eigener Ausführer-Client, Weiterleiter, 18.11.2026) | ja (HA-App `mcp_app_executor` 0.1.1) | angebunden; Pilot Welle 2b: install → rollback → install bestanden (18.11.2026), je `install` folgt `resolve`; nur Teilprojekt `sdui-ha` |
| HA-Automatisierung | keiner | nicht anbinden | ja | nein | nein | nein | kein Release-Artefakt |
| HomeAssistant | keiner | nicht anbinden | ja | nein | nein | nein | Umfang undokumentiert |
| einkaufsliste | unklar | nicht anbinden | ja | nein | nein | nein | Umfang undokumentiert |
| MCP | keiner | Infrastruktur | ja | nein | nein | nein | Infrastruktur selbst, kein Release-Artefakt |

Hinweis: Die Spalte A zeigt den Stand der GitHub-App-Installation 180779341. Sie enthält 13 Repos, darunter `fab242/ai-project-sync` und `fab242/Spotify-Flex-App`. Beide sind bewusst im Zugriff belassen (Entscheidung 13.11.2026), aber keine Release-Projekte.

## Pflege
- Bei Aufnahme eines Projekts: Zeile aktualisieren, sobald eine Ebene erledigt ist.
- Bei Beendigung: Zeile auf „beendet“ mit Datum setzen; Entzug des App-Zugriffs ist eine eigene Entscheidung.
- Vierteljährliche Kontrolle: Repos der App-Installation, Bridge-Policy und Planer vergleichen (siehe U6).
