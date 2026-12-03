// Real Chromium verification of the Responsibilities workspace inside index.html; synthetic fixtures only.
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import path from "node:path";
import {pathToFileURL} from "node:url";

const moduleUrl = process.env.RADHOUSE_PLAYWRIGHT_MODULE
  ? pathToFileURL(process.env.RADHOUSE_PLAYWRIGHT_MODULE).href
  : new URL("../web/node_modules/@playwright/test/index.mjs", import.meta.url).href;
const {chromium, expect} = await import(moduleUrl);

const root = new URL("../src/radhouse/chat/static/", import.meta.url);
const origin = "http://127.0.0.1:61522";
const suggestedId = "58e8f3dd-cd82-48a4-9df9-63c3a15b310f";
const legacyId = "69e8f3dd-cd82-48a4-9df9-63c3a15b3200";
const scopeChangedId = "79e8f3dd-cd82-48a4-9df9-63c3a15b3300";
const sourceRequestId = "req-source-1";
const now = () => Math.floor(Date.now() / 1000);

const profile = {
  schema: "radhouse.agent-profile.v1",
  revision: 1,
  name: "Ember",
  intro: "Calm helper",
  theme: "hearthside",
  portrait: "ember",
  accent: "fern",
  surface: "paper",
  stateMotion: true,
  iconMotion: true,
  portraitSize: 80,
};

const state = {
  active: true,
  scope: {
    purpose: "Spot open commitments and prepare next steps privately.",
    sources: "Recent text in this conversation, up to seven days.",
    followups_supported: true,
    public_research_supported: true,
    preparation: "Prepare useful suggestions",
    confirmation: "You confirm what counts",
    excluded: "Attachments, browser and external actions",
  },
  coverage: {checked_at: now() - 60, outcome: "ready"},
  last_review: {state: "ready", created_at: now() - 60, error: null, kind: "review"},
  suggestions: [
    {
      id: suggestedId,
      source_request_id: sourceRequestId,
      state: "suggested",
      title: "Prepare the draft",
      quote: "I intend to send the draft tomorrow.",
      reason: "This may be a commitment you want to keep track of.",
      preparation: "Review the draft and prepare a short checklist. <script>window.untrusted=true</script>",
      followup: null,
    },
    {
      id: scopeChangedId,
      source_request_id: sourceRequestId,
      state: "confirmed",
      title: "Old conversation scope check",
      quote: "Check weekly budget on old branch.",
      reason: "Confirmed under previous conversation boundaries.",
      preparation: "Previous notes.",
      followup: {
        state: "scope_changed",
        revision: 2,
        progress: "",
        started_at: now() - 7200,
        next_review_at: now() + 86400,
        snoozed_until: 0,
        last_review_at: null,
        latest_note: null,
        needs_attention: false,
        research: {enabled: false, question: "", coverage: null},
      },
    },
  ],
};

const catalog = JSON.parse(await fs.readFile(new URL("agent-profile/catalog.json", root), "utf8"));
const mutations = [];
const errors = [];
let authenticated = true;
let getCommitmentsCount = 0;
let forcedError = null;

const browser = await chromium.launch({
  headless: true,
  ...(process.env.RADHOUSE_CHROMIUM_EXECUTABLE_PATH ? {executablePath: process.env.RADHOUSE_CHROMIUM_EXECUTABLE_PATH} : {}),
});

try {
  const context = await browser.newContext({viewport: {width: 1280, height: 900}});
  await context.route(origin + "/**", async route => {
    const request = route.request();
    const url = new URL(request.url());
    const pathname = url.pathname;
    const json = (value, status = 200) => route.fulfill({status, contentType: "application/json", body: JSON.stringify(value)});

    if (pathname === "/auth/session") {
      if (!authenticated) return json({error: "authentication_required"}, 401);
      return json({
        username: "alice",
        csrf_token: "synthetic-csrf",
        management: {read: true, write: true},
        features: {responsibilities: true, browser: false, browser_control: false, terminal: false, inference: false, documents: false},
      });
    }
    if (pathname === "/auth/logout") {
      authenticated = false;
      return route.fulfill({status: 204});
    }
    if (pathname === "/chat/agent-profile") {
      if (request.method() === "POST") Object.assign(profile, request.postDataJSON());
      return json(profile);
    }
    if (pathname === "/chat/history" || pathname === "/chat/reply") {
      return json({
        turns: [{
          seq: 1,
          request_id: "older-turn",
          text: "Initial check-in",
          status: "completed",
          output: "Ready whenever you are.",
          attachments: [],
        }],
        older_before: null,
      });
    }
    if (pathname === "/chat/messages/" + sourceRequestId) {
      return json({
        turn: {
          seq: 2,
          request_id: sourceRequestId,
          text: "I will finish the technical draft tomorrow.",
          status: "completed",
          output: "Noted. Ask me if you want help reviewing it.",
          attachments: [],
        },
      });
    }
    if (pathname === "/chat/responsibilities/commitments") {
      if (request.method() === "GET") {
        getCommitmentsCount++;
        return json(state);
      }
      if (request.method() === "POST") {
        expect(request.headers()["x-radhouse-csrf"]).toBe("synthetic-csrf");
        const body = request.postDataJSON();
        mutations.push(body);
        state.active = Boolean(body.active);
        return json(state);
      }
    }
    if (pathname.startsWith("/chat/responsibilities/commitments/") && request.method() === "POST") {
      expect(request.headers()["x-radhouse-csrf"]).toBe("synthetic-csrf");
      if (forcedError) {
        const err = forcedError;
        forcedError = null;
        return json({error: err.code}, err.status || 409);
      }
      const targetId = decodeURIComponent(pathname.split("/").at(-1));
      const item = state.suggestions.find(entry => entry.id === targetId);
      const body = request.postDataJSON();
      mutations.push(body);
      if (body.decision === "confirmed_followup") {
        if (item.state !== "suggested" && item.state !== "confirmed") return json({error: "commitment_already_decided"}, 409);
        item.state = "confirmed";
        item.followup = {
          state: "active",
          revision: 1,
          progress: "",
          started_at: now(),
          next_review_at: now() + 86400,
          snoozed_until: 0,
          last_review_at: null,
          latest_note: null,
          needs_attention: false,
          research: {enabled: false, question: "", coverage: null},
        };
        return json({status: "confirmed"});
      } else if (body.decision) {
        if (item.state !== "suggested" && item.state !== body.decision) return json({error: "commitment_already_decided"}, 409);
        item.state = body.decision;
        return json({status: body.decision});
      } else if (body.action) {
        if (!item.followup || !["active", "snoozed"].includes(item.followup.state) || body.revision !== item.followup.revision) {
          return json({error: "followup_changed"}, 409);
        }
        if (body.action === "progress") {
          if (typeof body.progress !== "string" || !body.progress.trim()) return json({error: "invalid_followup_action"}, 422);
          item.followup.progress = body.progress;
          item.followup.needs_attention = false;
        } else if (body.action === "snooze") {
          item.followup.state = "snoozed";
          item.followup.snoozed_until = now() + body.days * 86400;
          item.followup.needs_attention = false;
        } else if (body.action === "resume") {
          item.followup.state = "active";
          item.followup.snoozed_until = 0;
        } else if (body.action === "complete") {
          item.followup.state = "completed";
          item.followup.needs_attention = false;
        } else if (body.action === "stop") {
          item.followup.state = "stopped";
          item.followup.needs_attention = false;
        } else if (body.action === "research") {
          if (body.question !== "" && body.question.trim().length < 5) {
            return json({error: "invalid_public_research_question"}, 422);
          }
          item.followup.research = {
            enabled: Boolean(body.question),
            question: body.question,
            coverage: body.question ? item.followup.research?.coverage || null : null,
          };
        }
        item.followup.revision++;
        return json({followup: item.followup});
      }
      return json({error: "invalid_request"}, 422);
    }

    if (pathname === "/workspace-assets/agent-profile/catalog.json") return json(catalog);
    const isSpa = ["/", "/responsibilities", "/library", "/agent", "/browser", "/terminal", "/about-you"].includes(pathname);
    let file = isSpa ? "index.html"
      : pathname.startsWith("/workspace-assets/") ? pathname.slice("/workspace-assets/".length)
      : pathname.startsWith("/workspace-vendor/") ? "vendor/" + pathname.slice("/workspace-vendor/".length)
      : pathname.slice(1);
    if (file.includes("..")) return route.fulfill({status: 404});
    const contentType = file.endsWith(".js") ? "text/javascript"
      : file.endsWith(".css") ? "text/css"
      : file.endsWith(".json") ? "application/json"
      : file.endsWith(".webp") ? "image/webp"
      : file.endsWith(".svg") ? "image/svg+xml"
      : "text/html";
    try {
      return route.fulfill({contentType, body: await fs.readFile(new URL(file, root))});
    } catch {
      return route.fulfill({status: 404});
    }
  });

  const page = await context.newPage();
  page.on("pageerror", error => {
    errors.push(error.message);
    console.error("PAGEERROR:", error.message);
  });
  page.on("response", res => {
    if (res.status() >= 400 && !res.url().includes("/chat/responsibilities/commitments/")) {
      console.error("HTTP", res.status(), res.url());
    }
  });

  // 1. Open Chat (/) -> initial HTML <title>, single fetch for nav badge, zero polling interval
  await page.goto(origin + "/");
  assert.equal(await page.title(), "Radhouse", "index.html must include a default <title>Radhouse</title>");
  await expect(page.locator("#chat-view")).toBeVisible();
  await page.evaluate(() => { window.sameDocument = true; });
  await expect.poll(() => getCommitmentsCount).toBe(1);
  await page.waitForTimeout(300);
  assert.equal(getCommitmentsCount, 1, "Must fetch commitments at most once on workspace open");

  const respNavLink = page.getByRole("navigation", {name: "Main navigation"}).getByRole("link", {name: "Responsibilities", exact: true});
  await expect(respNavLink).toBeVisible();
  await expect(respNavLink).toHaveAttribute("aria-describedby", "responsibilities-attention-sr");
  await expect(page.locator("#responsibilities-attention-sr")).toHaveText("1 item needs your attention");
  await expect(respNavLink.locator(".nav-badge")).toHaveText("1");

  // 2. Navigate in-memory to /responsibilities and check 390x844 above-fold + XSS + inline consent strip
  await page.setViewportSize({width: 390, height: 844});
  await expect(page.locator("#navigation-panel")).toBeHidden();
  await page.locator("#navigation-toggle").click();
  await expect(respNavLink).toBeVisible();
  await respNavLink.click();
  await expect(page).toHaveURL(origin + "/responsibilities");
  await expect(page.locator("#responsibilities-page")).toBeVisible();
  assert.equal(await page.evaluate(() => window.sameDocument), true, "Must navigate to Responsibilities without page reload");

  const confirmBtn = page.getByRole("button", {name: "Confirm and follow up", exact: true});
  await expect(confirmBtn).toBeVisible();
  await expect(page.getByText(/I intend to send the draft tomorrow/)).toBeVisible();
  await expect(page.getByText(/No external action is authorized\./)).toBeVisible();
  assert.equal(await page.evaluate(() => window.untrusted), undefined);

  const ctaBox = await confirmBtn.boundingBox();
  assert.ok(ctaBox && ctaBox.y + ctaBox.height <= 844, `First item primary CTA must sit above fold at 390x844 (bottom=${ctaBox?.y + ctaBox?.height})`);

  const evidence = process.env.RADHOUSE_UI_EVIDENCE_DIR;
  if (evidence) {
    await fs.mkdir(evidence, {recursive: true});
    await page.screenshot({path: path.join(evidence, "mobile-attention.png"), fullPage: true});
  }

  // 3. Confirm -> moves from Needs your attention (band omitted!) into Watching quietly, nav badge drops to 0
  await confirmBtn.click();
  await expect(page.getByRole("heading", {name: "Needs your attention", exact: true})).toHaveCount(0);
  await expect(page.getByRole("heading", {name: "Watching quietly", exact: true})).toBeVisible();
  await expect(respNavLink.locator(".nav-badge")).toHaveCount(0);
  assert.deepEqual(mutations[0], {decision: "confirmed_followup"});

  // 3b. Verify scope_changed stays in Completed & stopped archive (never trapping badge) and legacy save-only has no Not a commitment
  const initialArchive = page.locator("#responsibilities-archive");
  await initialArchive.locator("summary").click();
  await expect(page.locator("#commitment-" + scopeChangedId)).toContainText("Scope changed");
  await expect(page.locator("#commitment-" + scopeChangedId)).toContainText(/conversation or review scope changed/);
  await initialArchive.locator("summary").click();

  state.suggestions.push({
    id: legacyId,
    source_request_id: sourceRequestId,
    state: "confirmed",
    title: "Legacy saved commitment",
    quote: "Previously saved item without ongoing follow-up.",
    reason: "Confirmed before follow-up existed.",
    preparation: "Optional step.",
    followup: null,
  });
  await page.reload();
  const legacyCard = page.locator("#commitment-" + legacyId);
  await expect(legacyCard).toBeVisible();
  await expect(legacyCard.getByRole("button", {name: "Start follow-up", exact: true})).toBeVisible();
  await expect(legacyCard.getByRole("button", {name: "Not a commitment", exact: true})).toHaveCount(0);
  await legacyCard.getByRole("button", {name: "Start follow-up", exact: true}).click();
  await expect(page.getByRole("heading", {name: "Needs your attention", exact: true})).toHaveCount(0);

  // 4. Expand Watching quietly row, validate empty progress error, save progress (keeps row expanded), snooze + resume via menu
  const rowToggle = page.locator("#commitment-" + suggestedId + " .resp-row-toggle");
  await expect(rowToggle).toHaveAttribute("aria-expanded", "false");
  await rowToggle.click();
  await expect(rowToggle).toHaveAttribute("aria-expanded", "true");

  const progressBox = page.locator("#progress-" + suggestedId);
  const saveProgressBtn = page.locator("#commitment-" + suggestedId).getByRole("button", {name: "Save progress", exact: true});
  await progressBox.fill("   ");
  await saveProgressBtn.click();
  await expect(page.locator(".resp-error-banner")).toContainText(/Enter a progress note \(1 to 2,000 characters\)/);

  await progressBox.fill("The opening paragraph is finished.");
  await saveProgressBtn.click();
  await expect(progressBox).toHaveValue("The opening paragraph is finished.");
  await expect(rowToggle).toHaveAttribute("aria-expanded", "true");
  assert.deepEqual(mutations.at(-1), {action: "progress", revision: 1, progress: "The opening paragraph is finished."});

  await page.locator("#commitment-" + suggestedId + " .resp-menu-summary").click();
  await page.locator("#commitment-" + suggestedId).getByRole("button", {name: "Snooze 1 day", exact: true}).click();
  const resumeBtn = page.locator("#commitment-" + suggestedId).getByRole("button", {name: "Resume", exact: true});
  await expect(resumeBtn).toBeVisible();
  await resumeBtn.click();
  await expect(resumeBtn).toHaveCount(0);

  // 5. Keenable disclosure inline BEFORE enabling + validate <5 char question + public badge & https-only citations
  await expect(page.locator("#commitment-" + suggestedId).getByText(/Only this question is sent to Keenable for search\./)).toBeVisible();
  const researchBox = page.locator("#research-" + suggestedId);
  const startResearchBtn = page.locator("#commitment-" + suggestedId).getByRole("button", {name: "Start public research", exact: true});
  await researchBox.fill("hi");
  await startResearchBtn.click();
  await expect(page.locator(".resp-error-banner")).toContainText(/5 to 300 characters/);

  await researchBox.fill("What makes a clear technical draft?");
  await startResearchBtn.click();
  await expect(page.locator("#commitment-" + suggestedId).getByRole("button", {name: "Stop public research", exact: true})).toBeVisible();
  await expect(rowToggle).toContainText("Public web (Keenable)");
  await expect(rowToggle).toContainText("Search does not cover the whole web.");

  state.suggestions[0].followup.research.coverage = {coverage: "partial", checked_at: now(), provider: "keenable", source_count: 1};
  state.suggestions[0].followup.latest_note = {
    action: "completion_check",
    reason: "Public source supports this next step.",
    preparation: "Consider the audience first.",
    quote: "send the draft",
    created_at: now(),
    citations: [
      {source_id: "a".repeat(64), title: "Public writing guide <img onerror=alert(1)>", url: "https://example.org/" + "longsegment_".repeat(10), quote: "Identify the audience.", retrieved_at: now()},
      {source_id: "b".repeat(64), title: "Blocked JS scheme", url: "javascript:alert(1)", quote: "nope", retrieved_at: now()},
      {source_id: "c".repeat(64), title: "Blocked HTTP scheme", url: "http://insecure.example/x", quote: "nope", retrieved_at: now()},
    ],
  };
  state.suggestions[0].followup.needs_attention = true;
  await page.reload();
  await expect(page.getByRole("heading", {name: "Needs your attention", exact: true})).toBeVisible();
  await expect(page.locator("#navigation-toggle")).toBeVisible();
  await page.locator("#navigation-toggle").click();
  await expect(respNavLink.locator(".nav-badge")).toHaveText("1");
  await page.locator("#navigation-close").click();
  await expect(page.locator("#navigation-panel")).toBeHidden();
  await expect(page.getByText(/Limited research: 1 source/)).toBeVisible();
  const safeCitation = page.getByRole("link", {name: /Public writing guide/});
  await expect(safeCitation).toHaveAttribute("rel", "noopener noreferrer");
  await expect(page.getByRole("link", {name: /Blocked/})).toHaveCount(0);
  await expect(page.locator("article aside img")).toHaveCount(0);

  // 6. Test 320px zero horizontal overflow across Paper + Evening + long unbroken URL/quote
  state.suggestions[0].title = "Prepare_the_draft_with_extremely_long_unbroken_identifier_for_320px_layout_resilience_check_01234567890123456789";
  state.suggestions[0].quote = "I intend to send the draft tomorrow with https://example.org/" + "a".repeat(90);
  await page.reload();
  await page.setViewportSize({width: 320, height: 844});
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, "320px must have zero horizontal overflow");

  await page.evaluate(() => { document.documentElement.dataset.rhSurface = "night"; });
  await page.waitForTimeout(250);
  const nightContrast = await page.evaluate(() => {
    const lum = rgb => {
      const c = rgb.match(/[\d.]+/g).slice(0, 3).map(Number).map(v => v / 255).map(v => v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
      return c[0] * 0.2126 + c[1] * 0.7152 + c[2] * 0.0722;
    };
    const ratio = (fg, bg) => { const a = lum(fg), b = lum(bg); return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05); };
    const card = document.querySelector(".resp-card");
    const cardBg = getComputedStyle(card).backgroundColor;
    const h3 = card.querySelector("h3");
    const primary = document.querySelector(".resp-card button.primary");
    return {
      heading: ratio(getComputedStyle(h3).color, cardBg),
      primary: ratio(getComputedStyle(primary).color, getComputedStyle(primary).backgroundColor),
    };
  });
  assert.ok(nightContrast.heading >= 4.5, `Night card heading contrast ${nightContrast.heading} must be >= 4.5`);
  assert.ok(nightContrast.primary >= 4.5, `Night primary button contrast ${nightContrast.primary} must be >= 4.5`);
  await page.evaluate(() => {
    document.documentElement.dataset.rhSurface = "paper";
    document.documentElement.dataset.rhAccent = "clay";
  });
  await page.waitForTimeout(250);
  await page.getByRole("button", {name: "Pause all checks", exact: true}).hover();
  await page.waitForTimeout(250);
  const paperClayContrast = await page.evaluate(() => {
    const lum = rgb => {
      const c = rgb.match(/[\d.]+/g).slice(0, 3).map(Number).map(v => v / 255).map(v => v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
      return c[0] * 0.2126 + c[1] * 0.7152 + c[2] * 0.0722;
    };
    const ratio = (fg, bg) => { const a = lum(fg), b = lum(bg); return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05); };
    const pauseBtn = [...document.querySelectorAll("button.secondary")].find(el => el.textContent.trim() === "Pause all checks");
    const items = [".nav-badge", ".resp-status-pill--active", ".resp-badge--keen"].map(sel => {
      const node = document.querySelector(sel);
      if (!node) return null;
      const st = getComputedStyle(node);
      return {sel, ratio: ratio(st.color, st.backgroundColor)};
    }).filter(Boolean);
    if (pauseBtn) {
      const st = getComputedStyle(pauseBtn);
      items.push({sel: "button.secondary:hover", ratio: ratio(st.color, st.backgroundColor)});
    }
    return items;
  });
  await page.mouse.move(0, 0);
  for (const item of paperClayContrast) {
    assert.ok(item.ratio >= 4.5, `Paper+Clay ${item.sel} contrast ${item.ratio} must be >= 4.5`);
  }
  await page.evaluate(() => { document.documentElement.dataset.rhAccent = "fern"; });

  // 7. Pause checks -> inline consent card + paused button matrix (revocations enabled!)
  await page.setViewportSize({width: 1280, height: 900});
  await page.getByRole("button", {name: "Pause all checks", exact: true}).click();
  await expect(page.getByRole("button", {name: "Resume checks", exact: true})).toBeVisible();
  await expect(page.getByText(/Recent text in this conversation, up to seven days\./)).toBeVisible();

  const card = page.locator("#commitment-" + suggestedId);
  await expect(card.getByRole("button", {name: "Save progress", exact: true})).toBeDisabled();
  await expect(card.getByRole("button", {name: "Update public question", exact: true})).toBeDisabled();
  await card.locator(".resp-menu-summary").click();
  await expect(card.getByRole("button", {name: "Snooze 1 day", exact: true})).toBeDisabled();
  await expect(card.getByRole("button", {name: "Mark complete", exact: true})).toBeEnabled();
  await expect(card.getByRole("button", {name: "Stop following up", exact: true})).toBeEnabled();
  await expect(card.getByRole("button", {name: "Stop public research", exact: true})).toBeEnabled();

  await card.getByRole("button", {name: "Stop public research", exact: true}).click();
  await expect(card.getByRole("button", {name: "Start public research", exact: true})).toBeVisible();
  await expect(card.getByRole("button", {name: "Start public research", exact: true})).toBeDisabled();

  // 8. Test mapped backend error messages
  const ensureMenuOpen = async () => {
    const completeBtn = card.getByRole("button", {name: "Mark complete", exact: true});
    if (await completeBtn.isHidden()) {
      await card.locator(".resp-menu-summary").click();
      await expect(completeBtn).toBeVisible();
    }
    return completeBtn;
  };
  for (const [code, needle] of [
    ["followup_capacity_reached", /maximum active commitments \(10\)/],
    ["followup_changed", /changed before your update saved/],
    ["followup_already_started", /Follow-up already started/],
    ["followup_requires_current_confirmation", /earlier conversation scope/],
    ["commitment_already_decided", /decision was already recorded/],
    ["responsibility_paused", /Checks are paused\./],
    ["invalid_public_research_question", /5 to 300 characters/],
    ["assistant_maintenance", /assistant maintenance/],
  ]) {
    const completeBtn = await ensureMenuOpen();
    forcedError = {code, status: code === "assistant_maintenance" ? 503 : 409};
    await completeBtn.click();
    await expect(page.locator(".resp-error-banner")).toContainText(needle);
  }

  // 9. Complete item -> moves into collapsed Completed & stopped archive; hash focus auto-expands
  const completeBtn = await ensureMenuOpen();
  await completeBtn.click();
  const archive = page.locator("#responsibilities-archive");
  await expect(archive).toBeVisible();
  assert.equal(await archive.evaluate(node => node.open), false, "Archive starts collapsed");

  // 10. Verify realistic unhealthy/stale coverage warnings render inline without opening disclosures
  await page.getByRole("button", {name: "Resume checks", exact: true}).click();
  state.coverage = {checked_at: now() - 8000, outcome: "worker_upgrade_required"};
  state.last_review = {state: "failed", created_at: now() - 10, error: "review_evidence_too_large"};
  await page.goto(origin + "/responsibilities#commitment-" + suggestedId);
  await expect(page.locator("#responsibilities-archive")).toHaveJSProperty("open", true);
  await expect(page.locator("#commitment-" + suggestedId)).toBeVisible();
  await expect(page.locator(".resp-inline-alerts")).toContainText(/more than two hours old/);
  await expect(page.locator(".resp-inline-alerts")).toContainText(/Worker upgrade required/);
  await expect(page.locator(".resp-inline-alerts")).toContainText(/exceeded the size limit/);

  // 11. In-memory /?message= source link navigation returns to exact turn & switches aria-current to Chat
  await page.evaluate(() => { window.sameDocument = true; });
  const sourceLink = page.locator("#commitment-" + suggestedId + " a.resp-source-link");
  await expect(sourceLink).toHaveAttribute("href", "/?message=" + sourceRequestId);
  await sourceLink.click();
  await expect(page).toHaveURL(origin + "/?message=" + sourceRequestId);
  await expect(page.locator("#chat-view")).toBeVisible();
  await expect(page.getByText("I will finish the technical draft tomorrow.", {exact: true})).toBeVisible();
  assert.equal(await page.evaluate(() => window.sameDocument), true, "/?message= jump must stay in-memory");
  const chatNavLink = page.getByRole("navigation", {name: "Main navigation"}).getByRole("link", {name: "Chat", exact: true});
  await expect(chatNavLink).toHaveAttribute("aria-current", "page");
  assert.equal(await respNavLink.getAttribute("aria-current"), null, "Responsibilities link must clear aria-current after jumping to Chat");

  // 12. Logout from /responsibilities resets document.title to "Radhouse"
  await respNavLink.click();
  await expect(page).toHaveTitle("Responsibilities · Radhouse");
  await page.locator("#logout").click();
  await expect(page.locator("#login-view")).toBeVisible();
  assert.equal(await page.title(), "Radhouse", "Sign out must reset document.title to Radhouse");

  assert.deepEqual(errors, []);
  console.log("PASS: SPA responsibilities, single-fetch badge, scope_changed/legacy items, Paper+Clay/Evening contrast, inline consent/unhealthy warnings, Keenable disclosures/https citations, paused matrix, mapped errors, 320px/390px, aria-current on /?message=, and logout title");
} finally {
  await browser.close();
}
