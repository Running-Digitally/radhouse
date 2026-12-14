# Connect a model account to Radhouse

Sign in to Radhouse with your owner account, then open **Settings → Model connections**.
This chooses which provider Hermes uses for inference. The workspace keeps its
own password and second factor. One Compose deployment has one Hermes profile
and one shared default model.

## Choose a connection

| Connection | What pays for requests | How to connect |
| --- | --- | --- |
| ChatGPT | An eligible plan's Codex allowance | Select **Subscription → ChatGPT** in Settings and approve the device code on OpenAI's site. |
| OpenAI API | Your API account | Select **API key → OpenAI** and enter a provider key. |
| Google AI Ultra | A temporary allowance shared across eligible coding agents | Read the [pilot terms](#google-ai-ultra-pilot). Select **Google AI Ultra** and approve on Google's site. |
| Gemini API | Your Google API project | Select **API key → Gemini** and enter an AI Studio key. |
| Anthropic or OpenRouter | The selected API account | Select its API key option. |
| Nous Portal | Your [Nous subscription](https://hermesagent.com/docs/integrations/nous-portal) | Select **Nous Portal** and approve the device on the portal. |
| Grok | [SuperGrok or linked X Premium+](https://hermesagent.com/docs/guides/xai-grok-oauth) with xAI OAuth access | Select **Subscription → Grok** and approve on xAI's site. Some accounts can sign in but lack model access. |
| GitHub Copilot | Your eligible GitHub account | Choose **Review GitHub Copilot plugin** and approve installation of the optional [Hermes Labs provider](https://github.com/NousResearch/hermes-labs-plugins/tree/f9fd3a3f3990369e7a8b01eccc7fd2eba9f10bc7/github-copilot) first. Select **GitHub Copilot** and approve on GitHub. This is an unsupported community plugin. |

For ChatGPT, follow [OpenAI's device login instructions](https://learn.chatgpt.com/docs/auth#preferred-device-code-authentication-beta)
if the code is refused. Your workspace administrator may need to enable device
login. Approve only a code you requested. OpenAI API usage is billed separately.
See the [Hermes provider guide](https://hermesagent.com/docs/integrations/providers)
for account-specific requirements and available models.

For Copilot, select **GitHub Copilot → Review GitHub Copilot plugin**.
The pinned provider loads immediately upon installation. Review the [catalog disclosure](https://github.com/NousResearch/hermes-agent/blob/2e0157dd930767521e3f9ed1a7f61a7b59a0576d/plugin-catalog/github-copilot.yaml)
and your organization's policy before installing `github-copilot`. The plugin
uses the Copilot editor OAuth application. It can access prompts and stores
credentials in the Hermes profile. Leave it disabled if you do not trust it.

Use HTTPS or loopback access. Credentials go to the Hermes process on your
server. Anyone with access to the Hermes profile or code running inside that
process may have access to provider credentials. Do not paste credentials,
approval codes or callback URLs into chat.

Model setup requires a recent owner sign-in. If prompted, confirm your
identity with your Radhouse password and authenticator code when enabled.
Refreshing Settings in the same session resumes a pending
approval. You can cancel it before approval. If you already approved a
connection, use the [credential controls](#manage-saved-credentials) below.

With Compose, the web app talks to a helper inside the Hermes container
over a private Unix socket. Both images need to be up to date. The web app
has no Docker socket or mount of the Hermes profile. The helper runs a
fixed set of Hermes commands, including provider setup and catalog operations.
During subscription sign-in it only forwards a provider link and, when
applicable, the device code. The Hermes process handles the token exchange
and storage. Radhouse does not read your browser profile or import an existing
desktop sign-in.

## Use a local model server

1. Load a chat model on a server you trust. Ollama normally uses port 11434.
   In LM Studio, start the local server, typically on port 1234. Compatible
   servers must support OpenAI-style model listing and chat completions.
2. In **Settings → Model connections → Local server**, enter the address
   as seen from Hermes. For example, use `192.168.1.20:11434` or
   `http://192.168.1.20:1234/v1`. Docker Desktop can use
   `host.docker.internal:11434` for a server on its host. When connecting
   from a phone, use the model server's address on the Radhouse network.
3. If required, open **Server authentication**. Prefer HTTPS for API keys.
   HTTP exposes prompts and credentials to observers on the network.
4. Select **Find models**. This reads `/v1/models` without sending chat
   history or changing the default. Pick a chat model and choose **Set as
   default**. Hermes checks the list again and saves the route on the server.
5. Send a short message to check inference. A successful list request alone
   cannot confirm chat or tool support. Message options can override the
   default for an individual request. Other integrations and tools can
   still use external services.

Select a saved server to refresh its list or pick another model. A saved key
is reused only for that server. The model menu uses a short local identifier
shown next to each saved server in Settings. Changing the default preserves
the other saved local servers. No automatic fallback to cloud is configured.

Some local routers list chat models alongside image generators or decision
services. Radhouse skips routes marked as incompatible with chat completions.
For mixed catalogs, Hermes uses the saved chat list so refreshing the message
picker keeps those services out. To update that list, use **Find models** on
the saved server and confirm the default again.

If discovery fails, check the server's listening address, firewall and port
from the network running Hermes. Allow access only from intended clients.
Use an RFC 1918 IPv4 address or Docker's host alias, port 1024–65535 or
HTTPS on 443, and a trusted certificate for HTTPS. Loopback addresses point
inside the container. Redirects, public endpoints and arbitrary paths are
rejected during discovery. The list shows up to 512 supported model IDs per
endpoint. The UI connects an existing server. It does not download weights.

## Connect from the Docker host

Run **one** command from the directory containing the Compose project, with
the current `hermes-v1` service running. The CLI accepts account names and
optional model IDs. Hermes receives keys at its own masked prompt.

```sh
python3 scripts/providers.py connect chatgpt
python3 scripts/providers.py connect google-ultra
python3 scripts/providers.py connect openai
python3 scripts/providers.py connect gemini
python3 scripts/providers.py connect anthropic
python3 scripts/providers.py connect openrouter
python3 scripts/providers.py connect nous
python3 scripts/providers.py connect grok
python3 scripts/providers.py connect copilot
```

ChatGPT starts with [Hermes's default Codex model](https://github.com/NousResearch/hermes-agent/blob/v1.0.0/hermes_cli/codex_models.py).
Use `--model MODEL_ID` after `connect chatgpt` to choose a different model
available to your plan. The command asks for confirmation and runs `hermes auth add` inside the
container. Only successful enrollment updates the default in Hermes's
`config.yaml`. If saving the default fails after enrollment, the credential
may still be in Hermes's pool. Check the pool before repeating sign-in.

The CLI and Settings report the **configured default**. They do not spend
quota to verify model access. Check the selection with
`python3 scripts/providers.py status --json`. For an automatic or unknown
provider, the result contains nulls. After active work finishes, reload a
gateway still using an old selection with `docker compose restart hermes-v1`.
Then refresh the model list and send a short, non-sensitive message to test
the chosen account. Check for a conversation-specific model override first.

## Google AI Ultra pilot

[Google lists Hermes Agent](https://aistudio.google.com/docs/google-ai-plan-in-other-apps)
as an eligible coding agent through **January 9, 2027**. As of December 11,
2026 the pilot accepts an individual Ultra subscriber or paying family plan
manager using a personal Google account. Pro, Plus, shared family members and
business or education accounts are excluded. Check Google's current terms
before using the pilot. Approval applies to Hermes through its official
provider. Radhouse does not register as an additional Google OAuth client.

**Data handling matters.** Google says pilot traffic follows its
[Unpaid Services terms](https://aistudio.google.com/docs/terms#unpaid-services).
Prompts, context, tool calls and responses may be logged and reviewed by people.
Keep sensitive work out of this mode. Consider a billing-enabled Gemini API
project under the applicable paid services terms.

1. Choose **Google AI Ultra** in Settings. Alternatively, run
   `python3 scripts/providers.py connect google-ultra` on the Docker host.
2. Open the link from the [official Google provider](https://github.com/NousResearch/hermes-official-plugins/tree/436d7be866a2fafa046a1c14e97ac1474bb7f767/google)
   in your browser. Confirm the address is on `accounts.google.com`, check
   the account and approve the request.
3. Google redirects to `http://127.0.0.1:<port>/oauth2callback`. A connection
   error is expected when the listener is inside Docker. Copy the entire
   address, including everything after the question mark, and paste it into
   **Return URL from Google** in the same Settings session, then select
   **Finish Google sign-in**. For terminal setup, paste only into the
   terminal where you started sign-in. This address carries a
   one-time grant. Keep it private and start over if the session expires.
4. Renew access in the same Hermes installation after seven days. The grant is
   device-bound. Copying a saved credential to another machine will not work.

The Docker image checks the [Hermes v1.0.0 Google catalog entry](https://github.com/NousResearch/hermes-agent/blob/2e0157dd930767521e3f9ed1a7f61a7b59a0576d/plugin-catalog/google.yaml)
and bundles its unmodified provider and license. The first eligible start seeds
the provider under `$HERMES_HOME/plugins/google`. Existing installations,
disabled plugins and prior removal markers are preserved. The image bundle
is separate from user-installed marketplace packages. Use stock Hermes
`plugins disable google` or `plugins enable google` in the container to
manage it. Hermes's package manager may require a download on first use.

For revocation, run `docker compose exec hermes-v1 hermes auth disconnect google-ai-ultra`
or use [Google Account connections](https://myaccount.google.com/connections).
See the [Hermes Gemini guide](https://hermesagent.com/docs/guides/google-gemini)
for more on plans, limits and remote sign-in.

## Manage saved credentials

Hermes stores its account state in the persistent `hermes_home` volume.
The setup helper sets a single default and clears cross-provider fallbacks.
Hermes can still rotate credentials within a provider's pool. Repeating a
login can add an extra entry. Review the provider's pool privately on the
host with `docker compose exec hermes-v1 hermes auth list openai-codex`.
Remove a specific entry by its displayed identifier with
`docker compose exec hermes-v1 hermes auth remove openai-codex ID`.
Replace `openai-codex` with the configured provider slug for other pools.
Revoke unwanted API keys with their issuer and remove any original Compose
environment credentials separately.

For a custom endpoint, inline credential, or manually configured provider
route, use the native `docker compose exec hermes-v1 hermes model` workflow.
Guided setup stops when it detects conflicting routes. A custom Codex
`auth.codex_login_flow: browser` also requires native setup or a switch to
the default `device_code` flow.
