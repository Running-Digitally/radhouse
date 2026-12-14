"use strict";
const $ = id => document.getElementById(id);
const terminal = new Set(["completed","failed","cancelled","interrupted"]);
const explanations = {
  authentication_required:"Sign in again to continue. Your message and draft are kept.",
  login_denied:"Check your username, password and authenticator code.",
  invalid_credentials:"Check your username, password and authenticator code.",
  authentication_unavailable:"Sign-in is temporarily unavailable. Try again shortly.",
  identity_binding_denied:"This account’s conversation access needs to be checked.",
  work_home_unavailable:"This account’s conversation access needs to be checked.",
  owner_access_required:"This account doesn’t have access to this conversation.",
  assistant_unavailable:"The assistant is unavailable. Your message is kept; retry to check whether it was received.",
  assistant_maintenance:"The assistant is restarting. Your draft is kept. Try again shortly.",
  conversation_unavailable:"Your conversation couldn’t be loaded. Your draft is kept.",
  reply_pending:"A reply is already in progress. You can keep writing your next message.",
  followup_cancelled:"Follow-up cancelled before it was sent.",
  message_already_dispatching:"This follow-up has started. It can no longer be cancelled as a waiting message.",
  reply_dispatch_uncertain:"The connection was lost. Your message is kept; retry to check whether it was received.",
  reply_recovery_required:"This saved message needs recovery before another can be sent. You can keep your next draft here.",
  reply_status_unavailable:"Your message is saved. We couldn’t check the reply just now.",
  reply_stop_unavailable:"We couldn’t confirm the stop. Check the reply or try Stop again.",
  chat_capability_unavailable:"The assistant isn’t ready to receive this message. It is kept here for retry.",
  unexpected_runtime_approval:"The assistant needs attention before it can continue. Your message is saved.",
  reply_failed:"The assistant couldn’t finish this reply. You can send another message.",
  reply_cancelled:"Reply stopped. You can send another message.",
  reply_interrupted:"The reply was interrupted. You can send another message.",
  empty_reply:"The assistant finished without an answer. You can send another message.",
  request_origin_denied:"Your connection needs refreshing. Your message and draft are kept.",
  csrf_denied:"Your connection needs refreshing. Your message and draft are kept.",
  invalid_request:"This message couldn’t be sent. Its text and files are kept so you can edit it.",
  network_error:"We lost the connection. Your message and files are kept.",
  empty_message:"Write a message or attach a file before sending.",
  message_conflict:"This message has already been received with different content. Reconnect to check the saved conversation.",
  attachment_invalid:"This filename couldn’t be used. Edit the message and attach a renamed copy.",
  attachment_conflict:"This upload has different saved content. Edit the message and attach the file again.",
  attachment_not_found:"A saved file couldn’t be found. Your message is kept; reconnect and try again.",
  file_storage_unavailable:"The upload couldn’t be saved. Your original file and message are kept here for retry.",
  draft_storage_unavailable:"Your browser couldn’t save this draft. Keep this tab open and retry saving it.",
  draft_recovery_in_tab:"You’re signed out. Keep this tab open and sign in here to recover the draft your browser couldn’t save.",
  original_unavailable:"This browser no longer has the unsent original. Edit this message and attach the file again.",
  browser_context_changed:"The browser changed before this message was received. Take control of the current page and send a new message.",
  browser_context_unavailable:"Browser context is unavailable. Edit the message and turn off browser context before sending again.",
  browser_binding_unavailable:"Reconnect to use browser control. Your message and files are kept.",
  message_options_changed:"This message already has different saved settings or terminal context. Reconnect to check it.",
  inference_catalog_unavailable:"Model choices are unavailable. Select Default or refresh models before sending.",
  inference_model_unavailable:"That model is no longer available. Choose an available model or Default.",
  inference_selection_changed:"The assistant’s model settings changed. Choose a model and send a new message.",
  inference_selection_invalid:"Choose an available model and thinking setting before sending.",
  plugin_unavailable:"This plugin tool is no longer available. Edit the message to send without it or choose another tool.",
  inference_thinking_unavailable:"That thinking setting is no longer supported. Choose Default or refresh models.",
  skill_unavailable:"That skill could not be loaded. Check its name in Message options → Skills.",
  terminal_unavailable:"The terminal is unavailable. Your message is kept.",
  terminal_context_unavailable:"Open the terminal before including its context, or turn off Include terminal context.",
};
let session=null, turns=new Map(), outbox=null, busy=false, polling=false, filesLoading=false, capturingContext=false;
let captureEpoch=0;
let olderBefore=null, olderLoaded=false, openingHistory=false, followingLatest=true;
let pendingLookup=null;
let liveReply=null, stoppingReply=null;
const emptyDraft = () => ({text:"",attachments:[]});
let draft=emptyDraft(), noticeCode=null, noticeAction=null, draftSignature="";
const turnNodes=new Map(), previewUrls=new Map();
const retainedSnapshots=new Map();
const browserView=typeof window.BrowserView==="function" ? new window.BrowserView($("assistant-browser"),
  {persistent:true,request:browserRequest,onReturn:returnBrowser,tab:browserTab,upload:uploadBrowserOriginal}) : null;
const workspacePages=new Set(["/agent","/responsibilities","/library","/browser","/terminal","/about-you"]);
let currentPage=typeof location!=="undefined" && workspacePages.has(location.pathname) ? location.pathname : "/";
const library=typeof window.RadhouseLibrary==="function" ? new window.RadhouseLibrary({request:api,card:fileCard,openMessage}) : null;
const aboutYou=typeof window.RadhouseAboutYou==="function" ? new window.RadhouseAboutYou({container:$("about-you-content"),request:api,onAuthRequired:()=>showLogin(true)}) : null;
const responsibilities=typeof window.RadhouseResponsibilities==="function" ? new window.RadhouseResponsibilities({container:$("responsibilities-content"),request:api,openMessage:id=>openMessage(id,true),onAuthRequired:()=>showLogin(true),onAttentionChange:count=>window.RadhouseNavigation?.setResponsibilitiesAttention?.(count)}) : null;
const inferenceControls=typeof window.RadhouseInference==="function" ? new window.RadhouseInference({container:$("inference-controls"),request:api,onAuthRequired:()=>showLogin(true),onChange:()=>updateMessageOptions()}) : null;
const skillPanel=window.RadhouseSkills?.({
  request:api,
  use:name=>{
    const input=$("message");
    if(!session || outbox || busy || input.disabled)return false;
    input.value="/skill "+name+" "+input.value.replace(/^\/skill\s+[a-z0-9-]+(?:\s+|$)/,"");
    input.dispatchEvent(new Event("input",{bubbles:true}));
    input.focus();
    return true;
  }
});
let assistantDisplayName="Your Agent";
let emptyPortrait=null;
function updateEmptyPortrait(profile,entry) {
  const empty=$("empty"); if(!empty)return;
  const fallback=empty.querySelector(":scope > .rh-icon");
  if(entry){
    if(!emptyPortrait){emptyPortrait=document.createElement("img");emptyPortrait.className="rh-empty-portrait";emptyPortrait.alt="";emptyPortrait.decoding="async";empty.prepend(emptyPortrait);}
    emptyPortrait.src=entry.asset;
    window.RadhousePortrait?.update(emptyPortrait,profile,entry);
    if(fallback)fallback.setAttribute("hidden","");
  }else{
    if(emptyPortrait){window.RadhousePortrait?.clear(emptyPortrait);emptyPortrait.remove();emptyPortrait=null;}
    if(fallback)fallback.removeAttribute("hidden");
  }
}
const agentProfile=typeof window.RadhouseAgentProfile==="function" ? new window.RadhouseAgentProfile({container:$("agent-profile-content"),request:api,
  onAuthRequired:()=>showLogin(true),onChange:(profile,entry)=>{
    assistantDisplayName=profile?.name?.trim() || "Your Agent";
    document.querySelectorAll(".assistant-name").forEach(label=>{label.textContent=assistantDisplayName;});
    updateEmptyPortrait(profile,entry);
    if(session)controls();
  }}) : null;
const ownerTerminal=typeof window.OwnerTerminalView==="function" ? new window.OwnerTerminalView($("owner-terminal"),
  {request:(path,body,method,signal)=>api(path,body,false,signal,method ?? "POST"),tab:browserTab,
    onAuthRequired:()=>showLogin(true),onContextChange:wanted=>{terminalContextWanted=Boolean(wanted);updateTerminalChip();}}) : null;
let terminalContextWanted=false;
let browserEpoch=0, browserStatusRequest=null, browserRequestId=null, browserSuspended=false;
let browserTabId=null,lastBrowserStatus=null,browserContextWanted=true,lastBrowserActivity=0,browserHeartbeat=false;
function browserTab() {
  if(browserTabId)return browserTabId;
  try { browserTabId=sessionStorage.getItem("radhouse-browser-tab"); } catch { /* A tab can operate without storage. */ }
  if(!/^[a-f0-9-]{36}$/.test(browserTabId || ""))browserTabId=crypto.randomUUID();
  try { sessionStorage.setItem("radhouse-browser-tab",browserTabId); } catch { /* Keep the same binding in this page. */ }
  return browserTabId;
}
function browserRequest(path,body,method="POST") { return api(path,body,false,undefined,method); }
function browserIsPrivate() { return integratedBrowser() && lastBrowserStatus?.control?.mode==="human" && lastBrowserStatus.control.observation_mode!=="observe"; }
function currentBrowserContextAvailable() {
  return Boolean(!browserIsPrivate() && lastBrowserStatus?.state==="live" && lastBrowserStatus?.generation &&
    ["human","agent"].includes(lastBrowserStatus?.control?.mode));
}
const chatExperience = typeof window.RadhouseChatExperience === "function" ? new window.RadhouseChatExperience({
  root:$("chat-view"), pane:$("history-pane"), messages:$("messages"),
  onBrowse:()=>{followingLatest=false;updateLatest();},
  quote:text=>{
    if(outbox || busy)return;
    const input=$("message"), excerpt=text.slice(0,1200).split("\n").map(line=>"> "+line).join("\n");
    input.value+=(input.value ? "\n\n" : "")+excerpt+"\n\n";
    input.dispatchEvent(new Event("input",{bubbles:true}));input.focus();
  }
}) : null;
function updateBrowserChip() {
  const current=currentBrowserContextAvailable(),
    page=current ? {url:lastBrowserStatus.url,title:lastBrowserStatus.title} : lastBrowserStatus?.page_context?.previous;
  const chip=$("browser-context-chip"); if(!chip)return;
  chip.hidden=!session || session.features?.browser_control!==true || browserIsPrivate() || !page?.url;
  if(!chip.hidden) {
    $("browser-context-label").textContent=(current ? "Use current page: " : "Use previous page: ")+(page.title || page.url);
    $("use-browser-context").checked=browserContextWanted;
  }
  updateMessageOptions();
}
function updateTerminalChip() {
  const chip=$("terminal-context-chip"); if(!chip)return;
  chip.hidden=!session || session.features?.terminal!==true;
  $("use-terminal-context").checked=terminalContextWanted;
  updateMessageOptions();
}
function updateMessageOptions() {
  const current=currentBrowserContextAvailable();
  const page=current ? {url:lastBrowserStatus.url,title:lastBrowserStatus.title} : lastBrowserStatus?.page_context?.previous;
  const browserIncluded=Boolean(!browserIsPrivate() && session?.features?.browser_control && browserContextWanted && page?.url);
  const terminalIncluded=Boolean(session?.features?.terminal && terminalContextWanted);
  const selection=inferenceControls?.selection();
  const inferenceSummary=session?.features?.inference ? inferenceControls?.summary(selection) : null;
  const inferenceSelected=Boolean(inferenceSummary);
  const plugin=session?.features?.connections && $("plugin-tool").value;
  $("plugin-summary").hidden=!plugin;
  $("plugin-summary").textContent=plugin ? "Allow once · "+$("plugin-tool").selectedOptions[0].text : "";
  $("browser-context-summary").hidden=!browserIncluded;
  $("terminal-context-summary").hidden=!terminalIncluded;
  $("inference-summary").hidden=!inferenceSelected;
  $("active-message-options").hidden = !(browserIncluded || terminalIncluded || inferenceSelected || plugin);
  renderOptionSummaries(browserIncluded, current, page, inferenceSummary);
}
function renderOptionSummaries(browserIncluded, current, page, inferenceSummary) {
  if(browserIncluded){
    const full=(current ? "Current page: " : "Previous page: ")+(page.title || page.url);
    const brief=(page.title || page.url).slice(0,40);
    const button=$("review-browser-context");button.title=full;
    if(window.RadhouseIcons)window.RadhouseIcons.decorate(button,"browser",brief+(brief.length<(page.title || page.url).length ? "…" : ""),{accessibleLabel:"Review included browser context: "+full});
    else button.textContent=brief;
  }
  if(inferenceSummary){
    const chip=$("inference-summary");
    chip.textContent=inferenceSummary.text;
    chip.dataset.cloud=inferenceSummary.cloud ? "true" : "false";
    chip.title="Message settings: "+inferenceSummary.text;
  }
}
function openMessageOptions(focusId) {
  $("message-options").open=true;
  if(focusId)$(focusId).focus();
}
$("review-browser-context").addEventListener("click",()=>openMessageOptions("use-browser-context"));
$("review-terminal-context").addEventListener("click",()=>openMessageOptions("use-terminal-context"));
$("inference-summary").addEventListener("click",()=>{openMessageOptions();inferenceControls?.model.focus();});
$("plugin-summary").addEventListener("click",()=>openMessageOptions("plugin-tool"));
$("plugin-tool").addEventListener("change",updateMessageOptions);
$("remove-browser-context").addEventListener("click",()=>{browserContextWanted=false;updateBrowserChip();$("message").focus();});
$("remove-terminal-context").addEventListener("click",()=>{terminalContextWanted=false;if(ownerTerminal){ownerTerminal.contextEnabled=false;}updateTerminalChip();$("message").focus();});
window.RadhouseIcons?.decorate($("message-options-toggle"),"settings","Message options",{compact:true});
window.RadhouseIcons?.decorate($("attach"),"attach","Attach files",{compact:true});
window.RadhouseIcons?.decorate($("review-terminal-context"),"terminal-context","Terminal context");
for(const [id,name,label] of [["remove-browser-context","close","Remove browser context"],["remove-terminal-context","close","Remove terminal context"],
  ["open-browser-context","browser","Open browser"],["open-terminal-context","terminal","Open terminal"]]){
  window.RadhouseIcons?.decorate($(id),name,label,{compact:true});
}
document.addEventListener("pointerdown",event=>{if($("message-options").open && !$("message-options").contains(event.target))$("message-options").open=false;});
$("message-options").addEventListener("keydown",event=>{if(event.key==="Escape" && $("message-options").open){event.preventDefault();$("message-options").open=false;$("message-options-toggle").focus();}});
function outgoingBrowserContext() {
  const control=lastBrowserStatus?.control;
  if(!browserContextWanted || !currentBrowserContextAvailable())return null;
  if(integratedBrowser() && control?.mode==='human' && control.observation_mode!=='observe')return null;
  return {generation:lastBrowserStatus.generation,revision:control.revision,lease_id:control.lease_id || null,...(integratedBrowser() && control.mode==='human' && control.observation_mode==='observe'?{observation_only:true}:{})};
}
async function returnBrowser(binding) {
  if(!session || busy || pendingTurn())return;
  if(!browserAnchor() && !integratedBrowser()) { browserContextWanted=true;showPage("/",true,true);updateBrowserChip();return; }
  browserEpoch++;browserStatusRequest?.controller.abort();browserStatusRequest=null;
  const returningSession=session;busy=true;controls();
  try {
    const data=await api("/chat/browser/return",{...binding,request_id:crypto.randomUUID()});
    if(session!==returningSession)return;
    accept(data);showPage("/",true,true);
  } catch(error) { if(session===returningSession)tell(error.message,refreshHistory); }
  finally { if(session===returningSession){busy=false;controls();} }
}
function integratedBrowser() { return session?.features?.browser_streaming===true; }
let dismissedBrowserPreview=null, previewGeneration=null, previewAgentActive=false;
function browserPreviewActive() {
  return lastBrowserStatus?.state==="live" && lastBrowserStatus.generation!==dismissedBrowserPreview
    && (lastBrowserStatus.control?.mode==="agent" || lastBrowserStatus.control?.mode==="human" && !!lastBrowserStatus.control.lease_id);
}
let browserChatOpen=false;
function syncBrowserPreviewActivity() {
  if(lastBrowserStatus?.generation!==previewGeneration || lastBrowserStatus?.agent_active===true && !previewAgentActive) dismissedBrowserPreview=null;
  previewGeneration=lastBrowserStatus?.generation;previewAgentActive=lastBrowserStatus?.agent_active===true;
}
function syncBrowserHandoff(enabled, browserMode) {
  const control=browserView?.state!=="unavailable" && lastBrowserStatus?.state==="live" && lastBrowserStatus.control;
  const own=enabled && control?.mode==="human" && Boolean(control.lease_id);
  const observing=own && control.observation_mode==="observe";
  const paused=enabled && control?.mode==="paused";
  const elsewhere=enabled && control?.mode==="human" && !own;
  const open=$("browser-handoff-open");
  $("browser-privacy-bar").hidden = !(own || paused || (elsewhere && !browserMode));
  let label="Browser is private. Choose Return to agent to let Radhouse browse.";
  if(observing)label="The agent can read this page. Return control to let it browse.";
  if(paused)label="Browser paused. Take control, then choose Return to agent.";
  if(elsewhere)label="Another device has control. Review the browser to continue.";
  const status=$("browser-privacy-label");
  if(status.textContent!==label)status.textContent=label;
  open.hidden=browserMode || !(own || paused || elsewhere);
  open.textContent=elsewhere?"Review browser":"Open browser to return";
  $("browser-privacy-toggle").hidden=!own;
  $("browser-privacy-toggle").textContent=observing?"Make private":"Let agent observe";
  $("browser-privacy-toggle").disabled=!!browserView?.actionPending;
}
function syncConversationWorkspace() {
  syncBrowserPreviewActivity();
  const root=document.querySelector("main"), enabled=integratedBrowser() && ["/","/browser"].includes(currentPage);
  const browserMode=enabled && currentPage==="/browser", preview=enabled && !browserMode && browserPreviewActive();
  syncBrowserHandoff(enabled,browserMode);
  root.classList.toggle("conversation-workspace",enabled);
  root.classList.toggle("workspace-browser",browserMode);
  root.classList.toggle("workspace-chat",enabled && !browserMode);
  root.classList.toggle("has-browser-preview",preview);
  root.classList.toggle("chat-drawer-open",browserMode && browserChatOpen);
  $("browser-minimize").hidden=!browserMode;$("browser-chat-toggle").hidden=!browserMode;
  $("browser-preview-open").hidden=!preview;
  $("browser-preview-dismiss").hidden=!preview;
  $("browser-preview-open").querySelector('span').textContent=lastBrowserStatus?.control?.mode==='agent' && !previewAgentActive ? 'Browser ready · Open ↗' : 'Open live browser ↗';
  $("browser-chat-toggle").setAttribute("aria-expanded",String(browserChatOpen));
  if(enabled){$("chat-view").hidden=false;$("browser-page").hidden=!browserMode && !preview;}
  browserView?.streamPresenter?.presentation({preview,visible:enabled ? browserMode || preview : currentPage==="/browser"});
}
$("assistant-browser").addEventListener("browser-action-settled",()=>{syncConversationWorkspace();void refreshBrowser();});
$("browser-privacy-toggle").addEventListener("click",()=>browserView?.streamPresenter?.changeMode(lastBrowserStatus?.control?.observation_mode==='observe'?'private':'observe'));
$("browser-handoff-open").addEventListener("click",()=>showPage("/browser",true,true));
$("browser-preview-open").addEventListener("click",()=>showPage("/browser",true,true));
$("browser-preview-dismiss").addEventListener("click",()=>{dismissedBrowserPreview=lastBrowserStatus?.generation;syncConversationWorkspace();});
$("browser-minimize").addEventListener("click",()=>{browserView?.streamPresenter?.hideKeyboard();showPage("/",true,true);});
$("browser-chat-toggle").addEventListener("click",()=>{
  browserChatOpen=!browserChatOpen;browserView?.streamPresenter?.hideKeyboard();syncConversationWorkspace();
  if(browserChatOpen)$("message").focus();
});
$("assistant-browser").addEventListener("browser-input-focus",event=>{
  if(event.detail.focused && browserChatOpen){browserChatOpen=false;syncConversationWorkspace();}
});
function conversationViewport() {
  const height=window.visualViewport?.height || window.innerHeight;
  document.documentElement.style.setProperty("--conversation-viewport-height",height+"px");
  document.body.classList.toggle("conversation-keyboard-open",window.innerHeight-height>140);
}
window.visualViewport?.addEventListener("resize",conversationViewport);
window.addEventListener("resize",conversationViewport);conversationViewport();
function browserAnchor() { return [...turns.values()].sort((a,b)=>b.seq-a.seq)[0]?.request_id || null; }
function stopBrowser() {
  browserEpoch++; browserStatusRequest?.controller.abort(); browserStatusRequest=null;
  browserRequestId=null; browserView?.stop();
}
function applyBrowserStatus(status, controlled) {
  const incoming=status.control?.revision, current=lastBrowserStatus?.control?.revision;
  if(status.generation===lastBrowserStatus?.generation && Number.isInteger(incoming) && Number.isInteger(current) && incoming<current)return;
  if(lastBrowserStatus?.state==="live" && status.state==="idle")browserContextWanted=false;
  lastBrowserStatus=status;updateBrowserChip();
  if((currentPage==="/browser" || integratedBrowser() && currentPage==="/") && !browserView.actionPending)browserView.update(status);
  syncConversationWorkspace();
  $("browser-idle-hint").hidden=status.state!=="idle";
  $("browser-idle-hint").textContent=controlled ? "A browser opens only when you choose to use it." : "Browser control is not connected to this instance yet.";
}
async function refreshBrowser() {
  if(browserView?.actionPending)return;
  const controlled=session?.features?.browser_control===true;
  if (!browserView || !session || (!controlled && currentPage!=="/browser") || browserSuspended || openingHistory) {
    stopBrowser(); return;
  }
  // Instance wiring comes from the authenticated session, not a status request
  // that may fail while the browser service is temporarily unavailable.
  browserView.controlEnabled=controlled;
  if (session.features?.browser!==true) {
    browserView.update({state:"idle"});
    $("browser-idle-hint").hidden=false;
    $("browser-idle-hint").textContent="Browsing isn’t connected to this instance yet.";
    return;
  }
  if (document.hidden) { return; }
  const anchor=browserAnchor();
  if (!controlled && browserRequestId!==anchor) { stopBrowser(); browserRequestId=anchor; }
  if (browserStatusRequest) { return; }
  const request={session,anchor,epoch:browserEpoch,controller:new AbortController()};
  browserStatusRequest=request;
  const timeout=setTimeout(()=>request.controller.abort(),5000);
  const current=()=>session===request.session && browserEpoch===request.epoch && !browserSuspended &&
    (controlled || currentPage==="/browser" && browserAnchor()===request.anchor) && session.features?.browser===true;
  try {
    const status=await api("/chat/browser",undefined,false,request.controller.signal);
    if (current()) applyBrowserStatus(status, controlled);
  } catch {
    // The current request becomes unavailable; cancelled or obsolete requests stay quiet.
    if (current()) {
      browserView.update({state:"unavailable",run_id:browserView.run,generation:null,url:null});
      syncBrowserHandoff(false,false);
      $("browser-idle-hint").hidden=true;
    }
  } finally {
    clearTimeout(timeout);
    if (browserStatusRequest===request) { browserStatusRequest=null; }
  }
}
$("assistant-browser").addEventListener("browser-auth-required",()=>{ if (session) { showLogin(true); } });
$("assistant-browser").addEventListener("browser-activity",()=>{
  lastBrowserActivity=Date.now();
  if(browserView?.actionPending){browserEpoch++;browserStatusRequest?.controller.abort();browserStatusRequest=null;}
  else void refreshBrowser();
});
$("assistant-browser").addEventListener("browser-state",event=>{
  if(!session)return;
  browserEpoch++;browserStatusRequest?.controller.abort();browserStatusRequest=null;
  if(lastBrowserStatus?.state!=="live" && event.detail.state==="live")browserContextWanted=true;
  if(event.detail.state==="idle")browserContextWanted=false;
  lastBrowserStatus=event.detail;updateBrowserChip();syncConversationWorkspace();
});
$("use-browser-context").addEventListener("change",event=>{browserContextWanted=event.target.checked;lastBrowserActivity=Date.now();updateBrowserChip();});
$("open-browser-context").addEventListener("click",()=>{lastBrowserActivity=Date.now();showPage("/browser",true,true);});
$("use-terminal-context").addEventListener("change",event=>{terminalContextWanted=event.target.checked;if(ownerTerminal){ownerTerminal.contextEnabled=terminalContextWanted;}updateTerminalChip();});
$("open-terminal-context").addEventListener("click",()=>showPage("/terminal",true,true));
for(const event of ["pointerdown","keydown","wheel"])document.addEventListener(event,()=>{
  if(session && (currentPage==="/browser" || currentPage==="/" && browserContextWanted))lastBrowserActivity=Date.now();
},{passive:true});
document.addEventListener("visibilitychange",()=>{
  browserEpoch++; browserStatusRequest?.controller.abort(); browserStatusRequest=null;
  if (!document.hidden) { void refreshBrowser(); }
});
window.addEventListener("pagehide",stopBrowser);
window.addEventListener("pagehide",clearReplyStream);
window.addEventListener("pageshow",event=>{ if(event.persisted && session)void pollReply(); });
function messageFits(text) {
  const characters = text[Symbol.iterator]();
  for (let count = 0; count <= 16000; count++) {
    if (characters.next().done) return true;
  }
  return false;
}
function tell(code, action=null) {
  noticeCode=code; noticeAction=action;
  if (!session) { $("login-notice").textContent=explanations[code] || "We couldn’t sign you in. Try again."; $("login-notice").hidden=false; return; }
  $("notice-text").textContent=explanations[code] || "Something went wrong. Your draft is kept. Try reconnecting.";
  $("notice").hidden=false; $("notice-action").hidden=!action;
  $("notice-action").textContent=["csrf_denied","request_origin_denied","message_conflict"].includes(code) ? "Reconnect" : "Retry";
}
function clearNotice() { noticeCode=null; noticeAction=null; $("notice").hidden=true; $("login-notice").hidden=true; }
function managementNavigation() {
  if (window.RadhouseNavigation) { window.RadhouseNavigation.update(session); }
  else { $("management-nav").hidden=!session; }
}
let chatScroll=0, workspaceEpoch=0;
function showPage(path, push=false, focus=false, {preserveOptions=false}={}) {
  workspaceEpoch++;
  if (currentPage==="/" && path!=="/") { chatScroll=$("history-pane").scrollTop; }
  currentPage=workspacePages.has(path) ? path : "/";
  if(currentPage==="/browser"){lastBrowserActivity=Date.now();dismissedBrowserPreview=null;}
  if (push && typeof history!=="undefined") { history.pushState(null,"",currentPage); }
  $("chat-view").hidden=!session || currentPage!=="/";
  $("responsibilities-page").hidden=!session || currentPage!=="/responsibilities";
  $("library-view").hidden=!session || currentPage!=="/library";
  $("browser-page").hidden=!session || currentPage!=="/browser";
  $("terminal-page").hidden=!session || currentPage!=="/terminal";
  $("about-you-page").hidden=!session || currentPage!=="/about-you";
  $("agent-page").hidden=!session || currentPage!=="/agent";
  agentProfile?.setVisible(Boolean(session && currentPage==="/agent"));
  if (!preserveOptions || !session || currentPage!=="/") $("message-options").open=false;
  const pageTitles={"/agent":"Your Agent","/responsibilities":"Responsibilities","/library":"Library","/browser":"Browser","/terminal":"Terminal","/about-you":"About You"};
  document.title=!session || currentPage==="/" ? "Radhouse" : pageTitles[currentPage]+" · Radhouse";
  managementNavigation();
  if (currentPage!=="/responsibilities" || !session || openingHistory) { responsibilities?.cancel(); }
  else if (session?.features?.responsibilities!==true) { responsibilities?.renderDisabled(); }
  else { void responsibilities?.load(typeof location!=="undefined" ? location.hash : ""); }
  if (currentPage!=="/library") { library?.cancel(); }
  else if (session && !openingHistory) { void library?.load(); }
  if (currentPage!=="/browser" && !(integratedBrowser() && currentPage==="/")) { stopBrowser(); }
  else { void refreshBrowser(); }
  syncConversationWorkspace();
  if (currentPage!=="/terminal" || !session || openingHistory) { ownerTerminal?.hide(); }
  else { void ownerTerminal?.show(); }
  if (currentPage!=="/about-you" || !session || openingHistory) { aboutYou?.cancel(); }
  else { void aboutYou?.load(); }
  if (currentPage==="/" && session) {
    resizeMessage(); $("history-pane").scrollTop=followingLatest ? $("history-pane").scrollHeight : chatScroll;
  }
  if (focus) { $(currentPage==="/" ? "message" : currentPage.slice(1)+"-title").focus(); }
}
async function openMessage(requestId, push=true) {
  if (!session) return;
  if (push && typeof history!=="undefined") { history.pushState(null,"","/?message="+encodeURIComponent(requestId)); }
  showPage("/",false);
  const readingSession=session, pageEpoch=workspaceEpoch;
  try {
    if (!turnNodes.has(requestId)) {
      const result=await api("/chat/messages/"+encodeURIComponent(requestId));
      if (session!==readingSession || workspaceEpoch!==pageEpoch || currentPage!=="/") return;
      rememberTurn(result.turn); followingLatest=false; render();
    }
    const node=turnNodes.get(requestId)?.node;
    if (node) { followingLatest=false; node.tabIndex=-1; node.focus({preventScroll:true}); node.scrollIntoView({block:"start"}); updateLatest(); }
  } catch (error) { if (session===readingSession && workspaceEpoch===pageEpoch && currentPage==="/") { tell(error.message,refreshHistory); } }
}
window.addEventListener("popstate",()=>{
  if (!session) {
    currentPage=workspacePages.has(location.pathname) ? location.pathname : "/";
    return;
  }
  if (location.pathname===currentPage && currentPage==="/responsibilities") {
    responsibilities?.focusHash(location.hash);
    return;
  }
  showPage(location.pathname,false);
  const message=new URLSearchParams(location.search).get("message");
  if (currentPage==="/" && message) { void openMessage(message,false); }
});
window.addEventListener("hashchange",()=>{
  if (currentPage==="/responsibilities" && session) { responsibilities?.focusHash(location.hash); }
});
function key() { return "radhouse-chat-draft:"+session.username; }
let draftDatabase;
function database() {
  if (!draftDatabase) { draftDatabase=new Promise((resolve,reject) => {
    const request=indexedDB.open("radhouse-chat-drafts",1);
    request.onupgradeneeded=() => request.result.createObjectStore("drafts");
    request.onsuccess=() => resolve(request.result); request.onerror=() => reject(new Error("draft_storage_unavailable"));
  }); }
  return draftDatabase;
}
async function draftOperation(storageKey,value) {
  const db=await database();
  return new Promise((resolve,reject) => {
    const transaction=db.transaction("drafts",value===undefined ? "readonly" : "readwrite"), store=transaction.objectStore("drafts");
    const request=value===undefined ? store.get(storageKey) : store.put(value,storageKey);
    transaction.oncomplete=() => resolve(request.result);
    transaction.onerror=transaction.onabort=() => reject(new Error("draft_storage_unavailable"));
  });
}
let draftWrites=Promise.resolve(), draftRevision=0, savedSignature=null, draftWriteFailed=false;
let managementLeaving=false;
function snapshotSignature(value) {
  return JSON.stringify({...value,revision:undefined,
    attachments:value.attachments.map(file => ({...file,blob:undefined})),
    outbox:value.outbox ? {...value.outbox,phase:undefined,error:undefined,
      attachments:value.outbox.attachments.map(file => ({...file,blob:undefined}))} : null});
}
function saveState() {
  if (!session || openingHistory) { return Promise.resolve(); }
  draft.text=$("message").value;
  const saved=structuredClone({...draft,outbox}), signature=snapshotSignature(saved);
  // Merely checking history or signing out in an unchanged tab must not give
  // its older draft a fresh revision over another tab's newer user edits.
  if (signature===savedSignature && !draftWriteFailed) { return draftWrites; }
  savedSignature=signature;
  draftRevision=Math.max(draftRevision+1,Date.now());
  const storageKey=key(); saved.version=2; saved.revision=draftRevision;
  let fallback=false;
  try {
    localStorage.setItem(storageKey,JSON.stringify({version:2,revision:saved.revision,text:saved.text,
      attachments:saved.attachments.map(file => ({...file,blob:undefined})),
      has_files:!!(saved.attachments.length || saved.outbox?.attachments.length || saved.outbox?.missing_files),
      outbox:saved.outbox ? {...saved.outbox,attachments:saved.outbox.attachments.map(file => ({...file,blob:undefined}))} : null})); fallback=true;
  } catch { /* IndexedDB remains the authority when the text-only fallback fails. */ }
  draftWrites=draftWrites.catch(() => {}).then(() => draftOperation(storageKey,saved)).then(() => { draftWriteFailed=false; }).catch(() => {
    if (saved.attachments.length || saved.outbox?.attachments.length || !fallback) { draftWriteFailed=true; throw new Error("draft_storage_unavailable"); }
  });
  return draftWrites;
}
function persist() { const savingSession=session; return saveState().catch(() => { if (session===savingSession) { tell("draft_storage_unavailable",persist); } }); }
async function handleWorkspaceNavigation(event) {
  const link=event.target.closest("a");
  if (!link || event.button!==0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) { return; }
  event.preventDefault();
  const destination=new URL(link.href);
  if (!session || openingHistory || managementLeaving) { return; }
  if (["/",...workspacePages].includes(destination.pathname)) {
    void persist(); showPage(destination.pathname,true,true); return;
  }
  const leavingSession=session; managementLeaving=true;
  try {
    // Full-page navigation must not discard the only unsent original. Also
    // await edits/files queued while a previous IndexedDB write was pending.
    while (session===leavingSession && !openingHistory) {
      const saving=saveState(); await saving;
      if (session!==leavingSession || openingHistory) { return; }
      if (saving!==draftWrites || snapshotSignature({...draft,text:$("message").value,outbox})!==savedSignature) { continue; }
      location.assign(destination.href); return;
    }
  } catch { if (session===leavingSession) { tell("draft_storage_unavailable",persist); } }
  finally { managementLeaving=false; }
}
$("management-nav").addEventListener("click",handleWorkspaceNavigation);
document.addEventListener("click",event=>{if(event.target.closest?.("a.brand,.rh-header-portrait"))void handleWorkspaceNavigation(event);});
function releaseFile(file) { const url=previewUrls.get(file.file_id); if (url) { URL.revokeObjectURL(url); } previewUrls.delete(file.file_id); }
function releasePreviews() { for (const url of previewUrls.values()) { URL.revokeObjectURL(url); } previewUrls.clear(); }
function showLogin(expired=false) {
  skillPanel?.close();
  captureEpoch++; capturingContext=false;
  stopBrowser(); browserSuspended=false;
  lastBrowserStatus=null;updateBrowserChip();
  library?.clear(); chatExperience?.clear();
  aboutYou?.clear(); inferenceControls?.clear(); agentProfile?.clear(); responsibilities?.clear(); ownerTerminal?.dispose(); terminalContextWanted=false;
  window.RadhouseNavigation?.setResponsibilitiesAttention?.(0);
  assistantDisplayName="Your Agent";$("message-options").open=false;
  if (session) {
    $("username").value=session.username;
    // Keep the only original in this tab when browser storage is unavailable.
    // The signed-out UI is cleared; restoration uses the exact owner's key.
    if (!openingHistory) { retainedSnapshots.set(session.username,
      structuredClone({...draft,text:$("message").value,outbox,version:2,revision:draftRevision})); }
  }
  clearReplyStream(); stoppingReply=null;
  session=null; pendingLookup=null; releasePreviews(); draft=emptyDraft(); outbox=null; turns.clear(); turnNodes.clear(); draftSignature="";
  document.title="Radhouse";
  managementNavigation();
  busy=false; polling=false; filesLoading=false; openingHistory=false;
  $("messages").replaceChildren(); $("draft-files").replaceChildren(); $("message").value="";
  $("chat-view").hidden=true; $("logout").hidden=true; $("login-view").hidden=false; $("loading").hidden=true;
  $("library-view").hidden=true; $("browser-page").hidden=true; $("responsibilities-page").hidden=true;
  $("terminal-page").hidden=true; $("about-you-page").hidden=true; $("agent-page").hidden=true; updateTerminalChip();
  clearNotice(); if (expired) { tell("authentication_required"); }
}
async function api(path,body,initial=false,signal=undefined,method=undefined) {
  const requestingSession=session;
  const headers={};
  if(session?.features?.browser_control===true || session?.features?.terminal===true)headers["X-Radhouse-Browser-Tab"]=browserTab();
  if (body!==undefined) { headers["Content-Type"]="application/json"; if (session) { headers["X-Radhouse-CSRF"]=session.csrf_token; } }
  let response;
  try { response=await fetch(path,{method:method || (body===undefined ? "GET" : "POST"),headers,body:body===undefined ? undefined : JSON.stringify(body),signal}); }
  catch { throw new Error("network_error"); }
  if (!response.ok) {
    let value; try { value=await response.json(); } catch { value={}; }
    if (response.status===401 && session===requestingSession) { showLogin(!initial); }
    const error=new Error(value.error || "service_unavailable"); error.status=response.status; throw error;
  }
  return response.status===204 ? null : response.json();
}
function pendingTurn() { return [...turns.values()].find(turn => !terminal.has(turn.status)); }
function runningTurn() {
  return [...turns.values()].find(turn=>["queued","running","stopping"].includes(turn.status));
}
function clearReplyStream() {
  liveReply?.source?.close();
  liveReply=null;
}
// Display only public assistant messages and fixed activity labels. Tool
// previews, arguments, outputs and reasoning are never transcript content.
const replySteps=new Map([
  ["tool.started","Using a tool…"],["tool.completed","Reviewing the result…"],
  ["subagent.start","Working with another agent…"],["subagent.complete","Reviewing the result…"],
  ["run.steered","Applying your guidance…"],["run.stopping","Stopping…"],
  ["approval.request","Waiting for your approval"],["approval.responded","Continuing…"],
]);
function paintPartial(reply) {
  if(reply!==liveReply || !reply.step)return;
  const node=turnNodes.get(reply.id)?.node;
  if(!node)return;
  let preview=node.querySelector(".live-preview");
  if(!preview){
    preview=document.createElement("div");
    preview.className="assistant live-preview";
    const label=document.createElement("div");
    label.className="message-label rh-agent-label";
    const icon=agentMark("thinking");
    if(icon)label.append(icon);
    const identity=document.createElement("span");
    identity.className="assistant-name";
    identity.textContent=assistantDisplayName;
    const step=document.createElement("span");
    step.className="live-step";
    step.setAttribute("role","status");
    label.append(identity,step);
    const note=document.createElement("div"),answer=document.createElement("div");
    note.className="live-note";answer.className="live-answer";
    answer.setAttribute("aria-label",assistantDisplayName+" is replying");
    preview.append(label,note,answer);
    const pending=node.querySelector(".pending");
    if(pending)pending.hidden=true;
    node.append(preview);
  }
  const label=preview.querySelector(".live-step");
  if(label.textContent!==reply.step)label.textContent=reply.step;
  // Never interpret partial Markdown or add unfinished text to history/search.
  const note=preview.querySelector(".live-note"),answer=preview.querySelector(".live-answer");
  note.textContent=reply.note;note.hidden=!reply.note;
  answer.textContent=reply.text;answer.hidden=!reply.text;
  const pane=$("history-pane");
  if(followingLatest)pane.scrollTop=pane.scrollHeight;
  updateLatest();
}
function updatePartial(reply,event,data) {
  if(event==="message.delta"){
    if(typeof data.delta!=="string" || reply.text.length+data.delta.length>1048576)return false;
    if(!data.delta)return true;
    reply.text+=data.delta;reply.note="";reply.step="Writing…";
  }else if(event==="message.interim"){
    if(typeof data.text!=="string" || data.text.length>1048576)return false;
    if(data.already_streamed===true || reply.text.trimEnd().endsWith(data.text.trim()))return true;
    reply.note=data.text;reply.step="Working…";
  }else{
    reply.step=replySteps.get(event);
  }
  reply.activity=Date.now();
  if(!reply.paintPending){
    reply.paintPending=true;
    requestAnimationFrame(()=>{reply.paintPending=false;paintPartial(reply);});
  }
  return true;
}
function watchReply(turn) {
  if(!turn || !session?.features?.reply_streaming || !window.EventSource){
    clearReplyStream();
    return;
  }
  if(liveReply?.id===turn.request_id){
    // A fresh receipt can replace a pending row (e.g. after Stop).
    if(liveReply.step && !turnNodes.get(liveReply.id)?.node.querySelector(".live-preview"))paintPartial(liveReply);
    return;
  }
  clearReplyStream();
  const reply={id:turn.request_id,text:"",note:"",step:"",activity:Date.now(),lastSeq:-1,run:null};
  liveReply=reply;
  // Only the durable receipt owns completion, partial cancellation and queued
  // follow-ups. Closing an EventSource is never a cancellation request.
  function reconcile(event){
    if(reply!==liveReply || !reply.source)return;
    reply.source.close();
    reply.source=null;
    if(event?.type==="run.error"){
      let error;
      try{error=JSON.parse(event.data).error;}catch{ /* reconcile via authenticated history */ }
      if(error==="authentication_required"){showLogin(true);return;}
    }
    if(reply.step || event?.type==="replay.truncated"){
      reply.step=event?.type==="replay.truncated" ? "Earlier text unavailable. Waiting for the saved reply…" : "Checking for the saved reply…";
      paintPartial(reply);
    }
    void pollReply();
  }
  let source;
  try{source=reply.source=new EventSource("/chat/messages/"+encodeURIComponent(reply.id)+"/events");}
  catch{return;}
  source.onerror=reconcile;
  source.addEventListener("run.error",reconcile);
  source.addEventListener("replay.truncated",reconcile);
  for(const state of terminal)source.addEventListener("run."+state,reconcile);
  function receive(event){
    if(reply!==liveReply || !reply.source)return;
    let data;
    try{data=JSON.parse(event.data);}catch{return reconcile();}
    if(data?.request_id!==reply.id || data.event!==event.type)return reconcile();
    if(data.run_id!=null){
      if(typeof data.run_id!=="string" || !data.run_id || (reply.run && data.run_id!==reply.run))return reconcile();
      reply.run=data.run_id;
    }
    if(data.seq!=null){
      if(!Number.isSafeInteger(data.seq)||data.seq<0)return reconcile();
      if(data.seq<=reply.lastSeq)return;
      reply.lastSeq=data.seq;
    }
    if(!updatePartial(reply,event.type,data))reconcile();
  }
  for(const name of ["message.delta","message.interim",...replySteps.keys()])source.addEventListener(name,receive);
}
async function stopCurrentReply() {
  const turn=runningTurn();
  if(!session?.features?.reply_stop || !turn || stoppingReply || turn.status==="stopping")return;
  const attempt={id:turn.request_id,session};
  stoppingReply=attempt;
  controls();
  try {
    const data=await api("/chat/messages/"+encodeURIComponent(attempt.id)+"/stop",{});
    if(session===attempt.session)accept(data);
  } catch {
    if(session===attempt.session && runningTurn()?.request_id===attempt.id){
      tell("reply_stop_unavailable",refreshHistory);
    }
  } finally {
    if(stoppingReply===attempt){stoppingReply=null;controls();}
  }
}
$("stop-reply").addEventListener("click",stopCurrentReply);
function rememberTurn(turn) {
  const saved=turns.get(turn.seq);
  // Terminal receipts are immutable on the server. A delayed poll or history
  // response must not undo an acknowledged completion or follow-up cancellation.
  if (saved && !terminal.has(turn.status) && (terminal.has(saved.status) ||
      saved.status==="stopping" || (["running","queued"].includes(saved.status) &&
      ["waiting","awaiting_dispatch"].includes(turn.status)))) { turn=saved; }
  turns.set(turn.seq,turn);
  if (outbox?.request_id===turn.request_id) { outbox.attachments.forEach(releaseFile); outbox=null; persist(); }
}
async function reconcilePending(data) {
  const pending=pendingTurn();
  if (!session || !pending || pendingLookup || !data.turns.some(turn => turn.seq>pending.seq) ||
      data.turns.some(turn => turn.request_id===pending.request_id)) { return; }
  const lookup={request_id:pending.request_id,session}; pendingLookup=lookup;
  try {
    const receipt=await api("/chat/messages/"+encodeURIComponent(lookup.request_id));
    if (session!==lookup.session) { return; }
    rememberTurn(receipt.turn); render(); void refreshBrowser();
  } catch (error) { if (session===lookup.session) { tell(error.message,refreshHistory); } }
  finally { if (pendingLookup===lookup) { pendingLookup=null; } }
}
function accept(data,older=false,latest=false,requestedBefore=olderBefore) {
  const cachedLatest=[...turns.keys()].reduce((max,seq) => Math.max(max,seq),0);
  const disjointLatest=!older && cachedLatest && data.turns.length && data.turns[0].seq>cachedLatest &&
    !data.turns.some(turn => turns.has(turn.seq));
  if (outbox && outbox.request_id===data.accepted_request_id) { outbox.attachments.forEach(releaseFile); outbox=null; persist(); }
  for (const turn of data.turns) { rememberTurn(turn); }
  // A new latest page can be separated from an already-loaded older range.
  // Reopen pagination at that page so every intervening message stays reachable.
  if (older ? requestedBefore===olderBefore : !olderLoaded || disjointLatest) { olderBefore=data.older_before; }
  if (older) { olderLoaded=true; }
  if (["network_error","conversation_unavailable","assistant_unavailable"].includes(noticeCode)) { clearNotice(); }
  render({older,latest});
  if (!older) { void refreshBrowser(); }
  if (!older) { reconcilePending(data); }
}
function fileKind(file) {
  const extension=file.name.split(".").pop().toLowerCase();
  if (["png","jpg","jpeg","webp"].includes(extension) || ["image/png","image/jpeg","image/webp"].includes(file.type)) { return "image"; }
  if (["wav","mp3","m4a","ogg","flac","webm"].includes(extension)) { return "audio"; }
  return ["pdf","docx","xlsx","pptx"].includes(extension) ? "document" : "file";
}
function sizeLabel(bytes) {
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 * 1024) return Math.round(bytes / 1024) + " KB";
  return (bytes / 1024 / 1024).toFixed(1) + " MB";
}
function previewUrl(file) { if (!(file.blob instanceof Blob)) { return null; } if (!previewUrls.has(file.file_id)) { previewUrls.set(file.file_id,URL.createObjectURL(file.blob)); } return previewUrls.get(file.file_id); }
const documentTypes={pdf:{icon:"pdf",label:"PDF"},docx:{icon:"word",label:"Word"},xlsx:{icon:"excel",label:"Excel"},pptx:{icon:"powerpoint",label:"PowerPoint"}};
function readingLabel(file) {
  if (file.reading_state==="available") { return "Available to the assistant"; }
  if (file.reading_state==="excerpt") { return "Text excerpt shared"; }
  if (file.reading_state!=="not_read") { return null; }
  return ({document_encrypted:"Password-protected; original saved",document_needs_ocr:"No readable text; original saved",
    audio_transcription_not_configured:"Audio saved; transcription isn’t connected",audio_no_speech:"No speech found; original saved",
    image_transport_unavailable:"Image saved; not provided to the assistant",reading_budget:"Original saved; not included in this reply"})[file.reading_error] || "Original saved; assistant access pending";
}
function fileVisual(file, url, type) {
  if (file.kind==="image" && url || type) {
    const img=document.createElement("img"); img.className="file-visual "+(type ? "document-icon" : "image-preview");
    img.src=type ? "/icons/"+type.icon+".svg" : url; img.alt=type ? type.label+" document" : file.name; return img;
  } else { const icon=document.createElement("span"); icon.className="file-visual file-generic"; icon.textContent=file.kind==="audio" ? "♫" : "▤"; icon.setAttribute("aria-hidden","true"); return icon; }
}
function fileInfo(file, url, removable, type) {
  const info=document.createElement("div"); info.className="file-info";
  const name=document.createElement(removable || !url ? "span" : "a"); name.className="file-name"; name.textContent=file.name;
  if (!removable && url) { name.href=file.blob ? url : url+"?download=true"; name.setAttribute("download",file.name); }
  const detail=document.createElement("span"); detail.className="file-detail"; detail.textContent=(type?.label || file.kind)+" · "+sizeLabel(file.size); info.append(name,detail);
  const label=readingLabel(file);
  if (label) { const reading=document.createElement("span"); reading.className="file-detail"+(file.reading_state==="not_read" ? " file-warning" : ""); reading.textContent=label; info.append(reading); }
  if (file.kind==="audio" && url) {
    const playback=document.createElement("details"), summary=document.createElement("summary"), audio=document.createElement("audio");
    playback.dataset.detail="audio"; summary.textContent="Play audio"; audio.controls=true; audio.preload="none"; audio.src=url; audio.setAttribute("aria-label",file.name); playback.append(summary,audio); info.append(playback);
  }
  if (file.transcript) {
    const transcript=document.createElement("details"), summary=document.createElement("summary"), text=document.createElement("p");
    transcript.dataset.detail="transcript"; summary.textContent="Audio transcript"; text.textContent=file.transcript; transcript.append(summary,text); info.append(transcript);
  }
  return info;
}
function fileCard(file,url,removable) {
  const card=document.createElement("div"); card.className="attachment";
  const extension=file.name.split(".").pop().toLowerCase(), type=Object.hasOwn(documentTypes,extension) ? documentTypes[extension] : null;
  card.append(fileVisual(file, url, type));
  const info = fileInfo(file, url, removable, type);
  card.append(info);
  if (removable) {
    const remove=document.createElement("button"); remove.type="button"; remove.className="remove-file"; remove.textContent="×"; remove.setAttribute("aria-label","Remove "+file.name);
    remove.dataset.removeFile="true"; remove.disabled=capturingContext || openingHistory;
    remove.addEventListener("click",() => { if(capturingContext || openingHistory){return;}releaseFile(file); draft.attachments=draft.attachments.filter(a => a.file_id!==file.file_id); persist(); render(); $("attach").focus(); }); card.append(remove);
  }
  return card;
}
function attachmentList(turn) {
  const files=document.createElement("div"); files.className="attachments";
  const attachments=turn.attachments || [];
  const append=(target,file) => target.append(fileCard(file,turn.local ? previewUrl(file) : "/chat/messages/"+turn.request_id+"/attachments/"+file.position,false));
  attachments.slice(0,3).forEach(file => append(files,file));
  if (attachments.length>3) {
    const more=document.createElement("details"), summary=document.createElement("summary"), rest=document.createElement("div");
    more.className="attachment-list-more"; more.dataset.detail="more"; summary.textContent=(attachments.length-3)+" more files"; rest.className="attachments";
    attachments.slice(3).forEach(file => append(rest,file)); more.append(summary,rest); files.append(more);
  }
  return files;
}
// Presentation cues use known reply states; they do not infer VM activity.
function agentMark(state) {
  const icon=window.RadhouseIcons?.create("agent");
  if(icon)window.RadhouseIcons.setAgentState(icon,state);
  return icon;
}
function replyAgentState(turn) {
  if(turn.error || ["failed","interrupted","cancelled"].includes(turn.status))return "error";
  if(turn.status==="completed")return "complete";
  return ["awaiting_dispatch","waiting"].includes(turn.status) ? "waiting" : "thinking";
}
function assistantReply(turn) {
  const reply=document.createElement("div"); reply.className="assistant";
  const name=document.createElement("p"), answer=document.createElement("div"), copy=document.createElement("button"); name.className="message-label rh-agent-label";
  const identity=document.createElement("span");identity.className="assistant-name";identity.textContent=assistantDisplayName;name.append(identity);
  const icon=agentMark(replyAgentState(turn));if(icon)name.prepend(icon);
  answer.className="answer"; answer.append(window.RadhouseFormat.render(turn.output || "")); copy.type="button"; copy.className="copy-answer"; copy.dataset.label="Copy"; copy.dataset.copyKind="answer"; copy.dataset.accessibleLabel="Copy answer"; copy.setAttribute("aria-label","Copy answer"); copy.textContent="Copy"; copy.hidden=!turn.output;
  window.RadhouseIcons?.decorate(copy,"clipboard","Copy",{compact:true,accessibleLabel:"Copy answer"});
  copy.addEventListener("click",() => window.RadhouseFormat.copyText(turn.output,copy)); reply.append(name,answer);
  if (turn.shared_files?.length) {
    const files=document.createElement("div"); files.className="attachments";
    turn.shared_files.forEach(file=>files.append(fileCard(file,file.download_url,false))); reply.append(files);
  }
  if (turn.output && ["failed","cancelled"].includes(turn.status)) {
    const notice=document.createElement("p"); notice.className="turn-error";
    notice.textContent=turn.status==="cancelled" ? "Reply stopped." : "Reply ended before finishing."; reply.append(notice);
  }
  if (turn.output) {
    const actions=document.createElement("div"); actions.className="reply-actions";
    if(session?.features?.skills && turn.status==="completed")skillPanel?.offer(actions,turn.output);
    actions.append(copy);
    if(chatExperience) { actions.append(chatExperience.replyAction(turn)); }
    reply.append(actions);
  }
  return reply;
}
function turnStatusText(turn) {
  if (turn.error) return explanations[turn.error] || "This message needs attention. Its text and files are kept.";
  if (turn.local) {
    if (turn.phase === "uploading") return "Uploading files…";
    if (turn.phase === "checking") return "Checking your saved message…";
    return "Sending…";
  }
  if (turn.status === "waiting") return turn.error ? "Your follow-up is saved. Waiting for the assistant to become available…" : "Saved · Waiting for the current reply to finish…";
  if (turn.status === "awaiting_dispatch") return "Your message is saved. Preparing the reply…";
  return "Radhouse is replying…";
}
function pendingReply(block, turn) {
  const status=document.createElement("p"); status.className=turn.error ? "turn-error" : "pending";
  status.textContent = turnStatusText(turn);
  if(!turn.local){const icon=agentMark(replyAgentState(turn));if(icon){status.prepend(icon);status.classList.add("rh-agent-label");}}
  block.append(status);
  if (turn.local && turn.phase==="uploading") { const progress=document.createElement("p"); progress.className="sending-files"; progress.dataset.uploadProgress=""; block.append(progress); }
  if (turn.local && turn.error) {
    const retry=document.createElement("button"); retry.className="retry"; retry.dataset.outgoing="true"; retry.textContent="Retry message"; retry.addEventListener("click",retryOutgoing); block.append(retry);
    if (!turn.transmitted) { const edit=document.createElement("button"); edit.className="retry"; edit.textContent="Edit message"; edit.addEventListener("click",editOutgoing); block.append(edit); }
  } else if (!turn.local && turn.status==="waiting") {
    const cancel=document.createElement("button"); cancel.className="retry"; cancel.textContent="Cancel follow-up";
    cancel.addEventListener("click",async () => {
      const cancellingSession=session;
      cancel.disabled=true;
      try { const data=await api("/chat/messages/"+turn.request_id+"/cancel",{}); if(session===cancellingSession)accept(data); }
      catch(error) { if(session===cancellingSession)tell(error.message,refreshHistory); }
      finally { cancel.disabled=false; }
    }); block.append(cancel);
  } else if (!turn.local && turn.status==="awaiting_dispatch" && turn.error!=="reply_recovery_required") {
    const retry=document.createElement("button"); retry.className="retry"; retry.textContent="Retry message"; retry.addEventListener("click",() => retrySaved(turn.request_id)); block.append(retry);
  }
}
function makeTurn(turn) {
  const block=document.createElement("article"); block.className="turn"; block.dataset.requestId=turn.request_id;
  const label=document.createElement("p"), text=document.createElement("p"); label.className="message-label"; label.textContent="You";
  if(turn.created_at){
    const date=new Date(typeof turn.created_at === "number" ? turn.created_at * 1000 : turn.created_at);
    if(Number.isFinite(date.getTime())){const stamp=document.createElement("time");stamp.className="turn-time";stamp.dateTime=date.toISOString();stamp.textContent=date.toLocaleString(undefined,{month:"short",day:"numeric",hour:"numeric",minute:"2-digit"});label.append(stamp);}
  }
  text.className="message-text"; text.textContent=turn.text; block.append(label,text);
  if (turn.plugin_grant) {
    const permission=document.createElement("p");permission.className="message-label";
    permission.textContent="Allowed for this message · "+turn.plugin_grant.split("@")[0]+" · "+turn.plugin_grant.split(":")[1];
    block.append(permission);
  }
  if (turn.inference) {
    const settings=document.createElement("p"); settings.className="message-label";
    const info=inferenceControls?.summary(turn.inference);
    settings.textContent=info ? info.text : ((turn.inference.provider==="custom:openai" ? "OpenAI · Cloud · " : "") + (turn.inference.model || "Default model") + (turn.inference.thinking!=="default" ? " · Thinking: "+turn.inference.thinking : ""));
    block.append(settings);
  }
  if (turn.terminal_context) {
    const details=document.createElement("details"), summary=document.createElement("summary"), excerpt=document.createElement("pre");
    summary.textContent="Shared terminal excerpt"; excerpt.textContent=turn.terminal_context.text;
    excerpt.className="message-text"; details.append(summary,excerpt); block.append(details);
  }
  if (turn.attachments?.length) { block.append(attachmentList(turn)); }
  if (turn.output || turn.shared_files?.length) { block.append(assistantReply(turn)); }
  if (!turn.output && (turn.error || !terminal.has(turn.status) || !turn.shared_files?.length)) { pendingReply(block, turn); }
  return block;
}

function scrollAnchor() {
  const top=$("history-pane").getBoundingClientRect().top;
  for (const node of $("messages").children) { const r=node.getBoundingClientRect(); if (r.bottom>top) { return {id:node.dataset.requestId,offset:r.top-top}; } }
  return null;
}
function updateLatest() { $("latest").hidden=followingLatest || $("history-pane").scrollHeight<=$("history-pane").clientHeight+80; }
function replaceSavedTurn(turn, signature, saved) {
  const node=makeTurn(turn);
  if (saved) {
    const open=[...saved.node.querySelectorAll("details")].map(d => d.open);
    [...node.querySelectorAll("details")].forEach((d,i) => { d.open=!!open[i]; }); saved.node.replaceWith(node);
  }
  saved={signature,node}; turnNodes.set(turn.request_id,saved);
  return saved;
}
function renderHistory({older=false,latest=false}={}) {
  const pane=$("history-pane"), anchor=scrollAnchor();
  const ordered=[...turns.values()].sort((a,b) => a.seq-b.seq);
  if (outbox) { ordered.push({...outbox,local:true}); }
  let preceding=null;
  const current=new Set();
  for (const turn of ordered) {
    current.add(turn.request_id);
    const signature=JSON.stringify({...turn,attachments:turn.attachments?.map(file => ({...file,blob:undefined}))});
    let saved=turnNodes.get(turn.request_id);
    if (saved?.signature!==signature) {
      saved = replaceSavedTurn(turn, signature, saved);
    }
    const expected=preceding ? preceding.nextSibling : $("messages").firstChild;
    if (saved.node!==expected) { $("messages").insertBefore(saved.node,expected); }
    preceding=saved.node;
  }
  for (const [id,saved] of turnNodes) { if (!current.has(id)) { saved.node.remove(); turnNodes.delete(id); } }
  $("empty").hidden=ordered.length>0; $("older").hidden=!olderBefore;
  if (latest || followingLatest && !older) { followingLatest=true; pane.scrollTop=pane.scrollHeight; }
  else if (anchor && turnNodes.has(anchor.id)) { pane.scrollTop+=turnNodes.get(anchor.id).node.getBoundingClientRect().top-pane.getBoundingClientRect().top-anchor.offset; }
  updateLatest(); chatExperience?.update(ordered);
}
function renderDraft() {
  const signature=draft.attachments.map(a => a.file_id).join(":");
  if (signature!==draftSignature) { $("draft-files").replaceChildren(...draft.attachments.map(file => fileCard(file,previewUrl(file),true))); draftSignature=signature; }
}
function resizeMessage() { const input=$("message"); input.style.height="auto"; input.style.height=Math.min(input.scrollHeight,Math.min(180,innerHeight*.24))+"px"; }
function replyStatus(pending) {
  if (filesLoading) return "Adding files…";
  if (busy) return outbox?.phase === "uploading" ? "Uploading…" : "Sending…";
  if(!pending)return "";
  if(stoppingReply?.id===pending.request_id || pending.status==="stopping")return "Stopping reply…";
  return pending.status==="waiting" ? "Follow-ups are waiting…" : assistantDisplayName+" is replying…";
}
function updateAgentStatus(pending) {
  if(pending){window.RadhouseNavigation?.setAgentState?.(replyAgentState(pending),replyStatus(pending));return;}
  const latest=[...turns.values()].sort((a,b)=>b.seq-a.seq)[0];
  const failed=latest && ["failed","cancelled","interrupted"].includes(latest.status);
  window.RadhouseNavigation?.setAgentState?.(failed ? "error" : "ready",failed ? "Last reply needs attention" : "Ready");
}
function renderReplyStatus(pending) {
  const status=$("reply-status"),text=replyStatus(pending);
  const showAgent=pending && !pending.local && !filesLoading && !busy;
  // Preserve the same SVG through polling so ongoing state motion stays smooth.
  let icon=status.querySelector('.rh-icon[data-icon="agent"]'),label=status.querySelector("span");
  if(!label){label=document.createElement("span");status.replaceChildren(label);}
  label.textContent=text;
  if(showAgent){
    if(!icon){icon=agentMark(replyAgentState(pending));if(icon)status.prepend(icon);}
    if(icon)window.RadhouseIcons.setAgentState(icon,replyAgentState(pending));
  }else icon?.remove();
  if(!$("empty").querySelector(":scope > .rh-icon")&&!emptyPortrait){const idle=agentMark("idle");if(idle)$("empty").prepend(idle);}
}
function controls() {
  const pending=pendingTurn(), tooLong=!messageFits($("message").value), hasContent=!!($("message").value.trim() || draft.attachments.length);
  const active=runningTurn(), stop=$("stop-reply");
  stop.hidden=!session?.features?.reply_stop || !active;
  stop.disabled=!!stoppingReply || active?.status==="stopping";
  if(noticeCode==="reply_stop_unavailable" && !active)clearNotice();
  watchReply(active);
  $("message").disabled=openingHistory || capturingContext;
  $("send").disabled=busy || filesLoading || !!outbox || tooLong || !hasContent || openingHistory;
  $("attach").disabled=filesLoading || openingHistory || capturingContext; $("attach-text").disabled=filesLoading || openingHistory || capturingContext; $("long-text").hidden=!tooLong;
  inferenceControls?.setDisabled(busy || openingHistory);
  $("inference-controls").hidden=session?.features?.inference!==true;
  $("plugin-tool").disabled=busy || openingHistory || capturingContext;
  if(skillPanel)$("chat-skills").hidden=!session?.features?.skills;
  $("message-options").hidden=!session || ($("plugin-choice").hidden && !["browser_control","terminal","inference","skills"].some(feature=>session.features?.[feature]===true));
  updateAgentStatus(pending);
  document.querySelectorAll("[data-remove-file]").forEach(button=>{button.disabled=capturingContext || openingHistory;});
  if(window.RadhouseIcons){window.RadhouseIcons.decorate($("send"),"send",busy ? "Sending…" : "Send");window.RadhouseIcons.busy($("send"),busy);}
  else $("send").textContent=busy ? "Sending…" : "Send";
  renderReplyStatus(pending);
  document.querySelectorAll(".retry,#notice-action").forEach(button => { button.disabled=busy || openingHistory; });
  resizeMessage();
  updateBrowserChip();
  updateTerminalChip();
}
function render(options) { renderHistory(options); renderDraft(); controls(); }
function migrateFile(file) {
  if (file.blob instanceof Blob) { return {...file,file_id:file.file_id || crypto.randomUUID()}; }
  if (file.content===undefined) { return file; } // Text-only recovery preserves immutable file references, never omits them.
  const bytes=Uint8Array.from(atob(file.content),c => c.codePointAt(0));
  return {...file,content:undefined,blob:new Blob([bytes],{type:file.type}),file_id:crypto.randomUUID()};
}
function recoveredSnapshot(stored,fallback) {
  const revision=value => Number.isSafeInteger(value?.revision) && value.revision>=0 ? value.revision : 0;
  draftRevision=Math.max(draftRevision,revision(stored),revision(fallback));
  if (!fallback) { return stored; }
  const chosen=stored && revision(stored)>=revision(fallback) ? stored : fallback;
  // The newest snapshot owns text/request state. Either store or this tab may
  // retain its immutable originals after a failed write; never restore removals.
  const originals=new Map([...(stored?.attachments || []),...(stored?.outbox?.attachments || []),
    ...(fallback.attachments || []),...(fallback.outbox?.attachments || [])]
    .filter(file => file.file_id && file.blob instanceof Blob).map(file => [file.file_id,file.blob]));
  const files=values => (values || []).map(file => !(file.blob instanceof Blob) && originals.has(file.file_id) ? {...file,blob:originals.get(file.file_id)} : file);
  return {...chosen,attachments:files(chosen.attachments),
    outbox:chosen.outbox ? {...chosen.outbox,attachments:files(chosen.outbox.attachments)} : null};
}
function restoreSnapshot(saved) {
  if (saved && typeof saved.text==="string") {
    if (saved.version===2) { draft={text:saved.text,attachments:(saved.attachments || []).map(migrateFile)}; outbox=saved.outbox; }
    else if (saved.request_id) { outbox={text:saved.text,request_id:saved.request_id,attachments:(saved.attachments || []).map(migrateFile),transmitted:true,legacy:true}; }
    else { draft={text:saved.text,attachments:(saved.attachments || []).map(migrateFile)}; }
    if (outbox) {
      // Earlier text-only recovery records did not retain file IDs. Never retry these as a text-only message.
      if (saved.version!==2 && saved.has_files && !outbox.attachments.length) { outbox.missing_files=true; }
      outbox.attachments=outbox.attachments.map(migrateFile); outbox.phase="checking"; outbox.error=null;
    }
  }
}
function currentOpening(openingSession,generation) {
  return session===openingSession && openingGeneration===generation;
}
let openingGeneration=0;
async function finishOpening(openingSession,generation) {
  if (!currentOpening(openingSession,generation)) { return; }
  openingHistory = false;
  if (outbox) { outbox.phase = "failed"; outbox.error = "network_error"; }
  await persist();
  if (!currentOpening(openingSession,generation)) { return; }
  if (!draftWriteFailed) retainedSnapshots.delete(openingSession.username);
  render(); void refreshBrowser();
  // This refresh completes the initial load. The owner may already be using the menu.
  showPage(currentPage,false,false,{preserveOptions:true});
  if (openingSession?.features?.responsibilities===true && currentPage!=="/responsibilities") {
    void responsibilities?.refreshAttention();
  }
  const message=typeof location!=="undefined" ? new URLSearchParams(location.search).get("message") : null;
  if (currentPage==="/" && message) { void openMessage(message,false); }
  if (currentPage==="/" && !message && !$("message-options").open && !matchMedia("(pointer:coarse)").matches) $("message").focus();
}
async function loadPluginChoices(openingSession,generation) {
  const group=$("plugin-choice"), picker=$("plugin-tool");
  if(!group || !picker)return;
  group.hidden=true;
  picker.value="";
  if(!openingSession?.features?.connections)return;
  try {
    const data=await api("/connections/grants");
    if(!currentOpening(openingSession,generation))return;
    picker.replaceChildren(new Option("No plugin tools",""));
    for(const grant of data.grants) {
      picker.append(new Option(grant.split("@")[0]+" · "+grant.split(":")[1],grant));
    }
    group.hidden=data.grants.length===0;
    if(!group.hidden)$("message-options").hidden=false;
  } catch { /* A missing grant can never broaden the tools on a message. */ }
}
async function openConversation() {
  skillPanel?.close();
  stopBrowser(); browserSuspended=false;
  clearReplyStream(); stoppingReply=null;
  const openingSession=session, generation=++openingGeneration; openingHistory=true; followingLatest=true; olderLoaded=false; olderBefore=null;
  turns.clear(); turnNodes.clear(); $("messages").replaceChildren(); draftSignature=""; draft=emptyDraft(); outbox=null;
  $("login-view").hidden=true; $("logout").hidden=false; $("loading").hidden=true;
  showPage(currentPage);
  if(session.features?.inference===true) { void inferenceControls?.load(); }
  void loadPluginChoices(openingSession,generation);
  void agentProfile?.load();
  controls();
  const storageKey=key(); let stored, fallback;
  try { stored=await draftOperation(storageKey); } catch { /* Recover through the text fallback or this tab’s retained originals. */ }
  if (!currentOpening(openingSession,generation)) { return; }
  try { fallback=JSON.parse(localStorage.getItem(storageKey) || "null"); } catch { /* Invalid or blocked fallback storage cannot replace retained originals. */ }
  const retained=retainedSnapshots.get(openingSession.username);
  const saved=recoveredSnapshot(recoveredSnapshot(stored,fallback),retained);
  if (saved?.has_files && [...(saved.attachments || []),...(saved.outbox?.attachments || [])].some(file => !(file.blob instanceof Blob))) { tell("draft_storage_unavailable",persist); }
  if (!currentOpening(openingSession,generation)) { return; }
  restoreSnapshot(saved);
  savedSignature=snapshotSignature({...draft,outbox}); draftWriteFailed=!!retained;
  $("message").value=draft.text; render({latest:true});
  try { const data=await api("/chat/history"); if (currentOpening(openingSession,generation)) { accept(data,false,true); } }
  catch (error) { if (currentOpening(openingSession,generation)) { tell(error.message,refreshHistory); } }
  finally { await finishOpening(openingSession,generation); }
}

async function refreshHistory() {
  if (busy || !session) { return; }
  const readingSession=session;
  try {
    const fresh=await api("/auth/session");
    if (session!==readingSession) { return; }
    Object.assign(readingSession,fresh); managementNavigation(); clearNotice();
    const data=await api("/chat/history"); if (session===readingSession) { accept(data); }
  } catch (error) { if (session===readingSession) { tell(error.message,refreshHistory); } }
}
function progress(file,loaded,total,sendingSession) {
  if (session!==sendingSession) { return; }
  const box=outbox; if (!box) { return; }
  const target=document.querySelector("[data-upload-progress]");
  if (target) { target.textContent=file.name+" · "+(total ? Math.round(loaded/total*100)+"% transferred" : sizeLabel(loaded)+" transferred"); }
}
async function uploadBrowserOriginal(blob, privateFile) {
  const file={file_id:crypto.randomUUID(),name:blob.name,size:blob.size,blob};
  await uploadOriginal(file,session,privateFile); return file.file_id;
}
async function uploadOriginal(file, sendingSession, privateFile=false) {
  let receipt;
  try { receipt=await api("/chat/files/"+file.file_id); }
  catch (error) { if (error.status!==404) { throw error; } }
  if (session!==sendingSession) { throw new Error("authentication_required"); }
  if (!receipt && !(file.blob instanceof Blob)) { throw new Error("original_unavailable"); }
  if (!receipt) { receipt=await new Promise((resolve,reject) => {
    const request=new XMLHttpRequest(); request.open("PUT","/chat/files/"+file.file_id+"?name="+encodeURIComponent(file.name)+(privateFile ? "&private=true" : ""));
    request.setRequestHeader("Content-Type","application/octet-stream"); request.setRequestHeader("X-Radhouse-CSRF",sendingSession.csrf_token);
    request.upload.onprogress=event => progress(file,event.loaded,event.lengthComputable ? event.total : 0,sendingSession);
    request.onerror=request.onabort=() => reject(new Error("network_error"));
    request.onload=() => {
      let value; try { value=JSON.parse(request.responseText); } catch { value={}; }
      if (request.status>=200 && request.status<300) { resolve(value); }
      else { if (request.status===401 && session===sendingSession) { showLogin(true); } const error=new Error(value.error || "file_storage_unavailable"); error.status=request.status; reject(error); }
    };
    progress(file,0,file.size,sendingSession); request.send(file.blob);
  }); }
  if (receipt.name!==file.name || receipt.size!==file.size) { throw new Error("attachment_conflict"); }
  file.uploaded=true;
}
async function prepareOutgoingFiles(box, sendingSession) {
  if (box.legacy) {
    try { const data=await api("/chat/messages/"+box.request_id+"/retry",{}); if (session===sendingSession) { accept(data); } return false; }
    catch (error) { if (error.status!==404) { throw error; } box.transmitted=false; }
  }
  if (box.missing_files) { throw new Error("original_unavailable"); }
  for (const file of box.attachments) {
    box.phase="uploading"; render(); await uploadOriginal(file,sendingSession);
    if (session!==sendingSession) { return false; }
    await saveState();
  }
  return true;
}
async function recoverOutgoing(box, sendingSession, error) {
  if (session===sendingSession && outbox===box) {
    box.phase="failed"; box.error=error.message;
    if (["browser_context_changed","browser_context_unavailable","plugin_unavailable"].includes(error.message)) {
      // An earlier attempt may already have saved this request. Only unlock
      // editing when a receipt lookup confirms there is no saved message.
      try {
        const receipt=await api("/chat/messages/"+encodeURIComponent(box.request_id));
        if (session===sendingSession && outbox===box) { rememberTurn(receipt.turn); }
      } catch (receiptError) {
        if (session===sendingSession && outbox===box && receiptError.status===404) { box.transmitted=false; }
      }
      if (session!==sendingSession || outbox!==box) { return; }
      if (error.message==="plugin_unavailable") {
        void loadPluginChoices(sendingSession,openingGeneration);
      }
    }
    if ([413,422].includes(error.status) || ["reply_pending","inference_catalog_unavailable",
      "inference_model_unavailable","inference_thinking_unavailable","inference_selection_changed",
      "terminal_context_unavailable"].includes(error.message)) { box.transmitted=false; }
    await persist();
    if (["csrf_denied","request_origin_denied"].includes(error.message)) { tell(error.message,refreshHistory); }
    try { const data=await api("/chat/history"); if (session===sendingSession) { accept(data); } } catch { /* The failed outbox and its retry identity are already retained. */ }
  }
}
async function transmit(box) {
  if (busy || !session || outbox!==box) { return; }
  const sendingSession=session; busy=true; box.error=null; clearNotice(); box.phase="sending"; render({latest:true});
  try {
    const credentials=await api("/auth/session");
    if (session!==sendingSession) { return; }
    Object.assign(sendingSession,credentials); managementNavigation();
    await saveState();
    if (session!==sendingSession) { return; }
    if (!await prepareOutgoingFiles(box, sendingSession)) return;
    box.phase="sending"; box.transmitted=true; await saveState(); render();
    if (session!==sendingSession) { return; }
    const data=await api("/chat/messages",{request_id:box.request_id,text:box.text,attachments:box.attachments.map(a => a.file_id),
      ...(box.inference ? {inference:box.inference} : {}),
      ...(box.plugin_grant ? {plugin_grant:box.plugin_grant} : {}),
      ...(box.terminal_context ? {terminal_context:box.terminal_context} : {}),
      ...(box.browser_context ? {browser_context:box.browser_context} : {}),
      ...(box.use_previous_browser ? {use_previous_browser:true} : {})});
    if (session===sendingSession) { accept(data); }
  } catch (error) {
    await recoverOutgoing(box, sendingSession, error);
  } finally { if (session===sendingSession) { busy=false; render(); } }
}
function retryOutgoing() { if (outbox) { transmit(outbox); } }
async function retrySaved(requestId) {
  if (busy || !session) { return; }
  const sendingSession=session; busy=true; clearNotice(); controls();
  try {
    const credentials=await api("/auth/session");
    if (session!==sendingSession) { return; }
    Object.assign(sendingSession,credentials); managementNavigation();
    const data=await api("/chat/messages/"+requestId+"/retry",{}); if (session===sendingSession) { accept(data); }
  }
  catch (error) { if (session===sendingSession) { tell(error.message,refreshHistory); } }
  finally { if (session===sendingSession) { busy=false; render(); } }
}
function editOutgoing() {
  if (!outbox || outbox.transmitted || busy) { return; }
  const missingFiles=outbox.missing_files;
  draft.text=[outbox.text,$("message").value].filter(Boolean).join("\n\n");
  draft.attachments=[...outbox.attachments,...draft.attachments]; outbox=null;
  $("message").value=draft.text; persist(); render(); if (missingFiles) { tell("original_unavailable"); } $("message").focus();
}
async function addFiles(fileList) {
  if (!session || filesLoading || openingHistory || capturingContext) { return; }
  const addingSession=session; filesLoading=true; clearNotice(); controls();
  try {
    draft.attachments.push(...[...fileList].map(file => ({name:file.name,blob:file,file_id:crypto.randomUUID(),kind:fileKind(file),type:file.type,size:file.size})));
    await saveState();
  } catch (error) { if (session===addingSession) { tell(error.message,persist); } }
  finally { if (session===addingSession) { filesLoading=false; render(); } }
}
$("attach").addEventListener("click",() => $("file-picker").click());
$("file-picker").addEventListener("change",event => { addFiles(event.target.files); event.target.value=""; });
$("attach-text").addEventListener("click",async () => {
  const text=$("message").value, convertingSession=session;
  await addFiles([new File([text],"pasted-text.txt",{type:"text/plain"})]);
  if (session!==convertingSession) { return; }
  // Only clear after the file draft was successfully written.
  try {
    await saveState();
    if (session!==convertingSession) { return; }
    if ($("message").value===text) { draft.text=""; $("message").value=""; }
    await saveState(); if (session===convertingSession) { render(); $("message").focus(); }
  }
  catch { if (session===convertingSession) { tell("draft_storage_unavailable",persist); } }
});
$("compose").addEventListener("paste",event => { const files=[...(event.clipboardData?.files || [])]; if (files.length) { event.preventDefault(); addFiles(files); } });
$("chat-view").addEventListener("dragover",event => { if ([...event.dataTransfer.types].includes("Files")) { event.preventDefault(); $("compose").classList.add("dragging"); } });
$("chat-view").addEventListener("dragleave",event => { if (!$("chat-view").contains(event.relatedTarget)) { $("compose").classList.remove("dragging"); } });
$("chat-view").addEventListener("drop",event => { event.preventDefault(); $("compose").classList.remove("dragging"); addFiles(event.dataTransfer.files); });
// Safari blurs the draft without focusing the clicked button. Keep focus
// until click so keyboard-sized layouts cannot move Send before release.
// Use mousedown: cancelling pointerdown also suppresses WebKit touch clicks.
$("send").addEventListener("mousedown",event => {
  if (event.button===0 && document.activeElement===$("message")) {
    event.preventDefault();
  }
});
$("compose").addEventListener("submit",async event => {
  event.preventDefault();
  if ($("send").disabled) { return; }
  const sendingSession=session, text=$("message").value, attachments=[...draft.attachments],
    pluginGrant=session?.features?.connections ? $("plugin-tool")?.value : "",
    selection=inferenceControls?.selection() || null, browser_context=outgoingBrowserContext(),
    use_previous_browser=!browserIsPrivate() && browserContextWanted && !browser_context && !!lastBrowserStatus?.page_context?.previous?.url;
  let excerpt=null;
  const capture=++captureEpoch;
  busy=true; capturingContext=true; controls();
  try {
    if(terminalContextWanted) {
      excerpt=await ownerTerminal?.prepareContext();
      if(!excerpt)throw new Error("terminal_context_unavailable");
    }
    if(session!==sendingSession || capture!==captureEpoch)return;
    outbox={request_id:crypto.randomUUID(),text,attachments,phase:"sending",transmitted:false,error:null,
      ...(pluginGrant ? {plugin_grant:pluginGrant} : {}),
      ...(selection ? {inference:selection} : {}),...(excerpt ? {terminal_context:excerpt} : {})};
    if(pluginGrant)$("plugin-tool").value="";
  } catch(error) {
    if(session===sendingSession)tell(error.message);
    return;
  } finally {
    if(capture===captureEpoch) { capturingContext=false;if(session===sendingSession){busy=false;controls();} }
  }
  if(session!==sendingSession || capture!==captureEpoch)return;
  if(session?.features?.browser_control===true) {
    outbox.browser_context=browser_context;
    outbox.use_previous_browser=use_previous_browser;
  }
  draft=emptyDraft(); $("message").value=""; render({latest:true}); $("message").focus(); transmit(outbox);
});
$("message").addEventListener("input",() => { persist(); controls(); });
$("message").addEventListener("keydown",event => {
  if (event.key==="Enter" && !event.shiftKey && !event.isComposing && (!matchMedia("(pointer:coarse)").matches || event.ctrlKey || event.metaKey) && !$("send").disabled) { event.preventDefault(); $("compose").requestSubmit(); }
});
$("notice-action").addEventListener("click",() => noticeAction?.());
$("history-pane").addEventListener("scroll",() => { const pane=$("history-pane"); followingLatest=pane.scrollHeight-pane.scrollTop-pane.clientHeight<80; updateLatest(); });
$("latest").addEventListener("click",() => { followingLatest=true; $("history-pane").scrollTop=$("history-pane").scrollHeight; updateLatest(); });
new ResizeObserver(entries => { $("chat-view").style.setProperty("--composer-height",entries[0].target.offsetHeight+14+"px"); if (followingLatest) { $("history-pane").scrollTop=$("history-pane").scrollHeight; } updateLatest(); }).observe($("compose"));
new ResizeObserver(()=>{ if (followingLatest) { $("history-pane").scrollTop=$("history-pane").scrollHeight; } updateLatest(); }).observe($("assistant-browser"));
$("older").addEventListener("click",async () => {
  const readingSession=session, requestedBefore=olderBefore;
  try { const data=await api("/chat/history?before="+requestedBefore); if (session===readingSession) { accept(data,true,false,requestedBefore); } }
  catch (error) { if (session===readingSession) { tell(error.message,refreshHistory); } }
});
const passkeyLogin=$("passkey-login");
if(passkeyLogin && window.RadhousePasskeys?.supported){
  passkeyLogin.hidden=false;
  passkeyLogin.onclick=async()=>{
    const submit=$("login-form").querySelector('button[type="submit"]');
    if(session || submit.disabled || passkeyLogin.disabled)return;
    clearNotice();
    passkeyLogin.disabled=submit.disabled=true;
    try{
      const next=await window.RadhousePasskeys.prove(api,"login",$("remember").checked);
      if(session)return;
      session=next; $("password").value=""; $("totp").value=""; await openConversation();
    }catch{
      if(!session){
        $("login-notice").textContent="Passkey sign-in didn’t finish. Try again or use your password.";
        $("login-notice").hidden=false;
      }
    }finally{passkeyLogin.disabled=submit.disabled=false;}
  };
}
$("login-form").addEventListener("submit",async event => {
  if(passkeyLogin?.disabled){event.preventDefault();return;}
  event.preventDefault(); clearNotice(); const button=event.submitter, signingInSession=session; button.disabled=true;
  try {
    const credentials=await api("/auth/login",{username:$("username").value,password:$("password").value,totp_code:$("totp").value,remember_browser:$("remember").checked});
    if (session!==signingInSession) { return; }
    session=credentials; $("password").value=""; $("totp").value=""; await openConversation();
  }
  catch (error) { if (session===signingInSession) { tell(error.message); } } finally { button.disabled=false; }
});
$("logout").addEventListener("click",async () => {
  browserSuspended=true; stopBrowser();
  const signingOutSession=session; let saved=true;
  try { await saveState(); } catch { saved=false; }
  if (session!==signingOutSession) { return; }
  try { await ownerTerminal?.close(); } catch { /* Native expiry cleans a disconnected shell. */ }
  if (session!==signingOutSession) { return; }
  try { await api("/auth/logout",{}); if (session===signingOutSession) { showLogin(); if (!saved) { tell("draft_recovery_in_tab"); } } }
  catch (error) { if (session===signingOutSession) { browserSuspended=false; void refreshBrowser(); tell(error.message); } }
});
async function pollReply() {
  const pending=pendingTurn();
  if (!session || !pending || busy || polling || pendingLookup) { return; }
  polling=true; const readingSession=session;
  try {
    const data=await api("/chat/reply");
    // An exact lookup can be recovering a turn outside the latest page. Never
    // let an older in-flight poll replace its identity or move the page cursor.
    if(session!==readingSession || pendingLookup || pendingTurn()?.request_id!==pending.request_id)return;
    if(data.turns.some(turn=>turn.seq===pending.seq && turn.request_id!==pending.request_id))return;
    accept(data);
  }
  catch (error) { if (session===readingSession && pendingTurn()?.request_id===pending.request_id) { tell(error.message,refreshHistory); } }
  finally { if (session===readingSession) { polling=false; } }
}
setInterval(()=>{
  // A silent stream (tool run, buffering proxy or suspended tab) must not
  // hold up final receipts. Poll without opening another stream or resending.
  if(!liveReply?.source || Date.now()-liveReply.activity>10000)void pollReply();
},2000);
setInterval(()=>{ void refreshBrowser(); },2000);
async function heartbeatBrowser() {
  if(!session || session.features?.browser_control!==true || document.hidden || browserHeartbeat
      || browserView?.actionPending
      || !lastBrowserStatus?.generation || !lastBrowserStatus.control || Date.now()-lastBrowserActivity>120000
      || !(currentPage==="/browser" || currentPage==="/" && browserContextWanted))return;
  if(lastBrowserStatus.control.mode==="human" && !lastBrowserStatus.control.lease_id)return;
  browserHeartbeat=true;const presentSession=session,epoch=browserEpoch,control=lastBrowserStatus.control;
  try {
    const value=await api("/chat/browser/control/heartbeat",{generation:lastBrowserStatus.generation,
      revision:control.revision,lease_id:control.lease_id || null});
    if(session===presentSession && browserEpoch===epoch && !document.hidden && !browserView?.actionPending){
      lastBrowserStatus=value;updateBrowserChip();if(currentPage==="/browser" || integratedBrowser() && currentPage==="/"){browserView?.update(value);}syncConversationWorkspace();
    }
  } catch { /* Presence never retries an input or reopens a browser. */ }
  finally {browserHeartbeat=false;}
}
setInterval(()=>{void heartbeatBrowser();},15000);
window.addEventListener("resize", resizeMessage);
(async () => {
  const startingSession=session;
  try { const credentials=await api("/auth/session",undefined,true); if (session!==startingSession) { return; } session=credentials; await openConversation(); }
  catch (error) { if (session===startingSession && error.status!==401) { showLogin(); tell(error.message); } }
})();
