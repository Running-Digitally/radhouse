# [Radhouse](https://radhouse.runningdigitally.com/)

Hardened security, an isolated Private-takeover browser, and calm governance
over stock, unpatched [Hermes Agent `v1.0.0`](https://github.com/NousResearch/hermes-agent).

Run Radhouse on your own laptop, homelab or VPS with Docker Compose.
Connect an eligible ChatGPT plan or use your own provider key. The stack
uses SQLite and runs without KVM in container mode.

Feature design, technical research, security posture, and the engineering
roadmap live in this public repository; commercial strategy stays separate.
See [ADR-0007](docs/decisions/0007-public-engineering-private-commercial-strategy.md),
[SECURITY.md](SECURITY.md), [PRINCIPLES.md](PRINCIPLES.md), and
[runtime ownership](docs/runtime-ownership.md).

## Quickstart

Start the included `docker-compose.yml` in a Compose manager that can build
from this checkout. Docker Compose v2 supports `linux/amd64` and `linux/arm64`.
The first build downloads and compiles dependencies. If you prefer a shell,
the equivalent start command is `docker compose up -d --build`.

Open [Radhouse on this computer](http://127.0.0.1:8090). For a new installation,
Radhouse generates its internal secrets in private volumes. No provider key,
owner password or authenticator enrollment is needed in advance.

1. Choose an owner name and a password of at least 14 characters.
2. Scan the locally generated QR code with your authenticator and confirm
   the six-digit code. Save the password and authenticator securely.
3. Pick a subscription, enter an API key or connect a local model server. You can skip this step and
   return to **Settings → Model connections** later.

Finish local enrollment on a trusted computer before exposing a proxy.
The default loopback installation lets the first local visitor claim the
workspace. For remote first-run setup, configure a private random
`RADHOUSE_SETUP_CODE` of at least 24 characters and an HTTPS
`RADHOUSE_ORIGIN` in the deployment manager. Preserve the original Host
header through the proxy. Remove the setup code after enrollment.

Existing installations keep their owner account and sign-in. Preserve all
volumes and the existing private environment when rebuilding. The optional
`scripts/quickstart.sh` supports explicit CLI provisioning for operators
who already use that workflow. The [web app](src/radhouse/chat/static/manifest.webmanifest)
is installable on desktop and mobile.

If you rotate internal service tokens, rerun `radhouse-init` with the new
values, then restart Radhouse web, Hermes and the sidecar. Restart the
isolated browser as well if its service token changed.

### Choose where your messages go

Sign in as the Radhouse owner and open **Settings → Model connections**.
**Sign in with ChatGPT** uses the Codex allowance on an eligible plan.
Approve the one-time code on OpenAI's site. For separate API billing,
enter an OpenAI, Gemini, Anthropic or OpenRouter key. One deployment shares
a Hermes profile and default model. Keep provider secrets out of chat.

To use your own inference server, select **Local server**, enter its LAN
address and port, then choose **Find models → Set as default**. See the
[local server guide](docs/provider-setup.md#use-a-local-model-server) for
Ollama, LM Studio and compatible servers.

The [provider guide](docs/provider-setup.md) covers account access,
revocation and browser sign-in for Google AI Ultra, Grok, Nous and optional
GitHub Copilot. Copilot requires the separate in-app review and installation
of an unsupported Hermes Labs provider. Google's temporary Ultra pilot has privacy and eligibility
restrictions. Read those before connecting.

### Extend Hermes

Browse **Settings → Model connections → Hermes plugin marketplace**.
The [marketplace guide](docs/marketplace.md) explains how to inspect a
listing, install and enable a reviewed revision, and allow a tool
for one message from the UI. Plugins run inside Hermes with access to its files and
credentials. Only install code you trust.

### What `./scripts/quickstart.sh` and `docker-compose.yml` run

| Service | Network boundary | Responsibility |
| --- | --- | --- |
| `radhouse-init` | No network | Creates or reuses the private browser, Hermes and sidecar tokens in persistent volumes, then exits. |
| `radhouse-web` | `radhouse-edge` (loopback `127.0.0.1:8090`) + `radhouse-internal` | Authenticated web/PWA workspace (`radhouse.chat`), `0600` SQLite `LocalAuthService` (Argon2id + Fernet-encrypted TOTP + CSRF/Origin checks), durable transcript & Library uploads, native SSE streaming + Stop. |
| `hermes-v1` | `radhouse-internal` + `radhouse-egress` | **Stock, unpatched `NousResearch/hermes-agent` `v1.0.0`** (`Dockerfile.hermes`, `0` core patches), built-in `browser` toolset disabled, `fallback_providers: []`, loading Radhouse's Manifest v2 plugin (`runtime/hermes/plugin/`). |
| `radhouse-sidecar` | `radhouse-internal` + `radhouse-browser-net` (`internal: true`) | `radhouse-sidecard` (`runtime/hermes/sidecar.py`): Bearer-authenticated control plane + `0600` Unix domain socket (`RADHOUSE_SIDECAR_PLUGIN_SOCKET`) enforcing fail-closed per-turn tool admission (`pre_tool_call`), browser leases, encrypted login vault, About You read-only memory view, owner terminal, and maintenance fencing. |
| `radhouse-browser` | `radhouse-browser-net` (`internal: true`, `shm_size: 2gb`) | Isolated Chromium (`container-browser-v1`, `runtime/selkies/space_guest.py`) with managed password-manager-disabled policy (`runtime/selkies/radhouse-chromium-policy.json`), DW-3 retained profiles, and explicit **Reset browser data**. No direct internet route. |
| `radhouse-browser-egress` | `radhouse-browser-net` + `radhouse-egress` | ADR-0005 DNS-pinned public-web-only HTTP/CONNECT proxy (`runtime/selkies/public_proxy.py`); blocks RFC1918/loopback/metadata/non-global targets. |

## Architecture highlights

### Unforked stock Hermes `v1.0.0` + `radhouse-sidecard`

- **Zero core patches:** All legacy Hermes `v0.21.6` core patches, overlays,
  and schema-31 rollback shims are retired. `runtime/hermes/source-lock.json`
  pins stock `NousResearch/hermes-agent` `v1.0.0` (`patches: []`).
- **Manifest v2 / API v1 plugin (`runtime/hermes/plugin/`):** Pure-stdlib
  plugin with zero private Hermes imports. Registers Radhouse's 16 scoped tools
  (`browser_*`, `document_search`, `document_read`, `file_share`,
  `browser_upload`, `browser_login_list`, `browser_login_fill`, `radhouse_source`,
  `radhouse_profile`, `radhouse_plugin_settings`), vault
  redaction patterns, and a fail-closed `pre_tool_call` hook checked against
  `radhouse-sidecard` over a `0600` Unix domain socket.
- **Native SSE streaming & trustworthy Stop:** `GET /chat/messages/{request_id}/events`
  streams incremental deltas and lifecycle events from Hermes `v1.0.0`
  `GET /v1/runs/{run_id}/events` (with `Last-Event-ID` resume), and
  `POST /chat/messages/{request_id}/stop` cancels active runs via
  `POST /v1/runs/{run_id}/stop` while preserving partial output and advancing
  queued follow-ups cleanly. Chat shows the agent's public updates and
  reply as it arrives. Tool activity uses short labels that omit arguments
  and results. If the stream breaks or replay is incomplete, Chat checks
  for the saved answer before adding it to history.
- **Clean session transcripts:** Per-turn prompt scaffolding (browser handoff
  notes, document instructions, terminal excerpts, responsibility context) is
  dispatched in Hermes `instructions` (`ephemeral_system_prompt`), keeping user
  `input` clean in `SessionDB`.
- **[Agent files in Chat](docs/agent-files.md)** allow the agent to remember preferences
  and facts with native Hermes memory, read its saved profile and edit its
  identity on request. Enable with `RADHOUSE_AGENT_FILES=1` on the web service.
- **Reusable skills in Chat.** Ask the agent to draft a skill. Choose **Review skill**
  on the completed reply, check the instructions and choose **Save skill**.
  Find saved skills in **Message options → Skills**. See [skills and source access](docs/chat-skills.md)
  for manual entry, regular messages and operator controls.
- **Decoupled proactive worker & public research:** `runtime/hermes/commitment_worker.py`
  runs bounded, tool-free JSON review over standard HTTP
  (`POST /v1/chat/completions` or `POST /v1/responses` with `tools: []` and no
  fallback providers), and `runtime/hermes/public_research.py` performs
  global-IPv4-guarded keyless search validated against
  `radhouse.chat.research_contract`.

### Dual-mode browser containment & DW-3 retained profiles

- **Tier 1 (`container-browser-v1`, default):** Multi-arch (`amd64`/`arm64`)
  isolated Chromium container on an `internal: true` Docker network whose only
  outbound path is `radhouse-browser-egress`. Supports full DW-2 Library
  uploads/downloads, Private human takeover, and encrypted Vault fill without
  requiring KVM.
- **Tier 2 (`space-browser-v1`, optional):** Hardware-isolated SPACE microVM
  backend over the same closed `space_protocol.py` contract when running on
  KVM-capable Linux hosts. See [current browser guide](docs/selkies-browser.md)
  and [SPACE browser pilot](docs/design/space-browser-pilot.md).
- **DW-3 retained browser profiles & explicit reset:** Browser cookies and site
  state persist under `<state>/profiles/<profile_id>/chrome-profile` (`0700`,
  `flock` + SQLite `profile_leases` epoch), separate from ephemeral launch
  scratch. Crash recovery cleans only stale Chromium lock files after confirming
  zero live Chrome processes. Quiesced `checkpoint` prunes transient caches,
  retains `current`/`previous` SHA-256 archives, and integrates with
  `scripts/recovery_set.py` (`browser_profile` role). **Reset browser data**
  (`POST /chat/browser/reset`) cleanly wipes cookies, storage, and local
  browsing history while leaving the encrypted Login Vault intact.
- **Browser security hardening:**
  - Managed Chromium policy (`runtime/selkies/radhouse-chromium-policy.json`,
    installed `0444`) plus `0600` `Default/Preferences` seeding and launch flags
    disable Chromium's built-in plaintext password store and autofill.
  - Private-mode human takeover suppresses URL/title metadata and scrubs
    `previous_page` and unshared background tabs on handback so Private pages
    never leak into agent context.
- **Third-party provenance:** Upstream Selkies (`MPL-2.0`) attribution is
  recorded in [`runtime/selkies/SELKIES-LICENSE.txt`](runtime/selkies/SELKIES-LICENSE.txt)
  and [`runtime/selkies/source-lock.json`](runtime/selkies/source-lock.json);
  upstream Hermes Agent `v1.0.0` provenance is pinned in
  [`runtime/hermes/source-lock.json`](runtime/hermes/source-lock.json).

### Sign in with a passkey

Sign in with your existing owner account, then open **Settings → Sign-in →
Add a passkey** on your usual HTTPS hostname. Next time, choose **Sign in
with a passkey**. A verified passkey completes the Radhouse sign-in without
typing a password or code. Keep your password and authenticator as a backup.
An upstream access gateway still has its own sign-in.

- Passkeys use the exact configured site origin. A different host or port
  needs its own enrollment. Direct IP addresses still support password login.
- Use **Remove** next to a passkey in Settings to stop using it for future
  logins. Remove its copy in the device's password manager separately.
  Reprovisioning the owner invalidates the account's passkeys and sessions.
- **Saving skills** defaults to saving after review. For shared devices,
  enable **Require verification after 10 minutes**. This account preference
  also applies to the [mobile app](https://github.com/Running-Digitally/radhouse-app).
- The private authentication database adds tables on first use for WebAuthn
  public keys, short-lived challenges, the skill preference and per-session
  mobile verification keys. Back it up before an upgrade. No biometric data
  or private signing key is sent to Radhouse.

### Self-hosted SQLite auth & lean workspace

- **Zero PostgreSQL / zero C-extension toolchain:** Legacy Buzz integration,
  PostgreSQL auth/migrations, fleet/work engine, and `web/` are removed.
  `LocalAuthService` (`src/radhouse/auth/local.py`) uses one private `0600`
  SQLite file (`auth.sqlite3`) with `BEGIN IMMEDIATE` transactions, Argon2id
  password hashes, Fernet-encrypted TOTP secrets with replay protection,
  `SameSite=Strict` HttpOnly cookies, CSRF headers, Origin checks, and
  brute-force throttling.
- **Workspace capabilities:** Persistent conversation & Library file uploads
  (streamed originals, selective searchable PDF and DOCX/XLSX/PPTX reading with
  citations, `file_share` downloads), **Browser** (Open/Takeover/Private vs
  Observe/Return/Reset + local Login Vault), **Responsibilities** (opt-in
  standing commitments & follow-ups with quiet hours and pause), **About You**
  (read-only `USER.md` & `MEMORY.md` viewer), **Terminal** (independent owner
  shell with scrubbed optional context capture), **Your Agent** (character
  themes & Warm Paper / Evening appearance), owner **Settings** and a
  read-only **Infrastructure** page. See [OpenAI setup](docs/openai-models.md) for
  explicit model/thinking catalog controls and [agent identity](docs/design/agent-identity.md)
  for workspace theme assets.

## Run directly without Docker (local Python 3.12–3.14)

Bootstrap an owner account and `0600` config file using the built-in CLI:

```sh
uv sync --group dev
uv run python -m radhouse.chat init-owner \
  --state-dir ./state \
  --origin http://127.0.0.1:8090 \
  --hermes-endpoint http://127.0.0.1:8642 \
  --sidecar-endpoint http://127.0.0.1:8643

# Start radhouse-sidecard (with RADHOUSE_SIDECAR_TOKEN matching state/chat.json):
RADHOUSE_SIDECAR_HOST=127.0.0.1 \
RADHOUSE_SIDECAR_PORT=8643 \
RADHOUSE_SIDECAR_TOKEN="<sidecar_bearer>" \
RADHOUSE_SIDECAR_PLUGIN_SOCKET=/tmp/radhouse-plugin.sock \
RADHOUSE_SIDECAR_STATE_DIR=./state/sidecar \
  uv run python runtime/hermes/sidecar.py

# Start the web workspace:
uv run python -m radhouse.chat serve --config ./state/chat.json --host 127.0.0.1 --port 8090
```

Configuration (`state/chat.json`, mode `0600`) accepts:
- Required: `auth_db_path`, `auth_encryption_key`, `origin`, `owner_id`,
  `hermes_endpoint`, `hermes_bearer`, `transcript_path`.
- Optional: `sidecar_endpoint`, `sidecar_bearer`, `additional_origins`,
  `secure_cookie`, `document_access_enabled`, `browser_enabled`,
  `browser_streaming_enabled`, `transcription_endpoint`,
  `transcription_bearer`, `push`.

Set `RADHOUSE_ALLOW_INTERNAL_HTTP=1` only when `radhouse-web` communicates with
`hermes-v1` and `radhouse-sidecar` over a private `internal: true` container
network (as configured in `docker-compose.yml`).

Run one web worker per SQLite transcript file. Back up `state/auth.sqlite3`,
`state/chat.sqlite3`, `state/chat.sqlite3.files/`, and browser profile
checkpoints together using `scripts/recovery_set.py`.

## Verify locally

All tests run offline with zero PostgreSQL and zero external provider calls:

```sh
# Full Python test suite (Python 3.12–3.14, SQLite auth, sidecar, browser DW-3, Hermes v1.0)
uv run pytest -q

# Include the memory parser, model serializer and PTY checks with a clean
# Hermes v1.0.0 checkout. Export RADHOUSE_TEST_HERMES_SOURCE with its absolute path.
PYTHONPATH="${RADHOUSE_TEST_HERMES_SOURCE:?Set the path to the pinned checkout}" \
  HERMES_HOME="$(mktemp -d)" uv run pytest -q

# JavaScript unit tests
node --test tests/chat-client.test.mjs tests/chat-format.test.mjs tests/browser-address.test.mjs site/test/analytics.test.mjs

# Browser & public-site Playwright walkthroughs (after `npm ci`)
node tests/minimal-chat-browser.mjs
node tests/browser-reset-browser.mjs
node tests/workspace-browser.mjs
node tests/navigation-browser.mjs
node tests/responsibilities-browser.mjs
node tests/connections-browser.mjs
node tests/live-reply-browser.mjs
node site/test/site-walkthrough.mjs
node site/test/echo-walkthrough.mjs

# Offline Docker checks using previously built local images
sh tests/connections-smoke.sh "$WEB_IMAGE" "$HERMES_IMAGE"
sh tests/subscription-smoke.sh "$HERMES_IMAGE"
sh tests/sidecar-browser-smoke.sh "$SIDECAR_IMAGE" "$BROWSER_IMAGE"

# Fresh Compose and Playwright walkthrough. Image builds need network access.
# The test gateway runs on an internal network with simulated OAuth responses.
docker build --target radhouse-app -t radhouse-onboard-web:local .
docker build --target radhouse-sidecar -t radhouse-onboard-side:local .
docker build -f Dockerfile.hermes -t radhouse-onboard-hermes:local .
sh tests/marketplace-fixture.sh radhouse-onboard-hermes:local radhouse-onboard-fixture:local
uv run python tests/onboarding-e2e.py

# Privacy & Docker Compose gates
python3 scripts/public_privacy.py --source .
docker compose config --quiet
```

For static release qualification packets and local code-quality scans, see
[the release workflow](docs/deployment/repeatable-releases.md),
[local SonarQube launcher](docs/sonarqube.md), and the
[public site guide](site/README.md).
