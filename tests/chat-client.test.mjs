import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const source = readFileSync(new URL("../src/radhouse/chat/static/chat.js", import.meta.url), "utf8");

async function client({ browser = null } = {}) {
  const elements = new Map();
  const element = id => {
    if (!elements.has(id)) elements.set(id, {
      value: "", style: {}, dataset: {}, children: [], classList:{toggle(){},add(){},remove(){}},
      setAttribute() {},
      addEventListener() {}, replaceChildren() {},
      querySelector(selector) { return element(`${id} ${selector}`); },
      querySelectorAll() { return []; },
      getBoundingClientRect() { return { top: 0 }; },
    });
    return elements.get(id);
  };
  const context = vm.createContext({
    document: { documentElement:{style:{setProperty(){}}},body:{classList:{toggle(){}}},querySelector:()=>element("main"),getElementById: element, addEventListener() {}, querySelectorAll() { return []; } },
    window: { addEventListener() {}, ...(browser ? {BrowserView:class {constructor(){return browser;}}} : {}) },
    ResizeObserver: class { observe() {} },
    innerHeight: 800, setInterval() {}, setTimeout, clearTimeout, AbortController,
    localStorage: { getItem() { return null; } },
    fetch: async () => ({ ok: false, status: 401, json: async () => ({ error: "authentication_required" }) }),
  });
  vm.runInContext(source, context, { filename: fileURLToPath(new URL("../src/radhouse/chat/static/chat.js", import.meta.url)) });
  // Let the real startup request finish before arranging each history load.
  await new Promise(resolve => setImmediate(resolve));
  vm.runInContext(`
    session={username:"alice"};
    draftOperation=async () => null;
    controls=()=>{};
    render=()=>{};
    actualRefreshBrowser=refreshBrowser;
    refreshBrowser=async ()=>{};
    matchMedia=()=>({matches:true});
  `, context);
  return context;
}

test("a current browser status timeout retains capability and offers recovery", async () => {
  const updates=[];
  const browser={run:null,stop(){},update:value=>updates.push(value)};
  const context=await client({browser});
  vm.runInContext(`
    refreshBrowser=actualRefreshBrowser;
    session={username:"alice",features:{browser:true,browser_control:true}};
    currentPage="/browser";
    api=(_path,_body,_anonymous,signal)=>new Promise((_resolve,reject)=>{
      signal.addEventListener("abort",()=>reject(new Error("deadline")),{once:true});
    });
    timedOutStatus=refreshBrowser();
    browserStatusRequest.controller.abort();
  `,context);
  await vm.runInContext("timedOutStatus",context);
  assert.equal(browser.controlEnabled,true);
  assert.equal(updates.at(-1)?.state,"unavailable");
  // A navigation/sign-out cancellation is obsolete, so it cannot repaint.
  vm.runInContext(`
    cancelledStatus=refreshBrowser();
    stopBrowser();
  `,context);
  await vm.runInContext("cancelledStatus",context);
  assert.equal(updates.length,1);
});

test("history cleanup preserves an error when sign-out finishes during persistence", async () => {
  const context = await client();
  vm.runInContext(`
    api=async () => { throw new Error("history_failed"); };
    tell=() => { throw new Error("notice_failed"); };
    persist=async () => { session=null; };
  `, context);
  await assert.rejects(vm.runInContext("openConversation()", context), /notice_failed/);
});

test("history cleanup does not repaint a session that signed out during persistence", async () => {
  const context = await client();
  vm.runInContext(`
    let paints=0;
    api=async () => ({});
    accept=()=>{};
    render=()=>{ paints++; };
    persist=async () => { session=null; };
  `, context);
  await vm.runInContext("openConversation()", context);
  assert.equal(vm.runInContext("paints", context), 1);
});

test("history cleanup completes the current session after saving its draft", async () => {
  const context = await client();
  vm.runInContext(`
    let paints=0;
    api=async () => ({});
    accept=()=>{};
    render=()=>{ paints++; };
    persist=async () => { draftWriteFailed=false; };
    retainedSnapshots.set("alice",{});
  `, context);
  await vm.runInContext("openConversation()", context);
  assert.equal(vm.runInContext("paints", context), 2);
  assert.equal(vm.runInContext("retainedSnapshots.has('alice')", context), false);
  assert.equal(vm.runInContext("openingHistory", context), false);
});

test("a late browser heartbeat cannot repaint a browser that was closed", async () => {
  const context=await client();
  vm.runInContext(`
    session={username:"alice",features:{browser_control:true}};
    lastBrowserStatus={state:"live",generation:"before-close",control:{revision:1,lease_id:"lease-1"}};
    lastBrowserActivity=Date.now();
    let releaseHeartbeat;
    api=()=>new Promise(resolve=>{releaseHeartbeat=resolve;});
    const oldHeartbeat=heartbeatBrowser();
    browserEpoch++;
    lastBrowserStatus={state:"idle",generation:null};
    releaseHeartbeat({state:"live",generation:"before-close",control:{revision:1,lease_id:"lease-1"}});
  `,context);
  await vm.runInContext("oldHeartbeat",context);
  assert.equal(vm.runInContext("lastBrowserStatus.state",context),"idle");
  assert.equal(vm.runInContext("lastBrowserStatus.generation",context),null);
});


test("message limits count Unicode characters and stop at the accepted boundary", async () => {
  const context = await client();
  assert.equal(vm.runInContext("messageFits('💡'.repeat(16000))", context), true);
  assert.equal(vm.runInContext("messageFits('💡'.repeat(16001))", context), false);
  assert.equal(vm.runInContext("messageFits('x'.repeat(16000))", context), true);
  assert.equal(vm.runInContext("messageFits('x'.repeat(100000))", context), false);
});

test("an older history load cannot enable or save a newer draft restoration", async () => {
  const context = await client();
  vm.runInContext(`
    let saves=0, releaseHistory, releaseDraft;
    api=() => new Promise(resolve => { releaseHistory=resolve; });
    accept=()=>{};
    persist=async () => { saves++; };
    firstOpening=openConversation();
  `, context);
  await new Promise(resolve => setImmediate(resolve));
  vm.runInContext(`
    draftOperation=() => new Promise(resolve => { releaseDraft=resolve; });
    secondOpening=openConversation();
    releaseHistory({});
  `, context);
  await vm.runInContext("firstOpening", context);
  assert.equal(vm.runInContext("openingHistory", context), true);
  assert.equal(vm.runInContext("saves", context), 0);
  vm.runInContext(`api=async()=>({}); releaseDraft(null);`, context);
  await vm.runInContext("secondOpening", context);
  assert.equal(vm.runInContext("openingHistory", context), false);
  assert.equal(vm.runInContext("saves", context), 1);
});

test("late fallback polling cannot move the recovered cursor or replace the active follow-up", async () => {
  const context=await client();
  vm.runInContext(`
    const original={request_id:"first",seq:1,status:"running"};
    rememberTurn(original);
    let finishPoll;
    api=()=>new Promise(resolve=>{finishPoll=resolve;});
    const pendingPoll=pollReply();
    rememberTurn({...original,status:"completed",output:"Saved"});
    rememberTurn({request_id:"second",seq:2,status:"running"});
    olderBefore=21;
    finishPoll({turns:[original,{request_id:"second",seq:2,status:"waiting"}],older_before:null});
  `,context);
  await vm.runInContext("pendingPoll",context);
  assert.equal(vm.runInContext("olderBefore",context),21);
  assert.equal(vm.runInContext("pendingTurn().request_id",context),"second");
  assert.equal(vm.runInContext("runningTurn().status",context),"running");
  assert.equal(vm.runInContext("turns.get(1).output",context),"Saved");
});
