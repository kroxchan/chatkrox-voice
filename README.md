# chatkrox Basic

> **状态：已定格（Basic 版）**
>
> 本仓库是浏览器 + Android 手机（WebView）的完整可运行版本，功能已冻结，不再新增。
> 设备接入、健康管家和多端生态会在新仓库继续。这里的代码和 APK 继续可用。

对着浏览器说话就能聊天的实时语音助手。浏览器常开麦克风，说完话一秒左右就能听到回复，可以随时插话打断，会记住你是谁、聊过什么，也能联网查实时信息。

```
麦克风 16 kHz PCM
   │  WSS
   ▼
VAD 判停 ──► SenseVoice 识别 ──► DeepSeek 对话 ──► MiniMax 流式合成
                                       │                    │
                                  记忆 / 检索          24 kHz PCM 回流
                                       ▼                    ▼
                                  SQLite + JSON          浏览器播放
```

不是 LiveKit、DeepSeek、MiniMax 或妙搭的官方产品，是一套自己用的实现。

---

## 它现在能做什么

**说话就能聊，几乎不用等**
说完到听见大约 **1.0–1.5 秒**。第一句边合成边播，后面的句子并行准备。第二句起不用等整段回答生成完。

**随时打断**
助手说话时你开口，它会立刻闭嘴，且**不会把剩下的念完**——被打断的那轮音频带轮次号，晚到的直接丢弃，也不会写进对话历史污染上下文。

**记得住人**
聊几句之后它会自动提炼："名字、偏好、习惯、职业、家人宠物、人际关系、长期计划"。下次换个设备打开，只要还是同一个账号，它照样认识你。记忆可以在一页里逐条查看、修改、删除。

**记得住说过的话**
"我昨天说的那个菜是什么来着"——这类一次性的事不会进长期记忆，但会存进对话记录，模型会用 `search_history` 自己去翻。

**会查网**
"今天天气"、"这手机多少钱"、"谁赢了"——它会先搜索再回答，不凭记忆编。

**不把噪音当话**
自适应噪声门按环境自动调阈值；识别出的纯语气词（嗯嗯、啊啊）直接丢弃，不进模型。

---

## 三步用起来

### 一、直接用

打开部署好的页面 → 设置页填激活码 → 回通话页点「开始通话」。

激活码会配好访问口令、音色和模型，Key 由服务端托管，**不会下发到你的设备**。

### 二、自己部署

需要一台能跑 Python 的机器，一个能被访问的域名（或隧道）。

```bash
git clone https://github.com/kroxchan/chatkrox-voice.git
cd chatkrox-voice/backend

uv sync --python 3.12            # 依赖
uv sync --python 3.12            # 或 pip install -r requirements.txt

# --- 识别模型（228 MB，ONNX，不需要 torch）---
export SENSEVOICE_ONNX_DIR=/path/to/sensevoice-onnx
# 从 hf-mirror 下载：/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17
# model.int8.onnx + tokens.txt 放进该目录
```

服务端配置（`deploy/preset.json`，不要提交进仓库）：

```json
{
  "deepseekKey": "sk-...",
  "minimaxKey": "sk-...",
  "voice": "你的音色 ID",
  "model": "speech-2.8-turbo",
  "engine": "minimax"
}
```

启动：

```bash
export VOICE_PUBLIC_MODE=1
export VOICE_ACCESS_KEY=$(python -c "import secrets;print(secrets.token_hex(24))")
export VOICE_PRESET_FILE=/path/to/preset.json
export VOICE_CODES_FILE=/path/to/activation_codes.txt
export ASR_BACKEND=sensevoice
python src/local_miaoda_bridge.py --mode ws
```

前端是 `frontend/standalone/index.html` 一个文件，扔进任何静态服务器即可，不需要构建。

### 三、装到手机

```bash
# 已构建好的安装包在 Releases 里
https://github.com/kroxchan/chatkrox-voice/releases
```

或者自己打：`C:\android-build\chatkrox-app` 用 `gradle assembleRelease`。壳是 WebView，逻辑全在服务端，所以**改前端不用重新发版**。

---

## 关键数字

同一台机器、同一条链路实测：

| 阶段 | 耗时 |
|---|---|
| 语音识别（2.4 s 音频） | 130–250 ms |
| LLM 首字（`deepseek-chat`） | 334 ms |
| TTS 首块（语速 1.25） | 408 ms |
| **说完 → 听见** | **1.0–1.5 s** |
| 触发联网搜索时 | 2.3–2.6 s |

识别准确率对比（同段合成语音）：

| 模型 | 中文 CER | 内存 |
|---|---|---|
| faster-whisper base | ~17% | 400 MB |
| faster-whisper small | ~24%（**更差**） | 850 MB |
| **SenseVoice-Small ONNX** | **~3%** | 600 MB |

选型依据、被否掉的方案、踩过的坑都写在 [`docs/engineering-notes.md`](docs/engineering-notes.md)。

---

## 配置项

| 变量 | 默认 | 说明 |
|---|---|---|
| `VOICE_PUBLIC_MODE` | `0` | `1` 时要求访问口令 |
| `VOICE_ACCESS_KEY` | 自动生成 | 前端连后端用的 48 位口令 |
| `VOICE_API_HOST` | `127.0.0.1:18787` | 对外 Host（含端口，逐字匹配） |
| `VOICE_EXTRA_HOSTS` | 空 | 额外允许的 Host，逗号分隔 |
| `VOICE_ALLOWED_ORIGINS` | 空 | 允许的浏览器 Origin，逗号分隔 |
| `ASR_BACKEND` | `whisper` | `sensevoice` 或 `whisper` |
| `SENSEVOICE_ONNX_DIR` | 空 | ONNX 模型目录 |
| `VOICE_ACTIVATION_CODE` | 空 | 单个激活码（多码用下面的文件） |
| `VOICE_CODES_FILE` | — | 每行一个激活码 |
| `VOICE_PRESET_FILE` | — | 服务端 Key 与音色预设 |
| `DEEPSEEK_MODEL` | `deepseek-chat` | 对话模型 |
| `DEEPSEEK_TOOL_MODEL` | `deepseek-chat` | 搜索后回答用的模型 |
| `TTS_SPEED` | `1.25` | MiniMax 语速，0.5–2.0 |
| `VOICE_DAILY_TURNS` | `200` | 正式账号每日轮次 |
| `VOICE_TRIAL_TURNS` | `30` | 体验账号每日轮次 |

---

## 接口

| 方法 | 路径 | 用途 |
|---|---|---|
| `GET` | `/voice` | WebSocket 语音通道（首帧 `access` 认证） |
| `POST` | `/activate` | 激活码换账号 ID |
| `GET` | `/memory?account=` | 读该账号的记忆 |
| `POST` | `/memory` | 改 / 删 / 清空记忆 |
| `GET` | `/account?account=` | 身份、今日用量、记忆条数 |
| `POST` | `/minimax/voices` | 查询可用音色 |
| `GET` | `/health` | 健康检查 |

除 `/voice`（首帧认证）和 `/activate`（激活码即凭证）外，其余要求 `Authorization: Bearer <access key>`。

WebSocket 协议见 [`docs/direct-websocket.md`](docs/direct-websocket.md)：上行 16 kHz s16le PCM，下行 24 kHz，事件为 `ready` / `state` / `final` / `assistant_delta` / `error`。

---

## 目录结构

```
backend/src/
  voice_ws.py            WebSocket 语音主链路：VAD、分句、TTS 调度、打断、记忆注入
  accounts.py            账号、记忆、对话记录、每日用量
  local_miaoda_bridge.py HTTP 路由与启动
  bridge_security.py     Host/Origin 白名单、口令校验、请求预算
  minimax_tts.py         LiveKit 路线用的 MiniMax 适配器（保留作参考实现）
  persona.py             角色设定规范化
frontend/standalone/     零构建单页前端（App 形态：通话 / 人设 / 设置）
deploy/                  启动脚本、反代配置、看门狗（本机部署用，不进仓库的部分较多）
docs/                    工程笔记、协议说明、部署记录
```

---

## 已知限制

- **需要联网**：LLM 和 TTS 都是云 API，离线只能做语音转文字
- **搜索质量依赖 Bing**：百度返回反爬页，DDG 不通，Bing 是唯一可用的源，精确数字（气温、股价）常常抓不到
- **判停 0.95 秒**：停顿超过这个长度会被切成两段。调小容易截断思考停顿，调大显得迟钝
- **`deepseek-flash` 比 `deepseek-chat` 慢 4 倍**：名字有误导性，默认已用后者
- **记忆按账号隔离**，不是按人：多人共用一个激活码会共享同一份记忆
- **iOS 添加到主屏幕**后图标更新需要删掉重新添加

---

## 许可

代码遵循仓库内的 LICENSE。标志（`frontend/standalone/assets/logo.svg` 及其衍生 PNG）采用 **CC0 1.0**，随便用，不用署名——详见 [`LOGO.md`](frontend/standalone/assets/LOGO.md)。

---

## 致谢

识别用 [FunASR 的 SenseVoice](https://github.com/modelscope/FunASR)，ONNX 推理用 [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx)，模型来自 [csukuangfj 的镜像仓库](https://huggingface.co/csukuangfj)。

项目早期基于 LiveKit 的 WebRTC 路线，后因 CGNAT 环境下 ICE 无法建立而改为自建 WSS + PCM，LiveKit 相关代码保留但不再是主链路。
