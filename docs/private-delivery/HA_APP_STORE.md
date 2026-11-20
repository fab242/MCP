# Privates App-Repository für die MCP-Ausführer (U8a, Baustein C)

Home Assistant aktualisiert Apps über ein App-Repository (Git). Die Ausführer liegen bisher als
lokale Kopien unter `/addons/local/` (per Finder/SSH eingespielt). Künftig:

1. `tools/ha_apps_store.py` baut aus `deploy/ha-executor`, `deploy/ha-app-executor` und den
   Quellpaketen in `tools/` ein App-Repository (`repository.yaml` + ein Ordner je App,
   jeder Ordner ist Build-Kontext). Deterministisch, ohne Netzwerk; der `COPY`-Satz jedes
   Dockerfiles muss exakt den kopierten Quellen entsprechen.
2. Der Unraid-Betriebsdienst (Baustein D) erzeugt den Baum aus `main` und stellt ihn **nur im
   LAN, nur lesend** als Git-Repository bereit. Der Code bleibt privat (kein öffentliches
   Repository, Regel in `COMMON_AI_RULES.md`), Home Assistant braucht keine Zugangsdaten.
3. Claude trägt das Repository einmalig per HA-Werkzeug ein (`ha_manage_app` →
   `add_repository`) und installiert/aktualisiert die Ausführer danach per `install`/`update`.

Optional setzt der Dienst den Standardwert `bridge_url` (Adresse des Weiterleiters), damit nach
der Installation nichts eingetragen werden muss. Ein neuer Stand wird in Home Assistant erst als
Update angeboten, wenn die `version` in der jeweiligen `config.yaml` erhöht wurde.

Die Apps aus dem Repository haben eigene Slugs (`<repo-hash>_mcp_…`) und laufen neben den alten
`local_mcp_…`-Apps. Die alten werden erst nach erfolgreichem Probelauf entfernt (eigene Freigabe).
