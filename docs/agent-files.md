# Agent files in Chat

Use the same messages on web and mobile. This feature is optional for a
self-hosted workspace. Ask the agent to check the saved file when you need
to verify a change.

| Send this message | What happens |
| --- | --- |
| Remember that I prefer metric units. | Hermes can add a preference to `memories/USER.md`. |
| Remember in your notes that our test command is make test. | Hermes can add a project fact to `memories/MEMORY.md`. |
| Replace my metric preference with imperial units. | Hermes can patch the matching entry. |
| Forget my preference about units. | Hermes can remove the entry. |
| Read your SOUL.md and tell me your current style. | The agent can check the actual file without opening it for edits. |
| Update your SOUL.md to define technical terms on first use. | The agent can read and append a sentence or replace one exact passage. |
| /soul undo | The agent can restore the previous identity revision if the saved file still matches the last change. |

The first memory save creates the file. Hermes owns entry boundaries,
capacity, disabled stores, write approvals and persistence. When enabled,
Hermes may also save useful facts during ordinary owner chats. Check
**About You** in the web app for saved entries. A pending approval
does not confirm a save. An active session may still have a cached memory
snapshot. Request a live read to verify what is on disk.

Hermes uses `SOUL.md` for the agent's behavior. Radhouse recognizes
`identity.md` in a request as another name for it. The display name,
portrait and introduction are separate settings. Each identity edit starts
with a direct request such as **Update your SOUL.md …** or **/soul …**.
Use **/soul read** to inspect it. Quote a precise change and keep unrelated
instructions out of that message. An edit permits the agent to choose the
wording. Review what changed. A model can make mistakes.

## Operator setup

Set `RADHOUSE_AGENT_FILES=1` on the web service and update the web, Hermes
and sidecar images and the matching plugin together. Compose defaults to
off. The web service needs the private setup socket. Live file reads and
identity editing also need the standard document callback. The versioned
sidecar, current tool catalog and saved owner turn determine availability.
An older deployment keeps the previous permissions. To revoke access,
stop active work, set the switch to `0` and recreate the web service.
Existing profile files remain in place.

- The native `memory` tool can add, patch and remove entries. This is an
  ongoing permission for owner chat. Do not put secrets in either store.
  Profile content can enter prompts sent to the selected model.
- `radhouse_profile` has three fixed targets. Reads are bounded and redacted.
  The authenticated callback checks the active run, scope and saved message.
  Only an explicit identity request at the beginning of that message grants
  a change to `SOUL.md`. Quoted material in a file or an earlier turn cannot
  open that permission. Neither tool grants shell or general filesystem access.
- The private setup host checks the current identity revision, rejects
  managed profiles, linked files and ambiguous patches, scans the proposed
  text, keeps one private copy in `.radhouse-soul.previous`, writes atomically
  and checks the result. It requests a Hermes prompt refresh for the next
  turn of the same session. A failed refresh is reported separately.
  The previous copy also contains private text. Protect it in backups.
- Project-level `AGENTS.md`, repositories and arbitrary paths are outside
  the profile. Skill installation continues through [review and save](chat-skills.md).
  The [capability audit](hermes-coverage.md) tracks broader workspace access.
