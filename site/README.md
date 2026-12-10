# Radhouse public site

The source for https://radhouse.runningdigitally.com/, built around a
**Truth + Meaning** narrative arc: leading with why a persistent personal
assistant deserves a private home of its own (*"A home for your assistant.
Always there. Still yours."*) and backing that promise with verifiable
engineering boundaries around stock, unpatched Hermes Agent v1.0. Its frozen
deployable file list and SHA-256 checksums live in `release-manifest.json`.
Local preview verification runs before any Cloudflare rollout is authorized.

## Structure

- **Act 1 — Header & Hero (`#top`):** Brand wordmark (`radhouse-logo.svg`),
  single-tree responsive primary navigation (inline on desktop, compact
  top-layer popover sheet on mobile), human-first headline and actions, and the
  warm interactive **One conversation, over time** sun/moon/notebook stage
  (`#conversation-example` in `journey.js`: `Talk`, `Reply`, `Away`, `Return`)
  with keyboard navigation, polite ARIA live announcements, and a `<noscript>`
  fallback.
- **Act 2 — The Why (`#why`):** Names the 2026 shift toward always-on personal
  agents (Grok Bot, Meta's Muse, OpenAI's Dots) and frames the ownership seam—
  whose house the assistant lives in—paired with three human promises (*A place
  of your own*, *The right to close the door*, *Calm by default*).
- **Act 3 — Proof You Can Touch (`#browser`, `#workspace`, `#characters`,
  `#governance`):**
  - **Private Takeover Browser Simulator (`#browser`):** Zero-network, CSP-safe
    responsive HTML+CSS state machine (`browser-demo.js`) using container
    queries (side-by-side on desktop, legible full-width stack with a
    single-row scrollable step strip and compact 2×2 telemetry on mobile)
    walking through `Agent browsing` → `Take control privately` → `Fill from
    Vault` (`0` secret bytes in model context) → `Let agent observe` → `Return
    to agent`, paired with a `<noscript>` `<details>` walkthrough.
  - **Calm Workspace & Familiar Face (`#workspace`, `#characters`):** Live
    interactive **Warm Paper ↔ Evening + 4-accent (`Fern`, `Clay`, `Tide`,
    `Plum`)** workspace studio, transparent *About You* / live streaming &
    trustworthy Stop / installable web app highlights, the 3D Blender **Echo**
    continuous shuffled video centerpiece (`echo.js`), and the native
    `<dialog id="character-gallery">` modal (`gallery.js`).
  - **Calm Governance (`#governance`):** Interactive Standing Responsibility
    specimen (`Confirm`, `Snooze`, `Pause responsibility`, `Reset`) showing
    explicit read scope, honest coverage caveats, and quiet-hours discipline.
- **Act 4 — The Engineering Truth (`#boundaries`):** Interactive 4-tab
  **Containment Boundary Diagram** (`#boundary-diagram` in `journey.js`:
  `Boundary`, `Private Takeover`, `Public-Only Egress`, `Calm Governance`),
  rendered as a container-query responsive HTML+CSS architecture diagram
  (vertical isolation wall on desktop, legible horizontal divider stack on
  mobile), paired with the Hermes v1.0 external-boundary note and four
  architectural proof cards (container/microVM isolation, public-only browser
  egress, bounded 50 MB+ Library reads, secret-scrubbed human terminal).
- **Act 5 — Bring It Home (`#quickstart`, `#contribute`):** High-contrast
  Evening (`#202d28`) two-tab quickstart terminal (`Docker Compose Quickstart`
  vs. `Existing Hermes v1.0 Host`) with acknowledged `RadhouseIcons` copy
  control, model-provider independence footnote, and Apache-2.0 open invitation.
- **SEO, Open Graph & Privacy:** Metadata-stripped `1200×630` `og-card.png`
  (`summary_large_image`), `SoftwareApplication` JSON-LD, repository links on
  `main`, and a 1-click footer `Analytics: On/Off` opt-out button wired to
  `radhouse-analytics-disabled` (`analytics-policy.js` / `analytics.js`).

## Preview

From the repository root:

```sh
python3 site/preview.py
```

Open http://127.0.0.1:8931/ for the ordinary preview, or
http://127.0.0.1:8931/?analytics=preview to explicitly enable preview analytics.
Set `RADHOUSE_PREVIEW_PORT` to bind a different loopback port. The server binds
only to loopback, applies `public/_headers` (including the strict CSP), and
serves `public/404.html` with status 404 for missing paths.

- `/__qa/reduced-motion` forces the source's reduced-motion CSS branches across
  `styles.css`, `demos.css`, `gallery.css`, and `platform-icons.css` without
  changing OS preferences.
- `/__qa/no-js` serves the unenhanced HTML with `<noscript>` fallbacks exposed.

## Files and checks

`public/` is the complete deployable static artifact: HTML, CSS, zero-network
interactive scripts, synced 26-glyph `platform-icons.js` & `platform-icons.css`,
analytics policy/loader, character portraits and Echo clips, `og-card.png`,
byte-identical brand SVGs (`favicon.svg`, `radhouse-logo.svg`,
`radhouse-mark.svg`), `_headers`, `404.html`, and vendored PostHog SDK/license.
No build step or external CDN is required.

```sh
node --check site/public/journey.js
node --check site/public/browser-demo.js
node --check site/public/analytics-policy.js
node --check site/public/analytics.js
node --check site/public/platform-icons.js
node --check site/public/gallery.js
node --check site/public/echo.js
node --test site/test/analytics.test.mjs
python3.14 -m pytest tests/test_brand_assets.py -q
python3.14 scripts/public_privacy.py --source .
git diff --check -- site
```

Run the Playwright walkthrough suites against `site/preview.py` (including
`site-walkthrough.mjs`'s dedicated `390×844` touch mobile QA suite checking
header height, popover drawer behavior, diagram legibility, single-row tabs,
2×2 telemetry, `>= 44px` touch targets, and zero horizontal overflow from
`320px` to `1280px`):

```sh
RADHOUSE_PLAYWRIGHT_MODULE=/absolute/path/to/playwright/index.mjs \
RADHOUSE_BROWSER_ORIGIN=http://127.0.0.1:8931 \
node site/test/echo-walkthrough.mjs

RADHOUSE_PLAYWRIGHT_MODULE=/absolute/path/to/playwright/index.mjs \
RADHOUSE_BROWSER_ORIGIN=http://127.0.0.1:8931 \
node site/test/site-walkthrough.mjs
```

## Constraints

- **Brand asset parity:** Do not add extra top-level `*.svg` files to
  `site/public/`. `tests/test_brand_assets.py` enforces that `site/public/*.svg`
  matches `brand/*.svg` byte-for-byte. Use inline SVGs for diagrams and
  illustrations.
- **Strict CSP (`public/_headers`):** Zero inline `style` attributes or `<style>`
  blocks, zero inline executable `<script>` blocks, zero `data:image/` URIs, and
  zero external origins beyond first-party analytics (`connect-src https://posthog.sati.sh`).
- **Editorial restraint:** Avoid self-describing chrome (blanket uppercase
  eyebrow kickers, fake window dots, redundant meta-pills, arbitrary card
  numbers, and always-visible no-JS banners) and internal engineering codenames
  in user-facing copy.
- **Analytics & privacy:** Production requires exact hostname
  `radhouse.runningdigitally.com`. Loopback requires `?analytics=preview`. DNT,
  Global Privacy Control, and the footer `Analytics: On/Off` toggle
  (`localStorage` key `radhouse-analytics-disabled`) suppress capture.

## Hosting

See [HOSTING.md](HOSTING.md). Only upload `public/` to the Cloudflare Worker
(`radhouserunningdigitallycom`) after local preview review and explicit owner
approval.
