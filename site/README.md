# Radhouse public site

The source for https://radhouse.runningdigitally.com/, positioning Radhouse as
the open-source, `<5-minute` self-hosted security boundary, isolated
Private-takeover browser, and calm governance layer for stock Hermes Agent v1.0.
Its frozen deployable file list and SHA-256 checksums live in
`release-manifest.json`. Local preview verification runs before any Cloudflare
rollout is authorized.

## Structure

- **Header & Hero (`#top`):** Brand wordmark (`radhouse-logo.svg`), compact
  primary navigation targeting on-page sections and `main` repository docs,
  primary CTAs, and an interactive 4-tab **Containment Boundary Diagram**
  (`journey.js`: `Boundary`, `Private Takeover`, `Public-Only Egress`,
  `Calm Governance`) with keyboard navigation, polite ARIA live announcements,
  and a `<noscript>` fallback.
- **`<5-Minute` Self-Hosted Quickstart (`#quickstart`):** High-contrast Evening
  (`#202d28`) terminal card on Warm Paper (`#f3efe5`) with two tabs
  (`Docker Compose Quickstart` vs. `Existing Hermes v1.0 Host`) and an
  acknowledged `RadhouseIcons` copy control (`clipboard` → hand-drawn `check` +
  live status).
- **Interactive Private-Takeover Browser Simulator (`#browser`):** Pure
  client-side, zero-network, CSP-safe inline-SVG state machine
  (`browser-demo.js`) walking through `Agent browsing` → `Take control privately`
  (terracotta Private shield hiding frames, page structure, and downloads) →
  `Fill from Vault` (`0` secret bytes in model context) → `Let agent observe` →
  `Return to agent` (session rotation and cleared private history), paired with
  a `<noscript>` `<details>` walkthrough when JavaScript is disabled.
- **Defense-in-Depth Containment (`#containment`):** Four architectural cards
  contrasting container/microVM browser isolation, public-only browser egress,
  bounded 50 MB+ Library reads, and secret-scrubbed human Terminal against
  tool-level prompt fences.
- **Calm Governance (`#governance`):** Interactive Standing Responsibility card
  specimen (`Confirm`, `Snooze`, `Pause responsibility`, `Reset`) demonstrating
  explicit read scope, coverage caveats, and quiet-hours discipline.
- **Personal Workspace & Characters (`#workspace`, `#characters`):** Live
  interactive **Warm Paper ↔ Evening + 4-accent (`Fern`, `Clay`, `Tide`, `Plum`)**
  workspace theme studio with screen-reader status announcements, native Hermes
  v1.0 feature highlights, the 3D Blender **Echo** continuous shuffled video
  centerpiece (`echo.js`), and the native `<dialog id="character-gallery">`
  modal (`gallery.js`).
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

Run the Playwright walkthrough suites against `site/preview.py`:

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
