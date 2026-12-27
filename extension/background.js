// Realtime Subtitles: background service worker.
//
// Connects each video the content scripts find to the desktop app, which
// pre-generates subtitles ahead of the playhead. The app is started through
// native messaging (only this extension may launch it); after that all
// traffic goes over a localhost WebSocket that needs the token the app hands
// back. The worker also remembers which stream URLs each tab's player loads,
// for sites the app can't read by page address alone.
//
// Where nothing can be read ahead (DRM-protected video, live streams), the
// popup offers live captions instead: the tab's own sound is captured (only
// after the user clicks) and captioned in real time by the app.

importScripts("labels.js");
const HOST = "io.github.mimicue.bridge";
// Registration handshake only. Installing the extension never starts capture.
chrome.runtime.onInstalled.addListener(() => {
  chrome.runtime.sendNativeMessage(HOST, {type:"describe"}).catch(()=>{});
});
const DEFAULTS = { enabled: true, target: "Chinese", spoken: "Japanese", disabledSites: [] };

let ws = null;
let connecting = null;
let keepAlive = null;
let service = null; // { port, token } from the app

// tabIds with live captions running (or starting)
const liveTabs = new Set();
const liveRuns = new Map();
const liveJumps = new Map();
const BOOT_FRAMES = 128; // 4.096 seconds on a cold local model start
function activeRun(tabId, run) {
  return !!run && liveTabs.has(tabId) && liveRuns.get(tabId) === run;
}
// The previous few confirmed tracks remain in this worker only. No new
// browser storage, request permissions or cross-page subtitle guessing.
const warmTracks = new Map();
function remember(s) {
  if (!s.warmKey || !s.cues.length || s.cues.length > 4500) return;
  warmTracks.delete(s.warmKey);
  warmTracks.set(s.warmKey, { cues: s.cues, at: Date.now() });
  if (warmTracks.size > 6) warmTracks.delete(warmTracks.keys().next().value);
}

// sid ("tabId:frameId") -> { port, tabId, video, status, cues, language }
const sessions = new Map();
// tabId -> recent media/stream URLs requested by that tab's player
const mediaByTab = new Map();

// ------------------------------------------------------------ settings
async function settings() {
  return { ...DEFAULTS, ...(await chrome.storage.local.get(DEFAULTS)) };
}

function siteOf(url) {
  try { return new URL(url).hostname; } catch { return ""; }
}

// ------------------------------------------------------------ stream URLs
const STREAM = /\.(m3u8|mpd)(\?|$)/i;
const MEDIA_FILE = /\.(mp4|m4a|m4v|webm|mov|mp3|aac|ogg|opus)(\?|$)/i;

chrome.webRequest.onBeforeRequest.addListener(
  (details) => {
    if (details.tabId < 0 || !/^https?:/.test(details.url)) return;
    const isManifest = STREAM.test(details.url);
    const isMedia = details.type === "media" || MEDIA_FILE.test(details.url);
    if (!isManifest && !isMedia) return;
    const list = mediaByTab.get(details.tabId) || [];
    const previous = list.findIndex(e => e.url === details.url && e.frameId === details.frameId);
    if (previous >= 0) list.splice(previous,1);
    // Playlists first: they cover the whole video, a media file may be one segment.
    list.push({url:details.url,manifest:isManifest,hls:/\.m3u8(\?|$)/i.test(details.url),
               at:Date.now(),frameId:details.frameId});
    list.sort((a, b) => (b.manifest - a.manifest) || (b.at - a.at));
    mediaByTab.set(details.tabId, list.slice(0, 12));
    if (isManifest && /\.m3u8(\?|$)/i.test(details.url)) {
      const active=sessions.get(details.tabId+":"+details.frameId);
      if (active?.pending) prepare(active,details.url);
    }
  },
  { urls: ["<all_urls>"], types: ["media", "xmlhttprequest", "other"] }
);

// Some players use an extensionless media URL. Only check the MIME field
// for requests of a player already detected in that frame. No header values
// are retained or forwarded. We never request extraHeaders or cookies.
chrome.webRequest.onHeadersReceived.addListener((d) => {
  if (d.tabId<0 || !/^https?:/.test(d.url) || STREAM.test(d.url)) return;
  const s=sessions.get(d.tabId+":"+d.frameId);
  if (!s || (!s.pending && !s.video) || s.video?.drm ||
      s.status.state==="off" || liveTabs.has(d.tabId)) return;
  const type=d.responseHeaders?.find(h => h.name.toLowerCase()==="content-type")?.value || "";
  if (!/^(application|audio)\/(vnd\.apple\.|x-)?mpegurl(;|$)/i.test(type.trim())) return;
  const list=(mediaByTab.get(d.tabId)||[]).filter(e=>e.url!==d.url || e.frameId!==d.frameId);
  list.unshift({url:d.url,manifest:true,hls:true,frameId:d.frameId,at:Date.now()});
  mediaByTab.set(d.tabId,list.slice(0,12));
  if (s.pending) prepare(s,d.url);
}, {urls:["<all_urls>"],types:["media","xmlhttprequest","other"]},["responseHeaders"]);
chrome.tabs.onRemoved.addListener((tabId) => mediaByTab.delete(tabId));

// ------------------------------------------------------------ the app
async function connect() {
  if (ws && ws.readyState === WebSocket.OPEN) return ws;
  if (connecting) return connecting;
  connecting = (async () => {
    let reply;
    try {
      reply = await chrome.runtime.sendNativeMessage(HOST, { type: "connect" });
    } catch (err) {
      throw new Error("未检测到本地字幕程序，请检查安装。");
    }
    if (!reply || !reply.ok) throw new Error(reply?.error || "无法启动本地字幕程序。");
    service = { port: reply.port, token: reply.token };
    const sock = new WebSocket(`ws://127.0.0.1:${reply.port}/?token=${encodeURIComponent(reply.token)}`);
    await new Promise((resolve, reject) => {
      sock.onopen = resolve;
      sock.onerror = () => reject(new Error("无法连接本地字幕程序。"));
    });
    sock.onmessage = (event) => onServiceMessage(JSON.parse(event.data));
    sock.onclose = () => {
      if (ws !== sock) return;
      ws = null;
      clearInterval(keepAlive);
      for (const s of sessions.values()) {
        if (liveTabs.has(s.tabId)) continue;
        updateStatus(s, { state: "disconnected", message: "本地程序已断开，播放视频时会重连。" });
      }
    };
    ws = sock;
    // An open WebSocket with traffic keeps the service worker alive.
    clearInterval(keepAlive);
    keepAlive = setInterval(() => send({ type: "ping" }), 20000);
    return sock;
  })();
  try {
    return await connecting;
  } finally {
    connecting = null;
  }
}

function send(message) {
  if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(message));
}

// Bridge only clear, eligible HTML player audio. This never asks Chrome for a
// tab-capture grant. Stop on site change, seek, pause, disable or manual live.
function dropBridge(s,inform=false){
  const b=s.bridge;
  s.bridge=null;
  if(!b)return;
  clearTimeout(b.watch);
  b.queue.length=0;
  if(b.ws && b.ws.readyState<2) try { b.ws.close(); }catch{}
  if(inform)post(s,{type:"player-stop",serial:b.serial,epoch:b.epoch});
}
async function prefs(s,cfg){
  const video=s.video;
  if(!video) return;
  const generation=s.prefsSeq=(s.prefsSeq||0)+1;
  const p=await chrome.storage.local.get({playerAssist:true});
  if(s.video!==video||generation!==s.prefsSeq||sessions.get(s.sid)!==s)return;
  const active=!!(p.playerAssist && cfg.enabled && cfg.spoken==="Japanese" &&
    cfg.target==="Chinese" && !video.drm && !liveTabs.has(s.tabId) &&
    !cfg.disabledSites.includes(siteOf(video.page_url)) && /^https?:\/\//.test(video.page_url) &&
    Number.isFinite(video.duration) && video.duration>0 && Number.isInteger(video.serial));
  s.permit=active;
  if(!active) dropBridge(s);
  post(s,{type:"prefs",serial:video.serial,active});
  chrome.tabs.getZoom(s.tabId).then(zoom=>{
    if(s.video===video&&sessions.get(s.sid)===s)post(s,{type:"zoom",zoom});
  }).catch(()=>{});
}
chrome.tabs.onZoomChange.addListener(({tabId,newZoomFactor})=>{
  for(const s of tabSessions(tabId))post(s,{type:"zoom",zoom:newZoomFactor});
});
chrome.storage.onChanged.addListener(async (changes,area)=>{
  if(area==="local"&&changes.playerAssist){
    const cfg=await settings();
    for(const s of sessions.values())if(s.video)prefs(s,cfg);
  }
});
function isOwner(s,b){
  return s.bridge===b && sessions.get(s.sid)===s && s.video?.serial===b.serial &&
    s.permit && !liveTabs.has(s.tabId) && !s.video?.drm;
}
async function startBridge(s,b){
  try {
    await connect();
    if(!isOwner(s,b))return;
    const url="ws://127.0.0.1:"+service.port+"/?live=1&token="+encodeURIComponent(service.token);
    const sock=b.ws=new WebSocket(url);
    b.watch=setTimeout(()=>{if(isOwner(s,b)&&!b.running)dropBridge(s,true);},30000);
    sock.onopen=()=>{
      if(!isOwner(s,b)){sock.close();return;}
      sock.send(JSON.stringify({type:"live-start",spoken:"Japanese",target:"Chinese",player:true,pcm:"s16-shift"}));
    };
    sock.onmessage=ev=>{
      if(!isOwner(s,b))return;
      const m=JSON.parse(ev.data);
      if(m.type==="live-status"){
        if(m.state==="running"){
          clearTimeout(b.watch);
          b.running=true;
          b.precise=m.pcm==="s16-shift";
          for(const part of b.queue) sock.send(playerPacket(part,b.precise));
          b.queue.length=0;
        }else if(m.state==="error")dropBridge(s,true);
      }
      if(m.type==="live"&&m.text)
        post(s,{type:"player-caption",serial:b.serial,epoch:b.epoch,id:m.id,final:m.final,text:m.text,
                begin:m.begin,end:m.end,skipped:b.skipped||0});
    };
    sock.onclose=()=>{if(isOwner(s,b))dropBridge(s,true);};
    sock.onerror=()=>{if(isOwner(s,b))dropBridge(s,true);};
  } catch { if(isOwner(s,b))dropBridge(s,true); }
}
function playerPacket(pcm,precise){
  if(precise || pcm.byteLength===1024)return pcm;
  // A previous native build might be finishing a connection during rollback.
  const data=new Int16Array(pcm.buffer,pcm.byteOffset,512),scale=1<<pcm[1024];
  for(let j=0;j<data.length;j++)data[j]=Math.round(data[j]/scale);
  return pcm.subarray(0,1024);
}
function bridgeInput(s,msg){
  if(!s.permit || liveTabs.has(s.tabId) || s.video?.drm || sessions.get(s.sid)!==s ||
     msg.serial!==s.video?.serial || !Number.isSafeInteger(msg.epoch))return;
  if(msg.type==="player-stop"){
    if(s.bridge?.epoch===msg.epoch)dropBridge(s);
    return;
  }
  if(typeof msg.audio!=="string"||msg.audio.length!==1368)return;
  let pcm;
  try {
    if(typeof Uint8Array.fromBase64==="function") pcm=Uint8Array.fromBase64(msg.audio);
    else {
      const raw=atob(msg.audio);if(raw.length!==1024 && raw.length!==1025)return;
      pcm=new Uint8Array(raw.length);for(let i=0;i<raw.length;i++)pcm[i]=raw.charCodeAt(i);
    }
    if(pcm.byteLength!==1024 && !(pcm.byteLength===1025 && pcm[1024]>=1 && pcm[1024]<=8))return;
  } catch{return;}
  if(s.bridge?.epoch!==msg.epoch){
    dropBridge(s);
    const b=s.bridge={serial:msg.serial,epoch:msg.epoch,queue:[],ws:null,running:false};
    startBridge(s,b);
  }
  const b=s.bridge;
  if(b.running && b.ws?.readyState===WebSocket.OPEN){
    if(b.ws.bufferedAmount>160*1024){dropBridge(s,true);return;}
    b.ws.send(playerPacket(pcm,b.precise));
  }else{
    // Only a short in-memory preroll across cold startup, no accumulating backlog.
    if(b.queue.length>=BOOT_FRAMES){b.queue.shift();b.skipped=(b.skipped||0)+1;}
    b.queue.push(pcm);
  }
}

function onServiceMessage(msg) {
  const s = sessions.get(msg.sid);
  if (!s || liveTabs.has(s.tabId)) return;
  if (msg.type === "status") {
    updateStatus(s, msg);
  } else if (msg.type === "preview") {
    if (!liveTabs.has(s.tabId)) post(s, {type: "preview", cues: msg.cues});
  } else if (msg.type === "cues") {
    s.cues = msg.cues;
    remember(s);
    s.language = msg.language;
    post(s, { type: "cues", cues: msg.cues });
  }
}

function updateStatus(s, status) {
  s.status = { ...s.status, ...status };
  if (["off","live-on","live-starting","protected","disconnected"].includes(s.status.state)) {
    s.permit=false; dropBridge(s);
  }
  post(s, { type: "status", status: s.status });
}

function post(s, message) {
  try { s.port.postMessage(message); } catch { /* frame gone */ }
}

// ------------------------------------------------------------ videos
async function prepare(s, playlist) {
  const pending=s.pending;
  if (!pending || s.video || liveTabs.has(s.tabId) || s.prepared===playlist || !playlist ||
      (s.attempts || 0)>=3) return;
  const cfg=await settings();
  if (!cfg.enabled || cfg.disabledSites.includes(siteOf(pending.page_url))) return;
  if (s.video || s.prepared===playlist || s.pending !== pending || sessions.get(s.sid)!==s) return;
  s.prepared=playlist;
  s.attempts=(s.attempts||0)+1;
  try { await connect(); } catch { s.prepared=false; return; }
  if (s.video || s.pending!==pending || s.prepared!==playlist ||
      sessions.get(s.sid)!==s || liveTabs.has(s.tabId)) return;
  send({type:"prepare",sid:s.sid,page_url:pending.page_url,playlist,
        agent:navigator.userAgent,spoken:cfg.spoken,target:cfg.target});
}

async function openSession(s) {
  const video = s.video;
  const ticket = s.ticket = (s.ticket || 0) + 1;
  const cfg = await settings();
  if (sessions.get(s.sid) !== s || s.ticket !== ticket) return;
  s.warmKey = "";
  prefs(s,cfg);
  if (!cfg.enabled || cfg.disabledSites.includes(siteOf(video.page_url))) {
    updateStatus(s, { state: "off", message: "本站字幕已关闭。" });
    send({ type: "close", sid: s.sid });
    return;
  }
  if (liveTabs.has(s.tabId)) return; // live captions already cover this tab
  if (video.drm || !Number.isFinite(video.duration)) send({ type: "close", sid: s.sid });
  if (video.drm) {
    updateStatus(s, {
      state: "protected",
      message: "受保护的视频无法预读。",
    });
    return;
  }
  if (!Number.isFinite(video.duration)) {
    updateStatus(s, { state: "live", message: "直播无法预读，请开启极速听译。" });
    return;
  }
  const mediaId = /^https?:/.test(video.src) ? video.src :
    (mediaByTab.get(s.tabId) || []).find(e => e.manifest && e.frameId === Number(s.sid.split(":")[1]))?.url;
  if (mediaId) {
    s.warmKey = JSON.stringify([video.page_url, mediaId, video.duration.toFixed(2), cfg.target, cfg.spoken]);
    const warm = warmTracks.get(s.warmKey);
    if (warm && Date.now() - warm.at < 1800000) {
      s.cues = warm.cues;
      post(s, { type: "cues", cues: s.cues });
    }
  }
  updateStatus(s, {state: "starting", message: "正在准备字幕…", ready_until: 0, duration: video.duration});
  try {
    await connect();
  } catch (err) {
    updateStatus(s, { state: "error", message: err.message });
    return;
  }
  if (s.ticket !== ticket || sessions.get(s.sid) !== s || liveTabs.has(s.tabId)) return;
  // The video's own frame first: pages often embed ads with videos of their own.
  const frameId = Number(s.sid.split(":")[1]);
  const media = (mediaByTab.get(s.tabId) || [])
    .filter(e => e.frameId === frameId && Date.now() - e.at < 7200000)
    .sort((a,b) => Number(b.manifest) - Number(a.manifest) || b.at - a.at)
    .map((e) => e.url);
  if (video.src && /^https?:/.test(video.src)) {
    // A player can replace its src without navigating. Do not carry over an
    // unrelated HLS advertisement in that tab if the element has its own URL.
    if (/\.(mp4|m4v|mov|webm|m3u8)(\?|$)/i.test(video.src)) media.length = 0;
    if (!media.includes(video.src)) media.unshift(video.src);
  }
  send({
    type: "open",
    sid: s.sid,
    page_url: video.page_url,
    media_urls: media,
    playlist: (mediaByTab.get(s.tabId)||[]).find(e=>e.frameId===frameId && e.hls && media.includes(e.url))?.url || "",
    headers: { Referer: video.page_url, "User-Agent": navigator.userAgent },
    duration: video.duration,
    position: video.position,
    target: cfg.target,
    spoken: cfg.spoken,
  });
}

chrome.runtime.onConnect.addListener((port) => {
  if (port.name !== "rtsubs-frame" || !port.sender?.tab) return;
  const tabId = port.sender.tab.id;
  const sid = `${tabId}:${port.sender.frameId || 0}`;
  const s = { sid, port, tabId, video: null, status: {}, cues: [], language: "" };
  if(sessions.has(sid))dropBridge(sessions.get(sid));
  sessions.set(sid, s);

  port.onMessage.addListener((msg) => {
    if (msg.type === "player-pcm" || msg.type === "player-stop") {
      bridgeInput(s,msg);
    } else if (msg.type === "candidate" && !s.video) {
      s.pending = msg;
      const list = mediaByTab.get(tabId) || [];
      const item = list.find(e=>e.frameId===(port.sender.frameId||0) &&
                         Date.now()-e.at < 3500 && e.hls);
      if (item) prepare(s,item.url);
      else {
        // Warm the local model when a visible player starts loading metadata.
        // Do not capture sound, pass the page URL or start an unattended session.
        settings().then(cfg => {
          if (cfg.enabled && !cfg.disabledSites.includes(siteOf(msg.page_url)) &&
              cfg.spoken === "Japanese" && s.pending === msg && sessions.get(sid) === s)
            connect().catch(() => {});
        });
      }
    } else if (msg.type==="abort-candidate" && !s.video) {
      s.pending=null;
      if (s.prepared) send({type:"close",sid});
      s.prepared=false;
    } else if (msg.type === "video") {
      s.pending=null;
      dropBridge(s);
      s.permit=false;
      s.status={};
      s.video = msg;
      s.cues = [];
      openSession(s);
    } else if (msg.type === "position" && s.video) {
      s.video.position = msg.time;
      if (liveTabs.has(tabId)) {
        if (msg.jump && service && liveRuns.has(tabId)) {
          const marker=(liveJumps.get(tabId)||0)+1;
          liveJumps.set(tabId,marker);
          chrome.runtime.sendMessage({target:"offscreen",type:"capture-seek",tabId,marker,
            run:liveRuns.get(tabId),port:service.port,token:service.token}).catch(()=>{});
        }
        return;
      }
      if (s.status.state === "disconnected") {
        // The app shut down while idle: playing again starts it again.
        s.status.state = "starting";
        openSession(s);
      } else {
        send({ type: "position", sid, time: msg.time, jump: msg.jump === true });
      }
    }
  });
  port.onDisconnect.addListener(() => {
    if (sessions.get(sid) !== s) return;
    dropBridge(s);
    sessions.delete(sid);
    send({ type: "close", sid });
  });
});

// ------------------------------------------------------------ live captions
function tabSessions(tabId) {
  return [...sessions.values()].filter((s) => s.tabId === tabId && s.video);
}

async function ensureOffscreen() {
  const existing = await chrome.runtime.getContexts({ contextTypes: ["OFFSCREEN_DOCUMENT"] });
  if (existing.length) return;
  await chrome.offscreen.createDocument({
    url: "offscreen.html",
    reasons: ["USER_MEDIA"],
    justification: "按用户要求听译当前标签页的声音。",
  });
}

async function startLive(tabId, streamId) {
  const cfg = await settings();
  if (liveTabs.has(tabId) || !cfg.enabled ||
      !tabSessions(tabId).some(s => !cfg.disabledSites.includes(siteOf(s.video.page_url)))) return;
  const run=crypto.randomUUID();
  liveTabs.add(tabId);
  liveRuns.set(tabId,run);
  for (const s of tabSessions(tabId)) {
    send({ type: "close", sid: s.sid });
    s.cues = [];
    post(s, { type: "cues", cues: [] });
    updateStatus(s, { state: "live-starting", message: "正在启动极速听译…", ready_until: 0, tier: "极速听译 · 当前标签页" });
  }
  try {
    await Promise.all([connect(),ensureOffscreen()]);
    if (!activeRun(tabId,run)) return;
    await chrome.runtime.sendMessage({
      target:"offscreen",type:"capture-start",tabId,streamId,run,marker:liveJumps.get(tabId)||0,
      port:service.port,token:service.token,language:cfg.target,spoken:cfg.spoken,
    });
  } catch {
    if (activeRun(tabId,run)) onLiveStatus(tabId,"error","听译启动失败，请再试一次。");
  }
}

function stopLive(tabId) {
  if (!liveTabs.has(tabId)) return;
  const run=liveRuns.get(tabId);
  chrome.runtime.sendMessage({target:"offscreen",type:"capture-stop",tabId,run}).catch(()=>{});
  onLiveStatus(tabId,"stopped","");
}

function onLiveStatus(tabId, state, message) {
  if (state === "stopped" || state === "error") {
    liveTabs.delete(tabId);liveRuns.delete(tabId);liveJumps.delete(tabId);
  }
  for (const s of tabSessions(tabId)) {
    post(s, { type: "live", clear: true });
    if (state === "running") {
      updateStatus(s, { state: "live-on", message: "" });
    } else if (state === "starting" || state === "reconnecting") {
      updateStatus(s, { state: "live-starting", message: message || "正在启动极速听译…" });
    } else if (state === "error") {
      updateStatus(s, { state: "error", message: message || "听译已停止。" });
    } else {
      updateStatus(s, { state: "", message: "", tier: "" });
      openSession(s); // back to whatever this video supports
    }
  }
}

chrome.tabs.onRemoved.addListener((tabId) => stopLive(tabId));
chrome.tabs.onUpdated.addListener((tabId, change) => {
  if (change.url) {
    mediaByTab.delete(tabId);
    stopLive(tabId);
  } // a new page: its own video, its own choice
});

// ------------------------------------------------------------ popup
chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (msg.type === "popup-state") {
    const list = tabSessions(msg.tabId)
      .map((s) => ({ sid: s.sid, status: s.bridge ? {...s.status, state:s.bridge.running?"assist-on":"assist-start"} : s.status, video: s.video, cueCount: s.cues.length }));
    reply({ sessions: list, live: liveTabs.has(msg.tabId) });
  } else if (msg.type === "popup-cues") {
    const s = sessions.get(msg.sid);
    reply({ cues: s ? s.cues : [], title: s?.status?.title || "", language: s?.language || "" });
  } else if (msg.type === "settings-changed") {
    applySettings(msg.previous);
  } else if (msg.type === "live-start") {
    startLive(msg.tabId, msg.streamId);
  } else if (msg.type === "live-stop") {
    stopLive(msg.tabId);
  } else if (sender.url === chrome.runtime.getURL("offscreen.html") &&
             msg.type === "live-reconnect") {
    if (!activeRun(msg.tabId,msg.run)) {reply({stop:true});return false;}
    connect().then(()=>reply(activeRun(msg.tabId,msg.run) ?
        {port:service.port,token:service.token} : {stop:true})).catch(()=>reply({}));
    return true;
  } else if (msg.type === "live-event" && sender.url === chrome.runtime.getURL("offscreen.html")
             && activeRun(msg.tabId,msg.run)) {
    if ((msg.marker||0)!==(liveJumps.get(msg.tabId)||0)) return false;
    for (const s of tabSessions(msg.tabId)) post(s, { type: "live", id: msg.id, text: msg.text, final: msg.final });
  } else if (msg.type === "live-status" && sender.url === chrome.runtime.getURL("offscreen.html")
             && activeRun(msg.tabId,msg.run)) {
    onLiveStatus(msg.tabId, msg.state, msg.message);
  }
  return false;
});

async function applySettings(previous) {
  const cfg = await settings();
  for (const tabId of [...liveTabs]) {
    // Live captions use the settings they started with: restart to apply new ones.
    if (cfg.target !== previous.target || cfg.spoken !== previous.spoken || !cfg.enabled ||
        tabSessions(tabId).some(s => cfg.disabledSites.includes(siteOf(s.video.page_url)))) stopLive(tabId);
  }
  for (const s of sessions.values()) {
    if (!s.video && s.pending) {
      s.pending=null;
      s.prepared=false;
      send({type:"close",sid:s.sid});
    }
    if (!s.video || liveTabs.has(s.tabId)) continue;
    prefs(s,cfg);
    const site = siteOf(s.video.page_url);
    const wasOn = previous.enabled && !previous.disabledSites.includes(site);
    const isOn = cfg.enabled && !cfg.disabledSites.includes(site);
    post(s, { type: "visible", on: isOn });
    s.warmKey = "";
    s.ticket = (s.ticket || 0) + 1;
    if (isOn && !wasOn) {
      openSession(s);
    } else if (!isOn && wasOn) {
      send({ type: "close", sid: s.sid });
      updateStatus(s, { state: "off", message: "本站字幕已关闭。" });
    } else if (isOn && (cfg.target !== previous.target || cfg.spoken !== previous.spoken)) {
      post(s,{type:"clear-timeline"});
      send({
        type: "language",
        sid: s.sid,
        target: cfg.target,
        ...(cfg.spoken !== previous.spoken ? { spoken: cfg.spoken } : {}),
      });
    }
  }
}

