// Generate the public tour from the actual web workspace. All runtime data and
// the page inside the streamed browser are local fixtures. No sign-in or network.
import { mkdir } from 'node:fs/promises';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';

const app = new URL('../../src/radhouse/chat/static/', import.meta.url);
const output = new URL('../public/images/', import.meta.url);
const origin = 'http://127.0.0.1:61522';
const comparison = {
  seq: 1, request_id: 'weekend', status: 'completed',
  text: 'Which cabin is cheaper for two nights if we want a canoe?',
  attachments: ['Birch.pdf', 'Cedar.pdf'].map((name, position) => ({
    name, position, kind: 'document', media_type: 'application/pdf',
    size: 82000 + 30200 * position, reading_state: 'available'
  })),
  output: '**Cedar saves you $40.** The canoe is included.\n\n- **Cedar** costs $360 for two nights.\n- **Birch** costs $320 plus $80 for the canoe.\n\nBoth quotes include tax and cleaning.'
};
const decision = {
  seq: 2, request_id: 'member-rate', status: 'completed', attachments: [],
  text: 'Does the member rate change that? I’ll check with Maya on Thursday.',
  output: '**Birch now saves you $20.** The member rate brings the cabin down to $260. With the $80 canoe rental, that’s $340 against Cedar’s $360.\n\nI’ve left the booking open for you.'
};
const now = Date.parse('2026-06-16T14:16:00Z') / 1000;
const commitments = {
  active: true,
  scope: {
    purpose: 'Spot open commitments and prepare next steps privately.',
    sources: 'Recent text in this conversation, up to seven days.',
    followups_supported: true, public_research_supported: true,
    preparation: 'Prepare useful suggestions', confirmation: 'You confirm what counts',
    excluded: 'Attachments, browser and external actions'
  },
  coverage: { checked_at: now - 60, outcome: 'ready' },
  last_review: { state: 'ready', created_at: now - 60, error: null, kind: 'review' },
  suggestions: [{
    id: '58e8f3dd-cd82-48a4-9df9-63c3a15b310f', source_request_id: decision.request_id,
    state: 'suggested', title: 'Check with Maya about Birch cabin',
    quote: 'I’ll check with Maya on Thursday.', reason: 'You mentioned following up before booking.',
    preparation: 'Ask if Thursday works to confirm the cabin and canoe.', followup: null
  }]
};

const location = { url: 'https://pinelake.example/members', title: 'Pine Lake Cabins' };
const browserState = {
  state: 'live', generation: 'demo', ...location, viewport: {width: 800, height: 600},
  agent_active: true, stream: {path: '/chat/browser/stream/index.html', token: 'x'.repeat(43)},
  control: {
    mode: 'human', revision: 2, lease_id: 'demo', lease_expires_at: now + 600,
    next_sequence: 1, observation_mode: 'private', observation_epoch: 2
  },
  page_context: {current: location, previous: null}, can_return: true, vault_enabled: false
};
const viewer = `<!doctype html><meta charset="utf-8"><style>
body{margin:0;display:grid;place-content:center;min-height:100vh;color:#233d38;background:#f4ead7;font:16px system-ui}
main{background:#fffdf7;padding:28px 38px;border-radius:14px;width:310px;box-shadow:0 4px 30px #452b1b16}
small{font-weight:600;color:#965327}h1{font:32px Georgia;margin:10px 0 20px}
label{display:block;font-size:14px;margin-top:12px}input,button{width:100%;box-sizing:border-box;border:1px solid #ddd7c5;border-radius:7px;padding:11px;margin-top:4px;font:inherit}
button{background:#224d43;color:white;border:0;margin-top:18px}
</style><main><small>Pine Lake Cabins</small><h1>Member sign in</h1><label>Email<input value="alex@example.com"></label>
<label>Password<input value="••••••••••••"></label><button>See member rates</button></main>
<script>parent.postMessage({type:'framePresented'},location.origin)</script>`;

const browser = await chromium.launch({ channel: process.env.RADHOUSE_BROWSER_CHANNEL || 'chrome' });
try {
  for (const mobile of [false, true]) {
    const page = await browser.newPage({
      viewport: mobile ? { width: 390, height: 792 } : { width: 1000, height: 740 },
      deviceScaleFactor: 2, reducedMotion: 'reduce', timezoneId: 'America/Toronto'
    });
    await page.clock.setFixedTime(new Date(now * 1000));
    const errors = [];
    page.on('pageerror', err => errors.push(err.message));
    let scene;
    await page.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.origin !== origin) throw new Error('Unexpected external request');
      const path = url.pathname;
      const json = value => route.fulfill({json: value});
      if (path === '/auth/session') return json({
        username: 'alex', csrf_token: 'fixture',
        features: {browser: true, browser_control: true, browser_streaming: true, documents: true, responsibilities: true}
      });
      if (path === '/chat/agent-profile') return json({
        schema: 'radhouse.agent-profile.v1', revision: 1, name: 'Ember', intro: '',
        theme: 'hearthside', portrait: 'ember', accent: 'fern', surface: scene === 'return' ? 'night' : 'paper',
        stateMotion: false, iconMotion: false, portraitSize: 80
      });
      if (path === '/chat/history' || path === '/chat/reply') {
        const signIn = { ...comparison, text: 'Can you check the member rates at Pine Lake?', attachments: [],
          output: 'I found the sign-in page. Take control privately to sign in. You can hand the page back when the rates are visible.' };
        const turn = {private: signIn, return: decision}[scene] || comparison;
        return json({turns: [turn], older_before: null});
      }
      if (path === '/chat/browser/preferences') return json({revision: 0, search_engine: 'google', history: []});
      if (path === '/chat/browser') return json(scene === 'private' ? browserState : {state: 'idle', generation: null, control: null});
      if (path === '/chat/browser/stream/index.html') return route.fulfill({contentType: 'text/html', body: viewer});
      if (path === '/chat/library') return json({files: [], next_cursor: null});
      if (path === '/chat/responsibilities/commitments') return json(scene === 'follow-up' ? commitments : {...commitments, suggestions: []});
      const file = ['/', '/browser', '/responsibilities'].includes(path) ? 'index.html'
        : path.replace(/^\/workspace-assets\//, '').replace(/^\/workspace-vendor\//, 'vendor/').replace(/^\//, '');
      const asset = new URL(file === "favicon.svg" ? "brand/favicon.svg" : file, app);
      if (!asset.href.startsWith(app.href)) throw new Error('Invalid asset path');
      return route.fulfill({path: fileURLToPath(asset)});
    });
    for (const [name, path, selector] of [
      ['compare', '/', '.copy-answer'], ['private', '/browser', '.browser-privacy'],
      ['return', '/', '.copy-answer'], ['follow-up', '/responsibilities', 'text=Check with Maya about Birch cabin']
    ]) {
      scene = name;
      await page.goto(origin + path);
      await page.locator(selector).first().waitFor({timeout: 5000});
      await page.locator('.rh-header-portrait img').waitFor({timeout: 5000});
      if (name === 'follow-up') await page.getByText('Check with Maya about Birch cabin').first().evaluate(el => el.scrollIntoView({block: 'center'}));
      if (name === 'private') await page.frameLocator('iframe').getByText('See member rates').waitFor({timeout: 5000});
      await page.evaluate(() => Promise.all([...document.images].filter(img => img.clientWidth).map(img => img.decode())));
      if (errors.length) throw new Error(errors.join('\n'));
      const file = fileURLToPath(new URL(name + (mobile ? '-mobile' : '') + '.webp', output));
      const temp = new URL('../../.verify/output/playwright/', import.meta.url);
      await mkdir(temp, {recursive: true});
      const png = fileURLToPath(new URL(name + (mobile ? '-mobile' : '') + '.png', temp));
      await page.screenshot({animations: 'disabled', path: png});
      execFileSync('cwebp', ['-quiet', '-lossless', '-m', '5', png, '-o', file]);
      console.log(file);
    }
    await page.close();
  }
} finally {
  await browser.close();
}
