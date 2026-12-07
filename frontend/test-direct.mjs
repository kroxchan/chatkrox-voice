import fs from 'node:fs';
import ts from 'typescript';
import assert from 'node:assert/strict';
const toUrl=code=>'data:text/javascript;base64,'+Buffer.from(code).toString('base64');
const transpile=file=>ts.transpileModule(fs.readFileSync(file,'utf8'),{compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2022}}).outputText;
const protocolUrl=toUrl(transpile('src/ws_protocol.ts'));
const p=await import(protocolUrl);
const encoder=new p.Pcm16Encoder(48000);
let count=0;
for(let i=0;i<1000;i++)count+=encoder.push(new Float32Array(128).fill(.25)).byteLength/2;
assert.ok(Math.abs(count-128000/3)<2,'resampling phase must persist across packets');
const samples=p.decodePcm16(new Uint8Array([0,128,255,127]).buffer);
assert.equal(samples[0],-1);assert.ok(samples[1]>.99);
assert.throws(()=>p.decodePcm16(new ArrayBuffer(1)));
assert.throws(()=>p.wsAddress('ws://voice.test/voice'));
assert.throws(()=>p.wsAddress('wss://user:pass@voice.test/voice'));
let stoppedTracks=0,closedAudio=0;
class Context {
  sampleRate=48000;state='running';currentTime=1;audioWorklet={addModule:async()=>{}};
  async resume(){} async close(){closedAudio++;}
  createMediaStreamSource(){return{connect:n=>n};}
  createGain(){return{gain:{value:0}};}
  createBuffer(_channels,length,rate){return{duration:length/rate,copyToChannel(){}};}
  createBufferSource(){return{connect(){},start(){},stop(){},onended:null};}
  destination={};
}
class Worklet {constructor(){this.port={onmessage:null,close(){}};}connect(){return{connect(){}};}disconnect(){}}
class Socket {
  static OPEN=1;readyState=0;bufferedAmount=0;sent=[];
  constructor(){Socket.current=this;queueMicrotask(()=>{this.readyState=1;this.onopen?.();});}
  send(data){this.sent.push(data);if(typeof data==='string'&&JSON.parse(data).type==='start')queueMicrotask(()=>this.onmessage?.({data:JSON.stringify({type:'ready'})}));}
  close(){this.readyState=3;queueMicrotask(()=>this.onclose?.());}
}
globalThis.AudioContext=Context;globalThis.AudioWorkletNode=Worklet;globalThis.WebSocket=Socket;
Object.defineProperty(globalThis,'navigator',{value:{mediaDevices:{getUserMedia:async()=>({getTracks:()=>[{stop:()=>stoppedTracks++}]})}},configurable:true});
const code=transpile('src/direct_voice.ts').replace("'./ws_protocol'",JSON.stringify(protocolUrl));
const {DirectVoice}=await import(toUrl(code));
const states=[],captions=[],errors=[];
const direct=new DirectVoice({state:s=>states.push(s),caption:(...v)=>captions.push(v),error:e=>errors.push(e),notice(){},closed(){}});
const config={wsUrl:'wss://voice.test:34173/voice',accessKey:'placeholder-access-only-not-real',deepseekKey:'sk-placeholder-no-network-call',minimaxKey:'',region:'cn',model:'speech-2.8-turbo',voice:'test-voice',persona:'test-persona',ttsEngine:'fast'};
await direct.start(config);
const start=JSON.parse(Socket.current.sent[0]);
assert.equal(start.access,config.accessKey);assert.equal(start.deepseekKey,config.deepseekKey);assert.equal(start.persona,'test-persona');assert.equal(start.ttsEngine,'fast');
Socket.current.onmessage({data:JSON.stringify({type:'final',text:'测试语音'})});
Socket.current.onmessage({data:JSON.stringify({type:'assistant_delta',text:'测试回复'})});
Socket.current.onmessage({data:new Uint8Array([0,0,1,0]).buffer});
assert.equal(captions.length,2);assert.ok(states.includes('listening'));
Socket.current.onmessage({data:JSON.stringify({type:'error',code:'llm_failed',detail:'DO_NOT_EXPOSE'})});
assert.deepEqual(errors,['llm_failed']);
direct.stop();assert.equal(stoppedTracks,1);assert.equal(closedAudio,1);assert.equal(Socket.current.readyState,3);
console.log('PASS: stateful resampling, PCM endian, start frame credentials, ready, captions, sanitized errors, audio and cleanup (mock only).');
