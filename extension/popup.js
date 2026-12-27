// Realtime Subtitles popup: settings, progress for the current tab, downloads.

const LANGUAGES = [
  "English", "Chinese", "Cantonese", "Japanese", "Korean", "Spanish", "French", "German",
  "Russian", "Portuguese", "Italian", "Arabic", "Hindi", "Indonesian", "Vietnamese", "Thai",
  "Turkish", "Dutch", "Polish", "Swedish", "Danish", "Finnish", "Czech", "Greek", "Romanian",
  "Hungarian", "Persian", "Malay", "Filipino", "Macedonian", "Ukrainian", "Hebrew", "Norwegian",
];
const DEFAULTS = { enabled:true, target:"Chinese", spoken:"Japanese", disabledSites:[] };
const zh = globalThis.subtitleZh;
let failureUntil=0;
const $ = (id) => document.getElementById(id);
let tab = null;
let site = "";
let current = null;

function fill(select, options, value) {
  for (const [val, label] of options) select.add(new Option(label, val));
  select.value = value;
}

function clock(seconds) {
  if (!Number.isFinite(seconds)) return "--:--";
  const s = Math.max(0, Math.round(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = String(s % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${sec}` : `${m}:${sec}`;
}

async function getSettings() {
  return { ...DEFAULTS, ...(await chrome.storage.local.get(DEFAULTS)) };
}

async function save(change) {
  const previous = await getSettings();
  await chrome.storage.local.set(change);
  chrome.runtime.sendMessage({ type: "settings-changed", previous });
}

let machine = null;
async function describeHost() {
  try {
    const info=await chrome.runtime.sendNativeMessage("io.github.mimicue.bridge",{type:"describe"});
    machine=info?.ok ? info : {ready:false};
  } catch {
    machine={ready:false,missing:true};
  }
  const tiers={lite:"轻量 · 1.8B",standard:"均衡 · 1.8B",pro:"精听 · 7B"};
  $("machine").textContent=machine.ready ? "本机 · "+tiers[machine.tier] :
    machine.missing?"未连接本机程序":"请在控制台准备模型";
  if (machine.ready) {
    $("languageHint").hidden=machine.multilingual;
    for(const option of $("spoken").options)
      option.disabled=!machine.multilingual && option.value!=="Japanese";
    if(!machine.multilingual && $("spoken").value!=="Japanese") {
      $("spoken").value="Japanese";
      await save({spoken:"Japanese"});
      showPair();
    }
  }
}

async function init() {
  const [tabs,cfg,prefs]=await Promise.all([
    chrome.tabs.query({active:true,currentWindow:true}), getSettings(),
    chrome.storage.local.get({subtitleSize:30,playerAssist:true,displayMode:"anchor"})
  ]);
  [tab]=tabs;
  try {
    const u=new URL(tab.url);
    site=/^https?:$/.test(u.protocol) ? u.hostname : "";
  } catch { site = ""; }
  $("siteRow").hidden=!site;

  fill($("target"), [["original", "原文（不翻译）"], ...LANGUAGES.map((l) => [l, zh.names[l]])], cfg.target);
  fill($("spoken"), [["", "自动检测"], ...LANGUAGES.map((l) => [l, zh.names[l]])], cfg.spoken);
  const setSize=(n) => {
    const size=zh.size(n);
    $("subtitleSize").value=String(size);
    $("sizeOut").textContent=size+" 像素";
    $("subtitleSize").setAttribute("aria-valuetext",size+" 像素");
    return size;
  };
  setSize(prefs.subtitleSize);
  $("displayMode").value=prefs.displayMode;
  $("displayMode").onchange=e=>chrome.storage.local.set({displayMode:e.target.value});
  $("subtitleSize").oninput=e=>chrome.storage.local.set({subtitleSize:setSize(e.target.value)});
  $("resetSize").onclick=()=>chrome.storage.local.set({subtitleSize:setSize(30)});
  $("assist").checked=prefs.playerAssist===true;
  $("assist").onchange=e=>chrome.storage.local.set({playerAssist:e.target.checked});
  $("enabled").checked = cfg.enabled;
  $("site").textContent = site || "当前网站";
  $("siteOn").checked = !cfg.disabledSites.includes(site);
  $("siteOn").disabled = !site;

  $("enabled").onchange = (e) => save({ enabled: e.target.checked });
  $("target").onchange = (e) => save({ target: e.target.value });
  $("spoken").onchange = (e) => save({ spoken: e.target.value });
  $("siteOn").onchange = async (e) => {
    const sites = new Set((await getSettings()).disabledSites);
    if (e.target.checked) sites.delete(site); else sites.add(site);
    save({ disabledSites: [...sites] });
  };
  $("preset").onclick=async ()=>{
    $("preset").disabled=true;
    try {
      await save({spoken:"Japanese",target:"Chinese"});
      $("spoken").value="Japanese";
      $("target").value="Chinese";
      showPair();
    } finally { $("preset").disabled=false; }
  };
  for(const el of ["target","spoken","enabled","siteOn","assist"]) {
    $(el).addEventListener("change",showPair);
  }
  showPair();
  $("srt").onclick = () => download("srt");
  $("vtt").onclick = () => download("vtt");
  $("live").onclick = toggleLive;
  $("more").removeAttribute("inert");
  for (const id of ["enabled","resetSize","subtitleSize","displayMode"]) $(id).disabled=false;
  document.body.dataset.loading="false";

  describeHost();
  const tick=()=>refresh().catch(()=>{$('state').textContent='正在重新连接字幕服务…';});
  tick();
  setInterval(tick,750);
}

function showPair(){
  const from=$("spoken").value,to=$("target").value;
  const japanese=from==="Japanese" && to==="Chinese";
  $("from").textContent=zh.names[from]||"自动检测";
  $("to").textContent=zh.names[to]||"原文";
  $("preset").hidden=japanese;
  $("assistFlag").textContent=!$("enabled").checked || !$("siteOn").checked ? "已暂停":
      !japanese?"自定义语言":$("assist").checked?"自动听译已开":"自动听译已关";
  $("card").dataset.off=String(!$("enabled").checked || !$("siteOn").checked);
}
async function refresh() {
  const { sessions, live } = await chrome.runtime.sendMessage({ type: "popup-state", tabId: tab.id });
  // The main video: the one with subtitles, else the longest.
  current = sessions.sort((a, b) => (b.cueCount - a.cueCount) || (b.video.duration - a.video.duration))[0] || null;
  const on=$("enabled").checked && $("siteOn").checked;
  const count=on && current?.cueCount || 0;
  $("exports").hidden=!count;
  $("exportNote").textContent=count?"仅导出已确认的 "+count+" 条字幕":"";
  if (!current) {
    $("live").hidden = $("liveNote").hidden = !live;
    $("srt").disabled = $("vtt").disabled = true;
    $("progress").hidden=true;
    $("detail").textContent="";
    $("videoTitleText").textContent=live?"当前标签页":on?"自动字幕已开启":"字幕已暂停";
    $("state").textContent=live?"正在听译当前标签页":!$("enabled").checked?"打开总开关即可启用字幕。":
        !on?"开启当前网站的字幕即可继续。":"播放视频即可，字幕会跟随播放进度。";
    if(on && machine && !machine.ready) $("state").textContent=machine.missing ?
      "请先安装听幕本机程序，或打开控制台检查与修复。" : "请打开听幕控制台，等待模型准备完成。";
    if (live) $("liveNote").textContent="正在共享当前标签页的声音。";
    if (live) { $("live").textContent = "停止听译"; $("live").dataset.on = "1"; }
    return;
  }
  const { status, video } = current;
  const offerLive = live || ($("enabled").checked && $("siteOn").checked &&
                            status.state !== "off" && !!current.video);
  $("live").hidden = $("liveNote").hidden = !offerLive;
  $("live").textContent = live ? "停止听译" : "极速听译";
  $("live").dataset.on = live ? "1" : "";
  const duration = status.duration || video.duration;
  $("videoTitleText").textContent = live?"当前标签页听译":status.title || site || "当前视频";
  const needed=["unsupported","protected","error","live"].includes(status.state);
  $("live").dataset.needed=String(needed);
  $("liveNote").textContent=live?"正在共享当前标签页的声音。":
      needed?"点击后仅共享当前标签页的声音。":"有字幕时无需点击。手动听译会共享本页声音。";
  if (Date.now()>=failureUntil) $("state").textContent=zh.status(status);
  $("state").dataset.active=String(["live-on","ready","assist-on"].includes(status.state));
  const hint=zh.tier(status);
  const suffix=hint ? " · "+hint : "";

  const ready = status.ready_until || 0;
  const position = video.position || 0;
  const showBar = !live && on && Number.isFinite(duration) && duration > 0 && ready > position && position+.01 >= (status.ready_from||0);
  $("progress").hidden = !showBar;
  if (showBar) {
    const covered = Math.min(ready, duration);
    $("ready").style.left = `${(Math.min(position, covered) / duration) * 100}%`;
    $("ready").style.width = `${(Math.max(0, covered - position) / duration) * 100}%`;
    $("head").style.left = `${(position / duration) * 100}%`;
    const ahead = ready - position;
    $("detail").textContent = ready >= duration - 1
      ? `当前位置已预读到片尾${suffix}`
      : `已预读到 ${clock(ready)}${ahead > 0 ? `（提前 ${clock(ahead)}）` : ""}${suffix}`;
  } else {
    $("detail").textContent = hint;
  }
  $("srt").disabled = $("vtt").disabled = !count;
}

async function toggleLive() {
  if ($("live").dataset.on) {
    chrome.runtime.sendMessage({ type: "live-stop", tabId: tab.id });
    return;
  }
  $("live").disabled = true;
  try {
    // Only allowed right after the user clicks the extension, hence here.
    const streamId = await chrome.tabCapture.getMediaStreamId({ targetTabId: tab.id });
    chrome.runtime.sendMessage({ type: "live-start", tabId: tab.id, streamId });
  } catch (err) {
    $("state").textContent = "无法共享当前标签页的声音，请播放视频后再试。";
    failureUntil=Date.now()+5000;
  } finally {
    $("live").disabled = false;
  }
}

function stamp(seconds, sep) {
  const ms = Math.round(Math.max(0, seconds) * 1000);
  const h = String(Math.floor(ms / 3600000)).padStart(2, "0");
  const m = String(Math.floor((ms % 3600000) / 60000)).padStart(2, "0");
  const s = String(Math.floor((ms % 60000) / 1000)).padStart(2, "0");
  return `${h}:${m}:${s}${sep}${String(ms % 1000).padStart(3, "0")}`;
}

async function download(kind) {
  if (!current) return;
  const { cues, title, language } = await chrome.runtime.sendMessage({ type: "popup-cues", sid: current.sid });
  const body = kind === "srt"
    ? cues.map(([s, e, t], i) => `${i + 1}\n${stamp(s, ",")} --> ${stamp(e, ",")}\n${t}\n`).join("\n")
    : "WEBVTT\n\n" + cues.map(([s, e, t]) => `${stamp(s, ".")} --> ${stamp(e, ".")}\n${t}\n`).join("\n");
  const name = `${(title || site || "字幕").replace(/[\\/:*?"<>|]+/g, " ").trim().slice(0, 80)}.${zh.names[language] || "字幕"}.${kind}`;
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([body], { type: "text/plain;charset=utf-8" }));
  link.download = name;
  link.click();
  setTimeout(()=>URL.revokeObjectURL(link.href),10000);
}

init().catch(()=>{$('state').textContent='插件加载失败，请重新打开。';});

