/* Owner-only settings. Provider secrets never enter chat, URLs or browser storage. */
"use strict";
window.mountConnections = function mountConnections(root, request, signal, expired) {
  const labels = {
    chatgpt:"ChatGPT subscription", openai:"OpenAI API key", gemini:"Gemini API key",
    "google-ultra":"Google AI Ultra", anthropic:"Anthropic API key", openrouter:"OpenRouter API key",
    copilot:"GitHub Copilot", nous:"Nous Portal", grok:"Grok subscription"
  };
  const account = {
    "openai-codex":"ChatGPT", "openai-api":"OpenAI API", "google-ai-ultra":"Google AI Ultra",
    gemini:"Gemini API", anthropic:"Anthropic", openrouter:"OpenRouter", copilot:"GitHub Copilot",
    nous:"Nous Portal", "xai-oauth":"Grok"
  };
  const subscriptions={chatgpt:"ChatGPT","google-ultra":"Google",nous:"Nous",grok:"Grok",copilot:"GitHub"};
  const welcome=new URLSearchParams(location.search).has("welcome");
  const make = (tag, text, cls) => {
    const n = document.createElement(tag);
    if (text !== undefined) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  };
  function button(text, fn, secondary=false) {
    const el = make("button", text, secondary ? "rh-ghost" : "primary");
    el.type = "button";
    el.addEventListener("click",fn);
    return el;
  }
  function field(label, type="text") {
    const row=make("label",label),input=make("input");
    input.type=type;input.autocomplete="off";input.spellcheck=false;row.append(input);
    return [row,input];
  }
  function confirmOwner(){
    return new Promise((resolve,reject)=>{
      const dialog=make("dialog"), panel=make("form"), error=make("output");
      const [pwLabel,pw]=field("Owner password","password"), [otpLabel,otp]=field("Authenticator code");
      pw.autocomplete="current-password";pw.required=true;
      otp.inputMode="numeric";otp.autocomplete="one-time-code";otp.maxLength=6;
      const submit=make("button","Confirm identity","primary");submit.type="submit";
      panel.method="post";
      panel.append(make("h2","Confirm it’s you"),pwLabel,otpLabel,error,submit,button("Cancel",()=>dialog.close(),true));
      dialog.append(panel);root.append(dialog);dialog.className="connections";
      signal.addEventListener("abort",()=>dialog.close(),{once:true});
      dialog.onclose=()=>{pw.value=otp.value="";dialog.remove();reject(new Error("cancelled"));};
      panel.onsubmit=async e=>{
        e.preventDefault();submit.disabled=true;
        try{
          await request("/auth/reauthenticate",signal,{password:pw.value,totp_code:otp.value});
          if(dialog.open){resolve();dialog.close();}
        }catch {error.textContent="Check your password and a fresh code, or sign in again.";}
        finally{pw.value=otp.value="";submit.disabled=false;}
      };
      dialog.showModal();
    });
  }
  async function change(path,body){
    try{return await request(path,signal,body);}
    catch(error){
      if(error.message!=="reauthentication_required")throw error;
      await confirmOwner();
      return request(path,signal,body);
    }
  }
  const note = text => make("p",text,"connection-note");
  const status = make("p","Checking model settings…","connection-note");
  const section = make("section",undefined,"admin-section connections");
  const form = make("div"), browse = make("details"), results = make("div");
  const summary = make("summary","Hermes plugin marketplace");
  browse.append(summary);
  const next=make("a",welcome?"Skip for now →":"Back to chat →","return-chat");next.href="/";
  if(welcome)section.append(make("p","3 of 3   ·   Your workspace","setup-step"));
  section.append(make("h2",welcome?"Connect your first model":"Model connections"),status,form,browse,next);
  root.prepend(section);
  let models={}, timer, ticket, searching=0, management=false, manageTools=false, currentOffset=0;
  let busy=false,copilot,chatSettings=false;
  function lock(value){
    busy=value;select.disabled=value;
    results.inert=value;action.inert=value;
  }
  const action = make("div"), feedback=make("output");
  feedback.setAttribute("aria-live","polite");
  const select=make("select"), choice=make("label","Use a service");
  for (const [value,name] of Object.entries(labels)) {
    const option=make("option",name); option.value=value; select.append(option);
  }
  choice.append(select);
  select.addEventListener("change",choose);
  const message = {
    cancelled:"Change cancelled.",
    plugin_unavailable:"Tool unavailable. Check the active plugin, its revision and the eight-tool limit.",
    plugin_conflict:"The plugin state has changed or this plugin is restricted. Refresh the listing.",
    plugin_is_default_provider:"Connect a different default model in Model connections before disabling GitHub Copilot.",
    setup_in_progress:"Another connection is being set up. Finish it or wait for its code to expire.",
    check_provider_config:"Check the model ID and any custom provider endpoint on your host.",
    invalid_request:"Check the provider, key and model ID.",
    setup_not_found:"This sign-in has ended. Check your settings before trying again.",
    reauthentication_required:"Sign out and back in to confirm your identity, then reconnect."
  };
  function fail(error) {
    if (signal.aborted) return;
    if (error.status===401 || error.message==="management_access_required") {expired(error.message);return;}
    feedback.textContent=message[error.message] || "Could not confirm this change. Refresh Settings before trying again.";
    select.disabled=false;
  }
  async function refresh() {
    const value=await request("/connections/status",signal);
    if(signal.aborted)return;
    management=value.management===true;manageTools=value.manage_tools===true;
    models=value.models;copilot=value.copilot_status;
    const current=value.default;
    status.textContent=current.model && current.provider
      ? "Default · "+(account[current.provider] || current.provider)+" · "+current.model
      : "Choose how your assistant uses a model. Your Radhouse sign-in stays the same.";
    if(current.provider && current.model)next.textContent="Start chatting →";
    summary.textContent="Hermes plugin marketplace · "+value.total.toLocaleString();
    chatSettings=value.chat_settings===true;
    reload.replaceChildren();
    if(value.needs_reload && !value.pending_device)reload.append(note("Hermes still needs to reload the change."),button("Apply changes",()=>plugin("apply",{})));
    form.replaceChildren(choice,action,feedback);
    if(value.pending_device) {
      if(value.operation && value.operation!=="connect"){
        browse.open=true; followPlugin(value.pending_device,value.operation,value.target);
      }else{
        select.value=value.target||"chatgpt";
        action.replaceChildren();
        feedback.textContent="Resuming setup…";
        follow(value.pending_device,!!subscriptions[select.value]);
        return;
      }
    }
    const selected=({"openai-codex":"chatgpt","openai-api":"openai","xai-oauth":"grok",
      "google-ai-ultra":"google-ultra"})[current.provider] || current.provider;
    if(Object.hasOwn(labels,selected)){
      select.value=selected;
      if(current.model)models[selected]=current.model;
    }
    choose();
  }
  function follow(id,device){
    lock(true);action.inert=false;
    ticket={id};
    if(device)action.append(button("Cancel",()=>{
      ticket={id};void watch(id,true);
    },true));
    void watch(id);
  }
  function prompt(result,id){
    const name=select.value;
    const link=make("a","Open "+(name==="chatgpt"?"OpenAI":subscriptions[name])+" sign-in ↗");
    link.href=name==="chatgpt"?"https://auth.openai.com/codex/device":result.url;
    link.target="_blank";link.rel="noopener noreferrer";
    const group=make("div",undefined,"auth-prompt");
    if(result.code)group.append(note("Enter this one-time code on the provider’s site. Keep it private."),
      make("strong",result.code,"connection-code"));
    group.append(link);
    if(result.callback){
      const [row,input]=field("Return URL from Google","password");
      input.maxLength=4096;input.setAttribute("autocapitalize","none");
      const submit=button("Finish Google sign-in",async()=>{
        const url=input.value.trim();input.value="";submit.disabled=true;
        clearTimeout(timer);const run=ticket={id};
        try{
          await change("/connections/callback",{id,url});
          if(signal.aborted || run!==ticket)return;
          group.replaceChildren();feedback.textContent="Checking Google approval…";
          void watch(id);
        }catch(error){
          if(signal.aborted || run!==ticket)return;
          submit.disabled=false;
          feedback.textContent="Paste the full 127.0.0.1 return URL from this sign-in.";
          void watch(id);
        }
      });
      group.append(note("After approving, copy the entire address from the new tab, even if the page can’t connect. It starts with http://127.0.0.1. Paste it here only."),row,submit);
    }
    action.prepend(group);feedback.textContent="Waiting for approval…";
  }
  async function watch(id,cancel=false) {
    clearTimeout(timer);
    const run=ticket;
    try {
      const result=await request(cancel ? "/connections/cancel" : "/connections/poll",signal,{id});
      if(signal.aborted || run!==ticket)return;
      if(["starting","waiting"].includes(result.state)) {
        if((result.code||result.url) && !action.querySelector(".auth-prompt"))prompt(result,id);
        timer=setTimeout(()=>watch(id),1100);return;
      }
      ticket=null;lock(false);choose();
      if(result.state==="saved"){
        await refresh();
        feedback.textContent="Connection saved. Send a short message to check model access.";
      }else{
        feedback.textContent=result.state==="cancelled" ? "Setup cancelled. An already approved account may still be connected." :
          result.state==="expired" ? "Your code expired. Start a new sign-in." :
          "Sign-in didn’t complete. Check plan access and try again.";
      }
    } catch(error){if(run===ticket){ticket=null;lock(false);choose();fail(error);}}
  }
  async function start(key,model){
    if(busy)return;
    lock(true);
    const body={name:select.value,model:model.value.trim()};
    if (key) {body.key=key.value.trim();key.value="";}
    action.replaceChildren();
    feedback.textContent=key ? "Saving to Hermes…" : "Preparing secure sign-in…";
    try{
      const data=await change("/connections/connect",body);
      if(!signal.aborted)follow(data.id,!key);
    }catch(error){lock(false);choose();fail(error);}
    finally{delete body.key;}
  }
  function choose(){
    const name=select.value;
    feedback.textContent="";
    action.replaceChildren();
    if(name==="google-ultra"){
      action.append(note("Google’s pilot runs through January 9, 2027 for eligible personal Ultra accounts. Pro and Plus are excluded. Renew access every seven days."),
        note("Google may log and review prompts and tool calls. Avoid sensitive data. A Gemini API key uses separate billing."));
    }
    if(name==="copilot"){
      action.append(note("The optional Hermes Labs provider is unsupported. It uses the Copilot editor OAuth app and sends prompts to GitHub. Check your organization’s policy."));
      if(copilot==="available" || copilot==="installed"){
        if(management)action.append(button("Review GitHub Copilot plugin",async()=>{
          browse.open=true;filter.value="all";search.value="github-copilot";
          clearTimeout(debounce);await find(0,"github-copilot");
          results.scrollIntoView({block:"start"});
        }));
        else action.append(note("The required plugin is unavailable on this workspace."));
        return;
      }
    }
    if(name==="grok")action.append(note("Use SuperGrok or a linked X Premium+ account. Access depends on xAI approval."));
    if(name==="nous")action.append(note("Approve the device on Nous Portal using your subscription account."));
    let key=null;
    if (name==="chatgpt"){
      action.append(note("Use Codex access included with an eligible ChatGPT plan. Enable device code login in your ChatGPT security settings or workspace permissions, then approve on OpenAI’s site."));
    } else if(!subscriptions[name]) {
      action.append(note("API usage is billed by your provider. The key goes to Hermes on your server and is never added to chat."));
      const label=make("label","API key"); key=make("input"); key.type="password";key.maxLength=2048;
      key.autocomplete="off";key.spellcheck=false;key.setAttribute("autocapitalize","none");label.append(key);action.append(label);
    }
    const model=make("input"), label=make("label","Default model ID");
    model.value=models[name] || ""; model.maxLength=128; model.spellcheck=false;
    label.append(model);
    const connect=button(key ? "Save key and use model" : "Sign in with "+subscriptions[name],()=>start(key,model));
    if (key) {
      connect.disabled=true;
      key.addEventListener("input",()=>{connect.disabled=key.value.trim().length<8;});
    }
    action.append(label,connect);
  }
  const search=make("input"), heading=make("label","Search plugins"), count=make("output");
  search.type="search";search.maxLength=100;search.placeholder="Name, category or tool";heading.append(search);
  count.setAttribute("aria-live","polite");
  const progress=make("output"), reload=make("div");
  const filter=make("select"), filterLabel=make("label","Show");
  filter.append(new Option("All plugins","all"),new Option("Installed plugins","installed"));
  filterLabel.append(filter);filter.addEventListener("change",()=>find());
  progress.setAttribute("aria-live","polite");
  function pluginError(error){
    if(signal.aborted)return;
    lock(false);
    if(error.status===401){expired(error.message);return;}
    progress.textContent=message[error.message]||"Couldn’t finish the change. Refresh the listing to check its status.";
  }
  async function plugin(operation,item){
    if(busy)return;
    lock(true);
    try{
      const job=await change("/connections/plugins",{action:operation,name:item.name,sha:item.sha,reviewed:true,provider_consent:item.name==="github-copilot"});
      if(!signal.aborted)followPlugin(job.id,operation,item.name);
    }catch(error){pluginError(error);}
  }
  function followPlugin(id,operation,name){
    lock(true);
    const verb={install:"Installing",enable:"Enabling",disable:"Disabling",apply:"Reloading"}[operation];
    progress.textContent=verb+" "+(name||"Hermes")+"…";
    progress.scrollIntoView({block:"nearest"});
    async function poll(){
      try{
        const result=await request("/connections/poll",signal,{id});
        if(signal.aborted)return;
        if(result.state==="reloading")progress.textContent="Waiting for current work to finish and Hermes to reload…";
        if(["starting","reloading"].includes(result.state)){timer=setTimeout(poll,1100);return;}
        const state={install:"installed",enable:"enabled",disable:"disabled",apply:"reloaded"}[operation];
        progress.textContent=result.state==="saved" ? (name||"Hermes")+" "+state+"." :
          "Change incomplete. Check the installed list. Hermes can decline incompatible or unverified plugins.";
        lock(false);
        if(result.state!=="saved" || operation==="apply" || name==="github-copilot")await refresh();
        if(name==="github-copilot" && result.state==="saved"){
          select.value="copilot";choose();
          if(operation!=="disable")feedback.textContent="Provider installed. Continue with GitHub sign-in.";
        }
        await find(currentOffset,name);
      }catch(error){pluginError(error);}
    }
    void poll();
  }
  async function permission(item,grant,allow){
    if(busy)return;
    lock(true);
    try{
      await change("/connections/permissions",{grant,allow});
      if(signal.aborted)return;
      progress.textContent=allow?"Tool added to Message options. Choose it for one message at a time.":"Tool removed from Message options.";
      await find(currentOffset,item.name);
    }catch(error){pluginError(error);}
    finally{lock(false);}
  }
  function card(item,approved){
    const details=make("details",undefined,"plugin-card");
    const title=make("summary"), state=item.status||"available";
    title.append(make("b",item.name),make("span",[item.category,item.tier,state==="available"?"":state].filter(Boolean).join(" · ")));
    details.append(title,note(item.description));
    for (const [key,label] of [["tools","Tools"],["hooks","Hooks"],["middleware","Middleware"],["requires_env","Required environment variables"]]) {
      if (item[key]?.length)details.append(note(label+" · "+item[key].join(", ")));
    }
    const link=make("a","Review pinned source ↗");
    link.href=item.repo.replace(/\.git$/,"")+(item.repo.startsWith("https://gitlab.com/")?"/-/tree/":"/tree/")+item.sha;
    link.target="_blank";link.rel="noopener noreferrer";
    details.append(note(item.repo),make("code",item.sha),link);
    if(chatSettings && ["installed","enabled"].includes(state) && item.category!=="models"){
      details.append(note("Inspect available settings in Chat"),make("code","/plugin "+item.name),
        note("To save a preference, start your message with “Configure plugin "+item.name+"” and describe the change. Keep credentials out of Chat."));
    }
    if(item.name==="google" && item.tier==="official"){
      details.append(note("The Google provider is bundled. Choose Google AI Ultra or Gemini API key above."));
    }else if(!management){
      details.append(note("Plugin management is turned off for this workspace."));
    }else if(state==="blocked"){
      details.append(note("Unavailable for automatic installation. This listing may load a provider, request extra capabilities or conflict with installed code."));
    }else if(state==="enabled"){
      if(manageTools && item.tools.length){
        details.append(note("Add a tool to Message options. Each message still needs a separate choice."));
        for(const tool of item.tools){
          const grant=item.name+"@"+item.sha+":"+tool, active=approved.includes(grant);
          const row=make("div",undefined,"tool-row");
          row.append(make("code",tool),button((active?"Remove ":"Allow ")+tool,()=>permission(item,grant,!active),true));details.append(row);
        }
      }else if(item.tools.length)details.append(note("Allowed tools are managed by the host."));
      details.append(button("Disable "+item.name,()=>plugin("disable",item),true));
    }else{
      const install=state==="available";
      if(item.name==="github-copilot")details.append(note("This unsupported Hermes Labs provider can load immediately and read Hermes credentials. It uses the Copilot editor OAuth app and sends your prompts to GitHub. Review your organization’s policy first."));
      const review=make("label",undefined,"plugin-review"), check=make("input");check.type="checkbox";
      review.append(check,make("span",item.name==="github-copilot"?"I approve loading this exact community provider immediately with access to Hermes files and credentials.":"I trust this revision to run inside Hermes and access its files and credentials."));
      const apply=button((install?"Install ":"Enable ")+item.name,()=>plugin(install?"install":"enable",item));
      apply.disabled=true;check.onchange=()=>{apply.disabled=!check.checked;};
      details.append(note(install && item.name==="github-copilot"?"Installation also activates this provider.":install?"Installation downloads the reviewed version. You can enable it afterward.":"Enabling reloads Hermes after current work finishes. Hooks may run without asking again."),review,apply);
    }
    return details;
  }
  async function find(offset=0,openName="") {
    currentOffset=offset;
    const version=++searching;
    count.textContent="Searching…";
    try {
      const data=await request("/connections/marketplace?query="+encodeURIComponent(search.value.trim())+"&offset="+offset+"&installed="+(filter.value==="installed"),signal);
      if(signal.aborted || version!==searching)return;
      const end=offset+data.items.length;
      count.textContent=data.total ? (offset+1)+"–"+end+" of "+data.total.toLocaleString() : "No matching plugins.";
      if(offset && !data.items.length){await find(0);return;}
      results.replaceChildren(...data.items.map(item=>{
        const node=card(item,data.approved||[]);node.open=item.name===openName;return node;
      }));
      const footer=make("div",undefined,"connection-pager");
      if (offset)footer.append(button("Previous",()=>find(Math.max(0,offset-8)),true));
      if(end<data.total)footer.append(button("Next",()=>find(end),true));
      results.append(footer);
    } catch(error) {
      if(signal.aborted || version!==searching)return;
      if(error.status===401){expired(error.message);return;}
      results.replaceChildren();count.textContent="The local catalog is unavailable.";
    }
  }
  let debounce;
  browse.append(note("Browse the catalog bundled with Hermes. Listings are third-party software. Review each plugin before running it. Installing a plugin does not grant it chat tools."),filterLabel,heading,count,progress,reload,results);
  browse.addEventListener("toggle",()=>{if(browse.open && !results.children.length && !searching)void find();});
  search.addEventListener("input",()=>{++searching;clearTimeout(debounce);debounce=setTimeout(()=>find(),200);});
  signal.addEventListener("abort",()=>{clearTimeout(timer);clearTimeout(debounce);ticket=null;action.replaceChildren();},{once:true});
  refresh().catch(error=>{
    if(signal.aborted)return;
    if(error.status===401){expired(error.message);return;}
    status.textContent="Hermes setup is unavailable. Check that both the web and Hermes images are up to date.";
    browse.hidden=true;
  });
};
