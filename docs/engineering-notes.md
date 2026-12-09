# 语音链路工程笔记

这份文档记录构建过程中每个决策的**依据**，不只是结论。包括被否掉的方案、实测数字、以及踩过的坑——尤其是那些"看起来能用、实际会把用户体验毁掉"的坑。

适用对象：想把这套东西部署到自己环境、或者准备改其中某一段的人。

---

## 0. 一句话概括现状

```
浏览器麦克风 → 16 kHz PCM → WSS → VAD 判停 → SenseVoice 识别
    → DeepSeek 生成 → 分句 → MiniMax 流式合成 → 24 kHz PCM → 播放
```

首声延迟约 **1.0–1.5 秒**（说完到听见），单句 2–4 句连续播报，支持打断。

---

## 1. 为什么放弃 LiveKit，改用 WSS + 裸 PCM

**背景**：最初按 LiveKit 官方链路（WebRTC SFU + Agents）搭建。

**失败现象**：ICE 连接建立不了，18 对候选全部 `failed`，`responsesReceived: 0`。

**根因**：服务器在 CGNAT 后面（樱花 frp 隧道），没有可直接连通的 UDP 端口。WebRTC 需要双向 UDP 打洞，隧道只给了 TCP。

**当时的选项**：

| 方案 | 代价 |
|---|---|
| 买公网 IP 或 VPS | 每月成本 |
| 用 TURN 中继（自建 coturn） | 需要额外公网端口，同样没有 |
| 换 Cloudflare Calls | 延迟 +235 ms，且要改架构 |
| **自建 WSS + PCM** | 自己写 VAD、分句、TTS 调度 |

选了最后一个。理由是：语音数据本来就不需要 WebRTC 的那套能力（不需要多方、不需要带宽自适应、不需要 UDP 低延迟），而 WSS 在 frp 隧道上稳定可用。

**代价**：原来 LiveKit 提供的 VAD、turn detection、打断、音频缓冲全部要自己实现。这部分工作量占了整个项目的大半。

**保留的东西**：`minimax_tts.py`（LiveKit 版 TTS 适配器）留着没删，因为它已经实现了 SSE 流式音频，可以作为 WS 路线的参考实现。

---

## 2. ASR：从 whisper-base 换成 SenseVoice-Small

### 起点

`faster-whisper base`，int8 量化，CPU。

**问题**：中文准确率差。同一段合成语音：

```
原句：你好小助手，今天适合出门散步吗
识别：你好小助手今天是和出门散步吗     ← "适合"→"是和"，无标点
```

字错率约 17%（对短句尤为明显）。

### 候选对比（实测 + 公开数据）

| 模型 | 文件 | 运行内存 | 中文 CER | 流式 |
|---|---|---|---|---|
| faster-whisper base | 138 MB | ~400 MB | ~17% | 否 |
| faster-whisper small | 461 MB | ~850 MB | **~24%（更差）** | 否 |
| **SenseVoice-Small ONNX int8** | **228 MB** | **~600 MB** | **~3%** | 否 |
| Paraformer-zh-streaming | 220 MB | ~1.5 GB | ~5–6% | 是 |
| streaming zipformer-14M | 24 MB | ~150 MB | ~10% | 是 |

**反直觉发现**：whisper small 的中文比 base 更差。参数变多不等于中文变好，这条线不能靠"升级尺寸"解决。

### 为什么选 SenseVoice

- 准确率 3%，且**自带标点**（下游的情感标记、逗号切分、字幕排版全依赖标点）
- 用 ONNX Runtime 而不是 PyTorch：内存从 2.4 GB（PyTorch 版）降到 600 MB，加载从 30 秒降到 3 秒
- 推理是并行的，不是自回归，3.6 秒音频约 250 ms

### 为什么不用流式模型

这是被反复讨论过的问题。结论：**流式解决的不是你以为的那个问题**。

```
说话 → [VAD 判停 0.95 s] → [识别 0.25 s] → [LLM]
        ↑ 与流式无关            ↑ 只有这里能省
```

流式能把那 0.25 秒藏到说话期间，净收益约 200 ms。代价：

1. 准确率掉 2–7 个百分点
2. 内存从 600 MB 涨到 1.5 GB（Paraformer-streaming）
3. **流式模型不输出标点**，要再挂一个 CT-Transformer（290 MB + 50 ms），否则情感标记和逗号切分全部失效

花 200 ms 换来更差的识别，不划算。

**没做的事**：投机识别（说话过程中每 1.2 秒对累积音频跑一次 SenseVoice，判停时只补最后一段）。理论上能省 200–300 ms 且准确率不变，但会增加说话时的 CPU 占用（约 20% 一个核）。留作后续。

---

## 3. TTS：首声从这里省出来

### 3.1 `stream=False` 是最大的浪费

最初 `tts_minimax` 用 `stream: False`，等完整 MP3 返回再解码：

```
等待整句合成 1249 ms → 解码 → 一次性发送
```

改成流式后：

```
首块 527 ms → 边收边发
```

省掉 722 ms。

### 3.2 MP3 流式解码是个死路

MiniMax 流式的每个 SSE 分片是**任意字节切片**，不是完整 MP3 帧。PyAV 的 `decoder.decode(packet)` 直接抛 `InvalidDataError`，因为分片开头还带 ID3 标签。

试过：跳过 ID3 → 用 `decoder.parse()` 缓冲残帧 → 仍然不稳定。

**正解**：请求 `format: 'pcm'`。分片直接就是裸 PCM，一行代码都不用解码：

```python
'audio_setting': {..., 'format': 'pcm'}
...
yield bytes.fromhex(hex_audio)     # 完事
```

### 3.3 `status=2` 事件会把整句重播一遍

这个坑藏得最深。MiniMax 的流式事件里：

```
event 1: status=1  audio=15572 B  (0.32s)
event 2: status=1  audio=30650 B  (0.64s)
event 5: status=2  audio=46254 B  (0.96s)  ← 完整音频又发了一遍
```

`status=2` 那次的字节数**完全等于前面所有 `status=1` 的总和**。把所有事件都 yield 给前端，等于同一段音频播两次——用户听到的就是"第一句念两遍"。

修复：

```python
if data.get('status') == 2:
    continue    # the finished clip, byte-identical to what we already sent
```

验证：修之前 1.86 s 音频（0.93 s 内容），修之后 0.93 s。

### 3.4 aiohttp 的行长度限制

PCM 分片能到 284 KB，hex 编码后 568 KB，**超过 aiohttp `readline()` 的 512 KB 上限**，直接抛 `LineTooLong`。

改成手动按 `\n` 切 buffer：

```python
pending = b''
async for block in resp.content.iter_any():
    pending += block
    while b'\n' in pending:
        raw_line, pending = pending.split(b'\n', 1)
```

### 3.5 语速 1.25 倍

实测同一句话：

| 语速 | 音频时长 | 首块到达 |
|---|---|---|
| 1.00 | 4.37 s | 798 ms |
| **1.25** | **3.47 s** | **408 ms** |
| 1.40 | 3.36 s | 406 ms |

**意外收益**：语速提高让 MiniMax 更早返回第一块，首声又快了 390 ms。1.4 的边际收益很小，1.25 更自然。

---

## 4. LLM：`deepseek-chat` 比 `deepseek-flash` 快 4 倍

原本以为"flash"是快版本，实测打脸：

| 模型 | 首字延迟 |
|---|---|
| deepseek-flash | 1287 ms |
| deepseek-flash（带 system + 历史） | 1217 ms |
| **deepseek-chat** | **334 ms** |

带不带历史几乎没差别，说明不是 prompt 长度问题，是模型端的排队/调度差异。已把默认值改成 `deepseek-chat`。

---

## 5. 打断与取消：必须用 generation，不能用布尔标志

这是三个 bug 的演进史，每个都真实发生过。

### 5.1 第一版：只 cancel worker

```python
session.aborted = True
session.worker.cancel()
```

问题：queue 里已经创建的合成任务继续跑，晚到的音频仍会发出去。

### 5.2 第二版：加 generation 但取错了时机

```python
item = await queue.get()
kind, payload = item
generation = self.generation    # ← 出队那一刻的值
```

打断时 `generation` 已经 +1，旧 item 出队时读到的是**新值**，比较下来"相等"，照常发送。

实测：中断后仍发出 **802954 字节（33 秒音频）**。

### 5.3 第三版（当前）：生成时刻就写进 item

```python
await queue.put(('stream', sentence, turn_generation))
...
kind, payload, generation = item
if generation != self.generation:
    if kind == 'buffered' and not payload.done():
        payload.cancel()
    continue
```

同时 `_emit` 也接收 generation 参数，不再看共享的 `self.aborted`——因为 `handle_segment` 开头会 `self.aborted = False`，新一段进来就把旧轮次的判断重置了。

实测：中断后发出 **0 字节**。

### 5.4 打断的回复不进 history

```python
if self.generation == turn_generation and spoken:
    self.history.append(...)     # 只有完整说完才记录
```

否则半截回答会污染上下文，下一轮 LLM 以为"我刚才说过这些"。

---

## 6. 噪声：三层各管一段，谁也不能包打天下

### 层次划分

| 层 | 能判断 | 判断不了 |
|---|---|---|
| 音频噪声门 | 音量太低、不像说话 | 音量够大但内容是噪音 |
| 文本过滤 | 纯语气词、纯标点 | 语法通顺但无意义 |
| 模型（prompt） | 语义是否接得上上下文 | 音频里到底有没有人说话 |

### 音频层：自适应噪声门

```python
gate = max(0.012, 噪声底 × 2.4)
```

关键设计：**只在你没说话时更新噪声底**。说话期间冻结，否则自己的声音会把门限顶上去，把自己截断。

实测：安静房间 gate=0.0144，普通嘈杂 gate=0.0650，都不误触发。

### 文本层：只拦"不可能是人话"的

**最初写得太激进，被否掉了**：

| 被删的规则 | 为什么删 |
|---|---|
| 单字重复 ≥3 次 | `哈哈哈哈` 是真笑，`对对对对` 是真同意 |
| ASR 幻觉词表（谢谢观看/字幕由AI生成） | 在念屏幕内容时这就是真实输入 |

现在只拦：纯语气词（嗯/啊/哦/额/呃 + 6 字以内）、纯标点、单字符、与上一句完全相同。

**边界**：`紫色长方形那个东西是什么` 这种句子语法完整，后端判断不了是不是噪音，必须放行交给模型。

### 模型层：不给准话术

prompt 里写的是：

> 如果整句确实听不出在说什么（只有零碎词、语法不通、或者和上文完全接不上，像是环境噪音被误识别出来的），不要硬答也不要编，**用你自己的说话方式自然地再问一次**。

不写具体某句话，因为不同 persona 该有不同反应：温和的说"啊？你刚说啥"，正式的説"抱歉没接收到，能重复一下吗"。

---

## 7. 分句与切分：标记长度会骗人

### 首句用逗号提前切

第一句在逗号处就能切出来，不必等句号，首声快 300–500 ms。但必须防两种切坏：

```python
FIRST_MIN_CHARS = 4      # 前面至少 4 个可见字，避免 "嗯，" 被切
FIRST_MAX_CHARS = 42     # 超长无标点兜底
```

- 句末标点：立即切（但至少 2 字）
- 逗号：要 4 个**可见**字，且逗号后不能是数字（`1,000` / `3,5` 不许切）

### `[emo:]` 标记算进了字数

`[emo:happy]哟，` 这串的逗号在**第 12 位**，看起来够长，于是把"哟，"两个字切成了独立一句。修法：

```python
visible = strip_emotion(buffer[:match.end()])
if len(visible) < FIRST_MIN_CHARS:
    continue
```

按剥离标记后的可见字数判断。这和 `status=2` 叠加起来，就是用户听到的"第一句念两遍"。

---

## 8. 网络与部署

| 方案 | 延迟 | 端口 | 证书 | 结论 |
|---|---|---|---|---|
| Cloudflare Tunnel | ~235 ms | 443（干净） | 自动 | 慢，作备用 |
| 樱花 frp TCP | ~65 ms | 高位端口 | 自签/LE | 主用 |
| 樱花 frp HTTP | — | 80/443 | — | 需备案，走不通 |

**没有备案就只能用高位端口**。为了让 `voice.chatkrox.top:34173` 也能免警告访问，签了通配符证书 `*.chatkrox.top`（DNS-01 用根域 TXT，不受 CNAME 影响）。

Caddy 那边踩过两个坑：

1. **把 `:8088` 和 `hostname:8088` 写在同一个 site block 里** → `SEC_E_ILLEGAL_MESSAGE`。必须拆开。
2. **`auto_https off` 会让 internal 证书签不出来** → 用 `auto_https disable_redirects`。

Host/Origin 校验必须**逐字匹配**（含端口）。`chatkrox.top:34173` 和 `chatkrox.top:443` 是两个不同的 host，不能只看 hostname。

---

## 9. 踩坑清单

| 症状 | 根因 | 修法 |
|---|---|---|
| ICE 全失败 | CGNAT 无 UDP | 换 WSS + PCM |
| 识别出空字符串 | 前端 48 kHz 未重采样到 16 kHz | 前端 resample |
| `frpc` 报 "volume altered" | 腾讯电脑管家驱动级拦截 | 关实时防护 |
| 樱花 frpc 报 unknown shorthand `-f` | 必须用樱花自己的 frpc 构建 | 换客户端 |
| Caddy TLS 握手失败 | bare `:port` 与 `host:port` 混写 | 拆 block |
| `lego` DNS-01 超时 | 国内 1.1.1.1 不通 | 换 223.5.5.5 |
| 设置面板排版错位 | textarea 被 flex 压缩到 26px | `flex: none` + min-height |
| 字幕出现 `calm]` `appy]` | 逐 token 剥离标记，跨块切断 | 按整句发送 |
| 语音里念出 `[emm]` `[calm]` | 模型不用 `[emo:x]` 格式，自己发明方括号 | 兼容三种写法 + 方括号兜底 |
| 首句念两遍 | `status=2` 重复事件 + 标记污染切分 | 跳过 status=2；按可见字数切分 |
| 打断后继续念完 | 队列 item 不带 generation | item 携带轮次号 |
| PowerShell 改中文源码变乱码 | 命令行中文编码转换 | 一律写 UTF-8 脚本文件执行 |

---

## 10. 性能基线（同一台机器实测）

| 阶段 | 耗时 |
|---|---|
| 建立 WSS（首次） | 300–500 ms |
| SenseVoice 模型加载（服务启动时预热） | 3 s |
| ASR 识别（2.4 s 音频） | 130–250 ms |
| LLM 首字（deepseek-chat） | 334 ms |
| TTS 首块（语速 1.25） | 408 ms |
| **说完 → 听见（普通对话）** | **1.0–1.5 s** |
| 说完 → 听见（触发搜索） | 2.3–2.6 s |

---

## 11. 明确没做的事

| 方案 | 为什么不做 |
|---|---|
| APK 内置后端 | LLM 和 TTS 是云 API，省不掉；本地只省 ASR 的 250 ms，但 APK 从 55 KB 涨到 250 MB |
| 流式 ASR | 省 200 ms，代价是准确率 −2~7 点、内存 +900 MB、还要挂标点模型 |
| 判停降到 0.2 s | 会把"我今天想说……那个……"切成两半，反而更糟 |
| 流式 TTS 全量 | 多句并行会交错，只让第一句走流式，其余保持"并行合成 + 保序发送" |
| 克隆声音失败自动降级 | 违背"克隆声音不能静默替换"的产品要求，应直接报错 |
| `test_voice_ws.py` 真实测试 | 旧套件测的是已废弃的架构，目前顶层 `SkipTest`，需要重写 |

---

## 12. 还能往哪走

按收益排序：

1. **投机识别**（复用 SenseVoice，准确率不变，省 200–300 ms）
2. **WS 入口限流**（现在只做了鉴权，没做连接数/请求频率上限）
3. **MiniMax 失败直接报错**，不降级 Edge/SAPI
4. **结构化数据源**：天气接 wttr.in / 和风天气，比 Bing 抓网页靠谱得多
5. **测试重写**：把 `test_voice_ws.py` 换成针对当前实现的真实用例

---

*本文档随实现演进更新。所有数字都是本机实测，换机器或换网络会有差异，但相对关系基本稳定。*
