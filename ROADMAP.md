# Radhouse roadmap

This is the public capability and engineering roadmap. Commercial hypotheses,
pricing, and packaging stay in the private venture record and reference this
backlog. See [ADR-0007](docs/decisions/0007-public-engineering-private-commercial-strategy.md).

## Current direction: Path A — Hardened Hermes

Radhouse delivers hardened security, an isolated Private-takeover browser, and
calm governance over **stock, unpatched Hermes Agent `v1.0.0`** (`0` lines of
core patches) with a self-hosted Docker Compose workflow.

### Completed engineering milestones

1. **Zero-patch Hermes `v1.0.0` unfork & `radhouse-sidecard`:**
   - Retired the legacy Hermes `v0.21.6` core patch stack, overlays, and
     schema-31 rollback shims; pinned stock `NousResearch/hermes-agent` `v1.0.0`
     in `runtime/hermes/source-lock.json` (`patches: []`).
   - Built standalone `radhouse-sidecard` (`runtime/hermes/sidecar.py`) hosting
     per-turn admission binding (`/v1/admissions/bind`), browser leases,
     encrypted Login Vault, owner terminal, About You read-only memory view,
     inference catalog bridging, and maintenance fencing behind Bearer HTTP +
     a `0600` Unix domain socket.
   - Upgraded `runtime/hermes/plugin/` to Hermes `v1.0.0` Manifest v2 / API v1
     with zero private Hermes imports, 16 forwarded tools, vault redaction
     patterns, and a fail-closed `pre_tool_call` admission gate.
   - Decoupled `runtime/hermes/commitment_worker.py` (tool-free HTTP
     `/v1/chat/completions` & `/v1/responses`) and
     `runtime/hermes/public_research.py` (global-IPv4-guarded keyless search)
     from internal Hermes Python modules.
   - Wired native Hermes `v1.0.0` SSE streaming (`GET /chat/messages/{request_id}/events`
     -> `/v1/runs/{run_id}/events`), trustworthy Stop
     (`POST /chat/messages/{request_id}/stop` -> `/v1/runs/{run_id}/stop`), and
     ephemeral `instructions` separation so user `input` stays clean in
     `SessionDB`.

2. **DW-3 retained browser profiles, security hardening & dual-mode containment:**
   - Implemented **DW-3 retained browser profiles** in `runtime/selkies/space_guest.py`
     with persistent `0700` `chrome-profile` storage, `flock` + SQLite epoch
     leases, crash-safe stale Chromium lock cleanup, quiesced cache-pruned
     checkpoints (`current`/`previous` SHA-256 manifests integrated with
     `scripts/recovery_set.py`), and explicit **Reset browser data**
     (`POST /chat/browser/reset`) with native `<dialog>` confirmation that
     preserves the encrypted Login Vault.
   - Hardened browser security: disabled Chromium's built-in plaintext password
     store via managed policy (`runtime/selkies/radhouse-chromium-policy.json`),
     seeded `0600` preferences, and launch flags; suppressed Private-mode
     `previous_page` / URL / title leaks and scrubbed unshared tabs on handback.
   - Delivered **dual-mode containment**: multi-arch (`amd64`/`arm64`) zero-KVM
     `container-browser-v1` (with ADR-0005 `radhouse-browser-egress` public-web
     filtering and full DW-2 Library transfers) alongside optional KVM-backed
     `space-browser-v1` microVMs. Recorded Selkies `MPL-2.0` attribution in
     `runtime/selkies/SELKIES-LICENSE.txt`.

3. **Self-hosted stack, SQLite auth & legacy retirement:**
   - Removed retired legacy platform code (`src/radhouse/{domain,application,api,channels,storage}/`,
     Buzz integration, `web/`, PostgreSQL / `psycopg` / `coincurve`
     dependencies, and legacy deployment scripts).
   - Replaced PostgreSQL auth with drop-in `0600` SQLite `LocalAuthService`
     (`auth.sqlite3`, Argon2id + Fernet-encrypted TOTP + CSRF/Origin checks)
     and added the `python -m radhouse.chat init-owner` / `serve` CLI.
   - Shipped multi-arch `docker-compose.yml`, `Dockerfile`, `Dockerfile.hermes`,
     `.env.example`, and `./scripts/quickstart.sh`, plus an installable W3C PWA
     (`manifest.webmanifest`) and parameterized FCM `app_id`.

4. **Earlier foundations carried forward:**
   - [Durable assistant workspaces (DW-0..DW-2)](docs/design/durable-assistant-workspaces.md)
     and [development roadmap](docs/plans/2026-10-21-durable-workspace-roadmap.md):
     durable chat/Library storage, [browser/Library transfers (DW-2)](docs/design/browser-library-transfers.md),
     [controlled worker replacement](docs/design/controlled-worker-replacement.md),
     [SPACE browser pilot](docs/design/space-browser-pilot.md), and
     [browser address & ordered follow-ups](docs/design/browser-followups.md).
   - [Proactive assistance](docs/proactive-assistance.md) & standing
     responsibilities ([initial implementation](docs/plans/2026-11-02-native-proactive-assistance.md)
     and [ongoing follow-up extension](docs/plans/2026-11-03-confirmed-commitment-followup.md)):
     opt-in commitment suggestions, quiet hours, snooze/completion, and
     selective push notifications.

## Implemented locally and awaiting release qualification

- A fresh Compose workspace enrolls an owner and authenticator in the browser.
  [Model connections](docs/provider-setup.md) handle ChatGPT, Google AI Ultra,
  Grok, Nous, optional Copilot and provider API keys from Settings.
- The [Hermes plugin marketplace](docs/marketplace.md) supports local catalog
  search, reviewed in-app installations, activation, revocation and a per-message tool picker.
- Chat renders live reply deltas, exposes Stop during generation and falls
  back to polling when a stream is unavailable.
- The sidecar now packages its browser client. ARM64 containers passed a
  local open, private takeover, reset and reopen test.

## Active & upcoming engineering backlog

### Hermes feature parity

Apply the [parity principle](PRINCIPLES.md) to new work and Hermes upgrades.
Use the [capability audit](docs/hermes-coverage.md) to identify missing steps.
Prioritize regressions and tasks the agent offers but cannot finish. Record
each exception, its impact and the test that would close it in
[#156](https://github.com/Running-Digitally/radhouse/issues/156).

1. Use native memory, support explicit identity edits and undo, and accurately
   advertise usable tools. Give blocked requests an actionable next step.
2. Restore to-do tracking, recall, clarification, skill lifecycle and project
   files with reversible edits.
3. Qualify search, execution, media, scheduling, delegation and external
   connections against the same workspace and recovery expectations.

### Near-term hardening & self-hosted ergonomics

- **Live `v1.0.0` end-to-end Docker Compose qualification:** Record live
  multi-arch Docker Compose qualification transcripts against upstream
  `NousResearch/hermes-agent` `v1.0.0` (streaming tokens, Stop cancellation,
  Private-takeover browser session, DW-3 profile persistence across container
  restart, and explicit browser reset).
- **Provider and plugin qualification** covers real account approvals,
  renewal and revocation, model availability, and a reviewed external tool
  call with an explicit grant. Confirm the Google pilot terms at release.
- **Existing Hermes host attachment helper:** Provide a documented, one-command
  bootstrap script (`radhouse-sidecard` + plugin install) for users attaching
  Radhouse to an existing bare-metal or VM Hermes `v1.0.0` installation.
- **Release SBOM & container provenance:** Emit reproducible CycloneDX/SPDX
  SBOMs and image digests alongside `scripts/release_candidate.py` packets.

### Durable workspaces (DW-4 through DW-7)

Reference: [SPACE research](docs/research/space-and-durable-agent-workspaces.md)
and [DW-0..DW-7 roadmap](docs/plans/2026-10-21-durable-workspace-roadmap.md).

- **DW-4 / DW-5 (Replaceable compute & off-host recovery):** Off-host recovery
  custody for `recovery_set.py` bundles (chat + Library + DW-3 browser profile
  checkpoints + native Hermes state), replacement-host boot, and disposable
  task/shell computers separated from the credentialed browser.
- **DW-6 (Expanded standing responsibilities):** Broader authorized sources,
  prepared review artifacts, and adjustable attention/quiet-hours policy while
  preserving explicit owner confirmation before action.
- **DW-7 (Bounded helper workflows & optional profile import):** Explicit,
  auditable helper delegation and optional browser profile import without
  widening ambient tool permissions.

### Deferred workspace capabilities

- Scanned-document OCR and qualified audio transcription deployment profiles.
- Editable infrastructure administration settings beyond model connections.
- Standalone native mobile companion updates (currently frozen in the separate
  `radhouse-mobile` prototype repository in favor of the installable web PWA).
