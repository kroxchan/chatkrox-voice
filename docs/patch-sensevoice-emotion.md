# 补丁：SenseVoice ONNX 语音识别 + MiniMax 情感播报

> 这份文档记录 2026-12-08 在部署环境里验证过的两项改动。仓库当前的 `backend/src/voice_ws.py`
> 已经重构过（`whisper_runtime` 注入、`minimax_common` 拆分、生命周期限制），所以这里给的是
> **按函数落地的片段**，不是整文件替换——直接整文件覆盖会丢掉认证与限流那部分。

## 1. 把 ASR 从 whisper 换成 SenseVoice-Small（ONNX）

动机：`faster-whisper base` 在中文上字错率约 17%，而且模型体积 141 MB 却只能给到这个精度；
SenseVoice-Small 同场景 1.77%，用 sherpa-onnx 的 int8 ONNX 版运行时内存约 600 MB（PyTorch 版要 2.4 GB）。

### 依赖与模型

```bash
pip install sherpa-onnx        # 约 77 MB，不需要 torch
```

```bash
# 228 MB + 308 KB，国内走 hf-mirror
BASE=https://hf-mirror.com/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/main
curl -L -o model.int8.onnx "$BASE/model.int8.onnx"
curl -L -o tokens.txt      "$BASE/tokens.txt"
```

### 新增模块级函数

```python
_sensevoice = None
_sensevoice_lock = asyncio.Lock()


def clean_asr_text(text):
    return re.sub(r'<\|[^|]*\|>', '', text or '').strip()


async def get_sensevoice():
    global _sensevoice
    async with _sensevoice_lock:
        if _sensevoice is None:
            import sherpa_onnx
            model_dir = os.getenv('SENSEVOICE_ONNX_DIR', '')
            model_path = os.path.join(model_dir, 'model.int8.onnx')
            tokens_path = os.path.join(model_dir, 'tokens.txt')
            if not (os.path.isfile(model_path) and os.path.isfile(tokens_path)):
                raise RuntimeError('sensevoice_onnx_model_missing')
            threads = max(2, (os.cpu_count() or 4) - 2)
            _sensevoice = await asyncio.to_thread(
                lambda: sherpa_onnx.OfflineRecognizer.from_sense_voice(
                    model=model_path, tokens=tokens_path,
                    num_threads=threads, use_itn=True, provider='cpu'))
    return _sensevoice


async def warmup():
    """启动时预热，避免第一通电话等模型加载。"""
    if os.getenv('ASR_BACKEND', 'whisper').lower() == 'sensevoice':
        try:
            await get_sensevoice()
            print('/voice asr: sensevoice ready', flush=True)
        except Exception as exc:  # noqa: BLE001
            print('/voice asr warmup failed:', type(exc).__name__, flush=True)
```

### Session 里加一个分发方法

现有的 `handle_segment` 调 `self.runtime.transcribe(pcm)`，改成走 `self._transcribe(pcm)`：

```python
    async def _transcribe(self, pcm):
        if os.getenv('ASR_BACKEND', 'whisper').lower() == 'sensevoice':
            try:
                sv = await get_sensevoice()
                samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.
                def run():
                    stream = sv.create_stream()
                    stream.accept_waveform(SR_IN, samples)
                    sv.decode_stream(stream)
                    return stream.result.text
                return clean_asr_text(await asyncio.to_thread(run))
            except Exception as error:  # noqa: BLE001
                print('/voice sensevoice failed, using whisper:', type(error).__name__, flush=True)
        return await self.runtime.transcribe(pcm)
```

`self.runtime`（whisper）保留为兜底，`ASR_BACKEND=whisper` 时行为与现在完全一致。

### 环境变量

```bash
ASR_BACKEND=sensevoice
SENSEVOICE_ONNX_DIR=D:\livekit-voice\models\sensevoice-onnx
```

`warmup()` 需要在服务启动时调度一次（`asyncio.create_task(warmup())`），否则首次识别要等 3 秒。

### 顺带调 VAD

```python
MIN_SPEECH_S, SILENCE_HANG_S = .3, 1.0    # 原来是 .2 / .38
```

0.38 秒的静音判定会把正常换气当成句子结束，长句被切成两半、上下文丢失。1.0 秒更接近真人停顿。

## 2. MiniMax 情感播报

Minimax `t2a_v2` 的 `voice_setting.emotion` 取值范围是
`happy / sad / angry / fearful / disgusted / surprised / calm / fluent / whisper`，
官方说明是“模型会根据输入文本自动匹配合适的情绪，一般无需手动指定”，且**没有限制音色类型**
（系统音色、复刻音色、文生音色都走同一模型）。实测复刻音色传 emotion 不会报错。

真正让声音不平的是另外两点：

1. prompt 里没有任何情绪要求，DeepSeek 输出的文本本身是平的；
2. 文档里还有三个能力没被使用：**语气词标签**（`(laughs)` `(sighs)` `(emm)` `(breath)` 等 20 种，仅 2.8 系列支持）、
   **停顿标记** `<#0.3#>`、**行内注音**（修正多音字）。

### 三个正则 + 情绪映射

```python
EMOTION_RE = re.compile(r'\[emo:(happy|sad|angry|surprised|calm|fearful)\]\s*')
PAUSE_RE = re.compile(r'<#\d+(?:\.\d+)?#>')
PROSODY_RE = re.compile(r'\((?:laughs|chuckle|coughs|clear-throat|groans|breath|pant|inhale|exhale|gasps|sniffs|sighs|snorts|burps|lip-smacking|humming|hissing|emm|sneezes)\)')

EDGE_EMOTION = {
    'happy': ('+10%', '+2Hz'), 'sad': ('-8%', '-3Hz'), 'angry': ('+12%', '+1Hz'),
    'surprised': ('+6%', '+4Hz'), 'fearful': ('+4%', '+1Hz'), 'calm': ('+0%', '+0Hz'),
}


def take_emotion(sentence):
    match = EMOTION_RE.match(sentence.strip())
    if match:
        return match.group(1), sentence.strip()[match.end():]
    return None, sentence.strip()


def strip_emotion(text):
    """字幕用：情绪标记、停顿标记、语气词全部剥掉。"""
    return PAUSE_RE.sub('', PROSODY_RE.sub('', EMOTION_RE.sub('', text or '')))
```

### prompt

```python
SYSTEM_PROMPT = (
    '你是一个中文语音助手，正在打电话。用口语回答，最多两句，每句不超过二十个字，不要列表、不要 Markdown、不要旁白。'
    '你的回答会被直接朗读，所以可以自然地带上语气：'
    '1) 每句开头加情绪标记，只能是 happy / sad / angry / surprised / calm / fearful 之一，格式严格为 [emo:happy]，只有情绪明显时才加；'
    '2) 句中可插入语气词标签 (laughs) 笑、(sighs) 叹气、(emm) 嗯、(breath) 换气，最多每两句一个，不要滥用；'
    '3) 需要停顿时用 <#0.3#>（单位秒，最大 0.5）。'
    '平时的回答不要堆砌标签，像真人说话那样自然。'
)
```

### TTS 侧

```python
async def tts_minimax(text, key, region, model, voice, emotion=None):
    ...
    'voice_setting': {'voice_id': voice, 'speed': 1, 'vol': 1, 'pitch': 0,
                      **({'emotion': emotion} if emotion else {})},
```

`(laughs)` 这类标签**保留**给 MiniMax（它认识）；`<#0.3#>` 同样保留。

edge-tts 兜底路径不认识这些标记，要剥掉，并映射成 rate/pitch：

```python
async def tts_edge(text, emotion=None):
    import edge_tts
    rate, pitch = EDGE_EMOTION.get(emotion or 'calm', ('+0%', '+0Hz'))
    text = PAUSE_RE.sub('', PROSODY_RE.sub('', text))
    async for chunk in edge_tts.Communicate(text, 'zh-CN-XiaoxiaoNeural', rate=rate, pitch=pitch).stream():
        ...
```

`_synthesize` 里先拆情绪再合成：

```python
    async def _synthesize(self, sentence):
        emotion, sentence = take_emotion(sentence)
        if not sentence.strip():
            return b''
        ...
        tts_minimax(sentence, ..., emotion)
```

## 3. 字幕不要逐 token 剥离

这是踩过的坑：原来在**每个 delta** 上跑 `strip_emotion`。模型输出 `[emo:h` 和 `appy]` 是两个独立块，
正则匹配不到完整标记，结果 `[emo:` 被吃掉、`appy]` 漏到字幕里。

正确做法是**按整句发送**——句子收齐（遇到 `。！？；`）后再剥离一次：

```python
                while buffer:
                    match = re.search(r'[。！？!?；;\n]', buffer)
                    ...
                    sentence, buffer = buffer[:end], buffer[end:]
                    clean = strip_emotion(sentence)
                    if clean:
                        await self.send_event(type='assistant_delta', text=clean)
                    await enqueue(sentence)
```

代价是字幕从"逐字冒出来"变成"一句一句出现"，通话场景反而更自然。

## 4. 前端配套

`frontend/standalone/index.html` 已经同步：

- 新增「TTS 模型」下拉（`speech-2.8-turbo` / `2.8-hd` / `2.6-*` / `02-turbo`），
  只有 2.8 系列支持语气词标签
- 原来的「模型」改名为「DeepSeek 模型」，避免与 TTS 模型混淆
- 字幕侧再做一次 `cleanEmo()` 兜底（流式切块时的保险）
- Key 全部存 `localStorage`，带「清除本机保存的 Key」
- 打断判定：音量阈值 0.055 + 连续 480 ms（原来是 0.025 + 单帧，环境噪音一响就断）

## 验收记录

```
/voice asr: sensevoice ready
/voice stt: 你好，小助手，今天适合出门散步吗？
```

- 同一段 3.6 秒合成语音：whisper-base 识别成「你好小助手今天是和出门散步吗」（"适合"→"是和"，无标点）；
  SenseVoice 输出「你好，小助手，今天适合出门散步吗？」（标点完整）
- 识别耗时：whisper 约 1.2 s → SenseVoice 0.30–0.54 s
- 运行时内存：2468 MB → 612 MB
