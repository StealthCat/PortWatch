// Shared by the three administrator pages. All SVG paths are local artwork.
const settingsUI = (() => {
 const paths = {
  server:"M4 3h16q2 0 2 2v4q0 1-2 1H4q-2 0-2-1V5q0-2 2-2Zm0 11h16q2 0 2 2v3q0 2-2 2H4q-2 0-2-2v-3q0-2 2-2ZM6 6.5h.4M6 17.5h.4",
  pulse:"M5 2h14q3 0 3 3v14q0 3-3 3H5q-3 0-3-3V5q0-3 3-3ZM4 13h4l2-6 4 10 2-5h4",
  network:"M9 2h6v6H9zM2 16h6v6H2zM16 16h6v6h-6zM12 8v4M5 16v-4h14v4",
  users:"M15 21v-2a5 5 0 0 0-5-5H6a5 5 0 0 0-5 5v2zM12 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0ZM16 3a4 4 0 0 1 0 8m2 3q5 0 5 7h-5",
  cert:"M20 10a8 8 0 1 1-16 0 8 8 0 1 1 16 0ZM7 17l-2 6 7-3 7 3-2-6",
  warning:"M12 2 1 22h22zM12 9v5m0 4v.1",
  wifi:"M1 8q11-10 22 0M5 12q7-6 14 0M9 16q3-3 6 0M12 20h.1",
  camera:"M3 4l19 4-2 7-19-4zM10 13l-2 5H3m0-2v5",
  media:"M5 4h14q3 0 3 3v10q0 3-3 3H5q-3 0-3-3V7q0-3 3-3ZM10 8l6 4-6 4z",
  disk:"M3 6a9 4 0 1 0 18 0 9 4 0 1 0-18 0ZM3 6v12a9 4 0 0 0 18 0V6M3 12a9 4 0 0 0 18 0",
  door:"M6 2h12v20H6zM14 12h.1",
  tool:"M21 6a6 6 0 0 1-7 8l-8 8-4-4 8-8a6 6 0 0 1 8-7l-4 4 3 3z",
  search:"M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0ZM15 15l6 6"
 };
 function icon(key){
  const svg=document.createElementNS("http://www.w3.org/2000/svg","svg");
  svg.setAttribute("viewBox","0 0 24 24");
  svg.setAttribute("aria-hidden","true");
  const path=document.createElementNS(svg.namespaceURI,"path");
  path.setAttribute("d",paths[key]);
  svg.append(path);
  return svg;
 }
 function deviceIcon(name){
  const match=[[/\bap\b|wi-?fi|access point/i,"wifi"],[/camera|\bcam\b/i,"camera"],
   [/media|plex/i,"media"],[/door/i,"door"],[/\bnas\b|storage/i,"disk"],[/workshop/i,"tool"]].find(([re])=>re.test(name));
  return icon(match?.[1]||"server");
 }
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
