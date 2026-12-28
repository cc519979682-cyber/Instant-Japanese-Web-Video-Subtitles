// Exercise the production player capture, relay and worklet in isolation.
// CPU only. No browser or user tabs. Optionally transport an array of float fixtures.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict')
const base=path.resolve(process.argv[2]||'extension')
const read=k=>fs.readFileSync(path.join(base,k+'.js'),'utf8')
const version=JSON.parse(fs.readFileSync(path.join(base,'manifest.json'),'utf8')).version
const current=version.startsWith('2.')
assert(current)
function section(k,a,b){
  const s=read(k),m=s.indexOf('function '+a+'('),n=s.indexOf('function '+b+'(',m)
  assert(m>0&&n>m)
  return s.slice(m,n)
}
const sink=new Function('port','CLOCK_SLOTS',section('content','pcmSink','retryBridge')+'\nreturn pcmSink')
const bridge=new Function('sessions','liveTabs','WebSocket',section('background',current?'playerPacket':'bridgeInput','onServiceMessage')+'\nreturn bridgeInput')
function send(float, precise=true, rate=16000, right=null){
  let result=[]
  const ws={send(data){result.push(Buffer.from(data))},readyState:1,bufferedAmount:0}
  const state={permit:true,sid:1,tabId:3,video:{serial:8},bridge:{epoch:1,ws,running:true,queue:[],precise}}
  const relay=bridge(new Map([[1,state]]),new Set(),{OPEN:1})
  const put=sink({postMessage(msg){relay(state,msg)}},768)({serial:8,epoch:1})
  for(let i=0;i<float.length;i+=960) {
    let chunk=float.subarray(i,i+960)
    put({numberOfFrames:chunk.length,sampleRate:rate,numberOfChannels:right?2:1,copyTo(dst,{planeIndex}){dst.set(planeIndex?right.subarray(i,i+960):chunk)}})
  }
  return result
}
function capture(x,precise,right=null){
  let packets=[],cls
  const base=class {constructor(){this.port={postMessage(data){packets.push(Buffer.from(data))}}}}
  new Function('AudioWorkletProcessor','registerProcessor',read('capture-worklet'))(base,(_,C)=>cls=C)
  const unit=new cls({processorOptions:{precise}})
  for(let i=0;i<x.length;i+=128){
    const group=[x.subarray(i,i+128)]
    if(right)group.push(right.subarray(i,i+128))
    unit.process([group])
  }
  return packets
}
function unpack(packet){
 const power=packet.length===1025?packet[1024]:0
 assert([1024,1025].includes(packet.length)&&power<=8)
 return Float32Array.from({length:512},(_,i)=>packet.readInt16LE(i*2)/(32768<<power))
}
const soft=Float32Array.from({length:512*12},(_,i)=>.0021*Math.sin(i*.04359))
const loud=Float32Array.from(soft,v=>v*206)
let packet=send(soft),legacy=send(soft,false),manual=capture(soft,true)
assert.equal(packet.length,12)
assert.equal(manual.length,12)
for(let i=0;i<12;i++){
 assert.equal(packet[i].length,current?1025:1024)
 assert.equal(legacy[i].length,1024)
 assert.equal(manual[i].length,current?1025:1024)
 if(current)assert.deepEqual(packet[i],manual[i])
 const restored=unpack(packet[i])
 for(let j=0;j<512;j++)assert(Math.abs(restored[j]-soft[512*i+j])<=(current?.5/8388608:.5/32768))
}
assert.equal(capture(soft,false)[0].length,1024)
assert.equal(send(loud)[0].length,1024)
assert.equal(capture(loud,true)[0].length,1024)
assert.equal(send(new Float32Array(16384)).length,0)
const faint=Float32Array.from(soft,x=>x/36)
assert.deepEqual(send(faint),capture(faint,true))
assert.equal(send(faint).length,12)
const inverted=Float32Array.from(soft,x=>-x)
const zeros=new Float32Array(soft.length)
const half=Float32Array.from(soft,x=>x*.5)
for(const mix of [(a,b)=>send(a,true,16000,b),(a,b)=>capture(a,true,b)]){
  assert.deepEqual(mix(soft,soft),mix(soft))
  assert.deepEqual(mix(soft,inverted),mix(soft))
  assert.deepEqual(mix(soft,zeros),mix(half))
  assert.deepEqual(mix(soft,Float32Array.from(soft,x=>-x*.5)),mix(Float32Array.from(soft,x=>x*.25)))
}
const veryQuiet=Float32Array.from({length:512*56},(_,i)=>Math.sin(i*.1)/300000)
assert.equal(send(veryQuiet).length,0)
const tail=new Float32Array(soft.length+veryQuiet.length)
tail.set(soft);tail.set(veryQuiet,soft.length)
assert.equal(send(tail).length,68)
for(const rate of [44100,48000]){
  const stream=Float32Array.from({length:rate*2},(_,i)=>.004*Math.sin(i*.023))
  assert.equal(send(stream,true,rate).length,62)
}
if(current){
  const push=new Function('owns','WebSocket','retry',section('offscreen','push','link')+'\nreturn push')(()=>true,{OPEN:1},()=>{throw Error()})
  for(let precise of [false,true]){
    let saw=0
    const c={running:true,precise,ws:{readyState:1,bufferedAmount:0,send(p){saw=p.byteLength}}}
    const bytes=Uint8Array.from(manual[0])
    push(c,bytes.buffer);assert.equal(saw,precise?1025:1024)
  }
}
console.error('transport',version,'automatic, manual, fallback, mute, 16/44.1/48 kHz OK')
if(process.argv.includes('--binary')){
 const blob=fs.readFileSync(0)
 for(let pos=0;pos<blob.length;){
  const samples=blob.readUInt32LE(pos);pos+=4
  const mono=new Float32Array(blob.buffer,blob.byteOffset+pos,samples);pos+=samples*4
  const parts=send(mono)
  const total=Buffer.alloc(4);total.writeUInt32LE(parts.length)
  process.stdout.write(Buffer.concat([total,...parts.flatMap(p=>[Buffer.from([p.length-1024]),p])]))
 }
}
