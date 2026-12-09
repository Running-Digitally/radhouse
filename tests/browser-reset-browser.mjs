// Real DOM confirmation modal & explicit reset flow for DW-3 retained profiles.
import assert from "node:assert/strict";
import {existsSync} from "node:fs";
import {readFile} from "node:fs/promises";
import {pathToFileURL} from "node:url";

const rootModule = new URL("../node_modules/@playwright/test/index.mjs", import.meta.url).pathname;
const webModule = new URL("../web/node_modules/@playwright/test/index.mjs", import.meta.url).pathname;
const moduleUrl = process.env.RADHOUSE_PLAYWRIGHT_MODULE
  ? pathToFileURL(process.env.RADHOUSE_PLAYWRIGHT_MODULE).href
  : pathToFileURL(existsSync(rootModule) ? rootModule : webModule).href;
const {chromium, expect} = await import(moduleUrl);
const browser = await chromium.launch({
  headless: true,
  ...(process.env.RADHOUSE_CHROMIUM_EXECUTABLE_PATH
    ? {executablePath: process.env.RADHOUSE_CHROMIUM_EXECUTABLE_PATH}
    : {}),
});
const origin = "http://127.0.0.1:61491";

try {
  const native = await browser.newPage({viewport: {width: 960, height: 540}});
  await native.setContent("<body>Disposable browser page</body>");
  const jpeg = await native.screenshot({type: "jpeg"});
  await native.close();

  const page = await browser.newPage({viewport: {width: 1280, height: 900}});
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));

  await page.route(origin + "/**", async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/browser-view.js") {
      return route.fulfill({
        contentType: "text/javascript; charset=utf-8",
        body: await readFile(new URL("../src/radhouse/chat/static/browser-view.js", import.meta.url)),
      });
    }
    if (path === "/browser-view.css") {
      return route.fulfill({
        contentType: "text/css; charset=utf-8",
        body: await readFile(new URL("../src/radhouse/chat/static/browser-view.css", import.meta.url)),
      });
    }
    if (path === "/chat/browser/frame") {
      return route.fulfill({
        contentType: "image/jpeg",
        body: jpeg,
        headers: {
          "X-Radhouse-Browser-Generation": "generation-1",
          "X-Radhouse-Browser-Frame-Id": "frame-1",
          "X-Radhouse-Browser-Width": "960",
          "X-Radhouse-Browser-Height": "540",
        },
      });
    }
    return route.fulfill({
      contentType: "text/html; charset=utf-8",
      body: '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/browser-view.css"><div id="browser"></div><script src="/browser-view.js"></script>',
    });
  });

  await page.goto(origin);
  await page.evaluate(() => {
    window.calls = [];
    const request = async (path, body, method) => {
      window.calls.push({path, body: structuredClone(body), method});
      if (path === "/chat/browser/reset") {
        return {
          state: "idle",
          generation: null,
          url: null,
          title: null,
          control: null,
          viewport: null,
          page_context: {current: null, previous: null},
          can_return: true,
          vault_enabled: true,
          profile_reset: true,
        };
      }
      return {
        state: "live",
        generation: "generation-1",
        url: "https://example.org",
        title: "Example",
        viewport: {width: 960, height: 540},
        control: {mode: "human", revision: 2, can_take: false, lease_id: "lease-1", lease_expires_at: Date.now() / 1000 + 60, next_sequence: 1},
        page_context: {current: {url: "https://example.org", title: "Example"}, previous: null},
        can_return: true,
        vault_enabled: true,
      };
    };
    window.viewer = new window.BrowserView(document.getElementById("browser"), {
      persistent: true,
      request,
      tab: () => "a8b1f224-53a5-4a0a-bc67-5e51c4f5e2a6",
    });
    window.viewer.controlEnabled = true;
    window.viewer.update({
      state: "idle",
      generation: null,
      url: null,
      title: null,
      control: null,
      viewport: null,
      page_context: {current: null, previous: null},
      can_return: true,
      vault_enabled: true,
    });
  });

  // 1. Idle state exposes one Reset browser data button; Cancel & Esc never trigger reset.
  const resetTrigger = page.getByRole("button", {name: "Reset browser data", exact: true});
  await expect(resetTrigger).toBeVisible();
  await resetTrigger.click();
  const dialog = page.getByRole("dialog", {name: "Reset browser data?"});
  await expect(dialog).toBeVisible();
  await expect(dialog).toContainText("Saved logins in your encrypted Vault remain intact.");
  const cancelBtn = dialog.getByRole("button", {name: "Cancel", exact: true});
  await expect(cancelBtn).toBeFocused();
  await cancelBtn.click();
  await expect(dialog).toBeHidden();
  assert.equal(await page.evaluate(() => window.calls.length), 0);

  // Confirm reset from idle state.
  await resetTrigger.click();
  await expect(dialog).toBeVisible();
  await dialog.getByRole("button", {name: "Reset browser data", exact: true}).click();
  await expect(dialog).toBeHidden();
  await expect(page.locator(".browser-control-status")).toContainText("Vault logins remain intact");
  assert.deepEqual(
    await page.evaluate(() => window.calls.map(c => [c.path, c.body])),
    [["/chat/browser/reset", {}]],
  );

  // Dismissing via Escape after a previous reset must NOT leak stale returnValue="reset".
  await resetTrigger.click();
  await expect(dialog).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  assert.equal(await page.evaluate(() => window.calls.length), 1);

  // 2. Active/live browser exposes one Reset browser data button and forwards active binding.
  await page.evaluate(() => {
    window.viewer.update({
      state: "live",
      generation: "generation-1",
      url: "https://example.org",
      title: "Example",
      viewport: {width: 960, height: 540},
      control: {mode: "human", revision: 2, can_take: false, lease_id: "lease-1", lease_expires_at: Date.now() / 1000 + 60, next_sequence: 1},
      page_context: {current: {url: "https://example.org", title: "Example"}, previous: null},
      can_return: true,
      vault_enabled: true,
    });
  });
  await expect(page.locator("#browser img")).toBeVisible();
  for (const width of [320, 390, 1280]) {
    await page.setViewportSize({width, height: 844});
    assert.equal(
      await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
      true,
      `Overflow at width ${width}`,
    );
  }
  await page.getByRole("button", {name: "Reset browser data", exact: true}).click();
  await expect(dialog).toBeVisible();
  await dialog.getByRole("button", {name: "Reset browser data", exact: true}).click();
  await expect(dialog).toBeHidden();
  await expect(page.getByRole("button", {name: "Open browser", exact: true})).toBeVisible();
  const second = await page.evaluate(() => window.calls[1]);
  assert.equal(second.path, "/chat/browser/reset");
  assert.deepEqual(second.body, {generation: "generation-1", revision: 2, lease_id: "lease-1"});
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({result: "passed", resetModal: true, escapeNoLeak: true, liveResetBinding: true, mobileNoOverflow: true}));
} finally {
  await browser.close();
}
