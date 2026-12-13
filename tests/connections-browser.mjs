// Exercise the actual Settings UI with a synthetic device prompt, never a live login.
import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import {chromium, expect} from "@playwright/test";
import {startChatFixture} from "./fixtures/chat-experience-server.mjs";

const browser = await chromium.launch({headless:true, executablePath:process.env.RADHOUSE_CHROMIUM_EXECUTABLE_PATH || undefined});
const origin = "http://127.0.0.1:45689";
const dir = new URL("../src/radhouse/chat/static/",import.meta.url);
const shot = process.env.RADHOUSE_CONNECTIONS_SCREENSHOTS;
const errors=[];
try {
  for(const width of [320,360,390,480,481,520,521,600,760,950,1024,1280,1440]){
    const page=await browser.newPage({viewport:{width,height:880}});
    page.on("pageerror",e=>errors.push(e.message));
    let clicked, approved=false, pending=false, local=null, scans=0, saves=0;
    await page.route("**/*",async route=>{
      const req=route.request(),url=new URL(req.url()),p=url.pathname;
      const reply=json=>route.fulfill({json});
      assert.equal(url.origin,origin);
      if(req.method()==="POST"){
        assert.equal(req.headers()["x-radhouse-csrf"],"synthetic-csrf");
        assert.ok(!url.search);
      }
      if(p==="/auth/session")return reply({username:"alice",csrf_token:"synthetic-csrf",features:{connections:true},management:{read:true}});
      if(p==="/admin/settings")return reply({authentication:{idle_timeout_seconds:900,maximum_session_seconds:600,remembered_session_seconds:0},
        messages:{character_limit:16000},files:{upload_count_limit:null,upload_size_limit_bytes:null},documents:{},checked_at:new Date().toISOString()});
      if(p==="/connections/status")return reply({management:true,manage_tools:true,models:{chatgpt:"gpt-6-sol",gemini:"gemini-4-hydrogen"},
        pending_device:pending?"a".repeat(32):null,
        default:local || (approved?{provider:"gemini",model:"gemini-4-hydrogen"}:{}),local_servers:local?[local]:[],total:2971});
      if(p==="/connections/local/models"){
        const data=req.postDataJSON();
        if(++scans===1)return route.fulfill({status:422,json:{error:"local_unreachable"}});
        assert.equal(data.address,"http://192.168.1.24:11434");
        assert.ok(!data.key);
        return reply({address:data.address+"/v1",models:["a".repeat(100),"qwen:7b"]});
      }
      if(p==="/connections/local"){
        const data=req.postDataJSON();
        assert.equal(data.model,"qwen:7b");
        if(++saves===1)return route.fulfill({status:422,json:{error:"local_changed"}});
        local={provider:"custom:rh-local-0123456789abcdef",address:data.address+"/v1",model:data.model,requires_key:false};
        return reply(local);
      }
      if(p==="/connections/connect"){clicked=req.postDataJSON();pending=clicked.name==="chatgpt";return reply({state:"starting",id:"a".repeat(32)});}
      if(p==="/connections/poll"){
        if(clicked.name==="gemini"){approved=true;return reply({state:"saved"});}
        return reply({state:"waiting",code:"DEMO-0001"});
      }
      if(p==="/connections/cancel"){pending=false;return reply({state:"cancelled"});}
      if(p==="/connections/marketplace")return reply({total:1,items:[{name:"weather",repo:"https://github.com/example/weather",tier:"community",
        category:"tools",description:"<script>no script</script>",sha:"a".repeat(40),tools:["weather_lookup"]}]});
      const asset=p==="/settings"?"admin.html":p.replace(/^\/(?:workspace-assets\/)?/,"");
      if(!/^[a-z0-9-]+\.(html|js|css)$/.test(asset))return route.fulfill({status:404,body:""});
      return route.fulfill({contentType:asset.endsWith(".js")?"text/javascript":asset.endsWith(".css")?"text/css":"text/html",
        body:await readFile(new URL(asset,dir),"utf8")});
    });
    await page.goto(origin+"/settings");
    const pick=name=>page.getByRole("button",{name,exact:true}).click();
    await expect(page.getByRole("group",{name:"Connection method"})).toBeVisible();
    if(shot && [320,390,1280].includes(width))await page.screenshot({path:shot+"/models-"+width+".png"});
    await page.getByRole("button",{name:"Sign in with ChatGPT"}).click();
    await expect(page.getByText("DEMO-0001")).toBeVisible();
    assert.equal(clicked.name,"chatgpt");assert.equal(clicked.key,undefined);
    await page.reload();
    await expect(page.getByText("DEMO-0001")).toBeVisible();
    await expect(page.getByRole("link",{name:/Open OpenAI/})).toHaveAttribute("href","https://auth.openai.com/codex/device");
    await page.getByRole("button",{name:"Cancel"}).click();
    await expect(page.getByText("DEMO-0001")).toHaveCount(0);
    await pick("Google AI Ultra");
    await expect(page.getByRole("button",{name:"Sign in with Google"})).toBeVisible();
    await pick("API key");await pick("Gemini");
    await page.locator('.connections input[type="password"]').fill("synthetic-value");
    await page.getByRole("button",{name:"Save key and use model"}).click();
    await expect(page.getByText(/Default · Gemini API/)).toBeVisible();
    assert.equal(clicked.key,"synthetic-value");
    assert.equal(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage,document.body.textContent]).includes("synthetic-value")),false);
    await pick("Local server");
    const address=page.getByLabel("Server address");
    await address.fill("192.168.1.21:11434");
    await pick("Find models");
    await expect(page.getByText(/couldn’t reach that server/)).toBeVisible();
    await expect(address).toHaveValue("192.168.1.21:11434");
    await expect(page.getByText(/Default · Gemini API/)).toBeVisible();
    await page.getByText("Server authentication").click();
    await page.getByLabel("Server API key").fill("synthetic-unchanged");
    await address.fill("192.168.1.24:11434");
    await expect(page.getByLabel("Server API key")).toHaveValue("");
    for(let attempt=0;attempt<2;attempt++){
      await pick("Find models");
      const picker=page.getByLabel("Available models");
      await expect(picker).toBeFocused();
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),"Local layout at "+width);
      await picker.selectOption("qwen:7b");
      await pick("Set as default");
      if(attempt===0){
        await expect(page.getByText(/no longer available/)).toBeVisible();
        await expect(page.getByText(/Default · Gemini API/)).toBeVisible();
        await expect(picker).toHaveCount(0);
      }
    }
    await expect(page.getByText(/Default · Local · .*qwen:7b/)).toBeVisible();
    await expect(page.getByLabel("Saved servers")).toHaveValue(local.provider);
    await expect(page.getByRole("button",{name:"Local server"})).toHaveAttribute("aria-pressed","true");
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),"Saved layout at "+width);
    if(shot && [320,390,1280].includes(width))await page.screenshot({path:shot+"/saved-"+width+".png"});
    await pick("Add another server");
    await expect(address).toBeFocused();
    await expect(address).toHaveValue("");
    await expect(page.getByText(/Default · Local · .*qwen:7b/)).toBeVisible();
    await page.locator(".connections > details > summary").click();
    await page.getByLabel("Search plugins").fill("weather");
    await page.locator(".plugin-card summary").click();
    await expect(page.getByText("<script>no script</script>")).toBeVisible();
    await expect(page.locator(".plugin-card code")).toContainText("a".repeat(40));
    const install=page.getByRole("button",{name:"Install weather"});
    await expect(install).toBeDisabled();
    await page.getByRole("checkbox",{name:/I trust/}).check();
    await expect(install).toBeEnabled();
    assert.equal(await page.locator(".connections").evaluate(node=>node.innerText.includes("python3")),false);
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth));
    if(shot && [320,390,1280].includes(width))await page.screenshot({path:shot+"/plugins-"+width+".png"});
    await page.close();
  }
  const grant="weather@"+"a".repeat(40)+":weather_lookup";
  let granted=true;
  const fixture=await startChatFixture({
    features:{connections:true,inference:false},
    handleRequest({path,json}){
      if(path==="/connections/grants"){json({grants:granted?[grant]:[]});return true;}
    }
  });
  try {
    const page=await browser.newPage({viewport:{width:390,height:820}});
    page.on("pageerror",e=>errors.push(e.message));
    // Grants and history load independently. The owner can open options first.
    const history=Promise.withResolvers();
    await page.route("**/chat/history",async route=>{
      await history.promise;
      await route.continue();
    },{times:1});
    const toggle=page.locator("#message-options-toggle");
    try {
      await page.goto(fixture.origin);
      await toggle.click();
      await expect(page.locator("#plugin-tool")).toBeVisible();
      await expect(page.locator("#plugin-tool")).toBeDisabled();
    } finally {history.resolve();}
    await expect(page.locator("#message")).toBeEnabled();
    await expect(page.locator("#plugin-tool")).toBeVisible();
    await expect(toggle).toBeFocused();
    // Explicit same-chat navigation should still dismiss the menu.
    await page.evaluate(()=>window.history.pushState(null,"","/?message=fixture-1"));
    await page.goBack();
    await expect(page.locator("#plugin-tool")).toBeHidden();
    await toggle.click();
    await page.locator("#plugin-tool").selectOption(grant);
    await page.locator("#message").fill("Check the forecast");
    await page.locator("#message").click();
    await expect(page.locator("#plugin-summary")).toContainText("Allow once · weather · weather_lookup");
    if(shot)await page.screenshot({path:shot+"/tool-390.png"});
    await page.locator("#send").click();
    await expect.poll(()=>fixture.requests.length).toBe(1);
    assert.equal(fixture.requests[0].plugin_grant,grant);
    await expect(page.locator("#plugin-summary")).toBeHidden();
    await expect(page.locator("#plugin-tool")).toHaveValue("");
    await expect(page.getByText("Allowed for this message · weather · weather_lookup")).toBeVisible();
    await page.locator("#message").fill("Thanks");
    await page.locator("#send").click();
    await expect.poll(()=>fixture.requests.length).toBe(2);
    assert.ok(!("plugin_grant" in fixture.requests[1]));

    await page.locator("#message-options-toggle").click();
    await page.locator("#plugin-tool").selectOption(grant);
    await page.locator("#message").fill("Check tomorrow’s forecast");
    await page.locator("#message").click();
    granted=false;
    await page.route("**/chat/messages",async route=>{
      assert.equal(route.request().postDataJSON().plugin_grant,grant);
      await route.fulfill({status:409,json:{error:"plugin_unavailable"}});
    },{times:1});
    await page.locator("#send").click();
    await expect(page.getByText(/This plugin tool is no longer available/)).toBeVisible();
    await expect(page.locator("#plugin-choice")).toBeHidden();
    await page.getByRole("button",{name:"Edit message"}).click();
    await expect(page.locator("#message")).toHaveValue("Check tomorrow’s forecast");
    await page.locator("#send").click();
    await expect.poll(()=>fixture.requests.length).toBe(3);
    assert.ok(!("plugin_grant" in fixture.requests[2]));
    await page.close();
  } finally {await fixture.close();}
  assert.deepEqual(errors,[]);
  console.log("Connections, marketplace and single-message grants passed.");
} finally {await browser.close();}
