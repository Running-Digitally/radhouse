/* Owner-only settings. Provider secrets never enter chat, URLs or browser storage. */
"use strict";
window.mountConnections = function mountConnections(root, request, signal, expired) {
  const labels = {
    chatgpt:"ChatGPT", openai:"OpenAI", gemini:"Gemini",
    "google-ultra":"Google AI Ultra", anthropic:"Anthropic", openrouter:"OpenRouter",
    copilot:"GitHub Copilot", nous:"Nous Portal", grok:"Grok"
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
  const title=make("h2",welcome?"Connect your first model":"Model connections");
  const currentRow=make("div",undefined,"connection-current");
  const confirmation=make("output");
  confirmation.setAttribute("aria-live","polite");
  currentRow.append(status);
  section.append(title,currentRow,confirmation,form,browse,next);
  root.prepend(section);
  let models={}, timer, ticket, searching=0, management=false, manageTools=false, currentOffset=0;
  let busy=false,copilot,chatSettings=false;
  function lock(value){
    busy=value;choice.inert=value;
    results.inert=value;action.inert=value;
  }
  const action = make("div"), feedback=make("output");
  feedback.setAttribute("aria-live","polite");
  const choice=make("div"), methods=make("div",undefined,"connection-methods");
  const services=make("div",undefined,"connection-services");
  choice.append(methods,services);
  let provider="chatgpt", saved=[], current={}, localServer;
  const groups = {subscription:"Subscription", key:"API key", local:"Local server"};
  const groupFor=name=>name==="local"?"local":subscriptions[name]?"subscription":"key";
  for(const [group,label] of Object.entries(groups)){
    const control=button(label,()=>{
      if(groupFor(provider)===group)return;
      provider=group==="subscription"?"chatgpt":group==="key"?"openai":"local";
      localServer=saved.find(row=>row.provider===current.provider);
      choose();
    },true);
    control.dataset.method=group;
    methods.append(control);
  }
  methods.setAttribute("role","group");
  methods.setAttribute("aria-label","Connection method");
  services.setAttribute("role","group");
  services.setAttribute("aria-label","Provider");
  function showChoices(){
    const group=groupFor(provider);
    for(const item of methods.children)item.setAttribute("aria-pressed",item.dataset.method===group);
    services.replaceChildren();
    for(const [name,label] of Object.entries(labels)){
      if(groupFor(name)!==group)continue;
      const control=button(label,()=>{
        if(provider===name)return;
        provider=name;choose();
        services.querySelector('[aria-pressed="true"]').focus();
      },true);
      control.setAttribute("aria-pressed",provider===name);
      services.append(control);
    }
  }
  const message = {
    cancelled:"Change cancelled.",
    local_address:"Use a private IPv4 address with a port, such as 192.168.1.20:11434, or host.docker.internal. Only /v1 is supported.",
    local_auth:"This server needs a valid API key. Check the key and try again.",
    local_response:"Check the port and enable the server’s OpenAI-compatible /v1/models endpoint.",
    local_unreachable:"Radhouse couldn’t reach that server. Check the address, port and network access from the machine running Hermes.",
    local_empty:"No compatible models found. Load a chat model on the server and try again.",
    local_changed:"That model is no longer available. Your default is unchanged. Find models again to choose another.",
    local_limit:"This workspace has reached its limit of 32 local servers.",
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
    choice.inert=false;
  }
  async function refresh() {
    const value=await request("/connections/status",signal);
    if(signal.aborted)return;
    management=value.management===true;manageTools=value.manage_tools===true;
    models=value.models;copilot=value.copilot_status;
    current=value.default;
    saved=value.local_servers||[];
    localServer=saved.find(row=>row.provider===current.provider);
    currentRow.classList.toggle("configured",!!current.model);
    if(current.model){
      title.textContent="Model connections";
      currentRow.append(next);
    }
    status.textContent=current.model && current.provider
      ? "Default · "+(localServer?"Local · "+new URL(localServer.address).host:account[current.provider] || current.provider)+" · "+current.model
      : "Choose how to connect. You can change your default later.";
    if(current.provider && current.model)next.textContent=welcome?"Start chatting →":"Back to chat →";
    summary.textContent="Hermes plugin marketplace · "+value.total.toLocaleString();
    chatSettings=value.chat_settings===true;
    reload.replaceChildren();
    if(value.needs_reload && !value.pending_device)reload.append(note("Hermes still needs to reload the change."),button("Apply changes",()=>plugin("apply",{})));
    form.replaceChildren(choice,action,feedback);
    if(value.pending_device) {
      if(value.operation && value.operation!=="connect"){
        browse.open=true; followPlugin(value.pending_device,value.operation,value.target);
      }else{
        provider=value.target||"chatgpt";showChoices();
        action.replaceChildren();
        feedback.textContent="Resuming setup…";
        follow(value.pending_device,!!subscriptions[provider]);
        return;
      }
    }
    const selected=({"openai-codex":"chatgpt","openai-api":"openai","xai-oauth":"grok",
      "google-ai-ultra":"google-ultra"})[current.provider] || current.provider;
    if(localServer)provider="local";
    else if(Object.hasOwn(labels,selected)){
      provider=selected;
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
    const name=provider;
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
        next.focus();
        confirmation.textContent="Connection saved. Send a short message to check model access.";
      }else{
        feedback.textContent=result.state==="cancelled" ? "Setup cancelled. An already approved account may still be connected." :
          result.state==="expired" ? "Your code expired. Start a new sign-in." :
          "Sign-in didn’t complete. Check plan access and try again.";
      }
    } catch(error){if(run===ticket || !ticket){ticket=null;lock(false);choose();fail(error);}}
  }
  async function start(key,model){
    if(busy)return;
    confirmation.textContent="";
    lock(true);
    const body={name:provider,model:model.value.trim()};
    if (key) {body.key=key.value.trim();key.value="";}
    action.replaceChildren();
    feedback.textContent=key ? "Saving to Hermes…" : "Preparing secure sign-in…";
    try{
      const data=await change("/connections/connect",body);
      if(!signal.aborted)follow(data.id,!key);
    }catch(error){lock(false);choose();fail(error);}
    finally{delete body.key;}
  }
  function localForm(){
    if(saved.length){
      const row=make("label","Saved servers"), list=make("select");
      list.append(new Option("Add a server",""));
      for(const server of saved)list.append(new Option("Local "+server.provider.slice(-4).toUpperCase()+" · "+new URL(server.address).host,server.provider));
      list.value=localServer?.provider||"";
      list.onchange=()=>{
        localServer=saved.find(server=>server.provider===list.value);
        choose();action.querySelector("select").focus();
      };
      row.append(list);action.append(row);
      if(localServer)action.append(button("Add another server",()=>{
        localServer=undefined;
        choose();
        action.querySelector('input[type="text"]').focus();
      },true));
    }
    const [addressRow,address]=field("Server address");
    address.inputMode="url";address.autocapitalize="none";address.maxLength=128;
    address.placeholder="192.168.1.20:11434";
    address.value=localServer?.address||"";
    const [keyRow,key]=field("Server API key (optional)","password");
    key.autocapitalize="none";key.maxLength=2048;
    if(localServer?.requires_key)key.placeholder="Leave blank to use saved key";
    const options=make("details",undefined,"connection-model");
    options.append(make("summary","Server authentication"),keyRow,note("Use HTTPS for keys. HTTP sends them unencrypted on your network."));
    const found=make("div"), scan=button("Find models",()=>probe());
    const hint=note("Use an address Hermes can reach. Ollama usually uses port 11434 and LM Studio uses 1234. Other OpenAI-compatible servers work too.");
    const help=make("details",undefined,"connection-model");
    help.append(make("summary","Where do I find the address?"),
      note("Start your model server and allow connections from Radhouse. Use its private network IP and port. On Docker Desktop, use host.docker.internal for the same computer. Localhost points inside the Hermes container."));
    if(!localServer)action.append(hint);
    else address.readOnly=true;
    action.append(addressRow);
    if(!localServer)action.append(help);
    action.append(options,scan,found);
    function reset(){
      feedback.textContent="";found.replaceChildren();scan.disabled=!address.value.trim();
      scan.textContent="Find models";scan.className="primary";
    }
    address.oninput=()=>{key.value="";key.placeholder="";reset();};
    key.oninput=reset;
    reset();
    function payload(){
      const raw=address.value.trim();
      const body={address:raw.includes("://")?raw:"http://"+raw};
      if(localServer && localServer.address===body.address)body.saved=localServer.provider;
      if(key.value.trim())body.key=key.value.trim();
      return body;
    }
    async function probe(model){
      if(busy)return;
      confirmation.textContent="";
      const body=payload();
      if(model)body.model=model;
      lock(true);
      feedback.textContent=model?"Checking the model and saving…":"Looking for models…";
      try{
        const data=await change(model?"/connections/local":"/connections/local/models",body);
        if(signal.aborted)return;
        if(model){
          key.value="";
          await refresh();
          confirmation.textContent="Default saved. Send a short message to check the reply.";
          next.focus();
          return;
        }
        found.replaceChildren();
        const label=make("label","Available models"), picker=make("select");
        for(const id of data.models)picker.append(new Option(id,id));
        if(body.saved && data.models.includes(localServer.model))picker.value=localServer.model;
        label.append(picker);
        const use=button("Set as default",()=>probe(picker.value));
        found.append(label,note("Messages using Default will go to "+new URL(data.address).host+"."),use);
        scan.textContent="Refresh models";scan.className="rh-ghost";
        feedback.textContent=data.models.length===1?"1 model found.":data.models.length+" models found.";
        lock(false);picker.focus();
      }catch(error){
        reset();fail(error);
        if(error.message==="local_auth"){options.open=true;lock(false);key.focus();}
      }finally{delete body.key;lock(false);}
    }
  }
  function choose(){
    confirmation.textContent="";
    showChoices();
    const name=provider;
    feedback.textContent="";
    action.replaceChildren();
    if(name==="local"){localForm();return;}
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
      action.append(note("Use the Codex access in your ChatGPT plan. Approve a one-time code on OpenAI’s site."));
    } else if(!subscriptions[name]) {
      action.append(note("Your provider bills API usage separately. Hermes stores this key on your server."));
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
    const advanced=make("details",undefined,"connection-model");
    const summary=make("summary","Model · "+model.value);
    advanced.append(summary,label);
    if(name==="chatgpt")advanced.append(note("If OpenAI refuses the code, check device code login in ChatGPT security settings or ask your workspace admin."));
    model.oninput=()=>{summary.textContent="Model · "+(model.value.trim()||models[name]);};
    action.append(advanced,note("Messages using Default will go to "+labels[name]+"."),connect);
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
          provider="copilot";choose();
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
