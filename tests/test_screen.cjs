// Feed deterministic video and extension messages to the actual content script.
// Does not connect to a browser, website or personal profile.
const fs=require('node:fs'), vm=require('node:vm'),path=require('node:path'),assert=require('node:assert/strict')
const dir=path.resolve(process.argv[2]||'extension')
const boot=()=>{
 let now=0,send,frame,serial,box,notice,epoch=1,host,v,change
 const listeners={},posts=[]
 class Elem{
   constructor(){this.style={setProperty(k,v){this[k]=v},getPropertyValue(k){return this[k]}};this.children=[];this.textContent=''}
   get childElementCount(){return this.children.length}
   get lastElementChild(){return this.children.at(-1)}
   appendChild(a){a.parentNode=this;this.children.push(a)}
   remove(){this.parentNode.children=this.parentNode.children.filter(x=>x!==this)}
   attachShadow(){box=new Elem();notice=new Elem();return {querySelector:c=>c=='.box'?box:notice}}
 }
 class Video{
   constructor(){Object.assign(this,{readyState:4,currentTime:0,paused:false,volume:.8,muted:false,ended:false,isConnected:true,playbackRate:1,duration:120,seeking:false,currentSrc:'http://127.0.0.1/demo.mp4',ev:{}})}
   addEventListener(n,f){this.ev[n]=f} removeEventListener(){}
   getBoundingClientRect(){return {width:848,height:480,top:4,left:10,bottom:484,right:858}}
   captureStream(){return {getTracks:()=>[],getVideoTracks:()=>[],getAudioTracks:()=>[{readyState:'live'}]}}
 }
 v=new Video()
 const doc={hidden:false,fullscreenElement:null,querySelectorAll:()=>[v],documentElement:new Elem(),createElement:(name)=>{const a=new Elem();if(name==='rtsubs-overlay')host=a;return a},addEventListener:(e,f)=>(listeners[e]??=[]).push(f)}
 const port={onMessage:{addListener:f=>send=f},onDisconnect:{addListener(){}},postMessage:m=>{if(m.type==='video')serial=m.serial;posts.push(m)}}
 const c={location:new URL('http://127.0.0.1/page'),URL,HTMLVideoElement:Video,window:{addEventListener(){}},document:doc,console,
  chrome:{storage:{local:{get:()=>Promise.resolve({subtitleSize:30})},onChanged:{addListener:f=>change=f}},runtime:{connect:()=>port,id:'fixture'}},
  innerWidth:1100,innerHeight:720,getComputedStyle:()=>({visibility:'visible',opacity:'1',display:'block'}),Date:{now:()=>now},performance:{now:()=>now},
  setInterval(){},setTimeout(){return 1},clearTimeout(){},requestAnimationFrame:f=>frame=f,MediaStreamTrackProcessor:class{constructor(){this.readable={getReader:()=>({read:()=>new Promise(()=>{}),cancel:()=>Promise.resolve()})}}}}
 vm.createContext(c)
 for(const f of ['labels.js','content.js'])vm.runInContext(fs.readFileSync(path.join(dir,f),'utf8'),c,{filename:f})
 const msg=(type,more={})=>send({type,serial,...more})
 const event=type=>{const e={type,target:v};for(const f of listeners[type]||[])f(e);v.ev[type]?.(e)}
 const show=t=>{now+=Math.max((t-v.currentTime)*1000,32);v.currentTime=t;frame(now);return host?.style.display==='none'?'':box?.children.map(x=>x.textContent).join('\n')||''}
 const input=(t,fn)=>{now+=Math.max((t-v.currentTime)*1000,32);v.currentTime=t;fn();frame(now);return host?.style.display==='none'?'':box?.children.map(x=>x.textContent).join('\n')||''}
 const bridge=()=>msg('prefs',{active:true,zoom:1})
 const cap=(id,text,final=false,info={})=>msg('player-caption',{epoch,id,text,final,...info})
 const track=(...cues)=>msg('cues',{cues})
 const pre=(...cues)=>msg('preview',{cues})
 const manual=()=>msg('status',{status:{state:'live-on'}})
 const live=(id,text,final=false)=>msg('live',{id,text,final})
 const seek=t=>input(t,()=>{v.seeking=true;event('seeking');v.seeking=false;event('seeked');epoch++})
 const instant=(t,name,seeking=true)=>{v.currentTime=t;v.seeking=seeking;event(name);return box?.children.map(x=>x.textContent).join('\n')||''}
 const setMode=m=>change({displayMode:{newValue:m}},'local')
 const layout=()=>box.className
 return {msg,show,input,bridge,cap,track,pre,manual,live,seek,v,posts,event,doc,instant,setMode,layout}
}
const A='我们先回家吧。',B='明天再过来。',C='我们先回家吧！',D='先别走。'
const tests=[]
function check(label,want,run){const got=run(boot());let ok=JSON.stringify(got)===JSON.stringify(want);tests.push({label,ok,want,got});console.log(ok?'ok':'FAIL',label,ok?'':JSON.stringify(got))}
check('bridge delayed identical final',[A,'',''],({input:i,show:s,bridge,cap})=>{bridge();return [i(1,()=>cap(3,A)),s(3.8),i(4,()=>cap(3,A,true))]})
check('bridge repeated old final',[A,'',''],({input:i,show:s,bridge,cap})=>{bridge();return[i(1,()=>cap(3,A,true)),s(5),i(5.4,()=>cap(3,A,true))]})
check('bridge repeated with trailing punctuation',[A,'',''],({input:i,show:s,bridge,cap})=>{bridge();return[i(1,()=>cap(3,A)),s(4),i(4.2,()=>cap(3,C,true))]})
check('bridge correction survives',[A,'',B],({input:i,show:s,bridge,cap})=>{bridge();return[i(1,()=>cap(3,A)),s(4),i(4.2,()=>cap(3,B,true))]})
check('manual delayed identical final',[A,'',''],({input:i,show:s,manual,live})=>{manual();return [i(1,()=>live(1,A)),s(3.7),i(4,()=>live(1,A,true))]})
check('manual late partial cannot undo timed-out final',[A,'',''],({input:i,show:s,manual,live})=>{manual();return[i(1,()=>live(1,A,true)),s(7.6),i(8,()=>live(1,B))]})
check('manual duplicate packets in adjacent slots',[A,A],({input:i,manual,live})=>{manual();return[i(1,()=>live(1,A,true)),i(1.2,()=>live(2,A,true))]})
check('manual old packet after newer sentence',[A,'',B,B],({input:i,show:s,manual,live})=>{manual();return[i(1,()=>live(1,A)),s(3.6),i(4,()=>live(2,B)),i(4.2,()=>live(1,A,true))]})
check('preview never returns after committed correction',[A,B,''],({input:i,show:s,pre,track})=>[i(1,()=>pre([1,6,A])),i(2,()=>track([1,3,B])),s(3.1)])
check('assist must not resurface after track',[A,B,''],({input:i,show:s,bridge,cap,track})=>{bridge();return[i(1,()=>cap(1,A,true)),i(2,()=>track([1,3,B])),s(3.1)]})
check('same words after blank at handoff',[A,'',''],({input:i,show:s,bridge,cap,track})=>{bridge();return[i(1,()=>cap(1,A)),s(3.8),i(4,()=>track([.5,5,A]))]})
check('rewrite timing of already displayed row',[A,'',''],({input:i,show:s,track})=>[i(1,()=>track([1,2,A])),s(2.2),i(2.5,()=>track([1,3,A]))])
check('confirmed new occurrence preserved',[A,'',A],({input:i,show:s,track})=>[i(1,()=>track([1,2,A],[2.6,4,A])),s(2.2),s(2.8)])
check('natural live repetition after pause',[A,'',A],({input:i,show:s,bridge,cap})=>{bridge();return[i(1,()=>cap(1,A,true)),s(5),i(5.3,()=>cap(2,A,true))]})
check('deliberate replay of expired track',[A,'',A],({input:i,show:s,seek,track})=>[i(1,()=>track([1,2,A])),s(4),seek(1.1)])
check('seek discards prior audio callbacks',[A,'',''],({input:i,seek,cap,bridge})=>{bridge();return[i(1,()=>cap(1,A)),seek(35),i(35.3,()=>cap(1,A,true,{epoch:1}))]})
check('new video with same words',[A,'',A],({input:i,track,v,event,show:s})=>[i(1,()=>track([1,2,A])),s(3),i(3.2,()=>{v.currentSrc+='?new';event('loadedmetadata');track([1,4,A])})])
check('changed digits and negation are distinct',['一万日元。','', '一千日元。','不，别去。'],({input:i,show:s,bridge,cap})=>{bridge();return[i(1,()=>cap(3,'一万日元。')),s(4),i(4.1,()=>cap(3,'一千日元。',true)),i(4.4,()=>cap(4,'不，别去。'))]})
check('late partial cannot undo official final',[A,A],({input:i,bridge,cap})=>{bridge();return[i(1,()=>cap(3,A,true)),i(1.2,()=>cap(3,B))]})
check('two-frame seam between matching words',[A,A,A],({input:i,show:s,track})=>[i(1,()=>track([1,2,A],[2.083,4,A])),s(2.05),s(2.2)])
check('no ghost text between different turns',[A,'',B],({input:i,show:s,track})=>[i(1,()=>track([1,2,A],[2.083,4,B])),s(2.05),s(2.2)])
check('timing correction with shifted start',[A,'',''],({input:i,show:s,track})=>[i(1,()=>track([1,2,A])),s(2.2),i(2.5,()=>track([1.15,3.1,A]))])
check('do not flatten a question into a statement',[A,'','我们先回家吧？'],({input:i,show:s,bridge,cap})=>{bridge();return[i(1,()=>cap(3,A)),s(4),i(4.2,()=>cap(3,'我们先回家吧？',true))]})
check('punctuation in numbers matters',['3.5元。','','35元。'],({input:i,show:s,bridge,cap})=>{bridge();return[i(1,()=>cap(3,'3.5元。')),s(4),i(4.2,()=>cap(3,'35元。',true))]})
check('click switches before queued seek',[A,B],({input:i,instant,track})=>[i(1,()=>track([1,2,A],[5,7,B])),instant(6,'click')])
check('drag clears previous during loading',[A,''],({input:i,instant,track})=>[i(1,()=>track([1,2,A])),instant(150,'input')])
check('keyboard jump followed by new seek',[A,B,B],({input:i,instant,track,seek})=>[i(1,()=>track([1,2,A],[5,7,B])),instant(6,'keydown'),seek(6)])
check('ordinary click preserves live cue',[A,A],({input:i,instant,bridge,cap})=>{bridge();return[i(1,()=>cap(1,A)),instant(1,'click',false)]})
check('release replaces earlier drag destination',[A,B,D],({input:i,instant,track})=>[i(1,()=>track([1,2,A],[5,7,B],[7,10,D])),instant(6,'input'),instant(8,'pointerup')])
check('manual fixed origin until confirmation',[A,'box anchored',B,'box anchored'],({manual,live,input:i,layout})=>{
  manual();return [i(1,()=>live(1,A)),layout(),i(1.2,()=>live(1,B,true)),layout()]
})
check('final mode hides unfinished speech',["",B],({manual,live,input:i,setMode})=>{
  setMode('final');manual();return [i(1,()=>live(1,A)),i(1.2,()=>live(1,B,true))]
})
check('final mode still reveals matching confirmation',["",A],({bridge,cap,input:i,setMode})=>{
  setMode('final');bridge();return [i(1,()=>cap(1,A)),i(1.2,()=>cap(1,A,true))]
})
check('instant switch to centred mode',[A,'box anchored',A,'box'],({manual,live,input:i,setMode,layout})=>{
  manual();return [i(1,()=>live(1,A)),layout(),i(1.1,()=>setMode('center')),layout()]
})
check('keep anchor across handoff and next sentence',['我们','box anchored',A,'box anchored',B,'box anchored'],({pre,track,input:i,layout,show})=>{
  return [i(1,()=>pre([.7,3,'我们'])),layout(),i(1.4,()=>track([.7,3,A],[3.2,5,B])),layout(),show(3.3),layout()]
})
check('new pre-read after seek is anchored',[A,'box anchored',A,'box anchored'],({pre,track,input:i,seek,layout})=>{
  const first=i(1,()=>pre([.5,3,A])),a=layout();track([5,8,A]);return[first,a,seek(6),layout()]
})
check('first track and corrected prefix keep the same origin',[A,'box anchored',B,'box anchored'],({input:i,track,layout})=>{
  return [i(1,()=>track([1,3,A])),layout(),i(1.2,()=>track([1,3,B])),layout()]
})
check('release immediately uses the same anchor',[A,B,'box anchored'],({input:i,instant,track,layout})=>{
  return [i(1,()=>track([1,2,A],[5,7,B])),instant(6,'pointerup'),layout()]
})
check('CJK confirmation does not reflow earlier words',['明天早上一起','明天早上一起出发。'],({input:i,pre,track})=>{
  return [i(1,()=>pre([1,4,'明天早上一起'])),i(1.2,()=>track([1,4,'明天早上\n一起出发。']))]
})
check('distinct speaker lines keep breaks', ['- 一起吗？\n- 好。'],({input:i,track})=>[i(1,()=>track([1,4,'- 一起吗？\n- 好。']))])
check('immediate extension and transient rewrite',['明天','明天早上','明天早上','明天早上一起'],({input:i,manual,live})=>{
  manual();return [i(1,()=>live(1,'明天')),i(1.04,()=>live(1,'明天早上')),i(1.08,()=>live(1,'今天早上')),i(1.14,()=>live(1,'明天早上一起'))]
})
check('revision settles even without another packet',[A,A,B],({input:i,show,manual,live})=>{
  manual();return [i(1,()=>live(1,A)),i(1.1,()=>live(1,B)),show(1.26)]
})
check('assist revision never delays official correction',[A,A,B],({input:i,bridge,cap})=>{
  bridge();return [i(1,()=>cap(1,A)),i(1.1,()=>cap(1,B)),i(1.13,()=>cap(1,B,true))]
})
check('live negation and amounts bypass hold',['去','别去','别去3号门','别去2号门'],({input:i,manual,live})=>{
  manual();return ['去','别去','别去3号门','别去2号门'].map((s,n)=>i(1+n*.03,()=>live(1,s)))
})
check('old line cannot move or replace a newer draft',[A,B,B,''],({input:i,manual,live,show})=>{
  manual();return [i(1,()=>live(1,A,true)),i(1.1,()=>live(2,B)),i(1.2,()=>live(1,D,true)),show(3.6)]
})
check('new id and clear bypass pending rewrite',[A,A,B,A],({input:i,manual,live,msg})=>{
  manual();return [i(1,()=>live(1,A)),i(1.1,()=>live(1,B)),i(1.13,()=>live(2,B)),i(1.16,()=>{msg('live',{clear:true});live(2,A)})]
})
check('centred mode keeps both live rows',[A,A+'\n'+B],({manual,input:i,setMode,live})=>{
  setMode('center');manual();return [i(1,()=>live(1,A,true)),i(1.2,()=>live(2,B))]
})
check('assist can confirm the original wording while still visible',[A,A,B,A],({input:i,show,bridge,cap})=>{
  bridge();return [i(1,()=>cap(1,A)),i(1.12,()=>cap(1,B)),show(1.3),i(1.5,()=>cap(1,A,true))]
})
check('timed correction can return to the first wording',[A,B,A],({input:i,track})=>{
  return [i(1,()=>track([1,4,A])),i(1.2,()=>track([1,4,B])),i(1.5,()=>track([1,4,A]))]
})
check('revision after a real blank cannot reopen an old occurrence',[A,B,'',''],({input:i,show,track})=>{
  return [i(1,()=>track([1,2,A])),i(1.1,()=>track([1,2,B])),show(2.2),i(2.3,()=>track([1,3,A]))]
})
check('gap ends a correction run even if other words appear after it',[A,'',B,''],({input:i,show,track})=>{
  return [i(1,()=>track([1,2,A])),show(2.1),i(2.2,()=>track([1,4,B])),i(2.4,()=>track([1,4,A]))]
})
check('late final cannot erase identical words in a newer slot',[A,B,B,B],({input:i,manual,live})=>{
  manual();return [i(1,()=>live(1,A)),i(1.12,()=>live(2,B)),i(1.2,()=>live(1,B,true)),i(1.35,()=>live(2,B,true))]
})
check('older rewrite cannot change the currently anchored id',[A,B,B],({input:i,manual,live})=>{
  manual();return [i(1,()=>live(1,A)),i(1.12,()=>live(2,B)),i(1.2,()=>live(1,D,true))]
})
let result={passed:tests.filter(t=>t.ok).length,total:tests.length,tests}
if(process.argv[3])fs.writeFileSync(process.argv[3],JSON.stringify(result,null,1))
console.log('total',result.passed,tests.length)
if(result.passed!==result.total)process.exitCode=1
