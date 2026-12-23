// Local vector artwork shared by the read-only dashboard and settings.
const artwork = (() => {
 const paths = {
  container:"M1 12h16q3-3 6-1-2 2-4 2-2 8-10 8-6 0-8-9ZM4 12V8h12v4M7 8V4h6v8M7 8v4m3-8v8M5 16h.3",
  home:"M2 11 12 2l10 9M5 9v12h5v-7h4v7h5V9",
  radio:"M12 9a1.5 1.5 0 1 0 .01 0M12 12 7 22h10zM8 6q-4 4 0 8m8-8q4 4 0 8M5 3q-7 7 0 14M19 3q7 7 0 14",
  cube:"M12 1 22 6.5v11L12 23 2 17.5v-11zM2 6.5 12 12l10-5.5M12 12v11",
  monitor:"M2 3h20v14H2zM12 17v4M7 21h10",
  bolt:"M14 1 4 14h7l-1 9 10-13h-7z",
  passed:"M5 12.5 10 17.5 19 7",
  failed:"M6.5 6.5 17.5 17.5M17.5 6.5 6.5 17.5",
  dns:"M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M2 12h20M12 2c-5.5 5-5.5 15 0 20 5.5-5 5.5-15 0-20Z",
  clock:"M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M12 6v6l4 2",
  sliders:"M2 6h4m4 0h12M2 18h12m4 0h4M10 6a2 2 0 1 1-4 0 2 2 0 1 1 4 0m8 12a2 2 0 1 1-4 0 2 2 0 1 1 4 0",
  gear:"M10 2h4l1 3 2 1 3-1 2 4-2 2v2l2 2-2 4-3-1-2 1-1 3h-4l-1-3-2-1-3 1-2-4 2-2v-2L2 9l2-4 3 1 2-1zM16 12a4 4 0 1 1-8 0 4 4 0 1 1 8 0",
  exit:"M10 3H3v18h7M8 12h14m-5-5 5 5-5 5",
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
  svg.dataset.icon=key;
  svg.setAttribute("viewBox","0 0 24 24");
  svg.setAttribute("aria-hidden","true");
  const path=document.createElementNS(svg.namespaceURI,"path");
  path.setAttribute("d",paths[key]);
  svg.append(path);
  return svg;
 }
 const types={disk:"Database / NAS",container:"Containers",home:"Home automation",radio:"Radio tower",
  wifi:"Wireless",server:"Server",dns:"DNS",clock:"NTP clock",cube:"Appliance",network:"Switch",camera:"Camera",media:"Media",door:"Door",tool:"Workshop"};
 const rules=[
  [/docker|container|podman/i,"container"],[/home[ _-]?assistant/i,"home"],
  [/meshbase[-_ ]?t|meshtastic|\bap\b|wi-?fi|access point/i,"wifi"],
  [/meshbase|meshcore|piaware|ads-?b|radio/i,"radio"],[/openhab|appliance/i,"cube"],
  [/\bdb\d*\b|database|mysql|postgres|mariadb|\bnas\b|storage/i,"disk"],
  [/switch|router/i,"network"],[/camera|\bcam\b/i,"camera"],[/media|plex/i,"media"],
  [/door/i,"door"],[/workshop/i,"tool"]
 ];
 function deviceIconKey(name,override,checks=[]){
  if(Object.hasOwn(types,override))return override;
  if(checks.some(check=>check.type==="ntp"))return "clock";
  if(checks.some(check=>check.type==="dns"))return "dns";
  return rules.find(([re])=>re.test(name))?.[1]||"server";
 }
 function deviceIcon(name,override,checks){
  return icon(deviceIconKey(name,override,checks));
 }
 return {icon,deviceIcon,deviceIconKey,types};
})();
