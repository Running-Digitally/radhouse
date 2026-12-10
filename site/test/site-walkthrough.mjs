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

  const ogDim = await page.evaluate(async () => {
    const img = new Image();
    img.src = '/og-card.png';
    await img.decode();
    return { w: img.naturalWidth, h: img.naturalHeight };
  });
  assert.deepEqual(ogDim, { w: 1200, h: 630 }, 'og-card.png must decode at 1200x630');

  // 2a. Hero Conversation Over Time 4-tab stage
  assert.equal(await page.locator('#conversation-example').getAttribute('data-step'), '0');
  await page.locator('#journey-talk').focus();
  await page.keyboard.press('ArrowRight');
  assert.equal(await page.locator('#conversation-example').getAttribute('data-step'), '1');
  assert.equal(await page.locator('#journey-reply').getAttribute('aria-selected'), 'true');
  assert.equal(await page.locator('#journey-panel-reply').isVisible(), true);
  assert.ok((await page.locator('#journey-status').textContent()).includes('Stage 2 of 4'));
  await page.keyboard.press('End');
  assert.equal(await page.locator('#conversation-example').getAttribute('data-step'), '3');
  await page.locator('#conversation-example .journey-next').click();
  assert.equal(await page.locator('#conversation-example').getAttribute('data-step'), '0');

  // 2b. Act 4 Containment Boundary 4-tab diagram
  await page.locator('#boundary-diagram').scrollIntoViewIfNeeded();
  assert.equal(await page.locator('#boundary-diagram').getAttribute('data-step'), '0');
  await page.locator('#boundary-tab-0').focus();
  await page.keyboard.press('ArrowRight');
  assert.equal(await page.locator('#boundary-diagram').getAttribute('data-step'), '1');
  assert.equal(await page.locator('#boundary-tab-1').getAttribute('aria-selected'), 'true');
  assert.equal(await page.locator('#boundary-panel-1').isVisible(), true);
  assert.ok((await page.locator('#boundary-status').textContent()).includes('Layer 2 of 4'));
  await page.keyboard.press('End');
  assert.equal(await page.locator('#boundary-diagram').getAttribute('data-step'), '3');
  await page.locator('#boundary-diagram .journey-next').click();
  assert.equal(await page.locator('#boundary-diagram').getAttribute('data-step'), '0');

  // 3. <5-Minute Quickstart tabs & Copy button
  await page.locator('#quickstart').scrollIntoViewIfNeeded();
  await page.locator('#qs-copy-btn').click();
  await page.waitForFunction(() => document.getElementById('qs-copy-btn').hasAttribute('data-copied')
    && document.getElementById('qs-copy-tip').textContent.trim().startsWith('Copied'));
  assert.equal(await page.locator('#qs-copy-btn').getAttribute('data-icon'), 'check');
  assert.ok((await page.locator('#qs-copy-tip').textContent()).trim().startsWith('Copied'));
  const copiedDocker = await page.evaluate(() => navigator.clipboard.readText());
  assert.ok(copiedDocker.includes('./scripts/quickstart.sh'), 'Copied text must include quickstart.sh');
  assert.ok(copiedDocker.includes('docker compose up -d'), 'Copied text must include docker compose up -d');

  await page.locator('#qs-tab-existing').click();
  assert.equal(await page.locator('#qs-panel-existing').isVisible(), true);
  assert.equal(await page.locator('#qs-copy-btn').getAttribute('commandfor'), 'qs-code-existing');
  await page.locator('#qs-copy-btn').click();
  await page.waitForFunction(() => document.getElementById('qs-copy-btn').hasAttribute('data-copied'));
  const copiedExisting = await page.evaluate(() => navigator.clipboard.readText());
  assert.ok(copiedExisting.includes('hermes plugins install ./runtime/hermes/plugin'));

  // 4. Interactive Private-Takeover Browser Simulator state machine
  await page.locator('#browser').scrollIntoViewIfNeeded();
  const sim = page.locator('#browser-simulator');
  assert.equal(await sim.getAttribute('data-sim-state'), 'agent');
  assert.equal(await page.locator('#sim-agent-icon .rh-icon').getAttribute('data-agent-state'), 'working');

  // Step 2: Take control privately
  await page.locator('#sim-next-action').click();
  assert.equal(await sim.getAttribute('data-sim-state'), 'private');
  assert.equal(await page.locator('#sim-owner-badge').textContent(), 'Private · Human only');
  assert.equal(await page.locator('#sim-agent-icon .rh-icon').getAttribute('data-agent-state'), 'paused');
  assert.ok((await page.locator('#sim-metric-frames').textContent()).includes('Hidden'));
  assert.ok((await page.locator('#sim-metric-tools').textContent()).includes('Blocked'));

  // Step 3: Fill from Vault
  await page.locator('#sim-next-action').click();
  assert.equal(await sim.getAttribute('data-sim-state'), 'vault');
  assert.ok((await page.locator('#sim-metric-secrets').textContent()).includes('0 bytes'));

  // Step 4: Let agent observe
  await page.locator('#sim-next-action').click();
  assert.equal(await sim.getAttribute('data-sim-state'), 'observe');
  assert.equal(await page.locator('#sim-agent-icon .rh-icon').getAttribute('data-agent-state'), 'waiting');

  // Step 5: Return to agent
  await page.locator('#sim-next-action').click();
  assert.equal(await sim.getAttribute('data-sim-state'), 'returned');
  assert.equal(await page.locator('#sim-agent-icon .rh-icon').getAttribute('data-agent-state'), 'complete');
  assert.ok((await page.locator('#sim-metric-history').textContent()).includes('Private history cleared'));

  // Keyboard jump back to step 1 via Home
  await page.locator('#sim-step-returned').focus();
  await page.keyboard.press('Home');
  assert.equal(await sim.getAttribute('data-sim-state'), 'agent');

  // 5. Calm Governance Standing Responsibility specimen
  await page.locator('#governance').scrollIntoViewIfNeeded();
  const gov = page.locator('#governance-specimen');
  await page.locator('#resp-confirm-btn').click();
  assert.equal(await gov.getAttribute('data-resp-state'), 'confirmed');
  assert.ok((await page.locator('#resp-status-pill').textContent()).includes('Confirmed'));
  await page.locator('#resp-snooze-btn').click();
  assert.equal(await gov.getAttribute('data-resp-state'), 'snoozed');
  await page.locator('#resp-pause-btn').click();
  assert.equal(await gov.getAttribute('data-resp-state'), 'paused');
  assert.equal(await page.locator('#resp-pause-btn').textContent(), 'Resume responsibility');
  await page.locator('#resp-pause-btn').click();
  assert.equal(await gov.getAttribute('data-resp-state'), 'pending');

  // 6. Workspace Theme & Accent Studio (Warm Paper <-> Evening + 4 accents)
  await page.locator('#workspace').scrollIntoViewIfNeeded();
  const preview = page.locator('#studio-preview');
  assert.equal(await preview.getAttribute('data-surface'), 'paper');
  assert.equal(await preview.getAttribute('data-accent'), 'fern');
  await page.locator('[data-surface-choice="night"]').click();
  assert.equal(await preview.getAttribute('data-surface'), 'night');
  assert.ok((await page.locator('#studio-status').textContent()).includes('Evening surface'));
  await page.waitForFunction(() => getComputedStyle(document.getElementById('studio-preview')).backgroundColor === 'rgb(32, 45, 40)');
  const nightBg = await preview.evaluate(el => getComputedStyle(el).backgroundColor);
  assert.equal(nightBg, 'rgb(32, 45, 40)', 'Evening preview background must resolve to #202d28');
  for (const accent of ['clay', 'tide', 'plum', 'fern']) {
    await page.locator(`[data-accent-choice="${accent}"]`).click();
    assert.equal(await preview.getAttribute('data-accent'), accent);
  }
  await page.locator('[data-surface-choice="paper"]').click();
  assert.equal(await preview.getAttribute('data-surface'), 'paper');

  // 7. Footer 1-click Analytics opt-out toggle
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

  // 8. WCAG AA Contrast Check across Warm Paper, Evening Terminal, Private Badge, Governance & Evening Preview
  await page.locator('[data-surface-choice="night"]').click();
  await page.locator('#sim-step-private').click();
  await page.waitForFunction(() => getComputedStyle(document.getElementById('studio-preview')).backgroundColor === 'rgb(32, 45, 40)');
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
      ['Hero lede', '.lede', 4.5],
      ['Primary CTA', '.opening-actions .primary', 4.5],
      ['Why narrative lede', '.why-lede', 4.5],
      ['Promise card body', '.promise-card > p:not(.promise-foot)', 4.5],
      ['Quickstart code', '#qs-code-docker', 4.5],
      ['Quickstart note', '.terminal-note', 4.5],
      ['Private badge', '#sim-owner-badge', 4.5],
      ['Private shield title', '.sim-fence-title', 4.5],
      ['Private shield item', '.sim-fence-list li', 4.5],
      ['Private shield pill', '.sim-fence-pill', 4.5],
      ['Boundary node title', '.arch-node-title', 4.5],
      ['Boundary node meta', '.arch-node-meta', 4.5],
      ['Boundary wall pill', '.arch-wall-pill', 4.5],
      ['Containment card body', '.containment-card p', 4.5],
      ['Hermes contrast callout', '.hermes-contrast p', 4.5],
      ['Governance card quote', '.resp-specimen-quote p', 4.5],
      ['Evening studio message', '.studio-msg--assistant p', 4.5],
      ['Evening studio send pill', '.studio-send-pill', 4.5],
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

  // 9. Responsive zero horizontal overflow across [320, 360, 390, 412, 700, 900, 1280]
  const overflowWidths = [320, 360, 390, 412, 700, 900, 1280];
  for (const width of overflowWidths) {
    await page.setViewportSize({ width, height: 900 });
    const overflow = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth
    }));
    assert.ok(overflow.scrollWidth <= overflow.innerWidth,
      `Horizontal overflow at ${width}px: scrollWidth=${overflow.scrollWidth} > innerWidth=${overflow.innerWidth}`);
  }

  // 9b. Dedicated Mobile Touch Context QA Suite (390x844 @2x touch)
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
    const headerRect = document.getElementById('top').getBoundingClientRect();
    const menuBtn = document.getElementById('nav-menu-btn');
    const menuBtnRect = menuBtn.getBoundingClientRect();
    const inlineStyles = document.querySelectorAll('[style], style').length;
    const simSvgCount = document.querySelectorAll('.sim-svg').length;
    const boundarySvgCount = document.querySelectorAll('.boundary-svg').length;
    const convTabs = [...document.querySelectorAll('#conversation-example .journey-tabs button')]
      .map(el => el.getBoundingClientRect().top);
    const boundaryTabs = [...document.querySelectorAll('#boundary-diagram .journey-tabs button')]
      .map(el => el.getBoundingClientRect().top);
    const simStepTops = [...document.querySelectorAll('#browser-simulator .sim-steps button')]
      .map(el => el.getBoundingClientRect().top);
    const telemetryTops = [...document.querySelectorAll('#browser-simulator .sim-telemetry > div')]
      .map(el => el.getBoundingClientRect().top);
    const studioRailTops = [...document.querySelectorAll('#studio-preview .studio-rail .studio-nav-item')]
      .map(el => el.getBoundingClientRect().top);
    const terminalHeaderRect = document.querySelector('#quickstart-terminal .terminal-header').getBoundingClientRect();

    const fontSizes = {
      simDocTitle: parseFloat(getComputedStyle(document.querySelector('.layer-agent .sim-doc-title')).fontSize),
      simDocCopy: parseFloat(getComputedStyle(document.querySelector('.layer-agent .sim-doc-copy')).fontSize),
      simPanelTitle: parseFloat(getComputedStyle(document.querySelector('.layer-agent .sim-panel-title')).fontSize),
      archTitle: parseFloat(getComputedStyle(document.querySelector('.boundary-arch .arch-node-title')).fontSize),
      archMeta: parseFloat(getComputedStyle(document.querySelector('.boundary-arch .arch-node-meta')).fontSize)
    };

    const targetSelectors = [
      '#nav-menu-btn',
      '.opening-actions .primary',
      '.opening-actions .secondary-cta',
      '#sim-next-action',
      '#resp-confirm-btn',
      '#qs-copy-btn',
      '#analytics-opt-out'
    ];
    const touchTargets = targetSelectors.map(sel => {
      const rect = document.querySelector(sel).getBoundingClientRect();
      return { sel, width: Math.round(rect.width), height: Math.round(rect.height) };
    });

    return {
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
      headerHeight: Math.round(headerRect.height),
      menuBtnWidth: Math.round(menuBtnRect.width),
      menuBtnHeight: Math.round(menuBtnRect.height),
      inlineStyles,
      simSvgCount,
      boundarySvgCount,
      convTabSpread: Math.max(...convTabs) - Math.min(...convTabs),
      boundaryTabSpread: Math.max(...boundaryTabs) - Math.min(...boundaryTabs),
      simStepSpread: Math.max(...simStepTops) - Math.min(...simStepTops),
      telemetryFirstRowDiff: Math.abs(telemetryTops[0] - telemetryTops[1]),
      studioRailSpread: Math.max(...studioRailTops) - Math.min(...studioRailTops),
      terminalHeaderHeight: Math.round(terminalHeaderRect.height),
      fontSizes,
      touchTargets
    };
  });

  assert.ok(mobileInitial.scrollWidth <= mobileInitial.innerWidth,
    `Mobile overflow on initial load: ${mobileInitial.scrollWidth} > ${mobileInitial.innerWidth}`);
  assert.ok(mobileInitial.headerHeight <= 80,
    `Mobile header must stay compact (<= 80px), got ${mobileInitial.headerHeight}px`);
  assert.ok(mobileInitial.menuBtnWidth >= 44 && mobileInitial.menuBtnHeight >= 44,
    `Mobile Menu button must be >= 44x44px, got ${mobileInitial.menuBtnWidth}x${mobileInitial.menuBtnHeight}`);
  assert.equal(mobileInitial.inlineStyles, 0, 'Mobile view must have zero inline styles');
  assert.equal(mobileInitial.simSvgCount, 0, 'Shrunk desktop .sim-svg must be replaced with responsive HTML');
  assert.equal(mobileInitial.boundarySvgCount, 0, 'Shrunk desktop .boundary-svg must be replaced with responsive HTML');
  assert.ok(mobileInitial.convTabSpread <= 2,
    `Conversation tabs must stay on a single row on mobile (spread=${mobileInitial.convTabSpread})`);
  assert.ok(mobileInitial.boundaryTabSpread <= 2,
    `Boundary tabs must stay on a single row on mobile (spread=${mobileInitial.boundaryTabSpread})`);
  assert.ok(mobileInitial.simStepSpread <= 2,
    `Simulator step pills must stay on a single horizontal row on mobile (spread=${mobileInitial.simStepSpread})`);
  assert.ok(mobileInitial.telemetryFirstRowDiff <= 2,
    `Simulator telemetry must stay 2-column on 390px mobile (diff=${mobileInitial.telemetryFirstRowDiff})`);
  assert.ok(mobileInitial.studioRailSpread <= 2,
    `Workspace studio rail must stay on a single horizontal row on mobile (spread=${mobileInitial.studioRailSpread})`);
  assert.ok(mobileInitial.terminalHeaderHeight <= 74,
    `Quickstart terminal header must stay compact (<= 74px), got ${mobileInitial.terminalHeaderHeight}px`);
  for (const [label, size] of Object.entries(mobileInitial.fontSizes)) {
    assert.ok(size >= 12, `Mobile diagram text ${label} must be >= 12px, got ${size}px`);
  }
  for (const t of mobileInitial.touchTargets) {
    assert.ok(t.height >= 44, `Mobile touch target ${t.sel} must be >= 44px tall, got ${t.height}px`);
  }

  // Mobile navigation sheet open -> tap anchor link -> auto-close
  await mobilePage.locator('#nav-menu-btn').tap();
  await mobilePage.waitForFunction(() => document.getElementById('site-menu').matches(':popover-open'));
  assert.equal(await mobilePage.locator('#nav-menu-btn').getAttribute('aria-expanded'), 'true');
  await mobilePage.locator('#site-menu a[href="#browser"]').tap();
  await mobilePage.waitForFunction(() => !document.getElementById('site-menu').matches(':popover-open'));
  assert.equal(await mobilePage.locator('#nav-menu-btn').getAttribute('aria-expanded'), 'false');

  // Re-open and close via close button
  await mobilePage.locator('#top').scrollIntoViewIfNeeded();
  await mobilePage.locator('#nav-menu-btn').tap();
  await mobilePage.waitForFunction(() => document.getElementById('site-menu').matches(':popover-open'));
  await mobilePage.locator('#site-menu-close').tap();
  await mobilePage.waitForFunction(() => !document.getElementById('site-menu').matches(':popover-open'));

  // Step through all 5 browser simulator states on mobile touch
  await mobilePage.locator('#browser').scrollIntoViewIfNeeded();
  for (const expected of ['private', 'vault', 'observe', 'returned', 'agent']) {
    await mobilePage.locator('#sim-next-action').tap();
    assert.equal(await mobilePage.locator('#browser-simulator').getAttribute('data-sim-state'), expected);
  }

  const mobilePostOverflow = await mobilePage.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth: window.innerWidth,
    inlineStyles: document.querySelectorAll('[style], style').length,
    csp: window.__mobileCspViolations
  }));
  assert.ok(mobilePostOverflow.scrollWidth <= mobilePostOverflow.innerWidth,
    `Mobile overflow after interactions: ${mobilePostOverflow.scrollWidth} > ${mobilePostOverflow.innerWidth}`);
  assert.equal(mobilePostOverflow.inlineStyles, 0, 'Mobile interactions must not inject inline styles');
  mobileCsp.push(...mobilePostOverflow.csp);
  assert.deepEqual(mobileCsp, [], `Mobile CSP violations: ${JSON.stringify(mobileCsp)}`);
  await mobileContext.close();

  // Gather CSP violations observed across all interactions
  const observedCsp = await page.evaluate(() => window.__cspViolations);
  cspViolations.push(...observedCsp);

  // 10. Reduced Motion QA fixture (/__qa/reduced-motion)
  const rmPage = await context.newPage();
  const rmCsp = [];
  rmPage.on('pageerror', err => pageErrors.push(`reduced-motion: ${err.message}`));
  await rmPage.addInitScript(() => {
    window.__cspViolations = [];
    document.addEventListener('securitypolicyviolation', e => window.__cspViolations.push(e.effectiveDirective));
  });
  const rmResp = await rmPage.goto(`${origin}/__qa/reduced-motion`, { waitUntil: 'networkidle' });
  assert.equal(rmResp.status(), 200);
  const rmState = await rmPage.evaluate(() => ({
    iconAnim: document.documentElement.dataset.iconAnimation,
    scrollBehavior: getComputedStyle(document.documentElement).scrollBehavior,
    csp: window.__cspViolations
  }));
  assert.equal(rmState.iconAnim, 'off');
  assert.equal(rmState.scrollBehavior, 'auto');
  rmCsp.push(...rmState.csp);
  assert.deepEqual(rmCsp, [], 'Reduced motion route must have zero CSP violations');
  await rmPage.close();

  // 11. No-JS QA fixture (/__qa/no-js & disabled JS context)
  const noJsContext = await browser.newContext({ javaScriptEnabled: false, viewport: { width: 1280, height: 900 } });
  const noJsPage = await noJsContext.newPage();
  const noJsResp = await noJsPage.goto(`${origin}/__qa/no-js`, { waitUntil: 'load' });
  assert.equal(noJsResp.status(), 200);
  assert.ok((await noJsPage.locator('#conversation-example .no-script-note').textContent()).includes('private web conversation'));
  assert.ok((await noJsPage.locator('#boundary-diagram .no-script-note').textContent()).includes('Four containment layers'));
  assert.equal(await noJsPage.locator('#browser-takeover-fallback').isVisible(), true);
  await noJsPage.locator('#browser-takeover-fallback summary').click();
  assert.equal(await noJsPage.locator('#browser-takeover-fallback').getAttribute('open'), '');
  // Also verify real disabled-JS root page renders <noscript> fallback cleanly
  await noJsPage.goto(origin, { waitUntil: 'load' });
  assert.equal(await noJsPage.locator('#browser-takeover-fallback').isVisible(), true);
  await noJsContext.close();

  // 12. 404 route check (including zero eyebrow chrome)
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
    mobileTerminalHeaderHeight: mobileInitial.terminalHeaderHeight,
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
