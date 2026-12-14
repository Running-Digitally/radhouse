# Hermes plugins in Radhouse

Open **Settings → Hermes plugin marketplace** to search the official,
verified and community plugins bundled in your image’s catalog. Search
runs locally. The optional source link opens the publisher’s repository.
The [Hermes catalog guide](https://hermesagent.com/docs/user-guide/features/plugin-catalog)
explains the review tiers.

**Only install code you trust with your Hermes account.** Plugins can run
Python inside Hermes, read its files, contact other services and change how
the agent works. Hooks can run independently of a chat tool call. Neither
catalog review nor the message picker sandboxes that code.

## Add a plugin from Settings

1. Review the repository at the listed commit. Check the declared tools,
   hooks, middleware and environment variables. Check the publisher’s
   account requirements and pricing. Some listings need additional system
   packages or external credentials.
2. Confirm trust in the reviewed revision and choose **Install**. Radhouse may ask
   you to authenticate again. Hermes checks compatibility, removals and
   the downloaded commit, then scans the plugin. The first installation
   can also download the managed Python runtime and dependencies.
3. Finish any active work. Choose **Enable** to activate the plugin.
   Enabling or disabling a plugin reloads the gateway. Wait for it to
   reconnect, then return to chat. If a reload is pending, choose
   **Apply changes** once current work has finished. The enabled badge reflects saved
   configuration. A plugin can still need its own account setup.
4. To offer a particular tool in chat, choose **Allow** for that tool.
   Open **Message options** and select it for the current message. The
   picker resets after sending. The assistant decides whether to call
   the selected tool. Installation alone grants no chat tools.
5. To revoke just one tool, choose **Remove** next to its name. To stop
   the plugin, choose **Disable**. This removes its web-managed
   tool permissions and keeps the installed files and credentials.
   Disconnect any external account using the plugin’s instructions.

The owner can approve up to eight tools. Radhouse checks the image catalog,
Hermes install record, enabled and disabled settings, and installed
`plugin.yaml`. The exact tool must appear in both the catalog and manifest.
These checks verify the recorded install identity. They cannot detect every
local file change after installation. Review changes before re-enabling.

The web installer accepts native standalone plugins. The one optional
model provider is the exact reviewed [GitHub Copilot Labs revision](https://github.com/NousResearch/hermes-labs-plugins/tree/f9fd3a3f3990369e7a8b01eccc7fd2eba9f10bc7/github-copilot).
It requires separate consent and can activate immediately. The installer
blocks other auto-loading providers, protected names, tool overrides,
`pre_tool_call` hooks, ambiguous installs and plugins that need additional
capability consent. Some incompatible manifests are detectable only after
downloading the source. Settings cannot force a replacement or accept an
arbitrary URL or path. Use [model connections](provider-setup.md) for
provider setup. Skills and desktop-only extensions have separate requirements.

## Let the agent save plugin preferences

An administrator can use these messages in web or mobile Chat. Replace
the example name and value with ones your installed plugin supports.

1. Send `/plugin example` to inspect available preference names, types and
   choices. This message can only read. Secrets and arbitrary saved strings
   are omitted.
2. Send `Configure plugin example to use metric units`. Start with
   **Configure plugin** and the exact catalog name. This authorizes the
   agent to choose and save preferences for that plugin during this turn.
   Keep unrelated work out of that message.
3. Check the save receipt. For plugins that read settings at startup,
   choose **Apply changes** in the marketplace. Enabling a plugin and
   granting it tools are separate actions.

For the reviewed Advanced Delegation version, try
`/plugin advanced-delegation`. Ask the agent to save a named route with
a short description, provider and model from the available catalog.
Then ask it to select the default route or the model map. This saves
preferences for delegation. It does not grant the delegation tool or start
workers. Profile routes, custom URLs and embedded keys need owner setup.

Set `RADHOUSE_AGENT_PLUGIN_SETTINGS=1` on the web service with plugin
management enabled, the private setup socket, the standard document
callback and updated plugin and sidecar. The switch defaults to off.
Stop active work before revoking access and recreating the web service.

- The admin owner's selection is bound to one saved message. The runtime
  checks catalog and installed revisions, the manifest, managed keys and
  the inspected revision before saving.
- Standard settings support non-secret booleans, bounded numbers, simple
  text and enumerated preferences. Hermes persists them under
  `plugins.entries.<installed-id>.settings`. The delegation adapter uses
  `delegation.backends.model_map`. The active profile survives restarts.
- Unrecognized versions, environment-only plugins, credentials, device
  pairing and general configuration files stay outside Chat. Never paste
  passwords or API keys into a message. A save confirms persistence.
  Reload and test the plugin before relying on its new behavior.

## Host controls

To disable web installation, activation and permission changes while
keeping catalog browsing, set `RADHOUSE_PLUGIN_MANAGEMENT=0` in the private
project `.env`. To enforce a fixed list of approved chat tools, set
`RADHOUSE_PLUGIN_GRANTS` to comma-separated values of the form
`name@full-commit:tool`. For example, after installing and enabling the
reviewed Spotify plugin listed below, you can permit Spotify search.

```dotenv
RADHOUSE_PLUGIN_GRANTS=spotify@f814c83d070944b376f16b20379867d64cef3d4b:spotify_search
```

A nonempty fixed list replaces web-managed approvals and locks the tool
permission editor. Malformed, duplicate, unmatched or stale entries hide
the entire selection. To revoke a fixed grant, remove it from the list.
Clearing the list restores saved web approvals when management is enabled.
To keep chat tools off, clear the list and disable web management.
Once active work finishes, apply environment changes with
`docker compose up -d hermes-v1 radhouse-web` and reload the workspace.

## Manage plugins from the Docker host

Run these commands from the Radhouse checkout with `hermes-v1` running.
They use the same Compose project and private `hermes_home` volume as
the gateway.

```sh
python3 scripts/marketplace.py search spotify
python3 scripts/marketplace.py inspect spotify
python3 scripts/marketplace.py list
```

The web preview abbreviates long descriptions. `inspect` shows the full
description, repository, subdirectory, platforms, version requirements,
known issues, declared integrations and full commit.

For example, the Hermes v1.0.0 image lists
[Spotify at this revision](https://github.com/NousResearch/hermes-official-plugins/tree/f814c83d070944b376f16b20379867d64cef3d4b/spotify).
Only run the following example if you reviewed this exact source and want
it installed. Use the SHA from your own image if it differs. Spotify
requires its own developer configuration and authorization.

```sh
PIN=f814c83d070944b376f16b20379867d64cef3d4b
python3 scripts/marketplace.py install spotify --sha "$PIN"
python3 scripts/marketplace.py enable spotify --sha "$PIN"
python3 scripts/marketplace.py list
```

Review any dependency or capability prompts in the terminal. If Hermes
advises restarting, finish current work and run
`docker compose restart hermes-v1`. To turn the plugin off from the host,
run `python3 scripts/marketplace.py disable spotify`. Remove any saved
approvals separately when managing plugins through the CLI.

New images bundle the official Google provider. It can load automatically.
A bundled provider without a marketplace install record cannot be toggled
by this helper. The host helper also excludes auto-loading model providers beyond Google and the reviewed Copilot pin. The [Hermes v1.0.0 catalog policy](https://github.com/NousResearch/hermes-agent/blob/v1.0.0/plugin-catalog/README.md)
describes review and removal. New listings arrive when you upgrade
the pinned Hermes image.
