# Radhouse public site

[The public site](https://radhouse.runningdigitally.com/) is static. Serve
`public/` as the web root. The site has no build step and does not connect to a
Radhouse installation. [The manifest](release-manifest.json) records the local
candidate's file sizes and SHA-256 hashes. See [hosting](HOSTING.md) for the
separate release process.

## How the page works

The landing page follows one decision from a cabin quote to a follow-up.
Choosing **See it in action** plays four ten-second steps. Readers can also
select any step, use the arrow keys, move to the beginning or end with Home
and End, and enlarge the actual workspace captures. Each step has a separate
phone capture. The full sequence stays readable without JavaScript.

- `index.html` holds the copy, tour sequence, disclosures and image descriptions.
- `journey.js` runs the navigation, day and night controls, tour, screenshot
  dialog and setup copy action. The tour stops on manual selection, screenshot
  inspection, page hiding or scrolling past the tour. Reduced motion starts
  with manual navigation and static artwork.
- `styles.css` positions the illustrations and screen highlights. Review the
  four stroke positions at both image sizes after refreshing any captures.
- `gallery.js`, `gallery.css`, `echo.js` and the platform icons power the
  portrait picker and Echo clips. Playback respects reduced motion,
  visibility and the explicit pause button.
- The privacy answers distinguish local storage from context sent to a
  provider. Check future edits against the [current app guide](../README.md),
  [private browser controls](../docs/selkies-browser.md) and
  [project principles](../PRINCIPLES.md). The creator section links to
  [Running Digitally’s film on ownership](https://runningdigitally.com/films/company-ownership).
- Check the setup answers against [model connections](../docs/provider-setup.md)
  and the [plugin marketplace](../docs/marketplace.md) when support changes.

## Search and discovery

The canonical homepage is the only page in `sitemap.xml`. The tour and
setup links are sections of that page. Keep the canonical URL, `WebSite`,
`SoftwareApplication`, social previews and the sitemap listed in `robots.txt`
consistent. The error page stays out of search. The public `llms.txt` guide
and `.well-known/ard.json` link to the setup planning skill. None of these
resources connects to a user's installation.

Run Lighthouse against the homepage in desktop and mobile modes. Verify the
live sitemap and inspect the canonical URL in Google Search Console after
publication. A local SEO score cannot establish Google's indexing status.

## Preview and check

Run from the repository root. Change `RADHOUSE_PREVIEW_PORT` and the browser
origin together to use a different loopback port.

```sh
python3 site/preview.py
```

Open [the local preview](http://127.0.0.1:8931/). The preview applies
`public/_headers` and returns `404.html` for missing files. The preview-only
paths `/__qa/reduced-motion` and `/__qa/no-js` make it easy to inspect
fallbacks. The browser tests also run with real browser preferences.

In another terminal, use the repository's Node dependencies and Playwright
Chromium. Set `RADHOUSE_BROWSER_CHANNEL=chrome` to use installed Chrome.

```sh
export RADHOUSE_BROWSER_ORIGIN=http://127.0.0.1:8931
node --test site/test/analytics.test.mjs
node site/test/site-walkthrough.mjs
node site/test/echo-walkthrough.mjs
python3.14 -m pytest tests/test_brand_assets.py -q
python3.14 scripts/public_privacy.py --source .
git diff --check -- site
```

The privacy scanner uses Git’s file list. Unstaged deletions will be reported
as missing paths until the index reflects them. It needs Python 3.14 for
compressed Blender assets.

## Updating artwork and screenshots

[Artwork notes](ARTWORK.md) record the landscape prompts and encodings.
The workspace captures use a local Playwright browser with intercepted requests,
synthetic booking data and a fictional site in the browser frame. The rest of
the interface comes from `src/radhouse/chat/static/`. Keep personal accounts,
tokens, documents and conversation history out of public captures.

Run these optional commands with Chrome and `cwebp` installed. The sharing
card uses the running preview. Review the generated files and refresh the
manifest before preparing a release.

```sh
node site/test/capture-workspace.mjs
node site/test/capture-card.mjs
```

## Hosting and privacy

Keep the three top-level brand SVGs identical to `brand/`. Keep scripts,
styles, fonts and media local. The strict content security policy allows the
configured PostHog connection. Analytics are restricted to the production
homepage and explicit `?analytics=preview` on loopback. Do Not Track, Global
Privacy Control and the footer toggle suppress capture. The opt-out preference
is stored in `radhouse-analytics-disabled`.

Upload only `public/` after owner approval. Local preview and manifest
generation do not publish the site.
