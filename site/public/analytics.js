import { TOKEN, HOST, SITE, PREFERENCE_KEY, environment, privacyRequested, safeUrl, eventProperties } from './analytics-policy.js';

const root = document.querySelector('[data-public-site]');
const label = environment(location.hostname, new URL(location.href).searchParams.get('analytics') === 'preview');
const toggleBtn = document.getElementById('analytics-opt-out');
const toggleStatus = document.getElementById('analytics-toggle-status');
let client = null;
let initialized = false;

function isOptedOut() {
  try { return localStorage.getItem(PREFERENCE_KEY) === 'true'; } catch { return true; }
}

function browserBlocked() {
  return privacyRequested(navigator, window.doNotTrack);
}

function allowed() {
  if (!root || !label || location.pathname !== '/' || browserBlocked()) { return false; }
  return !isOptedOut();
}

function renderToggle(announce = false) {
  if (!toggleBtn) return;
  const blockedByBrowser = browserBlocked();
  const disabled = blockedByBrowser || isOptedOut();
  toggleBtn.setAttribute('aria-pressed', String(disabled));
  toggleBtn.textContent = blockedByBrowser ? 'Analytics: Off (DNT/GPC)' : disabled ? 'Analytics: Off' : 'Analytics: On';
  toggleBtn.disabled = blockedByBrowser;
  if (announce && toggleStatus) {
    toggleStatus.textContent = disabled
      ? 'First-party analytics disabled on this browser.'
      : 'First-party analytics enabled on this browser.';
  }
}

function linkPlacement(link) {
  for (const [selector, placement] of [
    ['header', 'header'],
    ['footer', 'footer'],
    ['.opening', 'opening'],
    ['#quickstart', 'quickstart'],
    ['#browser', 'browser'],
    ['#containment', 'containment'],
    ['#governance', 'governance'],
    ['#workspace', 'workspace'],
    ['#contribute', 'contribute']
  ]) {
    if (link.closest(selector)) return placement;
  }
  return 'page';
}

async function start() {
  renderToggle(false);
  if (!allowed()) {
    if (root) { root.dataset.analyticsState = 'disabled'; }
    return;
  }
  if (initialized) {
    client?.opt_in_capturing?.();
    if (root) { root.dataset.analyticsState = 'ready'; }
    return;
  }
  root.dataset.analyticsState = 'loading';
  try {
    const { PostHog } = await import('./vendor/posthog-1.436.1.js');
    if (!allowed()) {
      root.dataset.analyticsState = 'disabled';
      return;
    }
    client = new PostHog();
    client.init(TOKEN, {
      api_host: HOST, ui_host: HOST, defaults: '2026-05-30',
      persistence: 'localStorage', persistence_name: 'radhouse_public_analytics',
      cross_subdomain_cookie: false, consent_persistence_name: 'radhouse_analytics_consent',
      person_profiles: 'never', respect_dnt: true,
      disable_capture_url_hashes: true, capture_pageview: false, capture_pageleave: false,
      autocapture: { dom_event_allowlist: ['click'], element_allowlist: ['a', 'button', 'summary'], css_selector_allowlist: ['[data-public-site]'], capture_copied_text: false },
      capture_heatmaps: true, capture_dead_clicks: false, rageclick: false,
      capture_performance: { web_vitals: true, network_timing: false, web_vitals_attribution: false },
      capture_exceptions: false, enable_recording_console_log: false,
      disable_surveys: true, disable_product_tours: true, disable_web_experiments: true,
      session_recording: {
        maskAllInputs: true,
        blockSelector: '[data-private], .ph-no-capture, iframe, input[type="hidden"], input[type="file"], [contenteditable]',
        maskTextSelector: '[data-sensitive], .ph-mask',
        maskAttributeFn: (name, value) => /^(?:href|src)$/i.test(name) ? safeUrl(value, location.origin) : value,
        recordCrossOriginIframes: false, recordHeaders: false, recordBody: false,
        captureCanvas: { recordCanvas: false }, captureJsonLd: false, sampleRate: 1,
      },
      before_send: event => event && allowed() ? { ...event, properties: eventProperties(event.properties, label, location.pathname) } : null,
    });
    initialized = true;
    const capture = (name, properties = {}) => { if (allowed()) { client.capture(name, properties); } };
    client.register({ site: SITE, environment: label, page_path: '/' });
    capture('$pageview', { $current_url: safeUrl(location.href) });

    const permitted = new Set([
      'boundary_step_selected',
      'quickstart_tab_selected',
      'quickstart_copied',
      'browser_demo_step_selected',
      'governance_action_clicked',
      'workspace_theme_selected',
      'conversation_example_step_selected'
    ]);
    window.addEventListener('radhouse:interaction', event => {
      if (permitted.has(event.detail?.name)) {
        capture(event.detail.name, { step: event.detail.properties?.step, source: event.detail.properties?.source });
      }
    });
    window.addEventListener('click', event => {
      if (event.defaultPrevented || !(event.target instanceof Element) || event.target.closest('[data-private], .ph-no-capture')) { return; }
      const link = event.target.closest('a');
      if (!link) { return; }
      const href = link.getAttribute('href') || '';
      const placement = linkPlacement(link);
      if (href.startsWith('#')) { capture('navigation_clicked', { section: href.slice(1), placement }); }
      else if (/^https?:/.test(href)) { capture('outbound_link_clicked', { destination: safeUrl(href), placement }); }
    });
    root.addEventListener('toggle', event => {
      if (event.target instanceof HTMLDetailsElement) { capture('project_details_toggled', { section: event.target.id, open: event.target.open }); }
    }, true);
    const seen = new Set();
    const observer = new IntersectionObserver(entries => {
      for (const entry of entries) {
        if (entry.isIntersecting && !seen.has(entry.target.id)) {
          seen.add(entry.target.id);
          capture('section_viewed', { section: entry.target.id });
          observer.unobserve(entry.target);
        }
      }
    }, { threshold: .2 });
    document.querySelectorAll('#quickstart, #browser, #containment, #governance, #workspace, #contribute').forEach(section => {
      if (section.id) observer.observe(section);
    });
    let activeSeconds = 0;
    const timer = setInterval(() => { if (document.visibilityState === 'visible') { activeSeconds += 5; } }, 5000);
    const depths = new Set(); let frame = 0;
    window.addEventListener('scroll', () => {
      if (frame) { return; }
      frame = requestAnimationFrame(() => {
        frame = 0;
        const span = document.documentElement.scrollHeight - innerHeight;
        if (span <= 0) { return; }
        const depth = 100 * scrollY / span;
        for (const percent of [25, 50, 75, 90]) {
          if (depth >= percent && !depths.has(percent)) {
            depths.add(percent);
            capture('reading_depth_reached', { percent });
          }
        }
      });
    }, { passive: true });
    // Keep observers across a BFCache pagehide; a restored page retains this session.
    window.addEventListener('pagehide', event => {
      capture('$pageleave', { active_seconds: activeSeconds });
      if (!event.persisted) { clearInterval(timer); observer.disconnect(); }
    });
    root.dataset.analyticsState = 'ready';
  } catch { root.dataset.analyticsState = 'unavailable'; }
}

if (toggleBtn) {
  toggleBtn.addEventListener('click', async () => {
    if (browserBlocked()) return;
    const nextDisabled = !isOptedOut();
    try {
      if (nextDisabled) localStorage.setItem(PREFERENCE_KEY, 'true');
      else localStorage.removeItem(PREFERENCE_KEY);
    } catch { /* Storage unavailable; reflect disabled state. */ }
    renderToggle(true);
    if (nextDisabled) {
      client?.opt_out_capturing?.();
      if (root) root.dataset.analyticsState = 'disabled';
    } else {
      await start();
    }
  });
}

await start();
