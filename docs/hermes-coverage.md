# Hermes capability audit for web and mobile

[Backlog #156](https://github.com/Running-Digitally/radhouse/issues/156)
tracks this comparison. The reference is the [pinned Hermes v1.0.0 source](../runtime/hermes/source-lock.json),
the [upstream tool definitions](https://github.com/NousResearch/hermes-agent/blob/2e0157dd930767521e3f9ed1a7f61a7b59a0576d/tools/toolsets.py)
and the [feature guide](https://github.com/NousResearch/hermes-agent/tree/2e0157dd930767521e3f9ed1a7f61a7b59a0576d/website/docs/user-guide/features).
The client comparison uses Radhouse web and [mobile build 18](https://github.com/Running-Digitally/radhouse-app/tree/49d442881452a9d01e96f2e4f0226eb6bdda8893).
This is source and policy coverage. Provider availability, real account
access and optional hardware still require separate qualification.

## How to review a change

Apply the [parity principle](../PRINCIPLES.md) when changing a client, a
permission, an integration or the pinned Hermes version.

1. **Name the task.** Try it in stock Hermes with the same profile, model,
   provider and plugins. Identify any prerequisite the owner still needs.
2. **Try both clients.** Check what the agent offers, what the owner can
   authorize and what actually runs. Verify progress, the result and any
   saved state after reconnecting from the other client. Check recovery
   after failure and confirm that revoking access stops further use.
3. **Account for differences.** For each Radhouse restriction, describe the
   specific risk or constraint and demonstrate the equivalent workflow.
   If either client falls short, record the affected step, user impact,
   priority, next action and a test for closing the gap in
   [#156](https://github.com/Running-Digitally/radhouse/issues/156).
   Revisit it when the constraint or upstream support changes.

For example, a skill download proves export. To verify installation, review
and save the skill on one client, reconnect on the other and run it in the
same workspace. If the save fails, show what remains a draft and how to retry.

## Finding

Hermes declares 41 core tool names. Its API bundle includes 24 of them.
At the baseline, Radhouse passes through **zero** of those 24 by their native
names on an ordinary owner turn. Radhouse supplies its own browser, Library,
source and file-sharing tools. Some tasks work via a different route, some
require the owner to do the work and others are impossible from chat.
With [agent files](agent-files.md) enabled, one native name, `memory`, can
pass through. `radhouse_profile` adds live reads and identity editing.
Counting tool names alone overstates the gap for browsing and understates
the friction of a manual substitute for an agent action.

The highest-impact issue is the disconnect between the provider-visible
tool list and the turn policy. Hermes advertises many tools. The web
[dispatcher](../src/radhouse/chat/service.py) selects a smaller set, the
[sidecar](../runtime/hermes/sidecar.py) binds it and the
[plugin](../runtime/hermes/plugin/__init__.py) rejects calls after selection.
[Turn instructions](../src/radhouse/chat/workspace.py) help models choose,
but cannot remove an unusable schema or create an absent tool. A generic
denial can look like the model failed. Check these four steps separately
for each journey.

## API bundle

P0 restores continuity and honest capability discovery. P1 restores
common agent work. P2 covers more specialized or higher impact actions.
Each row describes the remaining test to pass in web and mobile Chat.
The first column enumerates the entire upstream API bundle.

| Tool names | Current path and gap | Priority and acceptance |
| --- | --- | --- |
| `memory` | Optional native add, patch and removal. Live profile reads, identity edits and one identity undo. Web About You can inspect notes. A continuing session can have stale context. | P0. Show which item changed, support memory undo, verify next-turn recall and revocation from a second device. |
| `todo_list` | No native agent plan in Chat. Standing responsibilities serve a different purpose. | P0. Ask for three steps, see updates in one plan, reconnect and resume with completed steps intact. |
| `session_search` | User-facing Find searches messages. The agent cannot search prior sessions on request. | P0. Recall a past decision with a link to its source. Exclude other owners, deleted sessions and private material. |
| `skills_list`, `skill_view`, `skill_manage` | Chat lists a bounded Radhouse subset, accepts explicit skill selection and saves reviewed single-file drafts. Native discovery, edits, related files, imports, curation and removal are missing. | P0. Find an eligible installed skill, read a reference, review one update, apply it on the other client and undo it. Honor upstream staged approvals. |
| `read_file`, `search_files`, `write_file`, `patch` | Library grants cover selected files. Text sharing creates new artifacts. The bundled source reader has a fixed file list. No agent working tree. | P1. Bind one owner-selected project. Search, preview, patch, show the diff, undo and reopen. Test links, concurrent changes, secrets and revoked roots. |
| `web_search`, `web_extract` | Isolated navigation and bounded background research exist. Chat lacks native ranked results and article extraction. | P1. Ask a sourced question and compare two pages. Verify attribution, provider readiness, private-network boundaries and a useful fallback. |
| `browser_exec`, `browser_cdp`, `browser_dialog`, `browser_vault` | The stock browser set is disabled in the image. Radhouse provides isolated navigation, snapshots, interactions, transfers, local logins and private takeover. Advanced scripting, tabs, protocol actions and dialogs lack equivalent coverage. | P1. Complete a multi-tab task with a dialog, login handoff and download. Keep private pages and credentials private. Match outcomes without exporting unrestricted browser control. |
| `terminal`, `process_manage`, `execute_code` | Owner Terminal and selected excerpts work. The agent cannot execute a test or monitor it. | P1. Run a test inside disposable project compute, watch progress, cancel, inspect artifacts and verify cleanup. Keep the owner's shell and credentials separate. |
| `vision_analyze`, `image_generate` | Inline images can reach a capable chat model. Separate vision and generation tools are excluded. | P1. Analyze a selected attachment, create an image with a configured provider, and reopen the artifact in Library. Offer a provider choice when unavailable. |
| `cronjob_manage` | Responsibilities, check-ins and push cover selected reminders. No general scheduled job lifecycle in Chat. | P1. Review a schedule with time zone, run once, inspect delivery history, pause and remove it. Recheck permissions at execution. |
| `delegate_task` | One active conversation with queued messages. No child workspaces or visible child results. | P2. Delegate a bounded job, show progress, cancel from either client and aggregate the result. A child cannot expand its parent's permissions. See [#40](https://github.com/Running-Digitally/radhouse/issues/40). |
| `manage_connections` | Web Settings manages specific providers and plugins. Chat cannot discover connector actions or guide account authorization. Mobile uses the configured workspace. | P2. Name available accounts safely, finish consent outside the prompt, use one scoped action and revoke it. |

## Outside the stock API bundle

The other 17 core names are excluded by Hermes itself. They should not be
counted as simple allowlist fixes.

| Upstream names | Current gap and acceptance |
| --- | --- |
| `clarify` | P0. Give the agent an answerable question and resume the same turn with the selected option or text. Handle cancellation and stale prompts. |
| `text_to_speech`, `computer_use` | P2. Offer read-aloud for selected answers. Qualify desktop actions only on an explicitly attached task computer. Preserve a visible stop control. |
| `kanban_show`, `kanban_list`, `kanban_comment`, `kanban_heartbeat`, `kanban_attachments` | P2. Introduce project-scoped work views, activity and authorized artifact reads when a dispatcher is present. |
| `kanban_create`, `kanban_link`, `kanban_attach`, `kanban_attach_url`, `kanban_complete`, `kanban_block`, `kanban_unblock`, `kanban_request_review`, `kanban_request_changes` | P2. Prove handoff, review and idempotent state transitions with dispatcher identities and scoped artifacts. |

## Wider product surface

These groups cover the upstream feature guide, configuration and client
surfaces beyond individual tools. Optional plugins can change a particular
installation. A catalog entry alone is insufficient evidence of parity.

| Area | Existing experience and work to schedule |
| --- | --- |
| Discovery, tool search, tool gateway | P0. Intersect effective schemas with current permissions before inference. Show exactly what can be enabled, by whom and why. Exercise a disabled plugin and a mid-queue revocation. |
| Session lifecycle, context references, personality, imports and recovery | P0. Preserve history, streaming, Stop and reconnect. Add new, switch, branch, compact, import, export and checkpoint recovery. Check identity refresh, project guidance and profile separation. |
| Plugins, built-in providers, hooks, marketplace and MCP | P1. Web can manage a curated catalog and select an approved tool. Add health checks, signed version visibility, usable MCP discovery, consent and revocation. Cover provider-specific integrations such as music and X search separately. |
| Models, local endpoints, pools, routing, fallback, subscription proxy and Codex runtime | P1. Model choice and connection settings exist. Resolve model-specific tool, context and media support. Surface failures before dispatch and get consent for provider or cost changes. Silent fallback is disabled. |
| Memory providers, Honcho, curation, skills and project context | P1. Identify the active store, support export, inspect independent profile and workspace context, and disclose when an external service will receive data. Check disabled stores and reviewed skill provenance. |
| Worktrees, LSP, execution on a computer, ACP and batch processing | P1. Connect project roots and repository identity first. Then qualify diagnostics, isolated edits, job limits, completion receipts and compatible development clients. |
| Document extraction, context files and deliverables | P1. Expand the existing parser and text downloads to rich artifacts, referenced sections and durable project files. Include preview, versioning and source attribution. |
| Voice mode, wake word, image, optional video and language packs | P2. Qualify capture, transcription and playback per client. Require visible recording consent. Check accessibility, localization and media retention. |
| Goals, loops, heartbeat, mixtures of agents and workers | P2. Link standing responsibilities to progress, resource limits and explicit termination. Distinguish model wait, tool progress and completed work. Verify a stopped task cannot restart itself. |
| CLI, desktop, dashboard extensions, bot screen, themes, skins and pets | P2. Keep the owner terminal and existing identity controls. Prioritize actionable progress, approvals and project panes. Treat platform decoration as optional, with no dependency on native window controls. |
| Messaging, bots, group chat, webhooks, API clients and gateway delivery | P2. Existing owner Chat and notifications do not imply a connected external channel. Map senders, reply destinations, credentials, accounts and private sessions. Validate inbound-only operation before any opt-in delivery. |
| Profiles, managed scope, remote configuration, authentication and backup | P2. Show active profile, storage boundaries and runtime version. Qualify isolated multi-profile attachment, credential rotation, transfer and restoration without copying login state between owners or servers. |

## How to repeat the audit

1. Check out the exact upstream revision in the source lock. Run
   `RADHOUSE_TEST_HERMES_SOURCE=/path/to/hermes uv run pytest -q tests/test_hermes_coverage.py`.
   The test compares the two tables against the stock definitions and checks
   for new guide topics or named toolsets. It never loads plugins or contacts a provider.
2. Compare enabled tool names from the runtime catalog with the saved turn
   and sidecar contract. Test with and without profile access, browser handoff,
   a plugin selection, an older sidecar and an unavailable provider.
3. For each proposed promotion, exercise the same goal on web and mobile,
   check the saved effect after reconnect, and test denial, cancellation
   and recovery. Record what remains a manual workaround.
