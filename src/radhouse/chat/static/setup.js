"use strict";
const $=id=>document.getElementById(id);
const messages={
  invalid_setup_code:"Check the private setup code for this installation.",
  invalid_code:"Check the six digits in your authenticator and try a fresh code.",
  setup_expired:"This setup has expired. Reload to start again.",
  setup_busy:"Several setup attempts are pending. Try again in ten minutes.",
  invalid_setup:"Check the username, password and authenticator code."
};
function note(value=""){$("notice").textContent=value;$("notice").hidden=!value;}
function step(security){
  $("security").hidden=!security;$("owner").hidden=security;
  document.querySelector("li[aria-current]").removeAttribute("aria-current");
  document.querySelectorAll("li")[security?1:0].setAttribute("aria-current","step");
  note();
  $(security?"code":"username").focus({preventScroll:true});
  window.scrollTo(0,0);
}
function clearEnrollment(){
  $("secret").textContent="";$("qr").width=0;$("code").value="";
  document.querySelector("details").open=false;
}
async function submit(event,path,body,done){
  event.preventDefault();note();
  const form=event.currentTarget;
  for(const control of form.elements)control.disabled=true;
  try{
    const response=await fetch("/setup/"+path,{method:"POST",headers:{"Content-Type":"application/json","X-Radhouse-Setup":"1"},body:JSON.stringify(body)});
    const data=await response.json();
    if(!response.ok)throw new Error(data.error);
    done(data);
  }catch(error){note(messages[error.message]||"Couldn’t complete setup. Reload Radhouse to check whether your account was saved.");}
  finally{for(const control of form.elements)control.disabled=false;}
}
$("owner").onsubmit=event=>{
  event.preventDefault();
  if($("password").value!==$("confirm").value){note("The passwords don’t match.");return;}
  submit(event,"start",{username:$("username").value,setup_code:$("claim-code").value},data=>{
    const qr=$("qr");qr.width=qr.height=data.qr.length*6;
    const ctx=qr.getContext("2d");ctx.fillStyle="white";ctx.fillRect(0,0,qr.width,qr.height);
    ctx.fillStyle="#132e21";
    data.qr.forEach((row,y)=>row.forEach((cell,x)=>{if(cell)ctx.fillRect(x*6,y*6,6,6);}));
    $("secret").textContent=data.secret;step(true);
  });
};
$("back").onclick=()=>{clearEnrollment();step(false);};
$("security").onsubmit=event=>submit(event,"finish",{password:$("password").value,code:$("code").value},data=>{
  clearEnrollment();$("owner").reset();location.replace(data.next);
});
window.addEventListener("pagehide",()=>{clearEnrollment();$("owner").reset();});
fetch("/setup/options").then(r=>r.json()).then(options=>{
  $("claim").hidden=!options.requires_code;$("claim-code").required=options.requires_code;
  $("next").disabled=false;
}).catch(()=>note("Open Radhouse from the configured address to set up this workspace."));
