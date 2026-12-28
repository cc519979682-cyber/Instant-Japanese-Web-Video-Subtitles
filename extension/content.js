// Realtime Subtitles: finds the page's main video, reports where the viewer
// is, and draws the pre-generated subtitles over it in sync with the video's
// own clock (so pausing, seeking and playback speed just work).
(() => {
  if (window.__rtsubsLoaded) return;
  window.__rtsubsLoaded = true;

  const MIN_AREA = 200 * 110; // ignore thumbnails and tiny previews
  const BUSY = new Set(["starting", "loading", "working", "downloading", "live-starting"]);
  const LIVE_LINES = 2;       // live captions on screen at once
  const LIVE_HOLD_MS = 6000;  // how long a finished live line stays up

  let port = null;
  let video = null;
  let videoKey = "";
  let encrypted = false;      // the stream announced DRM ("encrypted" event)
  let cues = [];
  let preview = null;
  let candidate = null;
  let lastJump = NaN;
  let jumpTimer=0, lastDrag=-Infinity, finishJump=null, lastRelease=-Infinity;
  const recentLines=[];
  // The same utterance may travel by three routes. Keep a short, in-memory
  // history of *painted* intervals, separate from the seek-back cache.
  const shown=[];
  let activeRow=null, pass=0, manualLast=null;
  function keyOf(text) {
    // Preserve internal punctuation, numbers and the question/statement
    // distinction. A line wrap or a final full stop is not a new sentence.
    const k=text.normalize("NFKC").trim().replace(/\s+/gu," ").replace(/([^\x00-\x7F]) (?=[^\x00-\x7F])/gu,"$1");
    return k.replace(/[。.!…]+$/gu,"") || k;
  }
  function resetPlayback() {
    shown.length=0;activeRow=null;manualLast=null;live=[];draftView=null;pass++;
  }
  function matches(row,kind,id,a,b) {
    if(row.kind===kind) {
      // Separate, adjacent time-coded occurrences must remain visible.
      if(kind==="assist")return row.id===id;
      const overlap=Math.min(row.b,b)-Math.max(row.a,a);
      return Math.abs(row.a-a)<.045 || overlap>.65*Math.min(row.b-row.a,b-a);
    }
    return Math.min(row.b,b)-Math.max(row.a,a)>.04;
  }
  function selectLine(cue,kind,id=null) {
    if (!cue) {activeRow=null;return null;}
    const [a,b,text]=cue;
    if(activeRow && activeRow.kind===kind && activeRow.id===id &&
       activeRow.text===text && activeRow.a===a && activeRow.b===b)return cue;
    const key=keyOf(text);
    for(let i=shown.length-1;i>=0;i--) {
      const old=shown[i];
      if(old.key!==key || !matches(old,kind,id,a,b)) continue;
      // Once it has left the screen the same occurrence cannot be opened
      // again by a late final, a reflowed track or a preview.
      // A -> B -> A is a valid correction while one utterance has
      // remained visible throughout. A real blank ends that run.
      if(activeRow?.run!==old.run){activeRow=null;return null;}
      activeRow=old;
      Object.assign(old,{kind,id,a,b,text});return cue;
    }
    const run=activeRow && matches(activeRow,kind,id,a,b) ? activeRow.run : {};
    activeRow={kind,id,a,b,text,key,run};
    shown.push(activeRow);
    if(shown.length>32)shown.shift();
    return cue;
  }
  // Only timestamps, never a recording. One in-memory ring for the
  // current playback stream, large enough for the longest live utterance.
  const CLOCK_SLOTS=768;
  function forgetTimeline(){
    clearTimeout(jumpTimer); jumpTimer=0;
    lastJump=NaN; lastDrag=lastRelease=-Infinity;finishJump=null;
    recentLines.length=0;
    resetPlayback();
  }
  function rememberLine(session,msg) {
    if (!msg.final || !session.clock || !Number.isFinite(msg.begin) || !Number.isFinite(msg.end)
        || msg.end <= msg.begin || !Number.isSafeInteger(msg.skipped) || msg.skipped<0) return;
    const start=msg.skipped+Math.round(msg.begin/.032);
    const end=msg.skipped+Math.round(msg.end/.032)-1;
    if(start<0 || start<session.written-CLOCK_SLOTS || end>=session.written || start>=end) return;
    const a=session.clock[start%CLOCK_SLOTS], b=session.clock[end%CLOCK_SLOTS];
    // Reject stalled playback, discontinuities and out-of-window events.
    // Rendering a known line must not assert any coverage outside its span.
    if (!Number.isFinite(a+b) || b-a<.48 || b-a>(msg.end-msg.begin)*2.55+.1) return;
    const tail=b-Math.min(.38,(b-a)*.18);
    if(tail<=a) return;
    for(let i=recentLines.length-1;i>=0;i--) {
      const prev=recentLines[i];
      if (Math.min(tail,prev[1])-Math.max(a,prev[0])>.35) recentLines.splice(i,1);
    }
    recentLines.push([a,tail,msg.text,pass]);
    if (recentLines.length>128) recentLines.shift();
  }
  function recentAt(t){
    if (!permit || !recentLines.length || encrypted || !visible || !video ||
        video.mediaKeys || video.srcObject || !videoKey || dead) return null;
    for(let i=recentLines.length-1;i>=0;i--) {
      const x=recentLines[i];
      // A live final is already on its first pass. Only an actual seek is
      // allowed to replay it from the in-memory timeline.
      if(x[3]!==pass && t>=x[0] && t<x[1]) return x;
    }
    return null;
  }
  let live = [];              // [{ id, text, final, at }], oldest first
  let status = {};
  let visible = true;
  let lastText = null, lastLayout = "";
  let displayMode = "anchor", draftView = null;
  const modeOf = v => ["anchor", "final", "center"].includes(v) ? v : "anchor";
  let lastNotice = null;
  let host = null;
  let box = null;
  let notice = null;
  let dead = false;

  // A temporary bridge over slow pre-reading. Read the visible, unencrypted
  // HTML player's audio only. Never request the microphone, display, or tab.
  let serial=0, sizePx=30, siteZoom=1, permit=false, tap=null, overlay=null;
  let blocked=false, tapCounter=0, lastProbe=0, lastRender=0, lastSize=0;
  let retries=0, retryAt=0;
  const zh=globalThis.subtitleZh;
  const playerKey=v=>v ? (v.currentSrc||v.src||"") : "";
  chrome.storage.local.get({subtitleSize:30,displayMode:"anchor"}).then(p=>{
    sizePx=zh.size(p.subtitleSize);
    displayMode=modeOf(p.displayMode);
  }).catch(()=>{});
  chrome.storage.onChanged.addListener((changes,area)=>{
    if (area==="local" && changes.displayMode) {
      displayMode=modeOf(changes.displayMode.newValue);
      draftView=null;
    }
    if (area==="local" && changes.subtitleSize) sizePx=zh.size(changes.subtitleSize.newValue);
    if (area==="local" && changes.playerAssist?.newValue===false) {permit=false;recentLines.length=0;stopBridge();}
  });
  function permittedVideo(){
    const v=video;
    if (performance.now() < retryAt || !v || !permit || dead || !visible || !port || !videoKey || document.hidden || blocked ||
        !v.isConnected || v.paused || v.ended || v.seeking || v.readyState<2 || v.muted || v.volume===0 ||
        encrypted || v.mediaKeys || v.srcObject || !Number.isFinite(v.duration) || v.duration<=0 ||
        v.playbackRate<.5 || v.playbackRate>2.5 || !/^https?:$/.test(location.protocol) ||
        /^(live-on|live-starting|off|disconnected|protected|live)$/.test(status.state)) return false;
    if (status.duration>0 && Math.abs(status.duration-v.duration)>3) return false;
    const src=playerKey(v);
    if (!/^(https?:|blob:https?:)/.test(src)) return false;
    if (src.startsWith("blob:") && !src.startsWith("blob:"+location.origin+"/")) return false;
    if (tap && (tap.element!==v || src!==tap.src)) return false;
    if (document.fullscreenElement && !document.fullscreenElement.contains(v)) return false;
    if (performance.now()-lastProbe>160 || !tap) {
      lastProbe=performance.now();
      const r=v.getBoundingClientRect(), css=getComputedStyle(v);
      if (r.width*r.height<MIN_AREA || r.bottom<=0 || r.top>=innerHeight ||
          r.right<=0 || r.left>=innerWidth || css.visibility!=="visible" ||
          css.display==="none" || Number(css.opacity)===0) return false;
    }
    return true;
  }
  function needsBridge(){
    if (!permittedVideo()) return false;
    const t=video.currentTime;
    // Do not compete with a track already prepared around this playhead.
    const known=t >= (status.ready_from||0)-.01 && t+.32 < (status.ready_until||0);
    if (known || inTrack(t)) return false;
    return true;
  }
  function stopBridge(remote=true){
    const session=tap;
    tap=null;overlay=null;
    if (!session) return;
    session.reader?.cancel().catch(()=>{});
    session.stream?.getTracks().forEach(t=>t.stop());
    if(remote&&port)try{port.postMessage({type:"player-stop",serial:session.serial,epoch:session.epoch});}catch{}
  }
  function pcmSink(session) {
    // Integrate input samples over each 16 kHz bin. Handles both 44.1/48 kHz,
    // carries fractional phase between chunks, and does not reroute playback.
    const packet=new Uint8Array(1025);
    const pcm=new Int16Array(packet.buffer,0,512),float=new Float32Array(512);
    let n=0,acc=0,phase=0,quiet=48,nonzero=false,audible=false,peak=0;
    let mono=new Float32Array(0),extra=mono;
    return function(data){
      const count=data.numberOfFrames,rate=data.sampleRate,channels=data.numberOfChannels;
      if (rate<8000||rate>192000||!count||count>32768||!channels) return;
      if(mono.length<count){mono=new Float32Array(count);extra=new Float32Array(count);}
      data.copyTo(mono,{planeIndex:0,format:"f32-planar"});
      if(channels>=2){
        data.copyTo(extra,{planeIndex:1,format:"f32-planar"});
        // Some stereo tracks carry the same voice with inverted polarity.
        // Only bypass averaging if it would erase almost the whole block.
        let power=0, sumPower=0;
        if(channels===2 && count>=64) {
          for(let j=0;j<count;j++) {
            const l=mono[j],r=extra[j],sum=l+r;
            power+=l*l+r*r;
            sumPower+=sum*sum;
          }
        }
        if(!power || sumPower>.01*power) {
          for(let j=0;j<count;j++)mono[j]=(mono[j]+extra[j])*.5;
        }
      }
      if (channels>2) {
        // Include the centre channel for ordinary surround mixes.
        data.copyTo(extra,{planeIndex:2,format:"f32-planar"});
        for(let j=0;j<count;j++)mono[j]=mono[j]*.45+extra[j]*.55;
      }
      for(let i=0;i<count;i++) {
        let left=16000;
        while(left>0){
          const span=Math.min(left,rate-phase);
          acc+=mono[i]*span;
          phase+=span;left-=span;
          if(phase>=rate){
            const sample=acc/rate;
            const v=Math.round(sample*32768);
            phase=acc=0;
            float[n]=sample;
            peak=Math.max(peak,Math.abs(sample));
            pcm[n++]=Math.max(-32768,Math.min(32767,v));
            // Inspect the original float before rounding a soft onset away.
            if(Math.abs(sample)>=1/8388608) nonzero=true;
            if(Math.abs(sample)>=1/32768) audible=true;
            if(n===pcm.length){
              n=0;
              // Preserve quiet 32 ms packets. The local service reverses
              // this scale before VAD and ASR. Playback stays untouched.
              const shift=peak>0 && peak<.03125?Math.min(8,Math.floor(Math.log2(.98/peak))):0;
              peak=0;
              if(!audible){nonzero=false;continue;}
              quiet=nonzero?0:quiet+1;
              nonzero=false;
              if(quiet>48) continue;
              if(shift){
                const scale=32768*(1<<shift);
                for(let j=0;j<pcm.length;j++)pcm[j]=Math.round(float[j]*scale);
                packet[1024]=shift;
              }
              const bytes=shift?packet:packet.subarray(0,1024);
              const audio=typeof bytes.toBase64==="function"?bytes.toBase64():btoa(String.fromCharCode(...bytes));
              if (session.clock) session.clock[session.written++ % CLOCK_SLOTS]=session.element.currentTime;
              port.postMessage({type:"player-pcm",serial:session.serial,epoch:session.epoch,audio});
            }
          }
        }
      }
    };
  }
  function retryBridge() {
    if (retries>=3) {blocked=true;return;}
    retryAt=performance.now()+[160,420,1000][retries++];
  }
  async function startBridge() {
    if (tap||!needsBridge()) return;
    if(typeof MediaStreamTrackProcessor!=="function" || typeof video.captureStream!=="function"){
      blocked=true;return;
    }
    const session={serial,epoch:++tapCounter,element:video,src:playerKey(video),clock:new Float64Array(CLOCK_SLOTS),written:0};
    tap=session;
    try {
      const stream=session.stream=video.captureStream();
      stream.getVideoTracks().forEach(t=>t.stop());
      const track=stream.getAudioTracks()[0];
      if (!track || track.readyState!=="live") {retryBridge();return;}
      const proc=new MediaStreamTrackProcessor({track,maxBufferSize:4});
      const reader=session.reader=proc.readable.getReader();
      const put=pcmSink(session);
      while(tap===session) {
        const {done,value}=await reader.read();
        if(done) {if(tap===session)retryBridge();break;}
        try {
          if (tap!==session || !permittedVideo()) break;
          put(value);
        } finally {value.close();}
      }
    } catch {
      // The browser remains in charge of origin and protected-media checks.
      if(tap===session) blocked=true;
    } finally {
      if(tap===session)stopBridge();
    }
  }
  function checkBridge() {
    if(!needsBridge()){if(tap)stopBridge();return;}
    if(!tap)startBridge();
  }
  function playerControl(e){
    if(e.target!==video)return;
    if (["pause","ended","emptied","seeking","abort"].includes(e.type)){
      stopBridge();
      if (["emptied","abort"].includes(e.type)) {forgetTimeline();permit=false;videoKey="";cues=[];preview=null;live=[];}
      if (e.type==="seeking") {
        status.ready_until=0;resetPlayback();preview=null;
        // Replace the old row synchronously on a slider change, even on
        // paused video. The next animation frame still controls positioning.
        if (box && videoKey && visible) {
          const ad=status.duration>0 && Math.abs(status.duration-video.duration)>3;
          const hit=ad?null:cueAt(video.currentTime);
          paintLines(hit?hit[2]:"");
        }
        if(retries){retries=retryAt=0;blocked=false;}
      }
    } else if (video && video.readyState>=2)checkBridge();
  }
  for(const ev of ["play","playing","volumechange","pause","ended","emptied","seeking","seeked","abort"]) document.addEventListener(ev,playerControl,true);
  // A custom player may set currentTime from a button or range handler.
  // The native seeking event is queued for a later task. Update the visible
  // row at the end of this interaction, without starting recognition twice
  // or advancing playback history before the actual seeking event.
  function paintPendingSeek(){
    if (dead || !video?.seeking || !videoKey || !visible || !box || status.state==="live-on") return;
    const ad=status.duration>0 && Math.abs(status.duration-video.duration)>3;
    const t=video.currentTime;
    const hit=ad?null:(inTrack(t)||recentAt(t));
    paintLines(hit?hit[2]:"");
  }
  for(const ev of ["input","change","click","pointerup","keydown","keyup"])
    document.addEventListener(ev,paintPendingSeek,{passive:true});
  document.addEventListener("visibilitychange",()=>{if(document.hidden)stopBridge();else checkBridge();});
  window.addEventListener("pagehide",()=>stopBridge());
  setInterval(()=>{ if(!dead && (tap||permit))checkBridge(); },160);

  // ---------------------------------------------------------- messaging
  function connectPort() {
    if (dead) return;
    try {
      port = chrome.runtime.connect({ name: "rtsubs-frame" });
    } catch {
      dead = true; // the extension was reloaded or removed
      return;
    }
    port.onMessage.addListener(onMessage);
    port.onDisconnect.addListener(() => {
      permit=false;stopBridge(false);
      port = null;
      if (!chrome.runtime?.id) { dead = true; host?.remove(); return; }
      // The background worker restarted: announce the video again (which
      // reconnects). Pages without a video never connect at all.
      setTimeout(() => { videoKey = ""; announce(); }, 500);
    });
  }

  function postMessage(message) {
    if (!port) connectPort();
    try { port?.postMessage(message); } catch { /* reconnecting */ }
  }

  function onMessage(msg) {
    if (msg.type === "prefs") {
      if (msg.serial!==serial) return;
      if(!permit && msg.active===true && retries){retries=retryAt=0;blocked=false;}
      permit=msg.active===true;
      siteZoom=msg.zoom>0?msg.zoom:siteZoom;
      if (!permit) {recentLines.length=0;stopBridge();} else checkBridge();
    } else if(msg.type==="zoom"){
      if(msg.zoom>0) siteZoom=msg.zoom;
    } else if (msg.type === "player-caption") {
      if(!tap || msg.serial!==serial || msg.epoch!==tap.epoch) return;
      if (!msg.text || (overlay && (msg.id < overlay.id || (msg.id===overlay.id && overlay.final && !msg.final)))) return;
      retries=retryAt=0;
      const t=video.currentTime, key=keyOf(msg.text);
      const old=tap.lastLine;
      if(old && (msg.id<old.id || (msg.id===old.id && old.final)))return;
      rememberLine(tap,msg);
      if(old && msg.id===old.id && old.key===key) {
        // Save the final for back-seeking but never restart the hold timer.
        if(msg.final) {
          old.final=true;
          if(overlay===old && t<old.until) {
            old.text=msg.text;
            old.until=old.at+3.8;
          }
        }
        return;
      }
      const same=old && old.id===msg.id;
      const id=tap.epoch+"/"+msg.id;
      const begin=same?old.begin:t;
      overlay=tap.lastLine={id:msg.id,token:id,key,begin,final:!!msg.final,at:t,
                            until:t+(msg.final?3.8:2.6),text:msg.text};
    } else if (msg.type === "player-stop") {
      if(tap && msg.serial===serial && msg.epoch===tap.epoch) {
        stopBridge(false);retryBridge();
      }
    } else if (msg.type === "clear-timeline") {
      forgetTimeline();cues=[];preview=null;live=[];stopBridge();
    } else if (msg.type === "cues") {
      cues = msg.cues || [];
    } else if (msg.type === "preview") {
      preview = msg.cues?.[0] || null;
    } else if (msg.type === "status") {
      status = msg.status || {};
      if (["off","protected","live-starting","live-on","live","disconnected"].includes(status.state)) stopBridge();
      if (["off","error","disconnected","live-on"].includes(status.state)) preview = null;
    } else if (msg.type === "visible") {
      visible = msg.on;
      if (!visible) {forgetTimeline();stopBridge();}
    } else if (msg.type === "live") {
      onLive(msg);
    }
  }

  function onLive(msg) {
    if (msg.clear) { live = []; manualLast=null; draftView=null; return; }
    if (!msg.text) return;
    const now=Date.now(),key=keyOf(msg.text);
    expireLive();
    const entry = live.find((e) => e.id === msg.id);
    // A late correction for an older slot must not remove a matching
    // newer line in the duplicate filter below.
    if(manualLast && msg.id<manualLast.id &&
       (!entry || displayMode==="anchor" || manualLast.key===key))return;
    if(manualLast && msg.id===manualLast.id) {
      if(manualLast.final)return;
      if(manualLast.key===key) {
        if(msg.final) {
          manualLast.final=true;
          if(entry){entry.text=msg.text;entry.final=true;}
        }
        return;
      }
    }
    if(entry?.final)return;
    if(!manualLast || msg.id>=manualLast.id)manualLast={id:msg.id,final:!!msg.final,key};
    live=live.filter(e=>e.id===msg.id || e.key!==key);
    if (entry) Object.assign(entry, { text: msg.text, key, final: msg.final, at: now });
    else live.push({ id: msg.id, text: msg.text, key, final: msg.final, at: now });
    live.sort((a, b) => a.id - b.id);
    live = live.slice(-LIVE_LINES);
  }

  function expireLive() {
    const now = Date.now();
    live = live.filter((e) => now - e.at < (e.final ? LIVE_HOLD_MS : 2400));
  }

  // Appending and confirming are immediate. Give an unstable revision of
  // the *same* partial a short chance to settle. The deadline never slides
  // with new packets. A correction of negation or a number cannot wait.
  function draftText(id, text, final) {
    if (displayMode !== "anchor" || final) {
      draftView=null;
      return text;
    }
    const prev=draftView;
    if (prev?.id===id) {
      if (prev.text===text) {
        prev.deadline=0;
        return text;
      }
      if (!text.startsWith(prev.text.replace(/[，。！？、…,!?]+$/u,"")) &&
          prev.text.match(/[不没别无勿莫未\d]/gu)?.join("")===text.match(/[不没别无勿莫未\d]/gu)?.join("")) {
        const now=performance.now();
        if (!prev.deadline) prev.deadline=now+140;
        if (now<prev.deadline) return prev.text;
      }
    }
    draftView={id,text,deadline:0};
    return text;
  }

  function liveText() {
    expireLive();
    if (displayMode === "anchor") {
      // Never push a new sentence down to make room for the previous one,
      // or redisplay that previous sentence when a newer draft expires.
      const e=live[live.length-1];
      if (!e || e.id!==manualLast?.id) return "";
      return draftText("live/"+e.id,e.text,e.final);
    }
    return live.filter(e => displayMode !== "final" || e.final).map(e => e.text).join("\n");
  }

  // ---------------------------------------------------------- the video
  function pickVideo() {
    let best = null;
    let bestArea = 0;
    for (const v of document.querySelectorAll("video")) {
      const r = v.getBoundingClientRect();
      const area = r.width * r.height;
      if (area >= MIN_AREA && area > bestArea) {
        best = v;
        bestArea = area;
      }
    }
    return best;
  }

  function pageUrl() {
    return location.href.split("#")[0];
  }

  function announce() {
    if (!video || video.readyState < 1 || !(video.duration > 0)) return;
    const src = video.currentSrc || "";
    // Players often attach their DRM keys after the metadata has loaded.
    const drm = encrypted || !!video.mediaKeys;
    const key = [pageUrl(),src,drm,Number.isFinite(video.duration)].join("|");
    if (key === videoKey) return;
    stopBridge();permit=false;blocked=false;serial++;live=[];retries=retryAt=0;
    forgetTimeline();
    videoKey = key;
    candidate = null;
    cues = [];
    preview = null;
    lastJump = NaN;
    status = {};
    lastText = null;
    postMessage({
      type: "video", serial,
      page_url: pageUrl(),
      src,
      duration: video.duration,
      position: video.currentTime,
      drm,
    });
  }

  function reportPosition(event) {
    if (!video || !videoKey) return;
    const time=video.currentTime;
    const seek=event?.type==="seeking" || event?.type==="seeked";
    if (!seek) {
      if (jumpTimer || video.seeking) return;
      lastJump=NaN;
      postMessage({type:"position",time,jump:false});
      return;
    }
    if (Number.isFinite(lastJump) && Math.abs(time-lastJump)<=.10) return;
    preview=null;
    lastJump=time;
    const now=performance.now(), rapid=now-lastDrag<155;
    lastDrag=now;
    clearTimeout(jumpTimer);jumpTimer=0;
    // A single jump is immediate. During scrubbing, paint every local hit
    // immediately but let only the latest target interrupt the decoder.
    const key=videoKey, run=serial;
    const submit=()=>{
      jumpTimer=0;finishJump=null;
      if(dead||!video||!videoKey||videoKey!==key||run!==serial) return;
      postMessage({type:"position",time:video.currentTime,jump:true});
    };
    if (rapid && now-lastRelease>32) {
      finishJump=submit;
      jumpTimer=setTimeout(submit,48);
    } else submit();
  }

  // A real pointer release ends the drag immediately. The short delay
  // remains for keyboard, scripted and cross-frame players without a release.
  function releaseJump(){
    if(!video || !videoKey || dead || performance.now()-lastDrag>170) return;
    lastRelease=performance.now();
    if(!finishJump || !jumpTimer)return;
    clearTimeout(jumpTimer);
    finishJump();
  }
  document.addEventListener("pointerup",releaseJump,{capture:true,passive:true});

  function onEncrypted() {
    if (candidate) postMessage({type:"abort-candidate"});
    candidate=null;
    permit=false;stopBridge();
    encrypted = true;
    announce();
  }

  function watch(v) {
    if (v === video) return;
    if (video) {
      for (const e of ["loadedmetadata", "durationchange", "emptied"]) video.removeEventListener(e, announce);
      video.removeEventListener("encrypted", onEncrypted);
      video.removeEventListener("seeking", reportPosition);
      video.removeEventListener("seeked", reportPosition);
      video.removeEventListener("play", reportPosition);
    }
    if (candidate && v!==candidate) {
      postMessage({type:"abort-candidate"});
      candidate=null;
    }
    permit=false;blocked=false;stopBridge();cues=[];preview=null;live=[];
    forgetTimeline();
    video = v;
    videoKey = "";
    encrypted = false;
    if (!v) return;
    for (const e of ["loadedmetadata", "durationchange", "emptied"]) v.addEventListener(e, announce);
    v.addEventListener("encrypted", onEncrypted);
    v.addEventListener("seeking", reportPosition);
    v.addEventListener("seeked", reportPosition);
    v.addEventListener("play", reportPosition);
    announce();
  }

  // Catch new players and SPA switches immediately instead of waiting for a poll.
  function scanPlayer(e) {
    if (dead || !(e.target instanceof HTMLVideoElement)) return;
    watch(pickVideo());
    if (video && !videoKey && !candidate && !document.hidden && video===e.target &&
        !encrypted && !video.mediaKeys && !video.srcObject && video.readyState<1 &&
        /^(blob:|https?:.*\.(?:m3u8|mp4|webm|m4v)(?:[?#]|$))/i.test(video.currentSrc || video.src || "")) {
      candidate=video;
      postMessage({type:"candidate",page_url:pageUrl()});
    }
    announce();
  }
  for (const ev of ["loadstart","loadedmetadata", "loadeddata", "canplay", "play", "playing"]) {
    document.addEventListener(ev, scanPlayer, true);
  }
  setInterval(() => {
    if (dead) return;
    watch(pickVideo());
    announce(); // catches single-page sites changing video without a reload
    if (video && !video.paused) reportPosition();
  }, 1000);

  // ---------------------------------------------------------- rendering
  function makeOverlay() {
    host = document.createElement("rtsubs-overlay");
    host.style.setProperty("all","initial","important");
    for (const [name,value] of Object.entries({position:"fixed","z-index":"2147483647",display:"none","pointer-events":"none",contain:"layout style",transition:"none",animation:"none",overflow:"hidden",transform:"none",zoom:"1"})) host.style.setProperty(name,value,"important");
    const root = host.attachShadow({ mode: "closed" });
    root.innerHTML = `
      <style>
        :host { all: initial; position: fixed; pointer-events: none; z-index: 2147483647;
                display: none; contain: layout style; }
        .box { position: absolute; left: 4%; right: 4%; text-align: center;
               font-family: "Microsoft YaHei UI", "Microsoft YaHei", "Noto Sans CJK SC", "Yu Gothic UI", sans-serif;
               font-weight: 600; color: #fff; -webkit-text-fill-color: #fff;
               paint-order: stroke fill; -webkit-text-stroke: 0.085em rgba(0,0,0,0.96);
               line-height: 1.27; letter-spacing: 0; text-size-adjust: none;
               display:flex; flex-direction:column; justify-content:flex-end; align-items:center; max-height:86%;
               text-shadow: 0 0.055em 0.14em rgba(0,0,0,0.92), 0 0 0.07em #000; }
        .line { display:block; max-width:100%; white-space:pre-wrap; overflow-wrap:anywhere; word-break:normal; text-wrap:balance; font:inherit; flex-shrink:0 }
        /* A centred, fixed-width reading area. Neither the first glyph nor
           the first baseline moves when a draft grows from one to two rows. */
        .box.anchored { left:50%; right:auto; transform:translateX(-50%); direction:ltr;
               width:min(17em,92%); min-height:min(var(--reserved,2.54em),86%); text-align:left;
               justify-content:flex-start; align-items:stretch; overflow-anchor:none; }
        .anchored .line { text-wrap:wrap; line-break:anywhere; min-width:0; font-kerning:none;
               font-variant-ligatures:none; text-align:left; }
        .notice { position: absolute; top: 3%; left: 2.5%; padding: 0.35em 0.75em;
                  border-radius: 1em; background: rgba(20,24,34,0.78); color: #dfe6f3;
                  font: 500 13px "Segoe UI", system-ui, sans-serif; display: none; }
      </style>
      <div class="box"></div><div class="notice"></div>`;
    box = root.querySelector(".box");
    notice = root.querySelector(".notice");
  }

  function cueAt(t) {
    const cached=inTrack(t);
    if (cached) {
      draftView=null;
      // Retire drafts covered by a confirmed line even before the bridge
      // timer fires. Otherwise they return when this cue ends.
      if(preview && preview[0]<=t)preview=null;
      if(overlay && overlay.at<=t+.08)overlay=null;
      return selectLine(cached,"track");
    }
    const replay=recentAt(t);
    if (replay) {draftView=null;return selectLine(replay,"replay");}
    if (displayMode !== "final" && preview && t >= preview[0] && t < preview[1]) {
      if(overlay && overlay.at<=t+.08)overlay=null;
      const text=draftText("preview/"+preview[0],preview[2],false);
      return selectLine([preview[0],preview[1],text],"preview");
    }
    if (overlay && tap && (displayMode !== "final" || overlay.final) && t>=overlay.at-.08 && t<overlay.until) {
      const text=draftText("assist/"+overlay.token,overlay.text,overlay.final);
      return selectLine([overlay.begin,overlay.until,text],"assist",overlay.token);
    }
    return selectLine(null);
  }

  function inTrack(t) {
    let lo = 0;
    let hi = cues.length - 1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (cues[mid][1] <= t) lo = mid + 1;
      else if (cues[mid][0] > t) hi = mid - 1;
      else return cues[mid];
    }
    // The layout normally reserves two video frames between cues. Do
    // not blink off and on for the same wording across this tiny seam.
    if (lo>0 && lo<cues.length) {
      const p=cues[lo-1],n=cues[lo];
      if (n[0]-p[1]<=.14 && t>=p[1] && t<n[0] && keyOf(p[2])===keyOf(n[2])) return p;
    }
    return null;
  }

  function noticeText(hasText) {
    if (hasText) return "";
    if (tap) return "";
    if (performance.now()-lastDrag<600 && BUSY.has(status.state)) return "";
    if (BUSY.has(status.state) && status.ready_until > video.currentTime+.25) return "";
    if (BUSY.has(status.state) || ["error","protected","live","unsupported","disconnected"].includes(status.state))
      return zh.status(status);
    return "";
  }

  // Adjust only an existing two-line Chinese cue, never two live utterances.
  // Run the browser's local word segmenter on text changes, not on every frame.
  let wordSegmenter;
  function readableLines(text, track) {
    const lines=text.split("\n").filter(Boolean);
    if (!track || lines.length!==2 || typeof Intl.Segmenter!=="function") return lines;
    const t=lines.join(""), pivot=lines[0].length;
    if (t.length>32 || t.length<12 || !/^[\u3400-\u9fff，。？！：；、…“”‘’《》（）]+$/.test(t)) return lines;
    if (!/[\u3400-\u9fff]/.test(t[pivot-1]) || !/[\u3400-\u9fff]/.test(t[pivot])) return lines;
    try {
      wordSegmenter ??= new Intl.Segmenter("zh-CN",{granularity:"word"});
      for (const {segment,index,isWordLike} of wordSegmenter.segment(t)) {
        if (index>=pivot) break;
        if (isWordLike && index+segment.length>pivot) {
          const ends=[index,index+segment.length].filter(i=>
            Math.abs(i-pivot)<=3 && i>=4 && i<=16 && t.length-i<=16 && t.length-i>=4 &&
            !/[，。？！：；、…”’》）]/.test(t[i]) && !/[“‘《（]/.test(t[i-1]));
          ends.sort((a,b)=>Math.abs(a-pivot)-Math.abs(b-pivot) || a-b);
          if (ends.length) return [t.slice(0,ends[0]), t.slice(ends[0])];
          break;
        }
      }
    } catch { /* Retain the supplied line break when ICU is unavailable. */ }
    return lines;
  }

  function place(key,value){
    if (host.style.getPropertyValue(key)!==value) host.style.setProperty(key,value,"important");
  }
  function paintLines(text) {
    // A track update, replay or seek must use the exact same origin as
    // live speech, even if the translator corrected the entire sentence.
    if (!text) draftView=null;
    const layout = displayMode === "anchor" ? "anchored" : "centered";
    if (text !== lastText || lastLayout !== layout) {
      if (lastLayout !== layout) {
        box.className = layout === "anchored" ? "box anchored" : "box";
        lastLayout = layout;
      }
      // Keep stable lines in place while the active line is revised.
      // A timed cue can include a balanced line break inserted by the
      // pre-reader. In fixed mode let the same column wrap a growing CJK
      // sentence. Preserve speaker markers and explicit non-CJK newlines.
      const fixed=layout==="anchored";
      const words=fixed ? text.replace(/([\u3400-\u9fff\u3040-\u30ff，。！？、…])\n(?=[\u3400-\u9fff\u3040-\u30ff])/gu,"$1") : text;
      const lines=readableLines(words,status.state!=="live-on" && !fixed);
      while (box.childElementCount > lines.length) box.lastElementChild.remove();
      lines.forEach((line,index)=>{
        let span=box.children[index];
        if (!span) {
          span=document.createElement("span");
          span.className="line";
          box.appendChild(span);
        }
        const node=span.firstChild;
        if (node && line.startsWith(node.data)) {
          if (line.length>node.length) node.appendData(line.slice(node.length));
        } else if (span.textContent!==line) span.textContent=line;
      });
      lastText = text;
    }
  }
  function render(stamp) {
    requestAnimationFrame(render);
    if(dead) return;
    if (stamp-lastRender<14) return;
    lastRender=stamp;
    if (!video || !visible || !videoKey) {
      if (host) place("display","none");
      return;
    }
    if (!host) makeOverlay();
    // A video that changed length is an ad playing in the same player.
    const ad = status.duration > 0 && Number.isFinite(video.duration) &&
               Math.abs(status.duration - video.duration) > 3;

    const parent = document.fullscreenElement || document.documentElement;
    if (host.parentNode !== parent) parent.appendChild(host);
    const r = video.getBoundingClientRect();
    if (r.width < 50 || r.height < 30) { place("display","none"); return; }
    place("display","block");
    const x=Math.round(r.left),y=Math.round(r.top),h=Math.round(r.height),w=Math.round(r.width);
    place("left",x+"px");place("top",y+"px");place("width",w+"px");place("height",h+"px");
    const fixed=Math.round(sizePx / siteZoom * 1000)/1000;
    if (fixed!==lastSize) {box.style.fontSize=fixed+"px";lastSize=fixed;}
    // Reserve two rows for normal cues (up to 32 Chinese characters).
    // Narrow players can require more. Base this only on player geometry,
    // never on the current text or on how many letters have arrived.
    const columns=Math.max(1,Math.floor(Math.min(17,w*.92/fixed)));
    const rows=Math.min(Math.max(2,Math.ceil(32/columns)),Math.max(2,Math.floor(h*.65/(fixed*1.27))));
    const reserve=(rows*1.27)+"em";
    if (box.style.getPropertyValue("--reserved")!==reserve) box.style.setProperty("--reserved",reserve);
    const bottom=Math.round(h*.08)+"px";
    if(box.style.bottom!==bottom)box.style.bottom=bottom;
    let text;
    if (status.state === "live-on") {
      text = liveText();
    } else {
      const cue = ad ? null : cueAt(video.currentTime);
      text = cue ? cue[2] : "";
    }
    paintLines(text);
    const message = ad ? "" : noticeText(!!text);
    if (message !== lastNotice) {
      notice.textContent = message;
      notice.style.display = message ? "block" : "none";
      lastNotice = message;
    }
  }

  watch(pickVideo());
  requestAnimationFrame(render);
})();

