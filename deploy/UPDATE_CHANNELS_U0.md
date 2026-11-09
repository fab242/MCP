# U0 – Inventory of update channels (Git → Home Assistant / Unraid)

**As of 9 November 2026, read-only.** Sources:
- current `main` of each project repository,
- reads through the HA connector (apps and manifest versions, `www/`),
- the read-only Unraid MCP (container list).

No changes were made. Hosts, tokens and other private network details are deliberately left out.

## Inventory

| Project | Target type (P1) | Repo `main` | Live | GitHub release | Channel today |
|---|---|---|---|---|---|
| SDUI · `sdui-ha` | `ha_app` (local) | 1.0.8 | **1.0.13** | – | files to `/addons/local`, Supervisor update (way the files arrive is undocumented) |
| SDUI · `termine-chat` | `ha_app` (local) | 1.2.0 | 1.2.0 | – | same as above |
| SDUI · `vertretungsplan` | `ha_app` (local) | no add-on manifest in repo | 1.0.4 | – | undocumented |
| SDUI · `waha` | `ha_app` (local) | only `docker-compose.yml.example` | 1.0.6 | – | undocumented |
| Delivery | `ha_integration` | 0.13.3 | 0.13.3 | – | files to `custom_components/delivery` (write path enabled in the HA connector on 9 Nov 2026) |
| Spotify Flex | `ha_integration` | 1.0.1 | 1.0.1 | v1.0.1 (unsigned) | `custom_components/spotify_flex` (write path enabled on 9 Nov 2026); rule: release first |
| Spotify Flex App | `ha_app` (local) | **1.17.6** | 1.17.4 | – | local app; repo has a `repository.yaml` (could become an add-on store repo) |
| Spotify Flex Flow Card | `ha_card` | (no version) | `www/spotify-flex-flow-card/` | – | **push** workflow `private-ha-deploy.yml` (Tailscale OAuth, SSH key and HA token stored as GitHub secrets) |
| Flex Lyrics Aligner | `unraid_container` | – | container running | – | `build.yml` pushes `:latest` and the version to GHCR **on every push to `main`**; no installation path |
| Einkaufsliste | `ha_integration` + card | 0.10.0 | 0.10.0 (+ `www/einkauf-flex-card-1.16.0.js`) | – | `custom_components/einkaufsliste` (enabled) |
| Haushaltsplan-Dashboard | `unraid_container` + card | package.json **1.3.88** | container running (+ `www/haushaltsplan-card.js`) | **v1.4.20** (unsigned) | `release.yml` on `v*` tags → GHCR; installation manual |
| HomeAssistant | HA configuration / dashboards | – | storage dashboards | – | HA connector dashboard tools; HA live approval required |
| HA-Automatisierung | HA automations | – | – | – | HA connector automation tools; HA live approval required |
| MCP | `unraid_container` (read-only MCP) + gateway (source mount) | `c6fce0b` | running | – | GHCR gate v2 (evidence and pin) or gateway source by SHA-256 |

## Findings

1. **No project has a signed Release Contract v1.** Only Spotify Flex and Haushaltsplan have GitHub releases at all, and both are unsigned. The P1 path (`ReleaseService.resolve_candidate`) currently has no real input.
2. **Drift between repository and live system:**
   - `sdui-ha`: live is newer than the repo.
   - Spotify Flex App: the repo is newer than live.
   - Haushaltsplan: the version in `package.json` does not match the release tag.
   - For `vertretungsplan` and `waha`, the installed add-on source is not in the repo at all.
3. **Five different channels:** local app, integration folder, push workflow carrying secrets in GitHub, GHCR on every push, manual. The Flow Card works in the opposite direction from a pull model: GitHub holds an HA token, an SSH key and Tailscale credentials.
4. **`:latest` on every push** (Lyrics Aligner) contradicts the rule of installing only exact digests.
5. **The read-only MCP does not report image or digest per container.** A planner that compares the installed and available digest needs that field, which would be a separate R3 change to the read-only MCP.

## Proposal for a uniform path (U2–U5, each with its own approval)

- **One source:** updates only as a signed GitHub release (Release Contract v1, P1). A merge, `:latest` or a commit is never an installation candidate.
- **One planner for ChatGPT and Claude:** P1 and P2 as **read-only MCP tools** behind the existing OAuth gateway, with no software on the client.
- **One approval:** installation approval through the owner's passphrase (gateway consent page), independent of the chat platform.
- **Two narrow executors (pull, not push):**
  - **HA:** fetches the verified asset itself and writes only into the project's allowlisted directory, or uses the Supervisor app API. Then restart or reload and verify. It replaces push workflows that keep HA secrets in GitHub.
  - **Unraid:** a separate container, independent of the read-only MCP, with a fixed container allowlist. It pulls exact digests only and rolls back to the previous digest.
- **Rules:** in `fab242/ai-project-sync`, add a field `update_target` to each project's `config.yaml` plus one shared rule "update channel".

| Stage | Content | Risk |
|---|---|---|
| U2 | P1/P2 as read-only MCP tools; read-only MCP reports image and digest | R3 code, no live write path |
| U3 | HA executor, pilot Delivery | R3 code + HA live approval |
| U4 | Unraid executor, pilot Lyrics Aligner | R3 code + Unraid live approval |
| U5 | Signed release workflow per project repository | one PR and one approval per repo |
| (alongside) | Resolve drift (sdui-ha, Spotify Flex App, Haushaltsplan, missing add-on sources) | per project |
