"use strict";
window.RadhousePasskeys = (() => {
  const supported = Boolean(window.isSecureContext && window.PublicKeyCredential &&
    navigator.credentials?.create && navigator.credentials?.get &&
    (location.hostname === "localhost" || (location.protocol === "https:" &&
      !/^[\d.]+$/.test(location.hostname) && !location.hostname.includes(":"))));
  function decode(value) {
    return Uint8Array.from(atob(value.replaceAll("-","+").replaceAll("_","/")), ch => ch.charCodeAt(0));
  }
  function encode(value) {
    return btoa(String.fromCharCode(...new Uint8Array(value)))
      .replaceAll("+","-").replaceAll("/","_").replace(/=+$/,"");
  }
  async function prove(request, purpose, remember=false, signal) {
    const path="/auth/passkeys/"+purpose;
    const publicKey=await request(path+"/options",{});
    if(signal?.aborted)throw new Error("cancelled");
    publicKey.challenge=decode(publicKey.challenge);
    if(publicKey.user)publicKey.user.id=decode(publicKey.user.id);
    for(const item of publicKey.excludeCredentials || [])item.id=decode(item.id);
    const registering=purpose==="register";
    const key=registering ? await navigator.credentials.create({publicKey,signal})
      : await navigator.credentials.get({publicKey,signal});
    if(!key || signal?.aborted)throw new Error("cancelled");
    const response={clientDataJSON:encode(key.response.clientDataJSON)};
    for(const name of registering ? ["attestationObject"] : ["authenticatorData","signature","userHandle"])
      response[name]=encode(key.response[name]);
    const credential={id:key.id,rawId:encode(key.rawId),type:key.type,response};
    return request(path,{credential,remember_browser:remember});
  }

  function settings(panel,request,signal,skills) {
    const node=(tag,text)=>{
      const el=document.createElement(tag);
      if(text!==undefined)el.textContent=text;
      return el;
    };
    const button=(text,action)=>{
      const el=node("button",text);
      el.type="button"; el.onclick=action;
      return el;
    };
    const area=node("div"), keys=node("div"), policy=node("div"), status=node("p");
    area.className="sign-in-options";
    status.setAttribute("role","status");
    const password=node("input"), code=node("input");
    password.type="password"; password.autocomplete="current-password";
    code.inputMode="numeric"; code.maxLength=6; code.autocomplete="one-time-code";
    const prompt=node("div"), pw=node("label","Password"), otp=node("label","Authenticator code, if required");
    pw.append(password); otp.append(code);
    let pending, busy=false, count=0;
    const useKey=button("Verify with a passkey",()=>run(pending,()=>prove(request,"confirm",false,signal)));
    const usePassword=button("Verify with password",()=>run(pending,()=>{
      const body={password:password.value,totp_code:code.value};
      password.value=code.value="";
      return request("/auth/reauthenticate",body);
    }));
    function dismiss(){
      password.value=code.value=""; prompt.hidden=true; pending=null;
    }
    prompt.append(useKey,pw,otp,usePassword,button("Cancel",()=>{dismiss();status.textContent="";}));
    dismiss();
    signal.addEventListener("abort",dismiss,{once:true});
    area.append(keys,policy,status,prompt);
    panel.append(area);
    async function run(action,verify){
      if(!action || busy || signal.aborted)return;
      busy=true;status.textContent="";
      area.querySelectorAll("button").forEach(el=>el.disabled=true);
      try{
        if(verify)await verify();
        if(signal.aborted)return;
        dismiss();
        await action();
      }catch(error){
        if(signal.aborted)return;
        if(error.message==="reauthentication_required"){
          status.textContent="Verify your identity to change this setting.";
          pending=action; prompt.hidden=false;useKey.hidden=!count || !supported;
          (useKey.hidden ? password : useKey).focus();
        }else if(error.message==="passkey_limit"){
          status.textContent="Remove an old passkey before adding another.";
        }else{
          status.textContent="Couldn’t confirm this change. Try again or refresh to check.";
        }
      }finally{
        busy=false;
        area.querySelectorAll("button").forEach(el=>el.disabled=false);
      }
    }
    async function list(){
      const data=await request("/auth/passkeys/list",{});
      count=data.keys.length;
      keys.replaceChildren(node("h3","Passkeys"),node("p","Use your device’s screen lock to sign in here. You can still use your password."));
      for(const key of data.keys){
        const row=node("div"), date=new Date(key.created*1000).toLocaleString();
        row.append(node("span","Added "+date),button("Remove",()=>{
          if(window.confirm("Remove the passkey added "+date+" from this account?"))run(async()=>{
            await request("/auth/passkeys/remove",{reference:key.reference});
            await list(); status.textContent="Passkey removed.";
          });
        }));
        keys.append(row);
      }
      if(supported)keys.append(button("Add a passkey",()=>run(async()=>{
        await prove(request,"register",false,signal);
        await list(); status.textContent="Passkey added. Try it the next time you sign in.";
      })));
    }
    async function preference(body={}){
      const {verify}=await request("/auth/skill-security",body);
      policy.replaceChildren(node("h3","Saving skills"),
        node("p",verify ? "Verify again if it’s been 10 minutes since you confirmed your identity."
          : "Save after review. No extra check while you’re signed in."),
        node("p","This applies to your account on web and mobile."),
        button(verify ? "Save after review" : "Require verification after 10 minutes",
          ()=>run(async()=>{await preference({verify:!verify});status.textContent="Skill preference saved.";})));
    }
    if(supported)list().catch(()=>{keys.textContent="Passkey settings are unavailable.";});
    if(skills)preference().catch(()=>{policy.textContent="Skill preferences are unavailable.";});
  }
  return {prove,settings,supported};
})();
