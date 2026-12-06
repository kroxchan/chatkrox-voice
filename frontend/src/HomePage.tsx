import { useEffect, useMemo, useRef, useState, type RefObject } from 'react';
import { useAgent, useLocalParticipant, useSession, useSessionContext, useStartAudio } from '@livekit/components-react';
import { ConnectionState, RoomEvent, TokenSource, type DataPacket_Kind, type RemoteParticipant } from 'livekit-client';
import { AgentSessionProvider } from '@/components/AgentSessionProvider';

type Target = { kind: 'local' } | { kind: 'demo' } | { kind: 'endpoint' | 'development'; value: string; agentName: string };
const inputRegression = import.meta.env.DEV && import.meta.env.VOICE_INPUT_REGRESSION;
const localEndpoint = inputRegression ? '/__input_regression/token' : 'http://127.0.0.1:18787/token';
const voiceQueryEndpoint = inputRegression ? '/__input_regression/voices' : 'http://127.0.0.1:18787/minimax/voices';
const voiceKinds = { cloned: '我的克隆声音', generated: '文生声音', system: '系统声音' };
type AvailableVoice = { id: string; name: string; kind: keyof typeof voiceKinds; description: string };
const demoEndpoint = 'https://livekit.com/api/homepage-agent/token'; // official React starter fallback
const keyStorageName = 'livekit-miaoda-voice:deepseek-session';
const keyRememberLifetime = 2 * 60 * 60 * 1000;

function readRememberedKey(): string {
  try {
    const raw = sessionStorage.getItem(keyStorageName);
    if (!raw) return '';
    const saved = JSON.parse(raw);
    if (typeof saved.apiKey === 'string' && /^sk-[A-Za-z0-9_-]{12,120}$/.test(saved.apiKey)
      && typeof saved.expiresAt === 'number' && saved.expiresAt > Date.now()) return saved.apiKey;
    sessionStorage.removeItem(keyStorageName);
  } catch { /* Storage may be unavailable; remain memory-only. */ }
  return '';
}

function storeRememberedKey(apiKey: string, remember: boolean): boolean {
  try {
    if (remember && apiKey.trim()) {
      sessionStorage.setItem(keyStorageName, JSON.stringify({ apiKey: apiKey.trim(), expiresAt: Date.now() + keyRememberLifetime }));
    } else sessionStorage.removeItem(keyStorageName);
    return true;
  } catch { return false; }
}

type KeySettings = {
  keyRef: RefObject<string>;
  inputRef: RefObject<HTMLInputElement | null>;
  value: string;
  remember: boolean;
  warning: string;
  change: (value: string) => void;
  toggleRemember: (remember: boolean) => void;
  clear: () => void;
};

function readKeyInput(settings: Pick<KeySettings, 'inputRef' | 'keyRef'>): string {
  const displayed = settings.inputRef.current?.value ?? settings.keyRef.current;
  return displayed.trim().replace(/^(?:deepseek\s*[:：]\s*)/i, '').replace(/^["“‘']|["”’']$/g, '').trim();
}

type TtsSettings = {
  provider: 'mac' | 'minimax';
  key: string;
  inputRef: RefObject<HTMLInputElement | null>;
  region: 'cn' | 'global';
  model: string;
  voice: string;
};

function readMinimaxKey(settings: TtsSettings): string {
  return (settings.inputRef.current?.value ?? settings.key).trim().replace(/^(?:minimax\s*[:：]\s*|Bearer\s+)/i, '').trim();
}

function readableError(error: unknown) {
  const name = error instanceof Error ? error.name : '';
  if (name === 'NotAllowedError' || name === 'SecurityError') return '无法使用麦克风。请检查浏览器授权，或在外部浏览器打开发布页。';
  if (name === 'NotFoundError') return '没有可用的麦克风。';
  const message = error instanceof Error ? error.message : '';
  if (message.includes('local_backend_unavailable')) return '连不到 Mac 上的语音服务。请先启动本机服务；如果 Chrome 询问本地网络访问，请允许。';
  if (message.includes('local_backend_busy')) return '本机试聊服务正在处理另一通电话，请稍后再试。';
  if (message.includes('invalid_key_format')) return 'DeepSeek Key 格式不正确。';
  const failures: Record<string, string> = {
    minimax_key_missing: '请填写 MiniMax API Key；该 Key 不要求以 sk- 开头。',
    minimax_key_rejected: 'MiniMax Key 鉴权失败，请检查账户地区或 Key。',
    minimax_unavailable: '无法访问 MiniMax 服务，请检查网络或账户地区。',
    minimax_rate_limit: 'MiniMax 触发限流，请稍后查询。',
    minimax_balance: 'MiniMax 账户余额不足。',
    minimax_invalid_response: 'MiniMax 返回的音色列表无法解析。',
    minimax_query_busy: '正在查询音色，请稍后。',
    minimax_parameters_invalid: 'MiniMax 模型或音色设置不正确。',
    deepseek_key_rejected: 'DeepSeek 拒绝此 Key，请检查是否填错或已撤销。',
    deepseek_balance: 'DeepSeek 账户余额不足。',
    deepseek_rate_limit: 'DeepSeek 暂时限流，请稍后重拨。',
    deepseek_unavailable: '本机无法访问 DeepSeek，请检查网络。',
    deepseek_model_unavailable: '此 Key 下没有配置的 DeepSeek 模型，需要调整后端模型配置。',
  };
  for (const [code, text] of Object.entries(failures)) if (message.includes(code)) return text;
  if (message.includes('deepseek_rejected')) return 'DeepSeek 未接受这个 Key，请检查是否已撤销、余额或限流。';
  return '接通失败。请检查麦克风、网络和 LiveKit 凭证接口；也可切换到外部浏览器重试。';
}

const labels: Record<string, string> = {
  disconnected: '等待助手加入', connecting: '正在连接助手', initializing: '助手正在初始化',
  listening: '助手在听', thinking: '助手正在思考', speaking: '助手正在说话，可以直接插话',
  failed: '助手未能加入，请检查 Agent 是否在线', idle: '助手在线',
};

function CallControls({ localKey, armToken, ttsSettings, changeTts }: { localKey?: KeySettings; armToken: (armed: boolean) => void; ttsSettings: TtsSettings; changeTts: (value: Partial<TtsSettings>) => void }) {
  const session = useSessionContext();
  const agent = useAgent();
  const { localParticipant, isMicrophoneEnabled } = useLocalParticipant();
  const { canPlayAudio } = useStartAudio({ room: session.room, props: {} });
  const startAudio = () => session.room.startAudio();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const [heardTrack, setHeardTrack] = useState(false);
  const [stages, setStages] = useState<Array<{ stage: string; text: string }>>([]);
  const [voices, setVoices] = useState<AvailableVoice[]>([]);
  const [voiceLoading, setVoiceLoading] = useState(false);
  const [voiceMessage, setVoiceMessage] = useState('');
  const [voiceSearch, setVoiceSearch] = useState('');
  const querySequence = useRef(0);
  useEffect(() => {
    querySequence.current++;
    setVoices([]); setVoiceMessage(''); setVoiceLoading(false);
  }, [ttsSettings.key, ttsSettings.region]);

  async function loadVoices() {
    const miniKey = readMinimaxKey(ttsSettings);
    if (miniKey.length < 16 || /\s/.test(miniKey)) {
      setVoiceMessage('请先填写完整的 MiniMax Key。'); return;
    }
    changeTts({key:miniKey});
    // Start after the key-update invalidation effect so stale account results cannot reappear.
    await new Promise<void>(resolve => setTimeout(resolve, 0));
    const sequence = ++querySequence.current;
    setVoiceLoading(true); setVoiceMessage(''); setVoices([]);
    try {
      const response = await fetch(voiceQueryEndpoint, {
        method:'POST',headers:{'Content-Type':'application/json'},credentials:'omit',redirect:'error',cache:'no-store',
        body:JSON.stringify({minimaxKey:miniKey,minimaxRegion:ttsSettings.region}),signal:AbortSignal.timeout(20000),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(typeof data.error === 'string' ? data.error : 'minimax_unavailable');
      const result = Array.isArray(data.voices) ? data.voices.filter((v: AvailableVoice) =>
        v && typeof v.id === 'string' && typeof v.name === 'string' && ['cloned','generated','system'].includes(v.kind)) : [];
      if (sequence !== querySequence.current) return;
      setVoices(result);
      setVoiceMessage(result.length ? `查到 ${result.length} 个声音，可在下拉框选择。` : '未查到可用声音；仍可手填克隆时返回的音色 ID。');
    } catch (cause) {
      if (sequence === querySequence.current) setVoiceMessage(readableError(cause instanceof TypeError ? new Error('local_backend_unavailable') : cause));
    } finally { if (sequence === querySequence.current) setVoiceLoading(false); }
  }
  const filteredVoices = voices.filter(v => `${v.name} ${v.id} ${v.description}`.toLowerCase().includes(voiceSearch.toLowerCase()));
  useEffect(() => {
    if (!localKey) return;
    const receive = (payload: Uint8Array, participant?: RemoteParticipant, _kind?: DataPacket_Kind, topic?: string) => {
      if (topic !== 'voice.status' || participant?.identity !== 'deepseek') return;
      try {
        const data = JSON.parse(new TextDecoder().decode(payload));
        if (typeof data.stage === 'string' && typeof data.text === 'string') {
          setStages(old => [...old.slice(-7), { stage: data.stage, text: data.text }]);
        }
      } catch { /* Ignore unrelated/malformed data. */ }
    };
    session.room.on(RoomEvent.DataReceived, receive);
    return () => { session.room.off(RoomEvent.DataReceived, receive); };
  }, [session.room, !!localKey]);
  const agentHasTrack = !!agent.microphoneTrack;
  const connecting = pending || session.connectionState === ConnectionState.Connecting;

  useEffect(() => {
    if (session.isConnected && agentHasTrack) setHeardTrack(true);
  }, [session.isConnected, agentHasTrack]);

  async function join() {
    setError('');
    setHeardTrack(false);
    setStages([]);
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
      setError('当前页面没有开放麦克风能力，请用浏览器打开 HTTPS 发布页。');
      return;
    }
    if (localKey) {
      const entered = readKeyInput(localKey);
      if (!entered) {
        setError('输入框为空，请填写 DeepSeek API Key。');
        return;
      }
      if (!/^sk-[A-Za-z0-9_-]{12,120}$/.test(entered)) {
        setError('已读到输入，但格式不正确。请只填以 sk- 开头的 Key，不要填接口地址。');
        return;
      }
      localKey.change(entered);
      if (ttsSettings.provider === 'minimax') {
        const miniKey = readMinimaxKey(ttsSettings);
        if (miniKey.length < 16 || /\s/.test(miniKey)) {
          setError('请填写完整的 MiniMax API Key，不要填写接口地址。');
          return;
        }
        changeTts({ key: miniKey });
      }
    }
    setPending(true);
    armToken(true);
    try {
      if (inputRegression) {
        await session.internal.tokenSource.fetch({});
        throw new Error('UI_REGRESSION_UNEXPECTED_SUCCESS');
      }
      void session.room.startAudio().catch(() => undefined);
      await session.start({ signal: AbortSignal.timeout(25000), tracks: { microphone: { enabled: true } } });
    } catch (cause) {
      armToken(false);
      await session.end().catch(() => undefined);
      setError(readableError(cause));
    } finally { armToken(false); setPending(false); }
  }

  return <section className="space-y-4 rounded-2xl border bg-card p-6" aria-label="通话控制">
    <p className="text-lg font-semibold" role="status">{connecting ? '正在接通…' : !session.isConnected ? '待接通' : session.connectionState !== ConnectionState.Connected ? '连接恢复中…' : (labels[agent.state] ?? '等待助手')}</p>
    <p className="text-sm text-muted-foreground">
      房间：{session.isConnected ? '已连接' : '未连接'} · 麦克风：{isMicrophoneEnabled ? '已开' : '未开'} · 助手音轨：{agentHasTrack ? '已订阅' : heardTrack ? '此前已订阅' : '未订阅'}
    </p>
    {localKey && <div className="grid gap-3 text-sm">
      <label className="grid gap-1">DeepSeek API Key<input ref={localKey.inputRef} defaultValue={localKey.value} onInput={e => localKey.change(e.currentTarget.value)} onChange={e => localKey.change(e.currentTarget.value)} type="password" autoComplete="off" spellCheck={false} disabled={connecting || session.isConnected} className="rounded-lg border bg-background p-2" /></label>
      <label className="flex items-center gap-2"><input type="checkbox" checked={localKey.remember} onChange={e => localKey.toggleRemember(e.target.checked)} /><span>本标签页记住 Key（刷新保留，最多 2 小时）</span></label>
      <p className="text-muted-foreground">默认只保留在页面内存，挂断重拨或切换模式不清空。勾选后写入本标签页的浏览器会话存储；不加密，勿在公用设备勾选，测试后请清除。</p>
      {localKey.warning && <p role="alert" className="text-red-700">{localKey.warning}</p>}
      <button type="button" onClick={localKey.clear} disabled={connecting || session.isConnected} className="w-fit rounded-lg border px-3 py-2 disabled:opacity-50">清除 Key</button>
    </div>}
    {localKey && <div className="grid gap-3 rounded-lg border p-3 text-sm" aria-label="TTS 声音设置">
      <label className="grid gap-1">助手声音<select value={ttsSettings.provider} disabled={connecting || session.isConnected} onChange={e => changeTts({ provider: e.target.value as 'mac' | 'minimax' })} className="rounded-lg border bg-background p-2"><option value="mac">Mac 本机音色（原方案）</option><option value="minimax">MiniMax 流式 TTS</option></select></label>
      {ttsSettings.provider === 'minimax' && <>
        <label className="grid gap-1">MiniMax API Key<input ref={ttsSettings.inputRef} defaultValue={ttsSettings.key} onInput={e => changeTts({ key: e.currentTarget.value })} type="password" autoComplete="off" spellCheck={false} disabled={connecting || session.isConnected} className="rounded-lg border bg-background p-2" /></label>
        <label className="grid gap-1">MiniMax 账户地区<select value={ttsSettings.region} disabled={connecting || session.isConnected} onChange={e => changeTts({ region: e.target.value as 'cn' | 'global' })} className="rounded-lg border bg-background p-2"><option value="cn">中国平台</option><option value="global">国际平台</option></select></label>
        <label className="grid gap-1">TTS 模型<select value={ttsSettings.model} disabled={connecting || session.isConnected} onChange={e => changeTts({ model: e.target.value })} className="rounded-lg border bg-background p-2"><option>speech-2.8-turbo</option><option>speech-2.8-hd</option><option>speech-2.6-turbo</option><option>speech-2.6-hd</option><option>speech-02-turbo</option></select></label>
        <button type="button" onClick={() => void loadVoices()} disabled={voiceLoading || connecting || session.isConnected} className="w-fit rounded-lg border px-3 py-2 disabled:opacity-50">{voiceLoading ? '正在查询声音…' : '查询可用声音'}</button>
        {voiceMessage && <p role="status" className="text-muted-foreground">{voiceMessage}</p>}
        {voices.length > 0 && <>
          <label className="grid gap-1">筛选声音<input value={voiceSearch} onChange={e => setVoiceSearch(e.target.value)} placeholder="声音名称、ID 或描述" className="rounded-lg border bg-background p-2" /></label>
          <label className="grid gap-1">选择声音<select value={voices.some(v => v.id === ttsSettings.voice) ? ttsSettings.voice : ''} disabled={connecting || session.isConnected} onChange={e => { if (e.target.value) changeTts({voice:e.target.value}); }} className="rounded-lg border bg-background p-2">
            <option value="">请选择，或在下面手填 ID</option>
            {Object.entries(voiceKinds).map(([kind,label]) => <optgroup key={kind} label={label}>
              {voices.filter(v => v.kind === kind && (filteredVoices.some(filtered => filtered.id === v.id) || v.id === ttsSettings.voice)).map(v => <option key={v.id} value={v.id}>{v.name}{v.name !== v.id ? ` · ${v.id}` : ''}</option>)}
            </optgroup>)}
          </select></label>
          {voices.find(v => v.id === ttsSettings.voice)?.description && <p className="text-muted-foreground">{voices.find(v => v.id === ttsSettings.voice)?.description}</p>}
        </>}
        <p className="text-muted-foreground">列表按克隆、文生、系统声音分组。尚未激活的克隆音色可能不在列表中，可手填音色 ID。</p>
        <label className="grid gap-1">音色 ID<input value={ttsSettings.voice} maxLength={200} disabled={connecting || session.isConnected} onChange={e => changeTts({ voice: e.target.value })} className="rounded-lg border bg-background p-2" /></label>
        <p className="text-muted-foreground">MiniMax Key 只保留在当前页面内存，挂断重拨不清空，刷新后需重填。助手回复文本会发送到所选地区的 MiniMax 平台合成语音，按你的账户用量计费；报错不会自动切回旧声音。</p>
        <button type="button" disabled={connecting || session.isConnected} onClick={() => { if (ttsSettings.inputRef.current) ttsSettings.inputRef.current.value = ''; changeTts({key:''}); }} className="w-fit rounded-lg border px-3 py-2">清除 MiniMax Key</button>
      </>}
    </div>}
    {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
    {localKey && <div className="rounded-lg border p-3 text-sm" aria-label="通话链路状态">
      <p className="mb-2 font-semibold">通话链路状态</p>
      {stages.length ? <ul className="space-y-1">{stages.map((entry, index) => <li key={index} className={entry.stage.endsWith('error') ? 'text-red-700' : ''}>{entry.text}</li>)}</ul> : <p className="text-muted-foreground">接通后显示后端检测到的语音、识别文字和模型回复。开场问候也由 DeepSeek 生成，不再播放固定假问候。</p>}
      <p className="mt-2 text-muted-foreground">这些状态与文字仅显示在本页，刷新后清空。语音和识别文本会用于 DeepSeek 对话。</p>
    </div>}
    <div className="flex flex-wrap gap-3">
      {!session.isConnected ? <button type="button" className="rounded-lg bg-primary px-4 py-2 font-medium text-primary-foreground disabled:opacity-50" onClick={join} disabled={connecting}>开始通话</button> : <>
        <button type="button" className="rounded-lg border px-4 py-2" onClick={() => void localParticipant.setMicrophoneEnabled(!isMicrophoneEnabled).catch(e => setError(readableError(e)))}>{isMicrophoneEnabled ? '静音' : '取消静音'}</button>
        <button type="button" className="rounded-lg bg-red-700 px-4 py-2 font-medium text-white" onClick={() => void session.end().catch(e => setError(readableError(e)))}>挂断</button>
        {!canPlayAudio && <button type="button" className="rounded-lg border px-4 py-2" onClick={() => void startAudio().catch(e => setError(readableError(e)))}>允许播放声音</button>}
      </>}
    </div>
  </section>;
}

function Call({ target, keySettings, ttsSettings, changeTts }: { target: Target; keySettings: KeySettings; ttsSettings: TtsSettings; changeTts: (value: Partial<TtsSettings>) => void }) {
  const ttsRef = useRef(ttsSettings);
  ttsRef.current = ttsSettings;
  const keyRef = keySettings.keyRef;
  const inputRef = keySettings.inputRef;
  const tokenArmed = useRef(false);
  const tokenSource = useMemo(() => {
    if (target.kind === 'local') return TokenSource.custom(async () => {
      if (!tokenArmed.current) throw new Error('token_request_not_user_started');
      const apiKey = readKeyInput({ keyRef, inputRef });
      if (!apiKey) throw new Error('invalid_key_format');
      const voice = ttsRef.current;
      const ttsBody = voice.provider === 'minimax' ? {
        ttsProvider: 'minimax', minimaxKey: readMinimaxKey(voice),
        minimaxRegion: voice.region, minimaxModel: voice.model, minimaxVoice: voice.voice.trim(),
      } : { ttsProvider: 'mac' };
      const res = await fetch(localEndpoint, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        credentials: 'omit', cache: 'no-store', redirect: 'error',
        body: JSON.stringify({ apiKey, ...ttsBody }), signal: AbortSignal.timeout(18000),
      }).catch(() => { throw new Error('local_backend_unavailable'); });
      if (!res.ok) {
        const detail = await res.json().catch(() => ({}));
        const code = typeof detail.error === 'string' ? detail.error : '';
        throw new Error(code.startsWith('deepseek_') || code.startsWith('minimax_') || code === 'invalid_key_format' ? code : res.status === 429 ? 'local_backend_busy' : 'local_backend_unavailable');
      }
      return await res.json();
    });
    if (target.kind === 'demo') return TokenSource.endpoint(demoEndpoint);
    return target.kind === 'development' ? TokenSource.developmentTokenServer(target.value) : TokenSource.endpoint(target.value);
  }, [target, keyRef, inputRef]);
  const agentName = 'agentName' in target ? target.agentName : undefined;
  const session = useSession(tokenSource, { agentName, agentConnectTimeoutMilliseconds: 18000 });
  return <AgentSessionProvider session={session}><CallControls localKey={target.kind === 'local' ? keySettings : undefined} armToken={armed => { tokenArmed.current = armed; }} ttsSettings={ttsSettings} changeTts={changeTts} /></AgentSessionProvider>;
}

export default function HomePage() {
  const minimaxInputRef = useRef<HTMLInputElement>(null);
  const [ttsSettings, setTtsSettings] = useState<TtsSettings>({ provider: 'mac', key: '', inputRef: minimaxInputRef,
    region: 'cn', model: 'speech-2.8-turbo', voice: 'Chinese (Mandarin)_Lyrical_Voice' });
  const changeTts = (next: Partial<TtsSettings>) => {
    if (next.key !== undefined && minimaxInputRef.current && minimaxInputRef.current.value !== next.key) minimaxInputRef.current.value = next.key;
    setTtsSettings(old => ({...old, ...next}));
  };
  const [keyValue, setKeyValue] = useState(readRememberedKey);
  const [remember, setRemember] = useState(() => !!keyValue);
  const [storageWarning, setStorageWarning] = useState('');
  const keyRef = useRef(keyValue);
  const inputRef = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (!remember) return;
    const timer = setInterval(() => {
      if (!readRememberedKey()) {
        setRemember(false);
        setStorageWarning('会话记忆已到期；当前页面仍保留输入，刷新后需要重填。');
      }
    }, 30000);
    return () => clearInterval(timer);
  }, [remember]);
  const keySettings: KeySettings = {
    keyRef, inputRef, value: keyValue, remember, warning: storageWarning,
    change: next => {
      keyRef.current = next;
      if (inputRef.current && inputRef.current.value !== next) inputRef.current.value = next;
      setKeyValue(next);
      if (!storeRememberedKey(next, remember)) setStorageWarning('浏览器不允许会话存储，刷新后需要重填；本页重拨仍保留。');
      else setStorageWarning('');
    },
    toggleRemember: enabled => {
      const entered = readKeyInput({ keyRef, inputRef });
      keyRef.current = entered;
      setKeyValue(entered);
      const ok = storeRememberedKey(entered, enabled);
      setRemember(enabled && ok);
      setStorageWarning(ok ? '' : '浏览器不允许会话存储，无法记住 Key。');
    },
    clear: () => {
      keyRef.current = '';
      if (inputRef.current) inputRef.current.value = '';
      setKeyValue('');
      setRemember(false);
      const ok = storeRememberedKey('', false);
      setStorageWarning(ok ? '' : '未能清除浏览器会话存储，请关闭本标签页并清除站点数据。');
    },
  };
  const [target, setTarget] = useState<Target>({ kind: 'local' });
  const [kind, setKind] = useState<'endpoint' | 'development'>('endpoint');
  const [value, setValue] = useState('');
  const [name, setName] = useState('my-agent');
  const [error, setError] = useState('');
  return <main className="mx-auto grid min-h-[80svh] w-full max-w-2xl content-center gap-5 px-5 py-10">
    <header>
      <p className="mb-2 text-sm font-semibold tracking-wide text-muted-foreground">LIVEKIT · 语音通话</p>
      <h1 className="text-3xl font-bold">实时语音联调</h1>
      <p className="mt-3 text-sm leading-6 text-muted-foreground">点一次接通。助手说话时麦克风保持开启，不用按住说话。测试时请戴耳机。</p>
    </header>
    <p className="rounded-lg border px-4 py-3 text-sm" role="status">{target.kind === 'demo' ? '当前：LiveKit 官方公共演示（尚未使用你的 LLM / TTS）。点击接通后，语音将发送给 LiveKit 演示服务，请只说测试语句。' : '当前：自有 LiveKit Agent。仅从配置的服务获取短期通话凭证。'}</p>
    <div className="flex flex-wrap gap-2" aria-label="通话模式">
      <button type="button" className="rounded-lg border px-3 py-2" onClick={() => setTarget({ kind: 'local' })}>DeepSeek 本机通话</button>
      {target.kind !== 'demo' && <button type="button" className="rounded-lg border px-3 py-2" onClick={() => setTarget({ kind: 'demo' })}>返回官方演示</button>}
    </div>
    {target.kind === 'local' && <p className="text-sm text-muted-foreground">请用运行语音后端的 Mac 打开。Key 仅用于本机后端的 DeepSeek 通话；浏览器记忆由下面的开关选择。</p>}
    <Call key={JSON.stringify(target)} target={target} keySettings={keySettings} ttsSettings={ttsSettings} changeTts={changeTts} />
    <details className="rounded-2xl border p-5">
      <summary className="cursor-pointer font-medium">连接自己的 LiveKit Agent</summary>
      <form className="mt-4 grid gap-3 text-sm" onSubmit={e => {
        e.preventDefault();
        const input = value.trim();
        setError('');
        if (kind === 'endpoint') {
          try {
            const url = new URL(input);
            if (url.protocol !== 'https:' || url.username || url.password || url.hash) throw new Error();
          } catch { setError('请输入不含账号、密码或锚点的 HTTPS Token 接口。'); return; }
        } else if (!/^[A-Za-z0-9_-]+$/.test(input)) {
          setError('请输入 LiveKit Cloud 的开发 Token Server ID，不要填 API Key 或 Secret。'); return;
        }
        setTarget({ kind, value: input, agentName: name.trim() });
      }}>
        <label className="grid gap-1">凭证来源<select value={kind} onChange={e => { setKind(e.target.value === 'development' ? 'development' : 'endpoint'); setValue(''); }} className="rounded-lg border bg-background p-2"><option value="endpoint">自有 HTTPS Token 接口</option><option value="development">LiveKit Cloud 开发 Token Server</option></select></label>
        <label className="grid gap-1">{kind === 'endpoint' ? 'Token 接口地址' : '开发 Token Server ID'}<input required value={value} onChange={e => setValue(e.target.value)} className="rounded-lg border bg-background p-2" /></label>
        <label className="grid gap-1">Agent 名称（自动分派时留空）<input value={name} onChange={e => setName(e.target.value)} className="rounded-lg border bg-background p-2" /></label>
        <p className="text-muted-foreground">切换配置会结束当前通话。此处仅填 LiveKit 凭证接口，DeepSeek Key 请在本机通话区填写。</p>
        {error && <p role="alert" className="text-red-700">{error}</p>}
        <div className="flex flex-wrap gap-2"><button className="rounded-lg border px-3 py-2">应用配置</button><button type="button" className="rounded-lg border px-3 py-2" onClick={() => setTarget({ kind: 'demo' })}>恢复官方演示</button></div>
      </form>
    </details>
  </main>;
}
