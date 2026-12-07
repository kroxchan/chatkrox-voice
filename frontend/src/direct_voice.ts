import { decodePcm16, Pcm16Encoder, startFrame, wsAddress, type DirectConfig } from './ws_protocol';

type Events = {
  state:(state:string)=>void; caption:(role:'user'|'assistant',text:string,delta:boolean)=>void;
  notice:(text:string)=>void; error:(code:string)=>void; closed:()=>void;
};
const WORKLET = `class MicCapture extends AudioWorkletProcessor {
  process(inputs) { const channel=inputs[0]?.[0]; if(channel)this.port.postMessage(channel.slice()); return true; }
} registerProcessor('voice-mic-capture',MicCapture);`;

export class DirectVoice {
  private socket:WebSocket|null=null;
  private context:AudioContext|null=null;
  private stream:MediaStream|null=null;
  private capture:AudioWorkletNode|null=null;
  private sources=new Set<AudioBufferSourceNode>();
  private nextTime=0;
  private stopped=false;
  private started=false;
  private speechFrames=0;
  private ignoreAudio=false;
  private lastInterrupt=0;
  constructor(private events:Events) {}
  async start(config:DirectConfig) {
    const url=wsAddress(config.wsUrl);
    this.context=new AudioContext();
    await this.context.resume();
    const stream=await navigator.mediaDevices.getUserMedia({audio:{channelCount:1,echoCancellation:true,noiseSuppression:true,autoGainControl:true}});
    if(this.stopped){stream.getTracks().forEach(t=>t.stop());throw new Error('ws_cancelled');}
    this.stream=stream;
    const blob=new Blob([WORKLET],{type:'text/javascript'}),workletUrl=URL.createObjectURL(blob);
    try {await this.context.audioWorklet.addModule(workletUrl);}finally{URL.revokeObjectURL(workletUrl);}
    if(this.stopped)throw new Error('ws_cancelled');
    this.capture=new AudioWorkletNode(this.context,'voice-mic-capture');
    const encoder=new Pcm16Encoder(this.context.sampleRate);
    const mute=this.context.createGain();mute.gain.value=0;
    this.context.createMediaStreamSource(stream).connect(this.capture).connect(mute).connect(this.context.destination);
    this.capture.port.onmessage=(event:MessageEvent<Float32Array>)=>{
      if(!this.started||this.stopped||this.socket?.readyState!==WebSocket.OPEN)return;
      const input=event.data;
      let rms=0;for(const value of input)rms+=value*value;rms=Math.sqrt(rms/input.length);
      this.speechFrames=rms>.025?this.speechFrames+input.length:0;
      if(this.sources.size&&this.speechFrames/this.context!.sampleRate>.12&&performance.now()-this.lastInterrupt>500){
        this.lastInterrupt=performance.now();this.ignoreAudio=true;this.stopPlayback();
        this.socket.send(JSON.stringify({type:'interrupt'}));this.events.state('listening');
      }
      if(this.socket.bufferedAmount>1024*1024){this.events.error('ws_audio_backpressure');this.stop();this.events.closed();return;}
      const audio=encoder.push(input);if(audio.byteLength)this.socket.send(audio);
    };
    await new Promise<void>((resolve,reject)=>{
      const socket=new WebSocket(url);this.socket=socket;socket.binaryType='arraybuffer';
      let settled=false;
      const settle=(error?:Error)=>{if(settled)return;settled=true;clearTimeout(timer);error?reject(error):resolve();};
      const timer=setTimeout(()=>{settle(new Error('ws_ready_timeout'));this.stop();},20000);
      socket.onopen=()=>{if(this.stopped){socket.close();return;}socket.send(JSON.stringify(startFrame(config)));};
      socket.onmessage=event=>{
        if(this.stopped)return;
        if(event.data instanceof ArrayBuffer){if(this.started&&!this.ignoreAudio)this.play(event.data);return;}
        let message;try{message=JSON.parse(event.data);}catch{return;}
        if(message.type==='ready'){this.started=true;this.events.state('listening');settle();}
        else if(message.type==='state'){
          if(message.state==='speaking')this.ignoreAudio=false;
          if(['listening','thinking','speaking'].includes(message.state))this.events.state(message.state);
        }else if(message.type==='final'&&typeof message.text==='string'){
          this.stopPlayback();this.ignoreAudio=true;this.events.caption('user',message.text,false);
        }else if(message.type==='assistant_delta'&&typeof message.text==='string'){
          this.ignoreAudio=false;this.events.caption('assistant',message.text,true);
        }else if(message.type==='interrupt'||message.type==='interrupted'){
          this.ignoreAudio=true;this.stopPlayback();this.events.state('listening');
        }else if(message.type==='notice'&&typeof message.text==='string')this.events.notice(message.text);
        else if(message.type==='error'){
          const code=typeof message.code==='string'?message.code:'ws_backend_error';
          // Never show raw detail: upstream errors can contain credentials or prompt content.
          if(!this.started){settle(new Error(code));this.stop();}else{this.events.error(code);this.stopPlayback();this.events.state('listening');}
        }
      };
      socket.onerror=()=>{const active=this.started;settle(new Error('ws_connect_failed'));if(active)this.events.error('ws_connect_failed');this.stop();if(active)this.events.closed();};
      socket.onclose=()=>{settle(new Error(this.stopped?'ws_cancelled':'ws_connection_closed'));const wasStarted=this.started;this.stop();if(wasStarted)this.events.closed();};
    });
  }
  private play(data:ArrayBuffer) {
    if(!this.context||this.stopped)return;
    if(this.nextTime-this.context.currentTime>20){this.events.error('ws_audio_backpressure');this.stop();this.events.closed();return;}
    try {
      const samples=decodePcm16(data);if(!samples.length)return;
      const buffer=this.context.createBuffer(1,samples.length,24000);buffer.copyToChannel(new Float32Array(samples),0);
      const source=this.context.createBufferSource();source.buffer=buffer;source.connect(this.context.destination);
      this.nextTime=Math.max(this.nextTime,this.context.currentTime+.06);source.start(this.nextTime);this.nextTime+=buffer.duration;
      this.sources.add(source);source.onended=()=>this.sources.delete(source);
      if(this.context.state==='suspended')this.events.notice('浏览器暂停了声音播放，请点击允许播放声音。');
    }catch{this.events.error('audio_format_invalid');this.stopPlayback();}
  }
  async resumeAudio(){await this.context?.resume();}
  private stopPlayback(){for(const source of this.sources){try{source.stop();}catch{/* already ended */}}this.sources.clear();this.nextTime=0;}
  stop() {
    if(this.stopped)return;this.stopped=true;this.started=false;
    this.capture?.disconnect();this.capture?.port.close();this.capture=null;
    this.stream?.getTracks().forEach(t=>t.stop());this.stream=null;
    this.stopPlayback();void this.context?.close().catch(()=>undefined);this.context=null;
    this.socket?.close();this.socket=null;
  }
}
