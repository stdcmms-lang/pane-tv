'use strict';
// Exercise real app dispatch/controls with a DOM/WebGL stub; this is not a visual/GPU test.
const assert=require('assert'), fs=require('fs'), vm=require('vm');
let now=10000, draws=0, sent=[], events={};
const gl=new Proxy({}, {get:function(_,name){
  if(name==='getShaderParameter'||name==='getProgramParameter') return function(){return true;};
  if(name==='getShaderPrecisionFormat') return function(){return {precision:23};};
  if(name==='clear') return function(){draws++;};
  if(name.startsWith('create')||name==='getUniformLocation') return function(){return {};};
  if(name.toUpperCase()===name) return 1;
  return function(){};
}});
const nodes={};
function node(id){return nodes[id]||(nodes[id]={style:{},firstChild:{style:{},complete:true,naturalWidth:1440},getContext:function(){return gl;}});}
function WS(){this.readyState=1;this.send=function(p){sent.push(p);};}
const c={performance:{now:()=>now},localStorage:{getItem:()=>null,setItem:()=>{}},
  document:{getElementById:node,addEventListener:(n,f)=>events[n]=f},
  location:{hash:'#grid&source=phone'},WebSocket:WS,Image:function(){},
  requestAnimationFrame:()=>{},setTimeout:()=>{},console:console};
c.window=c;vm.createContext(c);
for(const p of ['app/marker-config.js','app/phone-tracker.js']) vm.runInContext(fs.readFileSync(p,'utf8'),c);
vm.runInContext(fs.readFileSync('app/index.html','utf8').match(/<script>([\s\S]*?)<\/script>/)[1],c);
function message(p){c.socket.onmessage({data:JSON.stringify(p)});}
function key(k){events.keydown({keyCode:k,preventDefault:()=>{}});}
c.socket.onopen();assert(sent.some(p=>p==='{"type":"source","source":"phone"}'));
message({type:'settings',settings:{screenW:1.43,screenH:.8,renderScale:.6,defaultEye:[0,.74,1.91]}});
assert.strictEqual(c.canvas.width,1152);
message({type:'unknown',found:true});assert.strictEqual(c.tracker.packets,0);
c.socket.onmessage({data:'{'});
const status={type:'phone_status',v:1,session:'s',revision:2,seq:1,captureTime:110,sendTime:110,tracking:'normal',reason:'none',calibration:'collecting',markerVisible:true};
message(status);
message({type:'calibration_request',session:'s',revision:2,controlSeq:1,requestID:'r',action:'show'});
assert.strictEqual(c.markerShown,true);
assert(Math.abs(parseFloat(node('marker').firstChild.style.width)-100/1.43)<1e-8);
const before=draws;c.frame(now);assert.strictEqual(draws,before); // scene paused
message({type:'calibration_request',session:'s',revision:2,controlSeq:2,requestID:'h',action:'hide'});
assert.strictEqual(c.markerShown,false);
message({type:'calibration_request',session:'s',revision:2,controlSeq:1,requestID:'r',action:'show'});
assert.strictEqual(c.markerShown,false); // delayed show cannot reopen marker
message({type:'voice',voice:'on'});message({type:'level',level:{ai:.1,you:.2}});
assert.strictEqual(c.voiceState,'on');assert(c.voiceLevels.ai.target>0);
key(405);assert(sent.includes('voice stop'));
const smoothing=c.SETTINGS.smoothingLevel,gain=c.SETTINGS.parallax;
key(39);key(404);assert.strictEqual(c.SETTINGS.smoothingLevel,smoothing);assert.strictEqual(c.SETTINGS.parallax,gain);
key(406);assert.strictEqual(c.source,'webcam');
key(39);assert.strictEqual(c.SETTINGS.smoothingLevel,smoothing+1);
message({type:'webcam',found:false,capturedMs:0,sentMs:1,detectMs:1});assert.strictEqual(c.tracker.packets,1);
const preview=Buffer.concat([Buffer.from('camera_preview\n'),Buffer.alloc(4)]);
c.socket.onmessage({data:preview.buffer.slice(preview.byteOffset,preview.byteOffset+preview.byteLength)});
assert.strictEqual(c.cameraFrames,1);assert.strictEqual(c.cameraFrame.length,4);
key(406);c.setView('ball');now+=16;c.frame(now);assert(draws>before);
console.log('app typed dispatch, phone selection, marker sizing/pause/order, voice, keys and preview tests passed');
