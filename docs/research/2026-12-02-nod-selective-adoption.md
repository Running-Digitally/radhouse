# What Radhouse should take from Nod

Assessment dated 2026-12-02. This memo ranks ideas for selective adoption from
Nod. The [engineering roadmap](../../ROADMAP.md#always-on-assistance-first-standing-responsibility)
places saved drafts inside the broader milestone of noticing consequential
changes and preparing decisions for the owner.

## Decision memo

Keep the Hermes runtime, the native app, Private and Observe browser controls,
and the bounded Responsibilities worker. Start with one short follow-up draft
that the owner can open in Responsibilities, edit on a phone and reopen exactly
as saved after the next worker review. The existing generic push can open the
item when an update qualifies for attention. Nod's most transferable ideas are saved
results, recovery messages grounded in receipts, immutable action proposals, and
fixtures that verify what an integration actually did. The first slice uses the
current Radhouse stores, runtime and dependencies.

Treat browser privacy as a separate qualification track. Preserve the existing
model exclusion and per-client display requirements, and use the shared browser
acceptance guide when qualifying the next browser or release candidate. Prototype
approval for external actions separately with a fake provider. Consider one real
adapter only when a repeated owner task warrants it and the provider has a
credible way to reconcile an uncertain result.
[Browser acceptance guide](2026-11-04-browser-reliability-lessons.md#repeatable-release-acceptance).

## Evidence boundary

| Project | Revision used in the original assessment |
| --- | --- |
| Nod | [`baaf0af`](https://github.com/n8n-io/nod/commit/baaf0af42fe2c821f7e0df30e913cf218e8bfdbf). The second pass checked the proactive save path, approvals, action card and adapter fixtures at this revision. It is 13 commits ahead of desktop v0.10.6 (`0c6e9b5`). The explanation for a scheduled run stopping partway landed after the release. [Release comparison](https://github.com/n8n-io/nod/compare/nod-v0.10.6...baaf0af42fe2c821f7e0df30e913cf218e8bfdbf). |
| Radhouse | [`46216ce`](https://github.com/Running-Digitally/radhouse/commit/46216ce1054c1cc5fe54305820d996b416c98a71). The second pass fetched the original review pin and checked its follow-up storage, publication, notification eligibility and authenticated item routes. |
| Radhouse Mobile | [`7b64f20`](https://github.com/Running-Digitally/radhouse-mobile/commit/7b64f20cae765baa2caf13969e5d63ea11710686). Connected chat, push routing and Responsibilities controls were cross-checked at this pin. |

The second pass ran nine existing backend cases at the research pin, covering
restart, lost acknowledgement, stale owner revisions, quiet preparation and
eligible notification occurrences. All nine passed. Both mobile commitment and
notification test files passed at the mobile pin (22 cases). These are synthetic
baseline results. Physical-device observations below come from dated pilot records.

## What the five workflows show

### Resume work after a restart

The active native path is `ChatService` and `HermesRunsClient`. Radhouse stores
the transcript, frozen request and dispatch receipt in its private chat store.
Hermes owns model context. A known run is polled under its existing identity.
An ambiguous admission can reuse that identity inside the runtime's advertised
retention window. An expired retry window requires recovery, and interrupted work
never silently starts a new run. The operator-controlled replacement record
covers intact storage on the same host. Host or disk loss needs its own recovery
qualification. The earlier task controller and durable-work design remain
separate from native chat.
[Chat source](../../src/radhouse/chat/service.py), [recovery cases](../../tests/test_minimal_chat.py),
[runtime contract](../runtime-contract.md), [replacement record](../design/controlled-worker-replacement.md).

Nod separates task, model session and execution turn and marks interrupted turns
on startup. The useful adoption is the owner's view of recovery. Derive saved,
running, interrupted, outcome unknown and ready-to-review states from durable
records. An unknown effect needs reconciliation before any retry. Task durability
and provider-side effect certainty require separate evidence.
[Nod thread source](https://github.com/n8n-io/nod/blob/baaf0af42fe2c821f7e0df30e913cf218e8bfdbf/src/server/thread.ts),
[Nod approvals](https://github.com/n8n-io/nod/blob/baaf0af42fe2c821f7e0df30e913cf218e8bfdbf/src/server/approvals.ts).

### Take private browser control and hand it back

Radhouse explicitly separates Private, Observe and agent control. Observation is
revocable, and handback requires a fresh observation under current authority.
Nod also supports live handoff. The inspected Nod paths establish a different
handoff and browsing contract, including a distinction between a live view and a
saved screenshot. Keep Radhouse's contract. The browser acceptance guide already
requires that a noncontrolling client see neither private pixels nor private page
metadata. The November 4 record reports that cross-client privacy passed on the
web/simulator presentation candidate. The open question concerns independent
confirmation at the stream-delivery layer. Treat that as browser qualification
before extending browser authority. The proposed text editor uses no browser
capability and can be evaluated independently. Nod's action-target-change tests are useful for a later approval
prototype.
[Radhouse browser contract](../selkies-browser.md),
[shared acceptance guide](2026-11-04-browser-reliability-lessons.md),
[Nod browser provider](https://github.com/n8n-io/nod/blob/baaf0af42fe2c821f7e0df30e913cf218e8bfdbf/src/providers/agent-browser/index.ts),
[Nod browser tests](https://github.com/n8n-io/nod/blob/baaf0af42fe2c821f7e0df30e913cf218e8bfdbf/tests/browser.test.ts).

### Review work away from the desk

Radhouse Mobile has authenticated chat and a push route that opens the current
commitment after a fresh read. On a capable server the native button explicitly
offers **Confirm and follow up** in one tap. Older clients can record confirmation
alone, and a saved-only commitment can be activated later. The active chat service treats runtime
approval requests as unexpected. Nod has a more complete saved-action path with
immutable arguments, execution checks and durable outcomes. Its inspected card
abbreviates long content and lacks inline editing, so the proposed Radhouse
prototype should expose the whole payload and issue a new version on edit. Add
explicit expiry and authority checks. Keep approval in the authenticated app.
Nod's Telegram and WhatsApp options provide separate messaging surfaces.
[Current chat service](../../src/radhouse/chat/service.py),
[Mobile push contract](https://github.com/Running-Digitally/radhouse-mobile/blob/7b64f20cae765baa2caf13969e5d63ea11710686/docs/push-delivery.md),
[Nod action card](https://github.com/n8n-io/nod/blob/baaf0af42fe2c821f7e0df30e913cf218e8bfdbf/src/web/components/action-card.tsx),
[Nod approvals](https://github.com/n8n-io/nod/blob/baaf0af42fe2c821f7e0df30e913cf218e8bfdbf/src/server/approvals.ts).

### Run a recurring assignment

Radhouse already uses an hourly Hermes wakeup and a tool-free review of explicit
sources. The follow-up path retains owner progress, revisions and preparation
text, and applies review and notice budgets, quiet hours and backoff. Nod goes
further in schedules and saved proactive results. Borrow the complete result,
source freshness and coverage presentation. Keep the first slice within the
authorized conversation and owner-written progress. A newer note that the
synthetic invoice was paid must supersede the stale draft and its queued hint.
[Follow-up implementation and rollout](../plans/2026-11-03-confirmed-commitment-followup.md),
[Nod schedules](https://github.com/n8n-io/nod/blob/baaf0af42fe2c821f7e0df30e913cf218e8bfdbf/src/server/schedules.ts),
[Nod proactivity](https://github.com/n8n-io/nod/blob/baaf0af42fe2c821f7e0df30e913cf218e8bfdbf/src/server/proactivity.ts).

The existing worker accepts up to 2,000 characters of follow-up preparation.
Each nonquiet result replaces `latest_note`. The phone already shows its full
selectable text and quote. **Save progress** records new evidence from the owner.
It does not edit the prepared text. The first follow-up update is saved quietly.
Later eligible events can notify, and the same commitment can have several
distinct notification occurrences.
[Worker validation and publication](../../src/radhouse/chat/commitment_followup.py),
[native follow-up component](https://github.com/Running-Digitally/radhouse-mobile/blob/7b64f20cae765baa2caf13969e5d63ea11710686/src/components/CommitmentFollowup.tsx),
[follow-up cases](../../tests/test_commitment_followup.py).

Nod saves a result at a stable prepared-work link and decides separately whether
to surface it. On conflict its save path updates the proposal for the same
owner and issue identity. A history of owner-edited draft versions is a Radhouse
design choice. In particular, Radhouse's worker can replace `latest_note` without
incrementing the commitment revision. A safe draft save therefore needs to
identify the exact draft version the owner opened.
[Nod save and delivery](https://github.com/n8n-io/nod/blob/baaf0af42fe2c821f7e0df30e913cf218e8bfdbf/src/server/proactivity.ts#L910-L979),
[Radhouse publication](../../src/radhouse/chat/commitment_followup.py).

### Qualify an integration

Radhouse pins the Hermes version, adapter overlays and capabilities. Borrow
Nod's transport and outcome fixtures for one existing seam first. A useful
fixture verifies the exact account and operation, denial after revocation,
schema drift, cancellation and a lost response, then inspects the target state.
MCP provides a wire format. Authority, credentials, allowed destinations and
retry behavior remain the adapter's responsibility. The original review found
hosted services in Nod's default connection path even with a self-hosted server.
Evaluate credential custody and retention for the actual service before adopting
any connector.
[Hermes integration](../integrations/hermes.md),
[Nod app test guide](https://github.com/n8n-io/nod/blob/baaf0af42fe2c821f7e0df30e913cf218e8bfdbf/docs/src/content/docs/contribute/apps/test.md),
[Nod self-hosting guide](https://nod.n8n.io/docs/deploy/self-host/),
[Nod privacy at the reviewed revision](https://github.com/n8n-io/nod/blob/baaf0af42fe2c821f7e0df30e913cf218e8bfdbf/docs/src/content/docs/trust/privacy.md).

## Proposed backlog and acceptance

The priorities below rank the ideas from Nod. The [product roadmap](../../ROADMAP.md#first-product-milestone)
puts everyday use of existing Chat and Library ahead of these additions.

| Priority | Decision | Acceptance |
| --- | --- | --- |
| Browser track | Preserve the existing Private/Observe contract | Apply the shared browser acceptance guide on browser changes and before extending authority. Record the exact builds and the layer observed. |
| P1 | Borrow a complete prepared result | Persist one complete draft for one authorized synthetic invoice follow-up. Bind the draft to the commitment, authorized source revision and preparation time. A restart around save or notification leaves one current result. Invalid output stays out of the ready state. |
| P1 | Borrow native review and truthful recovery | Open the current authenticated item through the established generic hint. Show full text, source freshness and current review status. Save a new owner-edited version and keep it after force quit. Reject concurrent stale edits. Copy is explicit. Delayed or duplicate notices, expired sessions and a newer paid note must produce safe behavior. |
| P1 | Verify the draft save at the authenticated API | A lost acknowledgement followed by a retry resolves to the same saved version. Worker refresh and concurrent owner edits preserve the owner's saved text. Exercise old-client reads, migration and recovery. |
| P2 | Prototype exact external-action approval | Show the complete payload. Bind the owner, proposal version, action, account, audience, payload digest, authority revision and expiry. Reject stale, changed or revoked approvals. Two concurrent accepts of one valid version produce one fake effect. Save the decision, dispatch identity and receipt. Preserve uncertainty across a crash until the fake provider can reconcile it. |
| Later | Qualify one standards-based adapter if a repeated task warrants it | Review the dependency, service terms, scope and provider receipts. Test exact payload/account, revocation, schema changes, cancellation and lost responses against a synthetic target. Inspect target state across two upgrade rehearsals. |

Use one synthetic invoice whose facts come from the owner. The worker prepares
the draft within its existing source and attention budgets. The draft becomes
ready in Responsibilities once it is durably committed. Test two paths. First,
open the quiet initial draft directly, save an edit, force-quit, and recover the
exact text after another scheduled review. Then use a later eligible event to
exercise notification navigation. If a newer owner note says the invoice was
paid, retire the reminder from current work, preserve prior owner edits as
history, and discard a queued reminder. The owner decides when to mark the
commitment complete.

The original ten-engineering-day estimate covers baseline and browser
qualification, the saved result and authenticated API, native review, push and
recovery checks, and migration and mobile release checks. Re-estimate after the
baseline. Compare a realistic draft inside the existing 2,000-character bound to
the native selectable-text workflow first. If owners can already finish the task
there and do not need to reopen edits, defer the editor. Size the approval
prototype and browser qualification separately from the editor.
Measure the same journey before and after. Count usable drafts ready without a
status request, time from tap to usable text, manual recovery steps, lost edits,
and duplicate drafts, notifications or effects independently. Use the existing
physical-device process to qualify foreground, background and cold-start tap
behavior. The earlier suggestion-push rollout recorded two-phone receipt and
opening, with cold-start acceptance outside that observation.
[Proactive rollout record](../plans/2026-11-02-native-proactive-assistance.md#private-pilot-rollout--3-november-2026).

## Dependency and upstream decisions

The original license review identified Nod as Apache-2.0, and the selected Pi,
pg-boss and MCP TypeScript SDK versions as MIT. Nod's runtime, database, queues
and patched dependencies impose their own upgrade costs. No direct Nod component
clears the adoption threshold for the first slice. Skip a fork, runtime or queue
migration, broad catalog and skill ingestion, and a new primary mobile messaging
channel. Before any code reuse, check the exact revision and its license, notices
and transitive dependencies. The reviewed mobile checkout has no root repository
license or package license declaration. Existing dependencies have their own
license terms.
[Nod repository license](https://github.com/n8n-io/nod/blob/main/LICENSE),
[Nod license at the reviewed revision](https://github.com/n8n-io/nod/blob/baaf0af42fe2c821f7e0df30e913cf218e8bfdbf/LICENSE),
[Nod lockfile](https://github.com/n8n-io/nod/blob/baaf0af42fe2c821f7e0df30e913cf218e8bfdbf/pnpm-lock.yaml),
[mobile package metadata](https://github.com/Running-Digitally/radhouse-mobile/blob/7b64f20cae765baa2caf13969e5d63ea11710686/package.json).

If upstream review proves useful, trial 15 minutes weekly and 45 minutes monthly.
Watch releases and relevant changes to recovery, approval, privacy, scheduling,
adapter contracts and dependency or data handling. Record the upstream revision,
owner problem, Radhouse seam, adopt/defer/skip decision, scope, cost, test and a
trigger for reconsideration. Surface applicable regressions, changed license or
data custody, and small changes that can remove recurring owner effort. Leave
unrelated channels, packaging and already-covered behavior alone. For a retained
component, keep compact compatibility cases for request identity, recovery,
authority, isolation, cancellation and old-client behavior. Revisit it if upkeep
outweighs measured value.
