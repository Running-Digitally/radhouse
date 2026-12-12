import assert from "node:assert/strict";
import {randomBytes,createHmac} from "node:crypto";
import {chromium,expect as base} from "@playwright/test";

const origin=process.argv[2], shots=process.env.RADHOUSE_CONNECTIONS_SCREENSHOTS;
assert.match(origin,/^http:\/\/127\.0\.0\.1:[0-9]+$/);
const expect=base.configure({timeout:25000});
const browser=await chromium.launch({headless:true,executablePath:process.env.RADHOUSE_CHROMIUM_EXECUTABLE_PATH||undefined});
const page=await browser.newPage({viewport:{width:390,height:850}});
const errors=[];
page.on("pageerror",e=>errors.push(e.message));
page.on("response",r=>{if(r.status()>=400 && r.url().startsWith(origin+"/connections/"))console.log(r.status(),new URL(r.url()).pathname);});
page.setDefaultTimeout(25000);
const button=name=>page.getByRole("button",{name,exact:true});
const snap=async name=>{
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  if(shots)await page.screenshot({path:shots+"/"+name+".png"});
};
function totp(secret){
  const bits=Array.from(secret,c=>"ABCDEFGHIJKLMNOPQRSTUVWXYZ234567".indexOf(c).toString(2).padStart(5,"0")).join("");
  const key=Buffer.from(bits.match(/.{8}/g).map(s=>parseInt(s,2)));
  const time=Buffer.alloc(8);time.writeBigUInt64BE(BigInt(Math.floor(Date.now()/30000)));
  const mac=createHmac("sha1",key).update(time).digest();
  return String((mac.readUInt32BE(mac.at(-1)&15)&0x7fffffff)%1000000).padStart(6,"0");
}
try{
  await page.goto(origin);
  await expect(page.locator("#next")).toBeEnabled();
  await snap("welcome");
  const password=randomBytes(24).toString("base64url");
  await page.locator("#password").fill(password);await page.locator("#confirm").fill(password);
  await page.locator("#next").click();
  await expect(page.locator("#code")).toBeVisible();
  assert.ok(await page.locator("#qr").evaluate(c=>c.width>100));
  const secret=await page.locator("#secret").textContent();
  await page.locator("#code").fill(totp(secret));
  await button("Create my workspace →").click();
  const pick=page.getByLabel("Use a service");
  await expect(pick).toBeVisible();
  await snap("connect");
  console.log("Fresh owner, QR enrollment, TOTP and session OK");
  await button("Sign in with ChatGPT").click();
  await expect(page.getByText("DEMO-1234")).toBeVisible();
  await expect(page.getByText(/Default · ChatGPT/)).toBeVisible();
  console.log("ChatGPT device sign-in and default model OK");
  await pick.selectOption("google-ultra");
  await button("Sign in with Google").click();
  const link=page.getByRole("link",{name:/Open Google sign-in/});
  await expect(link).toBeVisible();
  const url=new URL(await link.getAttribute("href"));
  assert.equal(url.hostname,"accounts.google.com");
  const callback=url.searchParams.get("redirect_uri")+"?code=4%2Foffline&state="+url.searchParams.get("state");
  await page.getByLabel("Return URL from Google").fill(callback);
  await button("Finish Google sign-in").click();
  await expect(page.getByText(/Default · Google AI Ultra/)).toBeVisible();
  assert.ok(await page.evaluate(input=>!JSON.stringify([localStorage,sessionStorage,document.body.textContent]).includes(input),callback));
  console.log("Google sign-in, validated callback and default model OK");
  for (const [provider,name] of [["grok","Grok"],["nous","Nous"]]){
    await pick.selectOption(provider);
    await button("Sign in with "+name).click();
    await expect(page.getByText("DEMO-1234")).toBeVisible();
    await expect(page.getByText(new RegExp("Default · "+name))).toBeVisible();
    console.log(name+" device sign-in OK");
  }
  await pick.selectOption("copilot");
  await button("Review GitHub Copilot plugin").click();
  await page.getByRole("checkbox",{name:/I approve loading/}).check();
  await button("Install github-copilot").click();
  await expect(button("Disable github-copilot")).toBeVisible({timeout:60000});
  await pick.selectOption("copilot");
  await button("Sign in with GitHub").click();
  await expect(page.getByText("DEMO-1234")).toBeVisible();
  await expect(page.getByText(/Default · GitHub Copilot/)).toBeVisible();
  console.log("Copilot provider review, pinned installation and device approval OK");
  await page.locator(".connections > details > summary").click();
  await pick.selectOption("gemini");
  await page.getByLabel("API key",{exact:true}).fill("synthetic-gemini-key");
  await button("Save key and use model").click();
  await expect(page.getByText(/Default · Gemini API/)).toBeVisible();
  await page.setViewportSize({width:1200,height:900});
  async function plugin(installed){
    await page.locator(".connections > details > summary").click();
    if(installed)await page.getByRole("combobox",{name:"Show"}).selectOption("installed");
    await page.getByLabel("Search plugins").fill("fixture");
    const summary=page.locator(".plugin-card summary").filter({hasText:"fixture"});
    await summary.click();
    if(!installed){await button("Install fixture").scrollIntoViewIfNeeded();await snap("install");}
  }
  await plugin(false);
  await expect(button("Install fixture")).toBeDisabled();
  await page.getByRole("checkbox",{name:/I trust/}).check();
  await button("Install fixture").click();
  await expect(button("Enable fixture")).toBeVisible({timeout:45000});
  await page.getByRole("checkbox",{name:/I trust/}).check();
  await button("Enable fixture").click();
  await expect(button("Allow fixture_lookup")).toBeVisible({timeout:60000});
  await button("Allow fixture_lookup").click();
  await expect(button("Remove fixture_lookup")).toBeVisible();
  await button("Remove fixture_lookup").scrollIntoViewIfNeeded();await snap("enabled");
  console.log("Pinned plugin installed, enabled, gateway reloaded and permission saved");
  await page.goto(origin);
  await page.locator("#message-options-toggle").click();
  await page.locator("#plugin-tool").selectOption({label:"fixture · fixture_lookup"});
  await expect(page.locator("#plugin-summary")).toBeVisible();
  await page.goto(origin+"/settings");
  await plugin(true);
  await button("Disable fixture").click();
  await expect(button("Enable fixture")).toBeVisible({timeout:60000});
  await page.goto(origin);
  await expect(page.locator("#message")).toBeEnabled();
  await page.locator("#message-options-toggle").click();
  await expect(page.locator("#plugin-choice")).toBeHidden();
  const state=await page.request.get(origin+"/connections/grants");
  assert.deepEqual(await state.json(),{grants:[]});
  assert.deepEqual(errors,[]);
  console.log("Tool visible in chat, disabled through Installed plugins, access revoked");
}finally{await browser.close();}
