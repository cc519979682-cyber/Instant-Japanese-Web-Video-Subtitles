// Manual listening only. Acquire the user's tab once. Socket recovery may
// reuse that live track but is never allowed to create another capture.
const captures = new Map();
const MAX_PACKET_COUNT = 128; // a little over 4 s of 16-bit mono while models warm up
const RETRY_MS = [180, 450, 1100];

function owns(c) { return captures.get(c.tabId) === c; }
function notify(c, kind, fields) {
  return chrome.runtime.sendMessage({type:kind, tabId:c.tabId, run:c.run, ...fields});
}
function status(c, state, message="") {
  notify(c, "live-status", {state,message}).catch(()=>{});
}

function release(c, state="", message="") {
  if (!owns(c)) return;
  captures.delete(c.tabId);
  clearTimeout(c.timer);
  clearTimeout(c.watch);
  c.queue.length = 0;
  if (c.node) {
    c.node.port.onmessage = null;
    c.node.disconnect();
  }
  c.source?.disconnect();
  for (const track of c.stream?.getTracks() || []) track.stop();
  if (c.player) c.player.srcObject = null;
  c.context?.close().catch(()=>{});
  if (c.ws?.readyState < 2) c.ws.close();
  if (state) status(c,state,message);
}

function retry(c) {
  if (!owns(c) || c.timer) return;
  clearTimeout(c.watch);
  const old = c.ws;
  c.ws = null; c.running = false;
  if (old?.readyState < 2) old.close();
  if (c.attempt >= RETRY_MS.length || c.track?.readyState === "ended") {
    release(c,"error","本地连接中断，请重新开启听译。");
    return;
  }
  status(c,"reconnecting","正在恢复听译…");
  c.timer = setTimeout(async ()=>{
    if (!owns(c)) return;
    c.timer = null;
    let info;
    try { info = await notify(c,"live-reconnect",{}); } catch {}
    if (!owns(c)) return;
    if (info?.stop) return release(c,"stopped");
    if (!info?.port || !info?.token) return retry(c);
    try { link(c,info); } catch { retry(c); }
  },RETRY_MS[c.attempt++]);
}

function push(c, packet) {
  if (!owns(c)) return;
  if (!c.running || c.ws?.readyState !== WebSocket.OPEN) {
    if (c.queue.length === MAX_PACKET_COUNT) c.queue.shift();
    c.queue.push(packet);
    return;
  }
  if (c.ws.bufferedAmount > 160*1024) return retry(c);
  if (packet.byteLength === 1025 && !c.precise) {
    const gain = 1 << new Uint8Array(packet)[1024];
    const words = new Int16Array(packet, 0, 512);
    for (let j=0; j<words.length; j++) words[j] = Math.round(words[j] / gain);
    packet = words;
  }
  try { c.ws.send(packet); } catch { retry(c); }
}

function link(c, {port,token}) {
  if (!owns(c)) return;
  const sock = c.ws = new WebSocket("ws://127.0.0.1:"+port+"/?live=1&token="+encodeURIComponent(token));
  const current = ()=> owns(c) && c.ws === sock;
  sock.binaryType = "arraybuffer";
  c.watch = setTimeout(()=>{ if (current()) retry(c); },30000);
  sock.onopen = ()=>{
    if (!current()) return;
    sock.send(JSON.stringify({type:"live-start",target:c.language,spoken:c.spoken,
                              pcm:c.spoken==="Japanese"?"s16-shift":undefined}));
  };
  sock.onmessage = ({data})=>{
    if (!current()) return;
    let m;
    try { m = JSON.parse(data); } catch { return; }
    if (m.type === "live-status") {
      if (m.state === "error") return release(c,"error",m.message || "字幕模型暂未就绪。");
      if (m.state !== "running" || c.running) return;
      clearTimeout(c.watch);
      c.precise = m.pcm === "s16-shift";
      c.running = true;
      status(c,"running");
      const backlog = c.queue.splice(0);
      for (const packet of backlog) push(c,packet);
    } else if (c.running && m.type === "live" && m.text) {
      c.attempt=0;
      notify(c,"live-event",{marker:c.marker||0,id:m.id, text:m.text, final:m.final}).catch(()=>{});
    }
  };
  sock.onerror = sock.onclose = ()=>{ if (current()) retry(c); };
}

async function start(msg) {
  const {tabId,streamId,run,language,spoken} = msg;
  const old = captures.get(tabId);
  if (old) release(old);
  const c = {tabId,run,marker:msg.marker||0,language,spoken,queue:[],attempt:0,running:false};
  captures.set(tabId,c);
  status(c,"starting","正在加载本地模型…");
  try {
    const stream = await navigator.mediaDevices.getUserMedia({
      audio:{mandatory:{chromeMediaSource:"tab",chromeMediaSourceId:streamId}}, video:false
    });
    if (!owns(c)) { stream.getTracks().forEach(t=>t.stop()); return; }
    c.stream = stream;
    c.track = stream.getAudioTracks()[0];
    if (!c.track || c.track.readyState === "ended") throw Error("no track");
    c.track.addEventListener("ended",()=>release(c,"stopped"),{once:true});
    // Tab capture mutes native playback. Restore the original signal without
    // sending the analyser's downsampled output to the speakers.
    c.player = new Audio();
    c.player.srcObject = stream;
    await c.player.play();
    if (!owns(c)) return;
    link(c,msg);
    c.context = new AudioContext({sampleRate:16000});
    await c.context.resume();
    if (!owns(c)) return;
    await c.context.audioWorklet.addModule("capture-worklet.js");
    if (!owns(c)) return;
    c.node = new AudioWorkletNode(c.context,"rtsubs-capture",
                                  {processorOptions:{precise:c.spoken==="Japanese"}});
    c.node.port.onmessage = e=>push(c,e.data);
    c.source = c.context.createMediaStreamSource(stream);
    c.source.connect(c.node);
  } catch { release(c,"error","无法读取当前标签页音频，请重新开启听译。"); }
}

chrome.runtime.onMessage.addListener(msg=>{
  if (msg.target!=="offscreen") return;
  if (msg.type==="capture-start") start(msg);
  if (msg.type==="capture-seek") {
    const c=captures.get(msg.tabId);
    if (!c || c.run!==msg.run || !Number.isSafeInteger(msg.marker) || msg.marker<=(c.marker||0)) return;
    c.marker=msg.marker;
    c.queue.length=0;
    if (!c.ws) return; // startup or reconnect already creates a clean session
    const old=c.ws;
    c.ws=null; c.running=false;
    clearTimeout(c.watch);
    if (old.readyState<2) old.close();
    // Reset the recognizer only. Keep playing the same user-granted stream.
    try { link(c,msg); } catch { retry(c); }
  }
  if (msg.type==="capture-stop") {
    const c=captures.get(msg.tabId);
    if (c && c.run===msg.run) release(c);
  }
});

