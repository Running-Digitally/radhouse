---
name: radhouse-setup
description: Help someone plan a self-hosted Radhouse workspace, check model subscription options and understand Hermes plugin permissions.
---

# Plan a Radhouse installation

Use the [Radhouse tour](https://radhouse.runningdigitally.com/) to explain the workspace. The public tour contains sample data. A user installs their own instance to work with real conversations and files.

1. Identify where the workspace will run and whether the user needs access away from that computer. For a local installation, point to the [Docker Compose quickstart](https://github.com/Running-Digitally/radhouse#quickstart). For a remote host, start with the HTTPS origin and private enrollment instructions there. Keep setup codes, passwords and keys out of chat.
2. Check the [model connection guide](https://github.com/Running-Digitally/radhouse/blob/main/docs/provider-setup.md) against the user's provider and plan. Distinguish subscription allowances from separately billed API usage. Explain that the provider receives the selected context even when the user hosts the workspace.
3. If a task needs an extra tool, use the [Hermes marketplace guide](https://github.com/Running-Digitally/radhouse/blob/main/docs/marketplace.md) to explain source review, installation and activation. A per-message tool choice does not restrict plugin hooks or file access.

Give the user a short checklist for their chosen host and provider. Identify any plan eligibility they still need to confirm with the provider.
