export type DirectConfig = {
  wsUrl:string; accessKey:string; deepseekKey:string; minimaxKey:string;
  region:string; model:string; voice:string; persona:string; ttsEngine:'fast'|'minimax';
};
export function startFrame(c:DirectConfig) {
  return {type:'start',access:c.accessKey,deepseekKey:c.deepseekKey,minimaxKey:c.minimaxKey,
    region:c.region,model:c.model,voice:c.voice,persona:c.persona,ttsEngine:c.ttsEngine};
}
export function wsAddress(value:string) {
  const url=new URL(value.trim());
  if(url.protocol!=='wss:'||url.username||url.password||url.search||url.hash)throw new Error('ws_address_invalid');
  return url.href;
}
// Stateful resampling: do not reset sample phase at every AudioWorklet callback.
export class Pcm16Encoder {
  private pending:number[]=[];
  private position=0;
  constructor(private inputRate:number,private outputRate=16000) {}
  push(input:Float32Array):ArrayBuffer {
    this.pending.push(...input);
    const ratio=this.inputRate/this.outputRate,out:number[]=[];
    while(this.position+1<this.pending.length) {
      const i=Math.floor(this.position),f=this.position-i;
      const sample=Math.max(-1,Math.min(1,this.pending[i]*(1-f)+this.pending[i+1]*f));
      out.push(Math.round(sample*(sample<0?32768:32767)));this.position+=ratio;
    }
    const consumed=Math.min(Math.floor(this.position),this.pending.length);
    this.pending=this.pending.slice(consumed);this.position-=consumed;
    const buffer=new ArrayBuffer(out.length*2),view=new DataView(buffer);
    out.forEach((value,i)=>view.setInt16(i*2,value,true));return buffer;
  }
}
export function decodePcm16(buffer:ArrayBuffer):Float32Array {
  if(buffer.byteLength%2)throw new Error('audio_format_invalid');
  const view=new DataView(buffer),samples=new Float32Array(buffer.byteLength/2);
  for(let i=0;i<samples.length;i++)samples[i]=view.getInt16(i*2,true)/32768;
  return samples;
}
