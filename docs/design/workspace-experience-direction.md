# Workspace experience direction: from test harness to daily companion

**Proposed product and UI direction · 2 December 2026** *(revised 2 December 2026 after contract and test-coupling review; archived 14 December 2026)*. This document sets the three-phase experience direction for Radhouse across web and mobile. It is a **proposed design direction**—not deployment authorization or evidence of shipped behavior. Technical qualification, release gates and commercial decisions remain governed by the [roadmap](../../ROADMAP.md) and [ADR-0007](../decisions/0007-public-engineering-private-commercial-strategy.md).

> **Status note (14 December 2026):** Phase 1 shipped on `main` in PR #148 (`2026-12-03`). Under the `2026-12-09` Path A ("Hardened Hermes") direction, active native mobile companion development (`radhouse-mobile`) is frozen in favor of the responsive web workspace and installable PWA; the Phase 2–3 web workspace and standing-responsibility items remain relevant design reference.

## Core thesis

Radhouse already has substantial backend capability: a persistent personal
assistant session, large file uploads with selective reads, an authenticated
shared browser with owner-controlled Private mode, scheduled commitment review
with opt-in public research, and private mobile notifications. Yet the current
workspace still reads and behaves like an internal engineering test harness.

Fixing isolated accessibility or layout bugs is necessary but not sufficient.
People will only hand over recurring responsibilities to an always-on **Guardian
Angel** and **Cognition Amplifier** after Radhouse feels like a calm,
trustworthy place they want to open every day.

1. **Habit precedes delegation.** If finding yesterday's answer, reading its
   file, or switching cleanly between Chat and Browser feels effortless, people
   build the daily habit that makes standing responsibilities natural.
2. **Security-by-design is experienced as calm clarity and effortless control.**
   Trust comes from clear `Private` indicators, legible memory with simple
   correction, reversible preferences, and one-tap pause/undo—not walls of
   rate-limit prose, compliance disclaimers, and raw internal filenames.
3. **One coherent personal home.** Every surface plays a clear role instead of
   competing as eight peer engineering tabs:
   - **Chat** — the thinking desk (Cognition Amplifier)
   - **Responsibilities** — the watchtower (Guardian Angel)
   - **Library & Browser** — shared desk and shared hands (Continuity)
   - **About You & Assistant Profile** — shared memory and identity (Trust & Control)
   - **Settings, Terminal & Infrastructure** — operator tools tucked cleanly out
     of everyday sight
4. **Keep the editorial identity; remove the wireframe chrome.** Preserve
   Radhouse's warm Paper/Evening surfaces, Georgia serif headings, custom
   animated glyphs, and assistant character—while establishing clear button
   hierarchy, breathing room, and progressive disclosure.
5. **Cross-device parity on daily journeys.** Web and mobile should share the
   same mental model, destination hierarchy, and calm visual language.

## Structural gaps in the current experience

Grounded in the [2 December 2026 signed-in web audit](../research/2026-12-02-signed-in-web-usability-audit.md)
and inspection of the current web (`src/radhouse/chat/static/`) and mobile
(`radhouse-mobile`) codebases:

1. **The interface talks like a compliance spec.** Permanent reassurance
   slogans under Chat headers and composers, four paragraphs of scope and
   budget prose above the first commitment on Responsibilities, raw backend
   filenames in About You, unstyled recovery sentences on the idle Browser
   canvas, and transport-level jargon in model selection push engineering
   housekeeping in front of the user's work.
2. **Fractured information architecture and broken shells.** Eight peer links
   share the main web navigation (`Chat`, `Library`, `Browser`, `Terminal`,
   `About You`, `Responsibilities`, `Settings`, `Infrastructure`). Meanwhile,
   `responsibilities.html` sits outside the main workspace shell and Evening
   theme, `admin.html` omits `Responsibilities`, mobile buries `Responsibilities`
   under `Settings`, and mobile `Library` lists filenames without opening them.
3. **Chrome bloat and flat visual hierarchy.** Centered portrait stacks expand
   the web header (122 px on desktop, wrapping up to 145 px on narrow screens),
   paired with a Chat sub-toolbar and a tall boxed composer. Peer buttons wear
   uniform 1 px borders, Copy icons fade to ~1.54:1 contrast at rest in Evening
   mode, and commitment cards dump up to ~15 ungrouped elements with horizontal
   overflow at narrow widths.
4. **"One continuous conversation" lacks daily navigation.** Search checks only
   the 50 turns currently loaded in memory; routine browser handbacks inject
   owner-authored chat turns and trigger noisy replies; waiting on long
   replies offers little structured activity feedback; and there is no direct
   flow from a Chat exchange into Responsibilities.
5. **Disconnected feature silos.** Users cannot attach an existing Library file
   directly into a Chat draft, open files on mobile, or correct a mistaken
   memory note in About You without manually re-explaining it in Chat.

---

## Three-phase direction

### Phase 1 — Unified shell, visual hierarchy & calm Responsibilities

**Goal:** Make what already exists feel like one intentional, calm, finished
product. This is primarily frontend, shell, CSS, and copy work **plus two
minimal backend signals** (`needs_attention` in `followup.present()` within
`src/radhouse/chat/commitment_followup.py` and `features.responsibilities` in
the session payload from `src/radhouse/chat/app.py` / `commitment_routes.py`)
so the UI never guesses attention state or probes unmounted endpoints.

1. **Consolidate the shell and unify navigation**
   - **Move `/responsibilities` into the `index.html` SPA shell:** Refactor
     `responsibilities.js` into `window.RadhouseResponsibilities` inside the
     main workspace shell so Paper/Evening surfaces, accent tokens, navigation,
     and in-memory drafts survive navigation, and fix the broken
     `/?request=` source link to `/?message=` via in-memory `openMessage()`.
     Guard duplicate `@app.get("/responsibilities")` registration between
     `app.py` and `commitment_routes.py`.
   - **Keep `/settings` and `/infrastructure` on `admin.html`:** Retain
     server-side `management_session` gating at route entry on admin pages,
     while updating `admin.html` for navigation parity and `agent-portrait.js`
     inclusion. Register moved or new static assets in
     `scripts/release.py:static_route()`.
   - **Visible sidebar grouping and role safety:** Render visual group headings
     (**Workspace**: `Chat`, `Responsibilities`, `Library`, `Browser`;
     **Companion**: `Your Agent`, `About You`; **Tools**: `Terminal`,
     `Settings`, `Infrastructure`) inside `#management-nav` with all permitted
     links directly visible and keyboard-focusable (no collapsed nested
     dropdown traps). Preserve non-management `viewer` access to `Terminal`
     and `About You` (`data-management` strictly on `Settings` and
     `Infrastructure`), keep `/agent` and `/about-you` routes and accessible
     header `#logout` intact, and add missing `responsibilities` and `search`
     SVG paths to `RadhouseIcons` and `destinations` in `navigation.js`.
   - **Quiet attention indicator:** When `features.responsibilities` is enabled,
     fetch `/chat/responsibilities/commitments` at most once on workspace open
     and after `/responsibilities` mutations (no additional `setInterval`
     background poller).
2. **Reconcile compact header with assistant identity**
   - **Single-row `56–60 px` compact header across everyday workspace routes:**
     Render the compact inline portrait (`32 px` avatar + name) inside a
     `>= 44 px` `.rh-header-portrait` link to `/agent`, immediately followed by
     the separate inline `.rh-header-status` house SVG preserving runtime state
     motion and `aria-label`. Below `400 px`, hide `.rh-header-name` so the
     menu toggle, identity/status, and sign-out controls fit cleanly at
     `320 px`.
   - **Scope `--rh-portrait-size` (`48 / 80 / 128 px`):** Apply the size
     preference to the `/agent` preview stage and Chat `#empty` welcome state,
     updating [agent-identity.md](agent-identity.md) and its browser checks
     together.
3. **Establish UI hierarchy, clean Chat chrome & legible message actions**
   - **Three-tier action system:** Primary solid fill (at most one primary
     action per view or active card), Secondary subtle tinted surface, and
     Ghost/icon controls for utilities (`Refresh`, `Copy`, `Quote`, `Close`).
   - **Calm Chat & Composer:** Remove the permanent status slogan sub-toolbar
     (`.conversation-toolbar` status prose) and `.conversation-draft-hint`,
     while explicitly **preserving `#reply-status` (`aria-live="polite"`),
     `#long-text`, and `#browser-privacy-bar`**.
   - **Keyboard-safe search trigger:** Keep a compact top trigger
     (`aria-label="Find in conversation"`) that restores focus on `Escape`, and
     bind **`Cmd/Ctrl+K` only** (never intercept native browser `Cmd/Ctrl+F`).
   - **Compact Composer & honest model chip:** Keep `#inference-summary` in
     `#active-message-options` above the textarea—hidden when `Default` is
     selected and shown only on explicit model/thinking override—so the
     `320 px` button row remains uncrowded. Display honest `/chat/inference`
     model labels in Phase 1 and badge **`OpenAI · Cloud`** only when
     `provider === "custom:openai"` (never infer `Local` for arbitrary
     `custom:*` or default engines until verified backend locality metadata
     exists).
   - **Evening `Copy` contrast fix:** Remove `.assistant .copy-answer { opacity: .55 }`
     in `chat.css`, switch `.copy-answer` and `.quote-answer` to
     `color: var(--muted)` across both Paper and Evening themes, and align them
     in one shared action row (≥ 3:1 contrast at rest).
4. **Redesign Responsibilities while preserving all trust & consent contracts**
   - **Status strip & explicit consent boundary:** When `active === false`, keep
     full scope/exclusion copy and `Enable / Resume checks` **inline**—never
     inside a closed drawer ([proactive-assistance.md](../proactive-assistance.md)).
     When `active === true`, show a compact status strip with a direct one-tap
     **`Pause all checks`** button beside a `Scope & limits` disclosure. Always
     render non-healthy coverage/review states inline in the top status strip
     (`checked_at > 7200s` stale coverage, `budget_wait`,
     `worker_upgrade_required`, and `failed` / `interrupted` / `stale` /
     `revoked` / `review_evidence_too_large`).
   - **Three explicit bands:**
     - **Needs your attention** (`suggested`, legacy save-only `confirmed`
       without follow-up, `scope_changed`, and active/snoozed items with
       `needs_attention === true`): Omit section chrome when empty so active
       items remain high on screen. Keep `item.quote` and the one-line
       private-review / no-external-action note visible on unconfirmed
       `suggested` cards before confirmation.
     - **Watching quietly** (healthy active/snoozed items with
       `needs_attention === false`): Scannable compact rows expanding on click,
       with native `<details>` secondary action menus (`Snooze`, `Mark
       complete`, `Stop`).
     - **Completed & stopped** (collapsed archive at the bottom for
       `completed`, `stopped`, and `dismissed` items, auto-expanding when
       targeted by a `#commitment-<id>` hash).
   - **Public-web (Keenable) disclosures, disabled states & 320 px reflow:**
     Keep the Keenable outbound-search disclosure inline above/beside the
     question input before enabling; display a visible **`Public web
     (Keenable)`** badge and coverage caveat on enabled items even in
     collapsed summary; keep `Stop public research`, `Mark complete`,
     `Stop following up`, and `Not a commitment` enabled when `!active`; map
     explicit backend error codes (`followup_capacity_reached`,
     `followup_changed`, `responsibility_paused`,
     `invalid_public_research_question`, `assistant_maintenance`); and apply
     `overflow-wrap: anywhere` across cards, blockquotes, headings, and
     citation links for zero horizontal overflow down to `320 px`.

**Phase 1 exit check:** On desktop and `320–390 px` web views, a returning owner
stays inside one shell and theme with zero horizontal overflow, sees the first
actionable responsibility and its primary action above the fold (or truthful
inline consent/error status when paused or unhealthy), preserves `#reply-status`,
draft continuity, and `Cmd/Ctrl+K` search, and navigates Chat, Library, Browser,
and Responsibilities without reading internal housekeeping prose.

---

### Phase 2 — Fix broken daily journeys & close mobile parity gaps

**Goal:** Remove the everyday dead ends that prevent people from choosing
Radhouse as their daily thinking workspace across laptop and phone.

1. **Make "one continuous conversation" genuinely navigable**
   - **Full-history search inside the finder:** Search older server history
     directly from the Chat finder without scrolling to the top of the
     transcript; preserve the query, clearly distinguish loaded-window matches
     from full-history exhaustion, and add light structure (date dividers and
     quick filters such as `With files` or `Pinned`).
   - **Quiet browser handoffs:** Convert plain `Return control` into a compact
     inline activity entry instead of injecting a first-person user message that
     spawns unwanted assistant replies. Offer explicit `Resume task` (naming
     the waiting task) only when the user wants the assistant to continue.
     Clarify Browser navigation (`Show chat panel` vs `Return to conversation`)
     and auto-clear stale recovery banners once a new browser session opens or
     the user dismisses them.
   - **Transparent work-in-progress & verified model locality:** Surface calm,
     structured stage updates while the assistant is reading files, searching,
     or browsing, paired with a qualified Stop path as described in the
     [roadmap](../../ROADMAP.md). Introduce verified `Local vs Cloud` locality
     metadata and intent-oriented model labels (`radhouse.inference.v2` /
     native catalog update) once exported by the inference runtime.
2. **Make Library and About You genuinely actionable**
   - **Library:** Give every item a clear primary file action (`Open` /
     `Download` with generous touch target), keep `Open in Chat`, add
     **`Attach to Chat`** to reuse saved files in new messages, demote `Refresh`
     to a compact utility icon, and add `Clear filters` on empty search states.
   - **About You:** Replace raw backend filenames with plain human sections
     (`What your assistant knows about you` and `Working notes`) and add a
     one-click **`Correct in Chat`** (or delete/edit) flow that records changes
     only after memory persistence confirms them.
3. **Bring Mobile (`radhouse-mobile`) to daily-companion parity**
   - Verify and ship cold-launch automatic session restore (bypassing the extra
     manual Connect tap when a valid saved session exists).
   - Promote **`Responsibilities`** to the primary bottom tab bar alongside
     `Chat`, `Library`, and `Browser` (moving `Terminal` under `Settings / Tools`).
   - Make **Library files openable and searchable** on phone (starting with the
     authenticated file route if native previews follow later).
   - Align visual polish with Web: support Evening dark surface, human-readable
     model labels, and compact reply actions instead of stacked full-width
     buttons beneath every answer.

**Phase 2 exit check:** Pilot owners reliably complete the end-to-end daily
loop—finding an earlier answer from Chat or Library across web and phone,
opening and reusing its file, returning browser control without polluting Chat,
and checking/correcting a memory note or follow-up—and voluntarily return for
new tasks.

---

### Phase 3 — Activate the Guardian Angel & Cognition Amplifier loop

**Goal:** Once daily return and trust are effortless, connect Chat and
Responsibilities into a proactive loop where Radhouse quietly watches,
synthesizes changes into clear decisions, and remembers corrections.

1. **Earn delegation inside Chat**
   - When an exchange establishes a deadline, dependency, or open decision,
     offer a lightweight inline suggestion (`Want me to watch this?`) previewing
     the exact question/sources and one-tap `Start watching`.
   - Provide a direct **`Track this`** action on assistant answers so the owner
     can delegate follow-up from any useful turn.
2. **Quiet "Welcome back" orientation**
   - When the owner returns to Chat after an absence, surface a single
     dismissible orientation banner *only when something changed* (for example,
     one updated responsibility with a direct link to its card). Stay completely
     silent when nothing needs attention.
3. **Decision-ready Guardian Angel briefs & durable edits**
   - Lead alerts and Responsibility cards with the conflict or opportunity,
     placing dated external evidence alongside the owner's stated dependency,
     concrete options and tradeoffs, and a prepared local draft.
   - Adopt selective durability patterns from the
     [Nod assessment](../research/2026-12-02-nod-selective-adoption.md): keep
     reopenable prepared drafts and protect owner edits across subsequent
     assistant reviews, while keeping every external action strictly gated on
     explicit owner approval as detailed in
     [standing-responsibility-experience.md](standing-responsibility-experience.md).

**Phase 3 exit check:** Over a week of ordinary use on real personal
responsibilities, Radhouse catches consequential changes in time, surfaces
decision-ready briefs with zero unsolicited noise on quiet checks, and retains
owner corrections across web and mobile.

---

## Related documents

- [Radhouse roadmap](../../ROADMAP.md)
- [Signed-in web usability audit (2 December 2026)](../research/2026-12-02-signed-in-web-usability-audit.md)
- [Standing responsibility owner journey](standing-responsibility-experience.md)
- [Proactive assistance design](../proactive-assistance.md)
- [Agent identity mock and visual collections](agent-identity.md)
- [Nod selective adoption assessment](../research/2026-12-02-nod-selective-adoption.md)
