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

## Phase 2 – implementierte Schutzgrenzen und Restprüfungen

- Die GitHub App fordert ausschließlich Contents:read pro erlaubtem Repository an; Auth-Header werden nur an api.github.com gesendet und vor jedem erlaubten Redirect zu festgelegten GitHub-CDN-Hosts entfernt.
- HTTPS-Redirects werden nicht blind verfolgt; Downloadgröße und Metadatenmenge sind begrenzt, Cache schreibt atomar und verifiziert SHA-256.
- Client-Tokens werden außerhalb des Repos als SHA-256-Digests in mode-0600-Dateien hinterlegt; projektbezogene Prüfung erfolgt über konstante Zeit-Digestvergleiche.
- Sigstore wird via `python -m sigstore verify github --offline` auf originale Manifestbytes angewendet. Trust-Root-Validität und tatsächlicher privater Release-Signer sind vor jedem Produktivbetrieb erneut nachzuweisen.
- Auslieferung beim fehlenden, fehlerhaften oder fremdsignierten Bundle ist verboten. Signaturreferenz allein reicht ausdrücklich nicht.
- CI enthält einen negativen Test mit einem echten Sigstore-Bundle, das **nicht** dieses Manifest signiert hat. Dieser Test beweist korrekte Ablehnung; ein erfolgreicher kryptografischer Nachweis mit einer genehmigten positiven GitHub-Signatur steht aus.
- Keine automatischen Paket-Updates, kein Netzwerk-Deployment, keine GHCR-Credentials und kein administrativer HA-/Unraid-Zugang.

## Kryptografischer Positivtest mit fremder öffentlicher Testsignatur

Ein reales, bereits existierendes Sigstore-Bundle aus dem öffentlichen sigstore-python-Testkorpus wird unverändert importiert. Der signierte Herausgeber ist trailofbits/rfc8785.py, **nicht** ein privates fab242-Repository. Tests verwenden nur für die Dauer der jeweiligen Verifikation diese Testidentität. Produktive Allowlist und Bridge-Einstellungen bleiben unangetastet.

Ein positiver `sigstore verify github --offline`-Lauf bestätigt kryptografische Gültigkeit, signierte Datei und Zertifikats-/Workflow-Claims. Das ist weder ein autorisierter privater Release noch ein Deploymentnachweis. Negativfälle müssen falsch referenzierte Daten, Repository, Workflow, Tag, Commit, Event und Bundle abweisen. Fehlt eine gültige Trust Root, ist das Testresultat fehlgeschlagen; **keine** Vertrauensgrenzen lockern. Die spätere private Signier-Pipeline benötigt separate Genehmigungen.

## Phase 3 – gated manual pilot / public disclosure gate

- The signing workflow is never triggered by push, PR, tag creation or release publication. It is manually dispatchable only and additionally requires the fixed tag `v0.0.1`, fixed project repository and exact public-log acknowledgement input.
- It grants only `contents: read` and `id-token: write`; no release write scope, deployment secrets, GitHub App key or target-system token.
- A prior separate express signing approval must include acknowledgement that the **private repo identity and signing metadata can be visible in the public Sigstore transparency log**. Workflow confirmation text is defense in depth, not permission by itself.
- The draft reader rejects published releases, modified tags, mismatched commit/asset ID/size/GitHub digest, duplicate or additional assets, and unknown targets before any OIDC signing.
- The synthetic `MCP` test asset uses `ha_card` only because schema-v1 lacks a test-only target; it is not an installable HA resource. No productive signer trust is inferred from tests.
- Offline unit tests with mocked cryptography test only argument wiring; the genuine public positive signature test remains separate. A private positive crypto test requires a separate approved signing action.

## Phase 4 – external approval before OIDC signing (code-only PR #6)

- Trust is rooted in a pre-audited **pinned hash of an independent external
  Ed25519 approver public key**, not in user-provided GitHub workflow inputs.
  **No key hash is yet pinned**: the real checker fails closed on all inputs.
- Approval payload and signature are domain-separated, canonical, signed
  externally, short-lived (maximum 15 minutes) and contain explicit public
  log consent, repository/workflow/ref/commit, draft/asset IDs, actual digest
  and a nonce. The nonce alone does NOT prevent replay.
- A first GitHub Actions `authorize` job gets `contents: read` only and
  performs the complete real Ed25519 proof/draft/live tag/digest check.
  Only a successful `needs: authorize` permits the `sign-pilot` job;
  the latter repeats the check immediately before Sigstore signing.
- Only the signing job has `id-token: write`; neither has `contents: write`
  or deploy permissions. Any changed/expired/tag-mismatching metadata aborts.
- The live tag must resolve directly to a commit (lightweight tag);
  signed approval binds to that SHA. The underlying Git tag and workflow
  remain bypassable by principals allowed to rewrite refs/code; robust
  GitHub rulesets, workflow change review and a separately approved
  authorized approver key remain **mandatory before any live signing**.
- A job success in PR CI does NOT demonstrate independent GitHub admin
  enforcement, one-time approval consumption or production signing.
- Sigstore public transparency logging is a separate, potentially
  irreversible disclosure; no approval/consent or live signing is implied.

## Phase 5 – PR #7 offline hash-locked supply chain and minimal OIDC scope

- Only the fixed manual pilot workflow's `sign-pilot` job has
  `id-token: write`; `authorize` and `verify-and-store` have
  `contents: read` only, and no job has GitHub Release write access.
- All **Python 3.12 Ubuntu 24.04 Linux x86_64** dependencies (including
  transitive) for bridge tests and the pilot signer are locked to exact
  SHA-256 hashes of wheels actually downloaded by GitHub PR CI.
  Requirements use `--require-hashes --only-binary=:all:`, not source
  tarballs. CI and manual signer check their entire wheelhouse with
  stdlib before any third-party installation.
- The OIDC-bearing job has **NO pip network resolution**:
  `pip install --no-index --find-links=<verified wheelhouse>
  --require-hashes --only-binary=:all:`. The supplied GitHub Actions
  artifact integrity warning is not trusted without wheel SHA-256 and
  manifest-byte comparisons.
- The sign job re-fetches the real GitHub draft and immutable lightweight
  tag after preparation, repeats the Ed25519 approval verification before
  Sigstore and compares original manifest bytes with the independently
  approved, pre-OIDC manifest. Independent no-OIDC verification again
  validates Sigstore signature, identity, digest and approval before
  producing an artifact for review.
- All external `uses:` actions remain pinned to verified Git commit SHAs.
  The run remains manual-only; no tag, GitHub Release, signing, upload,
  public Rekor entry, secret or configuration change is authorized by PR #7.
- **Residual:** OIDC permission is still job-wide, not step-wide;
  a compromised OS runner, checked-out workflow or hash-approved package
  could compromise the signer. GitHub branch/tag/workflow protection,
  bypass controls and a separately authorized external Ed25519 approver
  key remain mandatory before any live signer run.
- `TRUSTED_APPROVER_ED25519_PUBLIC_KEY_SHA256 = None` is unchanged.
  The lock update and PR tests are not a live private Sigstore proof.
