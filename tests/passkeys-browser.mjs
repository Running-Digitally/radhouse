import {spawn} from "node:child_process";
import {once} from "node:events";
import {test} from "node:test";
import assert from "node:assert/strict";
import {chromium,expect} from "@playwright/test";

test("owner adds, uses and revokes a discoverable passkey", {timeout:40000}, async t=>{
  const server=spawn(process.env.RADHOUSE_PYTHON||".venv/bin/python",["-B","tests/fixtures/passkey_server.py"],
    {env:{...process.env,PYTHONPATH:".:src"},stdio:["ignore","pipe","inherit"]});
  t.after(()=>server.kill());
  const [line]=await once(server.stdout,"data");
  const origin=line.toString().trim();
  assert.match(origin,/^http:\/\/localhost:\d+$/);
  const browser=await chromium.launch({executablePath:process.env.RADHOUSE_CHROMIUM_EXECUTABLE_PATH});
  t.after(()=>browser.close());
  const page=await browser.newPage({viewport:{width:390,height:800}});
  page.setDefaultTimeout(6000);
  const errors=[];
  page.on("pageerror",error=>errors.push(error.message));
  const cdp=await page.context().newCDPSession(page);
  await cdp.send("WebAuthn.enable");
  await cdp.send("WebAuthn.addVirtualAuthenticator",{options:{protocol:"ctap2",transport:"internal",
    hasResidentKey:true,hasUserVerification:true,isUserVerified:true,automaticPresenceSimulation:true}});
  const click=name=>page.getByRole("button",{name,exact:true}).first().click();
  await page.goto(origin);
  await page.locator("#username").fill("alice");
  await page.locator("#password").fill("synthetic browser login");
  await page.locator('#login-form button[type="submit"]').click();
  await expect(page.locator("#chat-view")).toBeVisible();
  await page.goto(origin+"/settings");
  await click("Add a passkey");
  await expect(page.locator(".sign-in-options")).toContainText("Passkey added.");
  await click("Require verification after 10 minutes");
  await expect(page.locator(".sign-in-options")).toContainText("Skill preference saved.");
  await page.locator("#logout").click();
  await expect(page.locator("#login-form")).toBeVisible();
  await click("Sign in with a passkey");
  await expect(page.locator("#chat-view")).toBeVisible();
  await page.goto(origin+"/settings");
  await click("Save after review");
  await expect(page.locator(".sign-in-options")).toContainText("Skill preference saved.");
  page.once("dialog",dialog=>dialog.accept());
  await page.locator(".sign-in-options").getByRole("button",{name:"Remove",exact:true}).click();
  await expect(page.locator(".sign-in-options")).toContainText("Passkey removed.");
  assert.deepEqual(errors,[]);
});
