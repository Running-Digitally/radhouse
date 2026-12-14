// Plaintext drafts only. An assistant message can offer review, never trigger an install.
"use strict";
window.RadhouseSkills = function({request,use}) {
  let current;
  const node=(tag,text)=>{
    const element=document.createElement(tag);
    if(text!==undefined)element.textContent=text;
    return element;
  };
  function button(text,action,primary=false) {
    const el=node("button",text);
    el.type="button";
    el.className=primary?"primary":"rh-ghost";
    el.addEventListener("click",action);
    return el;
  }
  function field(label,value="",tag="input") {
    const row=node("label",label), input=node(tag);
    input.value=value;
    input.autocomplete="off";
    input.required=true;
    row.append(input);
    return {row,input};
  }
  const errors={
    skill_conflict:"This name is taken. Choose a different name to keep both skills.",
    skill_blocked:"Hermes declined this skill. Review the instructions and remove any commands or secrets.",
    skill_location_managed:"Your host manages the skill directory. Ask the operator to install this draft.",
    skill_pending:"Hermes requires a separate approval. Check pending skill changes with your operator.",
    invalid_skill:"Check the name, description and instructions. Keep the skill under 24 KB and omit inline shell commands.",
    managed_by_host:"Your host manages skill installation.",
    setup_in_progress:"Another settings change is in progress. Try again once it finishes."
  };
  function close() {
    current?.close();
    current?.remove();
    current=null;
  }
  function open(title) {
    close();
    const dialog=current=node("dialog"), heading=node("h2",title);
    dialog.className="rh-skills";
    heading.id="skill-title";
    dialog.setAttribute("aria-labelledby",heading.id);
    dialog.addEventListener("close",()=>{if(current===dialog)close();});
    dialog.append(heading);
    document.body.append(dialog);
    return dialog;
  }
  function pick(name,notice) {
    if(use(name)){
      close();
      document.getElementById("message").focus();
    }else notice.textContent="Wait for the current send to finish, then try again.";
  }
  async function library(){
    document.getElementById("message-options").open=false;
    const dialog=open("Skills"), notice=node("output","Checking saved skills…"), list=node("div");
    dialog.append(notice,list,button("New skill",()=>review(),true),button("Close",close));
    dialog.showModal();
    try{
      const data=await request("/connections/skills");
      if(!dialog.open)return;
      notice.textContent=data.skills.length?"Choose a skill to use in your next message.":"Ask your agent to draft a skill or write one here.";
      for(const skill of data.skills){
        const item=button(skill.name,()=>pick(skill.name,notice));
        item.append(node("span",skill.description));
        list.append(item);
      }
    }catch{notice.textContent="Saved skills are unavailable. Try again later.";}
  }
  function review(draft={}){
    const dialog=open(draft.name?"Review skill":"New skill");
    const name=field("Name",draft.name), description=field("When to use it",draft.description,"textarea");
    const steps=field("Instructions",draft.instructions,"textarea");
    name.input.pattern="[a-z0-9][a-z0-9\\-]{0,63}";
    name.input.placeholder="research-brief";
    name.input.title="Use lowercase letters, digits and hyphens. Start with a letter or digit.";
    name.input.autocapitalize="none";
    name.input.maxLength=64;
    description.input.rows=2;
    description.input.maxLength=60;
    description.input.placeholder="Compare sources for a research question";
    steps.input.rows=7;
    steps.input.maxLength=24576;
    const form=node("form"), notice=node("output"), save=node("button","Save skill");
    save.className="primary";
    save.type="submit";
    form.method="dialog";
    const password=field("Owner password"), otp=field("Authenticator code");
    password.input.type="password";password.input.autocomplete="current-password";
    otp.input.required=false;otp.input.inputMode="numeric";otp.input.autocomplete="one-time-code";
    const auth=node("fieldset");
    const passkey=button("Verify with a passkey",async ()=>{
      if(save.disabled)return;
      save.disabled=true;
      try {
        await window.RadhousePasskeys.prove(request,"confirm");
        if(!dialog.open)return;
        auth.hidden=auth.disabled=true;
        password.input.value=otp.input.value="";
        save.disabled=false;
        form.requestSubmit();
      }catch{
        if(!dialog.open)return;
        save.disabled=false;
        notice.textContent="Passkey verification didn’t finish. Try again or use your password.";
      }
    });
    passkey.hidden=!window.RadhousePasskeys?.supported;
    auth.append(node("legend","Confirm your identity"),passkey,password.row,otp.row);
    auth.hidden=auth.disabled=true;
    notice.setAttribute("role","status");
    form.append(name.row,description.row,steps.row,
      node("p","Hermes saves these instructions for future conversations. Review them for secrets or unwanted actions. Saving grants no extra tools."),
      auth,notice,save,button("Cancel",close));
    form.onsubmit=async event=>{
      event.preventDefault();
      if(save.disabled)return;
      const skill={name:name.input.value.trim(),description:description.input.value.trim().replace(/\s+/g," "),instructions:steps.input.value.trim()};
      if(!skill.description || !skill.instructions){notice.textContent="Add a description and instructions.";return;}
      save.disabled=true;
      for(const el of [name,description,steps])el.input.readOnly=true;
      notice.textContent="Checking your skill…";
      try{
        if(!auth.hidden){
          try{await request("/auth/reauthenticate",{password:password.input.value,totp_code:otp.input.value});}
          catch{notice.textContent="Check your password and authenticator code.";return;}
          finally{password.input.value=otp.input.value="";}
          if(!dialog.open)return;
          auth.hidden=auth.disabled=true;
        }
        const receipt=await request("/connections/skills",skill);
        if(!dialog.open)return;
        if(receipt.state!=="installed" || receipt.name!==skill.name)throw new Error("skill_unverified");
        dialog.querySelector("h2").textContent="Skill saved";
        notice.textContent=skill.name+" is available in Message options → Skills.";
        form.replaceChildren(notice,button("Use in chat",()=>pick(skill.name,notice),true),button("Done",close));
        form.querySelector("button").focus();
      }catch(error){
        if(!dialog.open)return;
        if(error.message==="reauthentication_required"){
          auth.hidden=auth.disabled=false;
          notice.textContent="Confirm your identity to save this skill.";
          (passkey.hidden?password.input:passkey).focus();
        }else notice.textContent=errors[error.message]||"Couldn’t confirm installation. Check Skills before trying again.";
      }finally{
        save.disabled=false;
        for(const el of [name,description,steps])el.input.readOnly=false;
      }
    };
    dialog.append(form);
    dialog.showModal();
  }
  function offer(actions,text){
    if(!text.includes("```skill"))return;
    const lines=text.replace(/\r\n/g,"\n").split("\n");
    const start=lines.findIndex(line=>line.trim()==="```skill");
    if(start<0)return;
    const end=lines.findIndex((line,i)=>i>start && line.trim()==="```");
    if(end<0)return;
    const content=lines.slice(start+1,end);
    if(content[0]==="---")content.shift();
    if(!content[0]?.startsWith("name:") || !content[1]?.startsWith("description:"))return;
    const name=content.shift().slice(5).trim(),description=content.shift().slice(12).trim();
    if(content[0]==="---")content.shift();
    actions.append(button("Review skill",()=>review({name,description,instructions:content.join("\n").trim()}),true));
  }
  document.getElementById("chat-skills").addEventListener("click",library);
  return {offer,close};
};
