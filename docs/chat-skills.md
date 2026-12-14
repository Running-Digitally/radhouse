# Skills and source access in Chat

## Save a skill

In the self-hosted web app, ask your agent to create a reusable skill. For
example, “Draft a skill for comparing two quotes, including fees and sources.”

1. Choose **Review skill** on the finished reply. Check the name, purpose and
   instructions. Remove confidential information and any actions you did
   not request.
2. Choose **Save skill**. Wait for
   **Skill saved**. A download or a message from the agent is only a draft.
3. Choose **Use in chat**. Add the details of your task and send it. For
   later tasks, open **Message options → Skills**, or start a message with
   `/skill trip-brief` followed by the task. This works from a mobile
   client that sends plain chat messages to the updated server.

If you already have a Markdown bundle, choose **Message options → Skills →
New skill**. Enter a lowercase name with digits or hyphens, a purpose of up
to 60 characters, and the instructions. Include necessary reference material
inline. This flow creates one Markdown document of up to 24 KiB including
metadata. It does not install scripts, support files or archives. To revise a
skill, save a new name. An identical retry can confirm a previous save.

## What the agent can see

Radhouse supplies the current turn's tool names and the product repository in
ephemeral instructions. A release revision comes only from a validated web
release receipt. The agent can see up to 32 saved Radhouse skill names. A
`/skill` request loads the exact saved text for that turn. The skill travels
to the selected model as context. The skill cannot grant tools.

On an eligible tool-enabled turn, `radhouse_source` lists a fixed selection
of packaged Radhouse files and reads bounded excerpts by file and line. Use
it to check how Chat, skill saving and tool admission work. The excerpts
reflect the sidecar image. The live web revision can differ. The tool cannot
browse Git history, list the owner's other repositories, inspect arbitrary
paths, use GitHub credentials, or modify code.

## Operator controls

Rebuild the web, Hermes and sidecar images together and update the matching
Radhouse plugin. The web service still has no mount of Hermes home.

- Skill creation uses the private setup socket, an authenticated owner with
  admin access and same-origin CSRF protection. By default, an active owner
  session is enough for this reviewed Markdown save. In **Settings → Sign-in →
  Saving skills**, choose **Require verification after 10 minutes** to ask for
  another check when the previous confirmation is older than ten minutes.
  Choose **Save after review** to return to the default. The preference applies
  across sessions on both web and mobile. Changing it requires recent account
  verification. Connection and tool permission checks remain in force.
  `RADHOUSE_PLUGIN_MANAGEMENT=0` disables creation and chat skill selection.
  An absent setup service leaves ordinary Chat available.
- The setup host scans the document, calls the pinned Hermes manager with
  the create action and verifies the catalog, resolved file and content in
  the active profile's `skills/radhouse` category. Custom creation directories,
  name conflicts, staged writes and an unconfirmed read-back cannot produce
  a successful receipt. Existing native approval requirements still apply.
- Compose enables the source guide by default. Set `RADHOUSE_SOURCE_GUIDE=0`
  before using a private fork if your changes to the [listed files](../runtime/hermes/source_guide.py)
  must stay out of model context. The sidecar and plugin must both advertise
  support. Tool-free turns remain tool-free.
