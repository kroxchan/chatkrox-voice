import { useEffect, useMemo, useRef, useState, type FormEvent, type RefObject } from 'react';
import { useAgent, useSession, useSessionContext, useStartAudio, useTranscriptions } from '@livekit/components-react';
import { RoomEvent, TokenSource, type DataPacket_Kind, type RemoteParticipant } from 'livekit-client';
import { AgentSessionProvider } from '@/components/AgentSessionProvider';
import { motion, MotionConfig, useReducedMotion } from 'framer-motion';
import { backendBase, backendHeaders, validateConnection } from './connection';
import { DirectVoice } from './direct_voice';
import { wsAddress } from './ws_protocol';
import './voice-ui.css';
import './phone-screen.css';

const regression = import.meta.env.DEV && import.meta.env.VOICE_INPUT_REGRESSION;
const accessStorage = 'livekit-miaoda-voice:access-session-v2';
function endpoint(config: Config, route: '/token' | '/minimax/voices' | '/health') {
  if(regression)return route === '/token' ? '/__input_regression/token' : route === '/health' ? '/__input_regression/health' : '/__input_regression/voices';
  return backendBase(config) + route;
}
const deepseekStorage = 'livekit-miaoda-voice:deepseek-session';
const minimaxStorage = 'livekit-miaoda-voice:minimax-session';
const preferencesStorage = 'livekit-miaoda-voice:settings';
const lifetime = 2 * 60 * 60 * 1000;
const groups = { cloned: '我的克隆声音', generated: '文生声音', system: '系统声音' };
type Voice = { id: string; name: string; kind: keyof typeof groups; description: string };
type Config = { backend: 'local' | 'remote' | 'ws'; wsUrl:string; ttsEngine:'fast'|'minimax'; backendUrl: string; accessKey: string; deepseekKey: string; minimaxKey: string; provider: 'mac' | 'minimax'; region: 'cn' | 'global'; model: string; voice: string; persona: string; remember: boolean };
type Message = { id: string; role: 'user' | 'assistant'; text: string; time: number; partial?: boolean };
const defaults: Config = { backend:'local', wsUrl:'', ttsEngine:'fast', backendUrl:'', accessKey:'', deepseekKey: '', minimaxKey: '', provider: 'mac', region: 'cn', model: 'speech-2.8-turbo', voice: 'Chinese (Mandarin)_Lyrical_Voice', persona: '', remember: false };

function readSecret(name: string) {
  try {
    const data = JSON.parse(sessionStorage.getItem(name) || 'null');
    if (typeof data?.apiKey === 'string' && data.expiresAt > Date.now()) return data.apiKey;
    sessionStorage.removeItem(name);
  } catch { /* Remain in memory when storage is unavailable. */ }
  return '';
}
function loadConfig(): Config {
  try {sessionStorage.removeItem('livekit-miaoda-voice:access-session');}catch{/* Storage unavailable. */}
  let preferences = {};
  try { preferences = JSON.parse(sessionStorage.getItem(preferencesStorage) || '{}'); } catch { /* No stored settings. */ }
  const deepseekKey = readSecret(deepseekStorage), minimaxKey = readSecret(minimaxStorage);
  const p = preferences as Partial<Config>;
  return { ...defaults, backend:p.backend==='ws'?'ws':p.backend==='remote'?'remote':'local', wsUrl:typeof p.wsUrl==='string'?p.wsUrl:'',ttsEngine:p.ttsEngine==='minimax'?'minimax':'fast', backendUrl:typeof p.backendUrl==='string'?p.backendUrl:'', accessKey:readSecret(accessStorage), provider: p.backend==='remote'||p.provider === 'minimax' ? 'minimax' : 'mac', region: p.region === 'global' ? 'global' : 'cn',
    model: ['speech-2.8-turbo','speech-2.8-hd','speech-2.6-turbo','speech-2.6-hd','speech-02-turbo'].includes(p.model || '') ? p.model! : defaults.model,
    voice: typeof p.voice === 'string' ? p.voice : defaults.voice, persona: typeof p.persona === 'string' && p.persona.length <= 4000 ? p.persona : '', deepseekKey, minimaxKey, remember: !!(deepseekKey || minimaxKey || readSecret(accessStorage)) };
}
function persist(config: Config) {
  try {
    sessionStorage.setItem(preferencesStorage, JSON.stringify({ backend:config.backend, wsUrl:config.wsUrl,ttsEngine:config.ttsEngine, backendUrl:config.backendUrl, provider: config.provider, region: config.region, model: config.model, voice: config.voice, persona: config.persona }));
    for (const [name,key] of [[deepseekStorage,config.deepseekKey],[minimaxStorage,config.minimaxKey],[accessStorage,config.accessKey]]) {
      if (config.remember && key) sessionStorage.setItem(name,JSON.stringify({apiKey:key,expiresAt:Date.now()+lifetime}));
      else sessionStorage.removeItem(name);
    }
    return true;
  } catch { return false; }
}
function normalizeKey(text: string, provider: string) {
  return text.trim().replace(new RegExp(`^(?:${provider}\\s*[:：]\\s*|Bearer\\s+)`,'i'),'').replace(/^["“‘']|["”’']$/g,'').trim();
}
function validate(config: Config) {
  const connectionError=validateConnection(config);if(connectionError)return connectionError;
  if(config.backend==='ws'){try{wsAddress(config.wsUrl);}catch{return '请填写完整的 WSS 地址，含后端端口与 /voice 路径。';}}
  const usesMiniMax=config.backend==='ws'?config.ttsEngine==='minimax':config.provider==='minimax';
  if(config.backend==='remote'&&config.provider!=='minimax')return 'Windows 公网后端请选择 MiniMax。';
  if (!/^sk-[A-Za-z0-9_-]{12,120}$/.test(config.deepseekKey)) return '请先在设置中填写有效格式的 DeepSeek Key。';
  if (usesMiniMax && (config.minimaxKey.length < 16 || /\s/.test(config.minimaxKey))) return '请在设置中填写完整的 MiniMax Key。';
  if (usesMiniMax && !config.voice.trim()) return '请选择声音，或填写音色 ID。';
  if (config.persona.length > 4000 || /[\u0000-\u0008\u000b\u000c\u000e-\u001f]/.test(config.persona)) return '角色设定最多 4000 字，不能包含控制字符。';
  return '';
}
function errorText(error: unknown) {
  if (error instanceof Error && ['NotAllowedError','SecurityError'].includes(error.name)) return '请允许浏览器使用麦克风及本地网络。';
  if (error instanceof Error && error.name === 'NotFoundError') return '没有找到可用麦克风，请检查设备。';
  const code = error instanceof Error ? error.message : '';
  const errors: Record<string,string> = {
    ws_connect_failed:'WSS 连接失败：检查证书信任、后端来源许可及网络。浏览器无法自动跳过证书验证。',
    ws_ready_timeout:'后端未在规定时间确认通话，请检查模型配置或后端日志。',
    ws_connection_closed:'后端连接已关闭。',ws_audio_backpressure:'音频积压过多，已停止通话，请检查网络。',audio_format_invalid:'后端音频格式不符合 PCM16 协议。',
    llm_failed:'模型调用失败，请检查 Key、余额和模型配置。',tts_failed:'语音合成失败，请检查音色或 TTS Key。',stt_failed:'语音识别失败，请检查后端。',
    persona_invalid:'角色设定格式不正确，请检查长度和内容。',
    access_key_rejected:'后端访问口令不正确。',origin_or_host_denied:'后端不允许此页面来源，请检查服务器的 Origin/Host 配置。',
    backend_rate_limit:'后端请求过多，请稍后再试。',agent_unavailable:'语音 Agent 未能连接媒体服务器，请检查后端。',tts_provider_unavailable:'此后端不支持 Mac 音色，请选择 MiniMax。',
    local_backend_unavailable: '连不到所选后端，请检查地址、HTTPS 或启动状态。', local_backend_busy: '后端通话名额已满或正在建立连接，请稍后重拨。',
    deepseek_key_rejected:'DeepSeek Key 鉴权失败，请到设置检查。',deepseek_balance:'DeepSeek 账户余额不足。',deepseek_rate_limit:'DeepSeek 暂时限流，请稍后重试。',
    deepseek_unavailable:'本机暂时无法连接 DeepSeek。',deepseek_model_unavailable:'此账户下没有配置的 DeepSeek 模型。',invalid_key_format:'DeepSeek Key 格式不正确。',
    minimax_key_missing:'请填写 MiniMax Key。',minimax_key_rejected:'MiniMax Key 鉴权失败，请检查 Key 和账户地区。',minimax_unavailable:'暂时无法连接 MiniMax 服务。',
    minimax_parameters_invalid:'MiniMax 模型或音色参数不正确。',minimax_rate_limit:'MiniMax 暂时限流。',minimax_balance:'MiniMax 账户余额不足。',
    minimax_query_busy:'音色查询正在进行，请稍后。',minimax_invalid_response:'MiniMax 音色列表无法解析。',
  };
  return Object.entries(errors).find(([key])=>code.includes(key))?.[1] || '暂时未能接通，请检查网络、麦克风或设置。';
}
function Icon({ kind }: { kind: 'phone' | 'settings' | 'back' | 'close' }) {
  const paths = { phone:'M5 3h4l2 5-3 2a15 15 0 0 0 6 6l2-3 5 2v4c0 1-1 2-2 2C10 20 4 14 3 5c0-1 1-2 2-2Z',
    settings:'M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8ZM9 3h6l1 3 3 1 2 5-2 5-3 1-1 3H9l-1-3-3-1-2-5 2-5 3-1 1-3Z',
    back:'m14 5-7 7 7 7M7 12h13',close:'m6 6 12 12M18 6 6 18' };
  return <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={paths[kind]} /></svg>;
}

function Settings({ config, save, cancel, locked, clearKeys }: { config: Config; save:(value:Config)=>void;cancel:()=>void;locked:boolean;clearKeys:()=>void }) {
  const [draft,setDraft]=useState(config);
  const dsInput=useRef<HTMLInputElement>(null), miniInput=useRef<HTMLInputElement>(null), personaInput=useRef<HTMLTextAreaElement>(null);
  const accessInput=useRef<HTMLInputElement>(null), backendInput=useRef<HTMLInputElement>(null),wsInput=useRef<HTMLInputElement>(null);
  const [voices,setVoices]=useState<Voice[]>([]),[search,setSearch]=useState(''),[loading,setLoading]=useState(false),[notice,setNotice]=useState('');
  const queryId=useRef(0);
  useEffect(()=>{queryId.current++;setVoices([]);setNotice('');setLoading(false);},[draft.minimaxKey,draft.region,draft.backend,draft.backendUrl,draft.accessKey]);
  useEffect(()=>()=>{queryId.current++;},[]);
  function currentDraft() {
    return {...draft,wsUrl:(wsInput.current?.value??draft.wsUrl).trim(),backendUrl:(backendInput.current?.value??draft.backendUrl).trim(),accessKey:(accessInput.current?.value??draft.accessKey).trim(),deepseekKey:normalizeKey(dsInput.current?.value ?? draft.deepseekKey,'deepseek'),minimaxKey:normalizeKey(miniInput.current?.value ?? draft.minimaxKey,'minimax'),persona:(personaInput.current?.value ?? draft.persona).trim(),voice:draft.voice.trim()};
  }
  async function query() {
    const c=currentDraft();
    const invalid=validateConnection(c);if(invalid){setNotice(invalid);return;}
    if(c.minimaxKey.length<16 || /\s/.test(c.minimaxKey)){setNotice('请先填写完整的 MiniMax Key。');return;}
    const id=++queryId.current;setLoading(true);setNotice('');
    try {
      const r=await fetch(endpoint(c,'/minimax/voices'),{method:'POST',headers:backendHeaders(c),credentials:'omit',redirect:'error',cache:'no-store',body:JSON.stringify({minimaxKey:c.minimaxKey,minimaxRegion:c.region}),signal:AbortSignal.timeout(20000)});
      const d=await r.json();if(!r.ok)throw new Error(d.error || 'minimax_unavailable');
      if(id!==queryId.current)return;
      const found=Array.isArray(d.voices)?d.voices.filter((v:Voice)=>v&&typeof v.id==='string'&&typeof v.name==='string'&&Object.keys(groups).includes(v.kind)):[];
      setVoices(found);setNotice(found.length?`已找到 ${found.length} 个声音。`:'暂未找到声音，可手填克隆音色 ID。');
    }catch(e){if(id===queryId.current)setNotice(errorText(e));}finally{if(id===queryId.current)setLoading(false);}
  }
  async function checkBackend() {
    const c=currentDraft();const invalid=validateConnection(c);if(invalid){setNotice(invalid);return;}
    const id=++queryId.current;setLoading(true);setNotice('');
    try {
      const r=await fetch(endpoint(c,'/health'),{headers:backendHeaders(c),credentials:'omit',redirect:'error',cache:'no-store',signal:AbortSignal.timeout(10000)});
      const d=await r.json();if(!r.ok)throw new Error(d.error||'local_backend_unavailable');
      if(id===queryId.current)setNotice(d.ok?`后端已连接，当前 ${d.activeCalls??0}/${d.maxCalls??1} 通话。这里只检查接口，不代表音频已连通。`:'后端暂未就绪。');
    }catch(e){if(id===queryId.current)setNotice(errorText(e));}finally{if(id===queryId.current)setLoading(false);}
  }
  function submit(event:FormEvent) {
    event.preventDefault();const c=currentDraft();const error=validate(c);
    if(error){setNotice(error);return;} save(c);
  }
  const visible=voices.filter(v=>`${v.name} ${v.id} ${v.description}`.toLowerCase().includes(search.toLowerCase())||v.id===draft.voice);
  return <motion.main className="voice-settings" initial={{opacity:0}} animate={{opacity:1}} transition={{duration:.16}}>
    <header className="settings-intro"><h1>通话设置</h1><p>模型、声音与隐私。保存后直接开始通话。</p></header>
    <form onSubmit={submit}>
      <section className="settings-card"><div className="card-heading"><h2>后端连接</h2></div>
        <label className="voice-field">运行位置<select value={draft.backend} disabled={locked} onChange={e=>setDraft({...draft,backend:e.target.value as Config['backend'],provider:e.target.value==='remote'?'minimax':draft.provider})}><option value="local">本机 Mac（原模式）</option><option value="remote">远程 LiveKit / 公网后端</option><option value="ws">直连 WebSocket 语音后端</option></select></label>
        {draft.backend!=='local'&&<><label className="voice-field">后端 HTTPS 地址<input ref={backendInput} defaultValue={draft.backendUrl} disabled={locked} onInput={e=>setDraft({...draft,backendUrl:e.currentTarget.value})} placeholder="https://voice-api.example.com" /></label>
        {draft.backend==='ws'&&<><label className="voice-field">语音 WSS 地址<input ref={wsInput} defaultValue={draft.wsUrl} onInput={e=>setDraft({...draft,wsUrl:e.currentTarget.value})} disabled={locked} placeholder="wss://你的域名:端口/voice" /></label><p className="field-note">直连模式：麦克风 16k PCM，播放 24k PCM。浏览器必须信任服务证书，后端必须允许此妙搭来源。</p></>}
        <label className="voice-field">后端访问口令<input ref={accessInput} type="password" defaultValue={draft.accessKey} disabled={locked} autoComplete="off" onInput={e=>setDraft({...draft,accessKey:e.currentTarget.value})} placeholder="服务器管理员提供的访问口令" /></label>
        <p className="field-note">地址须指向你信任的后端；它会接收你的模型 Key、音色 Key 与对话音频。访问口令仅限制后端入口，不是 DeepSeek 或 MiniMax Key。</p></>}
        {draft.backend!=='local'&&<button type="button" className="secondary-action" disabled={locked||loading} onClick={()=>void checkBackend()}>{loading?'正在检查…':'检查后端连接'}</button>}
      </section>
      <section className="settings-card"><div className="card-heading"><h2>角色设定</h2><p>Persona · 从下一通电话开始生效</p></div>
        <label className="voice-field">人设与对话方式<textarea ref={personaInput} defaultValue={draft.persona} onInput={e=>setDraft({...draft,persona:e.currentTarget.value})} maxLength={4000} rows={6} disabled={locked} placeholder="例如：你是一位耐心的英语口语教练。每次只问一个问题，先自然回应，再简短纠正用词。语气轻松，不说教。" /></label>
        <p className="field-note">留空使用默认中文助手。设定会保留在本标签页，随通话发送给 DeepSeek；不要填写密钥或隐私资料。人设不等于额外工具权限。</p>
        <button type="button" className="secondary-action" disabled={locked} onClick={()=>{if(personaInput.current)personaInput.current.value='';setDraft({...draft,persona:''});}}>恢复默认角色</button>
      </section>
      <section className="settings-card"><div className="card-heading"><div><h2>对话模型</h2><p>DeepSeek</p></div></div>
        <label className="voice-field">DeepSeek API Key<input ref={dsInput} type="password" defaultValue={draft.deepseekKey} onInput={e=>setDraft({...draft,deepseekKey:e.currentTarget.value})} autoComplete="off" spellCheck={false} disabled={locked} placeholder="填写你的 DeepSeek Key" /></label>
      </section>
      <section className="settings-card"><div className="card-heading"><div><h2>助手声音</h2><p>本机音色或 MiniMax 克隆声音</p></div></div>
        {draft.backend==='ws'?<label className="voice-field">语音引擎<select value={draft.ttsEngine} onChange={e=>setDraft({...draft,ttsEngine:e.target.value as Config['ttsEngine']})} disabled={locked}><option value="fast">后端内置音色（MiniMax Key 可留空）</option><option value="minimax">MiniMax 音色</option></select></label>:<label className="voice-field">语音服务<select value={draft.provider} onChange={e=>setDraft({...draft,provider:e.target.value as Config['provider']})} disabled={locked}><option value="mac" disabled={draft.backend==='remote'}>Mac 本机音色</option><option value="minimax">MiniMax 流式 TTS</option></select></label>}
        {(draft.backend==='ws'||draft.provider==='minimax')&&<>
          <label className="voice-field">MiniMax API Key<input ref={miniInput} type="password" defaultValue={draft.minimaxKey} onInput={e=>setDraft({...draft,minimaxKey:e.currentTarget.value})} autoComplete="off" spellCheck={false} disabled={locked} placeholder="填写你的 MiniMax Key" /></label>
          <div className="field-row"><label className="voice-field">账户地区<select value={draft.region} onChange={e=>setDraft({...draft,region:e.target.value as Config['region']})} disabled={locked}><option value="cn">中国平台</option><option value="global">国际平台</option></select></label>
            <label className="voice-field">TTS 模型<select value={draft.model} onChange={e=>setDraft({...draft,model:e.target.value})} disabled={locked}>{['speech-2.8-turbo','speech-2.8-hd','speech-2.6-turbo','speech-2.6-hd','speech-02-turbo'].map(m=><option key={m}>{m}</option>)}</select></label></div>
          <button type="button" className="secondary-action query-button" onClick={()=>void query()} disabled={loading||locked}>{loading?'正在查询…':'查询可用声音'}<span aria-hidden="true">↗</span></button>
          {voices.length>0&&<>
            <label className="voice-field">筛选声音<input value={search} onChange={e=>setSearch(e.target.value)} placeholder="名称、音色 ID 或描述" /></label>
            <label className="voice-field">选择声音<select value={voices.some(v=>v.id===draft.voice)?draft.voice:''} onChange={e=>{if(e.target.value)setDraft({...draft,voice:e.target.value});}} disabled={locked}><option value="">请选择声音</option>{Object.entries(groups).map(([kind,label])=><optgroup label={label} key={kind}>{visible.filter(v=>v.kind===kind).map(v=><option value={v.id} key={v.id}>{v.name===v.id?v.id:`${v.name} · ${v.id}`}</option>)}</optgroup>)}</select></label>
          </>}
          <label className="voice-field">音色 ID<input value={draft.voice} onChange={e=>setDraft({...draft,voice:e.target.value})} maxLength={200} disabled={locked} /></label>
          <p className="field-note">未激活的克隆音色可能不在查询列表中，可以直接填写克隆时得到的 ID。</p>
        </>}
      </section>
      <section className="settings-card privacy-card"><div className="card-heading"><div><h2>隐私与记忆</h2><p>密钥仅保留在你的浏览器与所选后端</p></div></div>
        <label className="remember-toggle"><input type="checkbox" checked={draft.remember} onChange={e=>setDraft({...draft,remember:e.target.checked})} disabled={locked} /><span>本标签页记住 Key<span className="field-note">刷新保留，最多 2 小时 · 未加密</span></span></label>
        <p className="field-note">默认仅内存保存。设置页返回不会丢失 Key；不建议在公用设备启用记忆。音频在所选后端识别，对话文本发送至 DeepSeek，选择 MiniMax 时助手回复发送到对应地区合成语音，用量按你的账户计费。</p>
        <button type="button" className="text-danger" disabled={locked} onClick={()=>{if(dsInput.current)dsInput.current.value='';if(miniInput.current)miniInput.current.value='';if(accessInput.current)accessInput.current.value='';setDraft({...draft,deepseekKey:'',minimaxKey:'',accessKey:'',remember:false});clearKeys();}}>清除已记住的 Key</button>
      </section>
      {notice&&<p className="settings-notice" role="status">{notice}</p>}
      {locked&&<p className="settings-notice">通话中无法修改配置，请先挂断。</p>}
      <div className="settings-actions"><button type="button" className="secondary-action" onClick={cancel}>取消</button><button type="submit" className="primary-action" disabled={locked||loading}>保存并返回通话</button></div>
    </form>
  </motion.main>;
}

function CallSurface({configRef,armed,config,onSave}: {configRef:RefObject<Config>;armed:RefObject<boolean>;config:Config;onSave:(value:Config)=>boolean}) {
  const session=useSessionContext(),agent=useAgent();
  const reducedMotion=useReducedMotion();
  const {canPlayAudio}=useStartAudio({room:session.room,props:{}});
  const transcriptions=useTranscriptions({room:session.room});
  const [page,setPage]=useState<'call'|'settings'>(()=>location.hash==='#settings'?'settings':'call');
  const [pending,setPending]=useState(false),[ending,setEnding]=useState(false),[error,setError]=useState(''),[hint,setHint]=useState('');
  const [messages,setMessages]=useState<Message[]>([]),[duration,setDuration]=useState(0),[mockActive,setMockActive]=useState(false);
  const generation=useRef(0),controller=useRef<AbortController|null>(null),startTime=useRef(0),sessionId=useRef(''),scrollEnd=useRef<HTMLDivElement>(null),clearedStreams=useRef(new Set<string>());
  const direct=useRef<DirectVoice|null>(null);
  const [directActive,setDirectActive]=useState(false),[directState,setDirectState]=useState('listening');
  const directTurn=useRef(0),directCaptionId=useRef('');
  useEffect(()=>()=>{direct.current?.stop();},[]);
  const active=session.isConnected||directActive||(regression&&mockActive),locked=active||pending||ending;
  useEffect(()=>{const change=()=>setPage(location.hash==='#settings'?'settings':'call');window.addEventListener('hashchange',change);return()=>window.removeEventListener('hashchange',change);},[]);
  function navigate(next:'call'|'settings'){location.hash=next==='settings'?'settings':'call';setPage(next);}
  useEffect(()=>{
    if(!active)return;startTime.current=Date.now();setDuration(0);const timer=setInterval(()=>setDuration(Math.floor((Date.now()-startTime.current)/1000)),1000);return()=>clearInterval(timer);
  },[active]);
  useEffect(()=>{
    if(!transcriptions.length)return;
    setMessages(old=>{
      let next=[...old];
      for(const stream of transcriptions){
        if(!stream.text.trim())continue;
    const attributes=stream.streamInfo.attributes||{};
        const segment=attributes['lk.segment_id']||stream.streamInfo.id;
        const represented = stream.participantInfo.identity;
        const key=`${sessionId.current}:${represented}:${segment}`;
        if(clearedStreams.current.has(key))continue;
        const existing=next.findIndex(m=>m.id===key);
        const item:Message={id:key,role:represented===session.room.localParticipant.identity?'user':'assistant',text:stream.text,time:existing>=0?next[existing].time:Date.now(),partial:attributes['lk.transcription_final']==='false'};
        if(existing>=0)next[existing]=item;else next.push(item);
      }
      return next;
    });
  },[transcriptions,session.room]);
  useEffect(()=>{
    const el=scrollEnd.current?.parentElement;
    if(el)el.scrollTo({top:el.scrollHeight,behavior:reducedMotion?'auto':'smooth'});
  },[messages,page,reducedMotion]);
  useEffect(()=>{
    const receive=(payload:Uint8Array,p?:RemoteParticipant,_k?:DataPacket_Kind,topic?:string)=>{
      if(topic!=='voice.status'||p?.identity!=='deepseek')return;
      try{const d=JSON.parse(new TextDecoder().decode(payload));if(typeof d.text!=='string')return;if(typeof d.stage==='string'&&d.stage.endsWith('error'))setError(d.text);else if(d.stage==='ready')setHint('正在等待助手回应…');}catch{/* Ignore malformed packets. */}
    };
    session.room.on(RoomEvent.DataReceived,receive);return()=>{session.room.off(RoomEvent.DataReceived,receive);};
  },[session.room]);
  async function hangup(){
    generation.current++;controller.current?.abort();armed.current=false;setEnding(true);
    direct.current?.stop();direct.current=null;setDirectActive(false);directCaptionId.current='';
    try{if(!regression)await session.end();setMockActive(false);setHint('通话已结束，聊天记录保留在本页。');}catch(e){setError(errorText(e));}finally{setPending(false);setEnding(false);}
  }
  async function start(){
    const invalid=validate(configRef.current);if(invalid){setError(invalid);navigate('settings');return;}
    if(!regression&&(!window.isSecureContext||!navigator.mediaDevices?.getUserMedia)){setError('请在 Chrome 中打开 HTTPS 页面，并允许麦克风。');return;}
    setError('');setHint('');setDuration(0);setPending(true);const id=++generation.current;sessionId.current=String(Date.now());armed.current=true;
    const abort=new AbortController();controller.current=abort;const timeout=setTimeout(()=>abort.abort(),35000);
    try{
      if(configRef.current.backend==='ws'&&!regression){
        const c=configRef.current;
        directCaptionId.current='';
        const voice=new DirectVoice({
          state:s=>{if(id===generation.current)setDirectState(s);},
          caption:(role,text,delta)=>{
            if(id!==generation.current)return;
            if(role==='user')directCaptionId.current='';
            const key=delta?(directCaptionId.current||(directCaptionId.current=`${sessionId.current}:assistant:${++directTurn.current}`)):`${sessionId.current}:user:${++directTurn.current}`;
            setMessages(old=>{
              const found=old.findIndex(m=>m.id===key);
              if(found>=0)return old.map((m,i)=>i===found?{...m,text:m.text+text}:m);
              return [...old,{id:key,role,text,time:Date.now()}];
            });
          },
          notice:()=>{if(id===generation.current)setHint('后端发出提示；若无声音，请点击允许播放声音。');},
          error:code=>{if(id===generation.current)setError(errorText(new Error(code)));},
          closed:()=>{if(id===generation.current){setDirectActive(false);setPending(false);setHint('通话已结束。');}}
        });direct.current=voice;
        await voice.start(c);
        if(id===generation.current)setDirectActive(true);else voice.stop();
      }else if(regression){
        const d=await session.internal.tokenSource.fetch({}) as unknown as {testOk?:boolean};
        if(!d.testOk)throw new Error('UI_REGRESSION_FAILED');
        if(id!==generation.current)return;
        setMockActive(true);setMessages(old=>[...old,{id:`test-${id}-user`,role:'user',text:'你好，可以开始聊了吗？',time:Date.now()},{id:`test-${id}-assistant`,role:'assistant',text:'可以，我在听。你可以直接说话，也可以随时打断我。',time:Date.now()}]);
      }else{
        void session.room.startAudio().catch(()=>undefined);
        await session.start({signal:abort.signal,tracks:{microphone:{enabled:true}}});
      }
    }catch(e){if(id===generation.current){direct.current?.stop();setDirectActive(false);armed.current=false;if(!regression)await session.end().catch(()=>undefined);setError(errorText(e));}}
    finally{clearTimeout(timeout);if(id===generation.current){armed.current=false;setPending(false);}}
  }
  const displayState=config.backend==='ws'?directState:agent.state;
  const state=ending?'正在挂断':pending?'正在接通':active?({listening:'聆听中',thinking:'生成回复',speaking:'回应中',initializing:'正在准备',failed:'连接出现问题'}[displayState as 'listening'|'thinking'|'speaking'|'initializing'|'failed']||'通话中'):duration>0?'通话结束':'未开始';
  const elapsed=`${String(Math.floor(duration/60)).padStart(2,'0')}:${String(duration%60).padStart(2,'0')}`;
  return <MotionConfig reducedMotion="user"><div className={`voice-app ${page==='call'?'phone-screen':'settings-screen'}`}>
    <header className="voice-nav"><div className="voice-brand"><span>通话</span></div>
      <motion.button whileTap={{scale:.96}} transition={{type:'spring',bounce:0,duration:.25}} className="nav-action" onClick={()=>navigate(page==='call'?'settings':'call')} aria-label={page==='call'?'打开设置':'返回通话'}><Icon kind={page==='call'?'settings':'back'} /><span>{page==='call'?'设置':'返回通话'}</span></motion.button></header>
    {page==='settings'?<Settings config={config} locked={locked} clearKeys={()=>{onSave({...config,deepseekKey:'',minimaxKey:'',accessKey:'',remember:false});}} cancel={()=>navigate('call')} save={c=>{const persisted=onSave(c);setHint(persisted?'设置已保存。':'设置已保留在内存，浏览器不允许会话存储。');setError('');navigate('call');}} />:
      <motion.main className="call-page" initial={{opacity:0}} animate={{opacity:1}} transition={{duration:.16}}>
        <section className="call-heading"><div className="call-presence"><span role="status">{state}</span>{active&&<span className="call-duration">{elapsed}</span>}</div></section>
        <div className={`call-visual ${active?'active':''} ${pending?'connecting':''} ${displayState==='speaking'?'speaking':''} ${displayState==='thinking'?'thinking':''}`}>
          <motion.div className="voice-circle" animate={{scale:active?1:.98}} transition={{type:'spring',bounce:0,duration:.35}} aria-hidden="true">
            <div className="voice-wave"><i></i><i></i><i></i><i></i><i></i></div>
          </motion.div>
        </div>
        <section className="subtitle-area" aria-label="文字聊天记录">
          <div className="conversation-scroll" role="log" aria-live="polite" aria-relevant="additions text">{messages.length===0?<p className="subtitle-placeholder">字幕</p>:messages.map((m,index)=><motion.article initial={{opacity:0}} animate={{opacity:1}} transition={{duration:.18}} key={m.id} className={`subtitle-line ${m.role} ${index===messages.length-1?'latest':''}`}><span className="subtitle-speaker">{m.role==='user'?'你':'助手'}{m.partial?' · 转写中':''}</span><p>{m.text}</p></motion.article>)}<div ref={scrollEnd} /></div>
        </section>
        {error&&<p className="call-error" role="alert">{error}<button className="text-button" onClick={()=>navigate('settings')}>检查设置</button></p>}
        <div className="call-dock"><div className="phone-action"><motion.button whileTap={{scale:.91}} transition={{type:'spring',bounce:0,duration:.25}} aria-label={ending?'正在挂断':active||pending?'挂断':'开始通话'} className={`call-button ${active||pending?'hangup':''}`} onClick={()=>void(active||pending?hangup():start())} disabled={ending}><Icon kind="phone" /></motion.button><span className="phone-action-label">{ending?'正在挂断…':active||pending?'挂断':'开始通话'}</span></div>
          {hint&&!active&&<span className="dock-note" role="status">{hint}</span>}
          {active&&(config.backend==='ws'||!canPlayAudio)&&!regression&&<button className="text-button" onClick={()=>void(config.backend==='ws'?direct.current?.resumeAudio():session.room.startAudio())?.catch(e=>setError(errorText(e)))}>允许播放声音</button>}
        </div>
        {regression&&<p className="regression-banner">界面回归测试 · 模拟对话，不调用麦克风或外部模型</p>}
      </motion.main>}
    <footer className="voice-footer"><span>基于 LiveKit</span><span>聊天记录仅保留在本页</span></footer>
  </div></MotionConfig>;
}

export default function HomePage(){
  const [config,setConfig]=useState(loadConfig);const configRef=useRef(config),armed=useRef(false);
  function save(c:Config){configRef.current=c;setConfig(c);return persist(c);}
  const tokenSource=useMemo(()=>TokenSource.literal(async()=>{
    if(!armed.current||configRef.current.backend==='ws')return {serverUrl:'ws://127.0.0.1:7880',participantToken:''};
    const c=configRef.current;
    const body={apiKey:c.deepseekKey,persona:c.persona,ttsProvider:c.provider,...(c.provider==='minimax'?{minimaxKey:c.minimaxKey,minimaxRegion:c.region,minimaxModel:c.model,minimaxVoice:c.voice}:{})};
    const r=await fetch(endpoint(c,'/token'),{method:'POST',headers:backendHeaders(c),credentials:'omit',cache:'no-store',redirect:'error',body:JSON.stringify(body),signal:AbortSignal.timeout(28000)}).catch(()=>{throw new Error('local_backend_unavailable');});
    const d=await r.json();if(!r.ok)throw new Error(d.error||'local_backend_unavailable');
    if(regression)return d;
    return {serverUrl:d.server_url || d.serverUrl,participantToken:d.participant_token || d.participantToken};
  }),[]);
  const session=useSession(tokenSource,{agentConnectTimeoutMilliseconds:18000});
  return <AgentSessionProvider session={session}><CallSurface configRef={configRef} armed={armed} config={config} onSave={save} /></AgentSessionProvider>;
}
