const settingsUI = (() => {
 const {icon,deviceIcon}=artwork;
 const labels=Array.from(document.querySelectorAll(".settings-tabs > *"),(tab,i)=>{
  const copy=document.createElement("span"), detail=document.createElement("small");
  tab.setAttribute("aria-label",tab.textContent);
  detail.textContent="Loading…";
  copy.append(tab.textContent,detail);
  tab.replaceChildren(icon(["server","pulse","network","users","cert"][i]),copy);
  return detail;
 });
 function show(i,text,tone=""){
  const label=labels[i];
  label.textContent=text;
  label.dataset.tone=tone;
  if(tone==="warn")label.prepend(icon("warning"));
 }
 let devices=new Map();
 async function refresh(path,paint,fail,delay){
  try{
   const response=await fetch("/api/"+path,{signal:AbortSignal.timeout(8000)});
   if(!response.ok)throw Error();
   paint(await response.json());
  }catch{fail()}
  finally{setTimeout(()=>refresh(path,paint,fail,delay),delay)}
 }
 function update(snapshot){
  devices=new Map(snapshot.devices.map(d=>[d.name,d]));
  const failed=snapshot.devices.filter(d=>d.status==="Failing").length;
  show(0,devices.size+(devices.size===1?" device":" devices"));
  if(failed){
   const flag=document.createElement("span");
   flag.className="offline";
   flag.textContent=failed+" failing";
   labels[0].append(" · ",flag);
  }
  const down=snapshot.unifi?.state==="Down";
  show(1,(snapshot.dry_run?"Dry run":"Live")+(down?" · Down":""),down?"bad":snapshot.unifi?.state==="Up"?"good":"");
  document.dispatchEvent(new Event("endpoint-health"));
 }
 refresh("status",update,()=>{
  devices.clear();
  show(0,"Unavailable");show(1,"Unavailable");
  document.dispatchEvent(new Event("endpoint-health"));
 },5000);
 refresh("settings/summary",s=>{
  show(2,s.families.join(" + ")||"Unconfigured");
  show(3,s.users+(s.users===1?" user":" users")+" · Pushover "+(s.pushover?"on":"off"));
  const days=Math.ceil((s.expires*1000-Date.now())/86400000);
  if(!s.https)show(4,"HTTP only");
  else if(!s.ready)show(4,"HTTPS pending","warn");
  else if(!s.expires)show(4,"HTTPS ready","good");
  else show(4,days<=0?"Expired":days===1?"Expires within 24h":"Expires in "+days+" days",days<=14?"warn":"good");
 },()=>{for(const i of [2,3,4])show(i,"Unavailable")},15000);
 return {icon,deviceIcon,invalidate:name=>devices.delete(name),lookup:name=>devices.get(name)};
})();
