# Bounded Codex capabilities for Radhouse

## Engineering boundaries and checks

Radhouse owns its public site, private application contracts, and product design,
tests, and release evidence. Under ADR-0085, link changes to shared hosts, routes,
database roles, runners, inference, backup, or security custody to the owning
infrastructure record. Preserve owner authority, scoped grants, and private-data
boundaries. Use synthetic evidence in public development and follow
[ADR-0007](decisions/0007-public-engineering-private-commercial-strategy.md)
for documentation placement.

- **Offline** — run `git diff --check` and the nearest local tests. Use the
  [site checks](../site/README.md) for public changes and the
  [application checks](../README.md#verify-locally) for private application changes.
- **Online** — confirm the exact PR's checks. Public-site promotion follows
  [the site hosting contract](../site/HOSTING.md). Private application releases
  follow [the repeatable release workflow](deployment/repeatable-releases.md).
  Each action requires current authorization for its specific target and revision.

## SonarQube scan on request

Owner: Satish. Authorized destination: `https://sonarqube.satishsurath.com`.
Authorized project: `Running-Digitally_radhouse`.
Payload: this repository's committed remote `main` source plus measured Python
and JavaScript coverage from the owned synthetic local PostgreSQL/browser fixture.
The owner explicitly approved the destination and payload on 7 October 2026
and asked for reusable repository capabilities after automatic review required
an extra approval despite the existing scan request.

A future explicit request to scan/rescan invokes this known bounded capability.
It does not start a scheduler or permit analysis when the owner has not requested
it. Use the reviewed local [launcher and runbook](sonarqube.md). The launcher
requires a clean temporary clone of remote main and refuses source movement,
failed/skipped tests, incomplete cleanup and report-digest mismatch. It strips
the analysis token from test and dependency environments and uses HTTPS for
submission. The token remains in macOS Keychain (`radhouse-sonarqube`, account
`local-analysis`) or the documented environment input.

The scan excludes live chats, deployed configuration, credentials, unrelated
local files and other private owner data. Different destinations/projects,
feature-branch analysis, arbitrary uploads, rule/profile/gate changes or issue
suppression require separate authority. Merge and server deployment remain
separate actions with their existing review and recovery requirements.

For an explicitly authorized merge/rescan effort, follow the Community Build
sequence recorded in the local `AGENTS.md`: merge a reviewed bounded change, analyze
exact remote main, and use a new follow-up branch/PR for relevant findings.
The owner authorized this sequence for the 15 October runtime-scope and bounded
stabilization effort. A scan-only request does not authorize unrelated merges.

## Codex configuration and limits

The owner-local, gitignored `AGENTS.md` exposes the capability to agents. The project-local
`.codex/config.toml` adds the same exact scope through `auto_review.extra_policy`
for the automatic approval reviewer. It changes no approval mode, sandbox,
network permission or global settings. Codex loads project-local configuration
only for trusted projects; Radhouse is trusted on the owner's current laptop.
New sessions load the configuration; the active chat is already authorized by
its explicit owner response.

[OpenAI's configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference)
documents project configuration and `auto_review.extra_policy`; managed
`guardian_extra_policy` takes precedence. This records the authorization clearly
and reduces repeated ambiguity; it cannot guarantee that a managed reviewer
will accept every future action. A network allowlist grants technical reachability
and does not establish payload authorization. If automatic review rejects an
otherwise matching scan, surface its stated reason and stop that upload rather
than changing modes or bypassing it.

## Historical baseline: 8 October 2026

Merged source `bfb66f309cfb9e7bc4b872c7c7b68acbc7866342` was scanned on
8 October 2026 at 02:29 UTC. The processed dashboard shows 81.3% new-code coverage
(required 80%), 81.4% overall coverage, zero new security/reliability issues and
six new maintainability issues in verification/parser tests. The quality gate
fails only on the six new issues. Existing contextual security flags remain open.
This is historical evidence, not the current quality state.

## Review baseline: 15 October 2026

The 14:32:23 UTC analysis of `c67faa907fad844e9b3bf0d57e9b9efb3ee08e7c`
contained 620 open overall issues, including 542 in the configured new-code
period; coverage was 75.8% overall and 69.2% new code. This scope omitted
`runtime/`. The [stabilization plan](plans/2026-10-15-boundary-stabilization.md)
records the full-scope review and subsequent expanded-baseline checkpoint.
Do not reuse the historical six-issue claim as current evidence.

## Expanded runtime baseline: 15 October 2026

Analysis `d23b48b7-a307-4e74-b9da-549c0410bdcb` processed at 17:39:00 UTC
for merged main `3eb4ec2effc2a32f61c3e0a47bc0e13c0276e9aa`. It includes owned
runtime source: 749 overall issues, 650 new-code issues, 71.7% overall coverage,
66.3% new-code coverage, zero reported hotspots and zero accepted issues.
The gate fails on new issues and coverage; duplication passes. Full qualification
recorded 1,745 tests with no failures, errors or skips and complete cleanup.

The normal launcher now prepares the exact pinned public Hermes source and
an empty synthetic profile for native integration checks. This fixes missing
test prerequisites; it does not analyze general upstream source or access a
live installation. A nonzero gate exit leaves the local receipt's import flag
unconfirmed, while processed server measures verify imported runtime coverage.
The [plan](plans/2026-10-15-boundary-stabilization.md) records evidence and the
bounded follow-up sequence. None of this asserts that remediation is complete.
