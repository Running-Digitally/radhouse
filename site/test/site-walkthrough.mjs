import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';

const moduleUrl = process.env.RADHOUSE_PLAYWRIGHT_MODULE
  ? (process.env.RADHOUSE_PLAYWRIGHT_MODULE.startsWith('file://')
      ? process.env.RADHOUSE_PLAYWRIGHT_MODULE
      : pathToFileURL(process.env.RADHOUSE_PLAYWRIGHT_MODULE).href)
  : new URL('../../node_modules/@playwright/test/index.mjs', import.meta.url).href;
const { chromium } = await import(moduleUrl);
const origin = process.env.RADHOUSE_BROWSER_ORIGIN || 'http://127.0.0.1:8931';

const browser = await chromium.launch({
  headless: true,
  ...(process.env.RADHOUSE_CHROMIUM_EXECUTABLE_PATH ? { executablePath: process.env.RADHOUSE_CHROMIUM_EXECUTABLE_PATH } : {}),
  ...(process.env.RADHOUSE_BROWSER_CHANNEL ? { channel: process.env.RADHOUSE_BROWSER_CHANNEL } : {})
});

const context = await browser.newContext({
  viewport: { width: 1280, height: 900 },
  permissions: ['clipboard-read', 'clipboard-write']
});
const page = await context.newPage();

const pageErrors = [];
const consoleErrors = [];
const cspViolations = [];
const failedRequests = [];

page.on('pageerror', err => pageErrors.push(err.message));
page.on('console', msg => {
  if (msg.type() === 'error') consoleErrors.push(msg.text());
});
page.on('requestfailed', req => {
  // Ignore aborted media prefetch on navigation/teardown if any.
  if (!req.url().includes('/characters/echo-')) failedRequests.push(`${req.url()} (${req.failure()?.errorText})`);
});

await page.addInitScript(() => {
  window.__cspViolations = [];
  document.addEventListener('securitypolicyviolation', e => {
    window.__cspViolations.push({
      directive: e.effectiveDirective,
      blockedURI: e.blockedURI,
      sample: e.sample
    });
  });
});

try {
  // 1. Primary page load & strict CSP / link / self-describing chrome hygiene
  const response = await page.goto(origin, { waitUntil: 'networkidle' });
  assert.equal(response.status(), 200);
  const cspHeader = response.headers()['content-security-policy'] || '';
  assert.ok(cspHeader.includes("style-src 'self'"), 'Strict CSP header must be enforced');

  const audit = await page.evaluate(() => {
    const html = document.documentElement.outerHTML;
    const visibleText = document.body.innerText;
    const inlineStyles = document.querySelectorAll('[style], style').length;
    const dataImages = [...document.querySelectorAll('img')].filter(img => (img.getAttribute('src') || '').startsWith('data:')).length;
    const handoverLinks = [...document.querySelectorAll('a[href]')].filter(a => a.getAttribute('href').includes('codex/browser-handover')).length;
    const designPreviewText = html.includes('Design preview');
    const brokenImages = [...document.querySelectorAll('img[src]')].filter(img => img.complete && img.naturalWidth === 0).map(img => img.src);
    const jsonLdRaw = document.querySelector('script[type="application/ld+json"]')?.textContent || '';
    const jsonLd = jsonLdRaw ? JSON.parse(jsonLdRaw) : null;
    const ogImage = document.querySelector('meta[property="og:image"]')?.content || '';
    const twitterCard = document.querySelector('meta[name="twitter:card"]')?.content || '';
    const twitterImage = document.querySelector('meta[name="twitter:image"]')?.content || '';
    const iconNames = window.RadhouseIcons?.names || [];

    // Self-describing chrome & decorative clutter regression audit
    const bannedSelectors = [
      '.eyebrow', '.section-eyebrow', '.header-pill', '.compat-pills',
      '.terminal-dots', '.sim-dots', '.journey-caption', '.studio-summary',
      '.card-index', '.sim-detail-eyebrow', '.workspace-number', '.workspace-live-label'
    ];
    const presentChrome = bannedSelectors.filter(sel => document.querySelector(sel) !== null);
    const visibleFallback = [...document.querySelectorAll('.sim-fallback')].some(el => el.getBoundingClientRect().height > 0);
    const noJsBanner = visibleText.includes('no JavaScript required');

    // Internal engineering jargon & retired phrasing check in visible page text
    const bannedJargon = [
      'Topology A2+', 'DW-3', 'DW-2', 'ADR-0005', 'pre_tool_call', '409 Fenced',
      'VaultBridge', 'space_guest.py', 'radhouse-sidecard', 'container-browser-v1',
      'space-browser-v1', 'public_proxy.py', 'fcntl.flock', 'previous_page',
      'Guardian Angel'
    ];
    const leakedJargon = bannedJargon.filter(term => visibleText.includes(term));

    // Heading hierarchy check (single H1, no skipped levels)
    const headings = [...document.querySelectorAll('main h1, main h2, main h3, main h4, main h5, main h6')];
    const h1Count = document.querySelectorAll('h1').length;
    let skippedHeading = null;
    let prevLevel = 0;
    for (const h of headings) {
      const level = Number(h.tagName.slice(1));
      if (prevLevel > 0 && level > prevLevel + 1) {
        skippedHeading = `h${prevLevel} -> h${level} (${h.textContent.trim()})`;
        break;
      }
      prevLevel = level;
    }

    return {
      inlineStyles, dataImages, handoverLinks, designPreviewText, brokenImages,
      jsonLd, ogImage, twitterCard, twitterImage, iconNames,
      presentChrome, visibleFallback, noJsBanner, leakedJargon, h1Count, skippedHeading
    };
  });

  assert.equal(audit.inlineStyles, 0, 'Must have zero inline style attributes or <style> tags');
  assert.equal(audit.dataImages, 0, 'Must have zero data:image URIs');
  assert.equal(audit.handoverLinks, 0, 'Must have zero codex/browser-handover links');
  assert.equal(audit.designPreviewText, false, 'Stale "Design preview" copy must be removed');
  assert.deepEqual(audit.brokenImages, [], 'All images must load cleanly');
  assert.deepEqual(audit.presentChrome, [], `Self-describing chrome selectors must be removed: ${audit.presentChrome.join(', ')}`);
  assert.equal(audit.visibleFallback, false, 'No-JS browser fallback must not be visible when JS runs');
  assert.equal(audit.noJsBanner, false, '"no JavaScript required" banner must not be visible');
  assert.deepEqual(audit.leakedJargon, [], `Internal engineering jargon leaked into visible copy: ${audit.leakedJargon.join(', ')}`);
  assert.equal(audit.h1Count, 1, 'Page must have exactly one <h1>');
  assert.equal(audit.skippedHeading, null, `Heading hierarchy skipped a level: ${audit.skippedHeading}`);

  // Verify synced 26-glyph RadhouseIcons
  assert.equal(audit.iconNames.length, 26, `Expected 26 RadhouseIcons glyphs, got ${audit.iconNames.length}`);
  assert.ok(audit.iconNames.includes('responsibilities'), 'Must include responsibilities icon');
  assert.ok(audit.iconNames.includes('search'), 'Must include search icon');

  // Verify SEO, OG & JSON-LD + og-card.png dimensions
  assert.equal(audit.twitterCard, 'summary_large_image');
  assert.equal(audit.ogImage, 'https://radhouse.runningdigitally.com/og-card.png');
  assert.equal(audit.twitterImage, 'https://radhouse.runningdigitally.com/og-card.png');
  assert.equal(audit.jsonLd?.['@type'], 'SoftwareApplication');
  assert.equal(audit.jsonLd?.name, 'Radhouse');
  assert.equal(audit.jsonLd?.license, 'https://www.apache.org/licenses/LICENSE-2.0');
  const home = 'https://radhouse.runningdigitally.com/';
  const discovery = await page.evaluate(async () => {
    const read = async path => {
      const response = await fetch(path);
      if (!response.ok) throw new Error(`Cannot load ${path}`);
      return response.text();
    };
    const structured = Array.from(document.querySelectorAll('script[type="application/ld+json"]'),
      script => JSON.parse(script.textContent));
    const xml = new DOMParser().parseFromString(await read('/sitemap.xml'), 'application/xml');
    const manifest = JSON.parse(await read(document.querySelector('link[rel="ard"]').href));
    return {
      canonical: document.querySelector('link[rel="canonical"]').href,
      website: structured.find(entity => entity['@type'] === 'WebSite'),
      locations: [...xml.querySelectorAll('url > loc')].map(node => node.textContent),
      robots: await read('/robots.txt'),
      summary: await read('/llms.txt'),
      skill: await read(new URL(manifest.entries[0].url).pathname)
    };
  });
  assert.equal(discovery.canonical, home);
  assert.equal(discovery.website.url, home);
  assert.equal(discovery.website.name, audit.jsonLd.name);
  assert.equal(discovery.website.about['@id'], audit.jsonLd['@id']);
  assert.deepEqual(discovery.locations, [home]);
  assert.ok(discovery.robots.includes('Sitemap: ' + home + 'sitemap.xml'));
  assert.match(discovery.summary, /^# Radhouse\n/);
  assert.match(discovery.skill, /^---\nname: radhouse-setup\n/);

  const ogDim = await page.evaluate(async () => {
    const img = new Image();
    img.src = '/og-card.png';
    await img.decode();
    return { w: img.naturalWidth, h: img.naturalHeight };
  });
  assert.deepEqual(ogDim, { w: 1200, h: 630 }, 'og-card.png must decode at 1200x630');

  // Illustrated hero, keyboard controls, enlarged screenshots and timed playback.
  await page.locator('.lighting').click();
  assert.equal(await page.locator('.lighting').getAttribute('aria-pressed'), 'true');
  await page.locator('.night img').evaluate(img => img.decode());
  await page.locator('#motion').click();
  assert.equal(await page.locator('.flock').evaluate(node => getComputedStyle(node).animationPlayState), 'paused');
  await page.locator('#motion').click();
  await page.locator('.lighting').click();
  await page.locator('#tour-link').click();
  const tour = page.locator('#workspace');
  await page.waitForURL('**/#workspace');
  await page.waitForFunction(() => Math.abs(document.querySelector('#workspace').getBoundingClientRect().top) < 2);
  assert.equal(await tour.getAttribute('data-playing'), '');
  await page.locator('#play-tour').click();
  assert.equal(await tour.getAttribute('data-playing'), null);

  const steps = ['conversation-example', 'browser', 'resume', 'governance'];
  const selected = async (root, id) => {
    assert.equal(await root.locator('[role=tab][aria-selected=true]').getAttribute('aria-controls'), id);
    assert.deepEqual(await root.locator('[role=tabpanel]:visible').evaluateAll(nodes => nodes.map(n => n.id)), [id]);
    const screen = root.locator('#' + id + ' .screen');
    await screen.scrollIntoViewIfNeeded();
    await screen.locator('img').evaluate(img => img.decode());
    return screen;
  };
  await page.locator('#files-tab').focus();
  for (const id of steps) {
    const screen = await selected(page, id);
    await screen.click();
    await page.locator('#enlarged[open] img').evaluate(img => img.decode());
    assert.equal(await page.locator('#enlarged img').getAttribute('alt'), await screen.locator('img').getAttribute('alt'));
    await page.locator('#zoom').click();
    assert.ok(await page.locator('#zoom-image').evaluate(frame => frame.scrollWidth > frame.clientWidth));
    await page.locator('#zoom').click();
    assert.ok(await page.locator('#zoom-image').evaluate(frame => frame.scrollWidth === frame.clientWidth));
    await page.keyboard.press('Escape');
    assert.ok(await screen.evaluate(a => a === document.activeElement));
    await page.locator('[aria-selected=true]').press('ArrowRight');
  }
  await selected(page, steps[0]);
  await page.keyboard.press('End');
  await selected(page, steps[3]);
  await page.locator('#governance .next').click();
  await selected(page, steps[0]);
  await page.locator('#files-tab').press('ArrowLeft');
  await selected(page, steps[3]);
  await page.locator('#follow-tab').press('Home');
  await selected(page, steps[0]);

  const timed = await context.newPage();
  await timed.clock.install();
  await timed.goto(origin + '/#workspace');
  await timed.locator('#play-tour').click();
  for (const id of steps.slice(1)) {
    await timed.clock.fastForward(10000);
    assert.equal(await timed.locator('[role=tabpanel]:visible').getAttribute('id'), id);
  }
  await timed.clock.fastForward(10000);
  assert.equal(await timed.locator('#workspace').getAttribute('data-playing'), null);
  await timed.close();

  // No dangling links or accessibility references. Header and tour links
  // point at real sections, even when starting with a legacy deep link.
  const invalid = await page.evaluate(() => {
    const ids = [...document.querySelectorAll('[id]')].map(el => el.id);
    const refs = [...document.querySelectorAll('[aria-controls],[aria-labelledby],[aria-describedby],a[href^="#"]')]
      .flatMap(el => ['aria-controls', 'aria-labelledby', 'aria-describedby', 'href'].map(a => el.getAttribute(a)))
      .filter(Boolean).flatMap(value => value.replace(/^#/, '').split(/\s+/));
    return [...ids.filter((id, i) => ids.indexOf(id) !== i), ...refs.filter(id => !ids.includes(id))];
  });
  assert.deepEqual(invalid, []);
  await page.goto(origin + '/#browser');
  await selected(page, 'browser');
  for (const id of ['models', 'containment', 'memory', 'responsibilities', 'analytics', 'subscriptions', 'plugins', 'remote']) {
    const details = page.locator('#' + id);
    await details.locator('summary').click();
    assert.ok(await details.locator('p').first().isVisible());
    await details.locator('summary').press('Enter');
    assert.ok(await details.locator('p').first().isHidden());
  }
  await page.locator('#copy').click();
  assert.equal(await page.evaluate(() => navigator.clipboard.readText()),
    'git clone https://github.com/Running-Digitally/radhouse.git\ncd radhouse\ndocker compose up -d --build');
  await page.evaluate(() => { navigator.clipboard.writeText = async () => { throw new Error('No clipboard'); }; });
  await page.locator('#copy').click();
  await page.waitForFunction(() => document.getElementById('copy-status').textContent.includes('unavailable'));
  assert.equal(await page.evaluate(() => getSelection().toString()), await page.locator('.terminal code').textContent());
  await page.goto(origin);

  // Footer 1-click Analytics opt-out toggle
  await page.locator('#analytics-opt-out').scrollIntoViewIfNeeded();
  assert.equal(await page.locator('#analytics-opt-out').textContent(), 'Analytics: On');
  await page.locator('#analytics-opt-out').click();
  assert.equal(await page.locator('#analytics-opt-out').textContent(), 'Analytics: Off');
  assert.equal(await page.locator('#analytics-opt-out').getAttribute('aria-pressed'), 'true');
  assert.equal(await page.evaluate(() => localStorage.getItem('radhouse-analytics-disabled')), 'true');
  await page.reload({ waitUntil: 'networkidle' });
  assert.equal(await page.locator('#analytics-opt-out').textContent(), 'Analytics: Off', 'Opt-out must persist across reload');
  await page.locator('#analytics-opt-out').click();
  assert.equal(await page.locator('#analytics-opt-out').textContent(), 'Analytics: On');
  assert.equal(await page.evaluate(() => localStorage.getItem('radhouse-analytics-disabled')), null);

  // Check text against the CSS surfaces. Review artwork overlap visually.
  const contrastReport = await page.evaluate(() => {
    const parseColor = str => {
      const m = str.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?\)/);
      if (!m) return null;
      return { r: +m[1], g: +m[2], b: +m[3], a: m[4] === undefined ? 1 : +m[4] };
    };
    const composite = (fg, bg) => ({
      r: fg.r * fg.a + bg.r * (1 - fg.a),
      g: fg.g * fg.a + bg.g * (1 - fg.a),
      b: fg.b * fg.a + bg.b * (1 - fg.a),
      a: 1
    });
    const effectiveBg = el => {
      const chain = [];
      for (let cur = el; cur; cur = cur.parentElement) {
        const bg = parseColor(getComputedStyle(cur).backgroundColor);
        if (bg && bg.a > 0) chain.push(bg);
        if (bg && bg.a === 1) break;
      }
      let out = { r: 243, g: 239, b: 229, a: 1 };
      for (const layer of chain.reverse()) out = composite(layer, out);
      return out;
    };
    const lum = ({ r, g, b }) => {
      const ch = [r, g, b].map(v => {
        const s = v / 255;
        return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
      });
      return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2];
    };
    const ratio = (c1, c2) => {
      const l1 = lum(c1), l2 = lum(c2);
      return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
    };
    const checks = [
      ['Hero H1', '#page-title', 3.0],
      ['Hero lede', '.opening-copy p', 4.5],
      ['Primary CTA', '.actions .primary', 4.5],
      ['Tour', '.step-copy p', 4.5],
      ['Tour control', '[role=tab]', 4.5],
      ['Privacy', '.workspace-controls > p', 4.5],
      ['Disclosure', 'summary', 4.5],
      ['Quickstart', '.terminal code', 4.5],
      ['Setup note', '.commands > p', 4.5],
      ['Creator', '.byline p', 4.5],
      ['Footer analytics toggle', '#analytics-opt-out', 4.5]
    ];
    return checks.map(([name, selector, minRatio]) => {
      const el = document.querySelector(selector);
      const fg = parseColor(getComputedStyle(el).color);
      const bg = effectiveBg(el);
      const val = Number(ratio(fg, bg).toFixed(2));
      return { name, selector, val, minRatio, pass: val >= minRatio };
    });
  });
  for (const item of contrastReport) {
    assert.ok(item.pass, `WCAG AA contrast failure on ${item.name} (${item.selector}): ${item.val} < ${item.minRatio}`);
  }

  // Responsive layout including both sides of the breakpoints.
  const overflowWidths = [320, 360, 390, 412, 620, 621, 700, 760, 761, 900, 901, 1024, 1280, 1600];
  for (const width of overflowWidths) {
    await page.setViewportSize({ width, height: 900 });
    const overflow = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth
    }));
    assert.ok(overflow.scrollWidth <= overflow.innerWidth,
      `Horizontal overflow at ${width}px: scrollWidth=${overflow.scrollWidth} > innerWidth=${overflow.innerWidth}`);
  }

  // Touch interaction at 390x844 @2x.
  const mobileContext = await browser.newContext({
    viewport: { width: 390, height: 844 },
    hasTouch: true,
    isMobile: true,
    deviceScaleFactor: 2
  });
  const mobilePage = await mobileContext.newPage();
  const mobileCsp = [];
  mobilePage.on('pageerror', err => pageErrors.push(`mobile: ${err.message}`));
  mobilePage.on('console', msg => {
    if (msg.type() === 'error') consoleErrors.push(`mobile: ${msg.text()}`);
  });
  await mobilePage.addInitScript(() => {
    window.__mobileCspViolations = [];
    document.addEventListener('securitypolicyviolation', e => {
      window.__mobileCspViolations.push({
        directive: e.effectiveDirective,
        blockedURI: e.blockedURI
      });
    });
  });

  const mobileResp = await mobilePage.goto(origin, { waitUntil: 'networkidle' });
  assert.equal(mobileResp.status(), 200);

  const mobileInitial = await mobilePage.evaluate(() => {
    const targets = document.querySelectorAll('.site-header a, #nav-menu-btn, .opening a, .opening button, [role=tab], #play-tour, #copy');
    return {
      headerHeight: document.querySelector('.site-header').offsetHeight,
      touchTargets: [...targets].filter(el => el.offsetWidth).map(el => [el.offsetWidth, el.offsetHeight])
    };
  });
  assert.ok(mobileInitial.headerHeight <= 84);
  assert.ok(mobileInitial.touchTargets.every(([width,height]) => width >= 44 && height >= 44));
  const menu = mobilePage.locator('#nav-menu-btn');
  await menu.tap();
  assert.equal(await menu.getAttribute('aria-expanded'), 'true');
  await menu.press('Escape');
  assert.equal(await menu.getAttribute('aria-expanded'), 'false');
  await menu.tap();
  await mobilePage.locator('#site-menu [href="#workspace"]').tap();
  await mobilePage.waitForURL('**/#workspace');
  assert.equal(await menu.getAttribute('aria-expanded'), 'false');
  for (const id of steps) {
    await mobilePage.locator('[role=tab][aria-controls="' + id + '"]').tap();
    const screen = await selected(mobilePage, id);
    assert.ok(await screen.locator('img').evaluate(img => img.currentSrc.endsWith('-mobile.webp')));
    assert.ok(await mobilePage.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await screen.tap();
    await mobilePage.locator('#zoom').tap();
    assert.ok(await mobilePage.locator('#zoom-image').evaluate(frame => frame.scrollHeight > frame.clientHeight));
    await mobilePage.locator('[aria-label="Close screenshot"]').tap();
  }
  mobileCsp.push(...await mobilePage.evaluate(() => window.__mobileCspViolations));
  assert.deepEqual(mobileCsp, []);
  await mobileContext.close();

  await page.emulateMedia({reducedMotion:'reduce'});
  await page.goto(origin);
  assert.ok(await page.locator('#motion').isHidden());
  assert.equal(await page.locator('.flock').evaluate(el => getComputedStyle(el).animationName), 'none');
  await page.locator('#tour-link').click();
  assert.equal(await tour.getAttribute('data-playing'), null);
  await page.locator('#private-tab').click();
  await selected(page, 'browser');
  cspViolations.push(...await page.evaluate(() => window.__cspViolations));
  const noJsContext = await browser.newContext({javaScriptEnabled:false, viewport:{width:390,height:844}});
  const staticPage = await noJsContext.newPage();
  await staticPage.goto(origin);
  assert.equal(await staticPage.locator('.tour-step:visible').count(), 4);
  assert.equal(await staticPage.locator('.tour-bar:visible,.scene-controls:visible,.next:visible,#copy:visible').count(), 0);
  assert.ok(await staticPage.locator('#site-menu a').first().isVisible());
  await staticPage.locator('#models summary').click();
  assert.ok(await staticPage.locator('#models p').isVisible());
  assert.ok(await staticPage.locator('.terminal code').isVisible());
  await noJsContext.close();

  // 404 route check (including zero eyebrow chrome)
  const notFoundPage = await context.newPage();
  const notFoundResp = await notFoundPage.goto(`${origin}/does-not-exist`, { waitUntil: 'load' });
  assert.equal(notFoundResp.status(), 404);
  assert.ok((await notFoundPage.locator('h1').textContent()).includes('Page not found'));
  assert.equal(await notFoundPage.locator('.eyebrow').count(), 0);
  await notFoundPage.close();

  assert.deepEqual(cspViolations, [], `CSP violations detected: ${JSON.stringify(cspViolations)}`);
  assert.deepEqual(pageErrors, [], `Page errors detected: ${JSON.stringify(pageErrors)}`);
  assert.deepEqual(consoleErrors, [], `Console errors detected: ${JSON.stringify(consoleErrors)}`);
  assert.deepEqual(failedRequests, [], `Failed requests detected: ${JSON.stringify(failedRequests)}`);

  console.log(JSON.stringify({
    passed: true,
    icons: audit.iconNames.length,
    ogCard: ogDim,
    contrastChecks: contrastReport.map(c => `${c.name}: ${c.val}:1`),
    viewports: overflowWidths,
    mobileHeaderHeight: mobileInitial.headerHeight,
    mobileTouchTargets: mobileInitial.touchTargets,
    selfDescribingChromeCount: audit.presentChrome.length,
    leakedJargonCount: audit.leakedJargon.length,
    cspViolations: 0,
    pageErrors: 0,
    consoleErrors: 0
  }, null, 2));
} finally {
  await context.close();
  await browser.close();
}
