# LiveKit Miaoda Voice

## 工程笔记

[docs/engineering-notes.md](docs/engineering-notes.md) 记录了每个技术决策的依据：被否掉的方案、实测数字、以及踩过的坑（首句重复、打断失效、标记污染分句等）。

## 后端启动模式（livekit / ws / both）

默认 **livekit**；**ws** 只启动 PCM WebSocket 链路，不安装/导入 LiveKit SDK、Silero，不启动 LiveKit Server，首次转写才加载 Whisper；**both** 同时提供两条路线，共享模型和通话容量。详见 [模式、依赖、限制与迁移](docs/backend-modes.md)。

- WS + MiniMax：backend 目录执行 `uv sync --frozen --python 3.12`，启动 `python src/local_miaoda_bridge.py --mode ws`。
- LiveKit：安装加 `--extra livekit`，Mac 启动 `bash start.command livekit`。
- both：安装加 `--extra livekit`，Mac 启动 `bash start.command both`。
- 需要 WS 在线内置音色时，安装额外加 `--extra edge`。MiniMax 失败默认不静默换音色。
- Windows：`setup-windows.ps1 -Mode ws -DownloadTools` 不下载 LiveKit；`start-windows.cmd --mode ws` 不启动 RTC 进程，且不要求 RTC 域名/媒体 IP。其他选择 `--mode livekit` / `--mode both`。

从此前同时挂载 WS 的版本更新时，必须明确选 ws 或 both，否则默认只提供 /token。前端协议兼容，无需妙搭重写页面。

中文通话式语音助手：**浏览器常开麦 → LiveKit → Silero VAD / Whisper → DeepSeek → MiniMax TTS 或 Mac 音色 → 浏览器播放**。支持助手说话时插话截停，支持 MiniMax 系统、克隆和文生音色查询与选择。

> 这是基于开源 LiveKit 的实验性集成项目，不是 LiveKit、DeepSeek、MiniMax 或妙搭官方产品。支持 **原 Mac 本机模式**和新增 **Windows x64 直接公网部署适配**；Windows 实机与公网音频尚待验收。妙搭只托管前端，不承载 Python/WebRTC 服务器。Windows 方案需要真实公网 IP 和媒体端口，不配置 Cloudflare 穿透。

## Windows 公网版

按 [Windows 安装、配置与公网验收说明](docs/windows-public.md) 使用 `backend/setup-windows.ps1` 与 `backend/start-windows.cmd`。设置页新增“后端连接”，选择远程后端、填写你自己的 HTTPS API 地址与访问口令，再填模型/TTS Key。没有固定公共服务器或内置账户，未填自己的后端时仍使用原本机模式。

小范围试点鉴权、限并发与独立房间已实现；不是生产级多租户服务。先确认单通话双向音频和插话，再开放更多并发。

## 直连 WebSocket 后端

新增 [PCM WebSocket 连接模式](docs/direct-websocket.md)：使用者填写自己的 HTTPS/WSS 地址与访问口令，首帧发送角色和AI Key，16k PCM上行、24k PCM下行与增量字幕；可选后端内置音色（MiniMax Key留空）或MiniMax。原LiveKit模式不变。要求可信TLS与后端允许前端Origin；浏览器不能绕过证书。没有硬编码访问口令或私有后端域名。模拟协议测试不代表真人通话已验收。

## 致谢与来源

感谢 **LiveKit 团队及所有开源贡献者**，他们提供的媒体传输、AgentSession、轮次/打断处理和 React 会话组件，让本项目无需重造 RTC 系统。

- [LiveKit React Agent Starter](https://github.com/livekit-examples/agent-starter-react)：参考基线 `a9b1d2a6e47a3c1caf179b27da40bbffc4ef83bb`。`frontend/src/components/AgentSessionProvider.tsx` 来自该 Starter 的会话包装模式，复用 `SessionProvider`、`RoomAudioRenderer`、`useSession`、`useAgent` 与 TokenSource。
- [LiveKit Python Agent Starter](https://github.com/livekit-examples/agent-starter-python)：参考基线 `381ac11180bb18e0837d65bd50c4868a5bb84f87`。本项目沿用 Agent/AgentSession 架构，改为本机 RTC 服务与用户自填模型/TTS Key；没有保留 Starter 默认的 LiveKit Inference 托管依赖。
- [LiveKit Server](https://github.com/livekit/livekit)、[LiveKit Agents](https://github.com/livekit/agents)、[LiveKit React Components](https://github.com/livekit/components-js)
- [Faster Whisper](https://github.com/SYSTRAN/faster-whisper)、[Silero VAD](https://github.com/snakers4/silero-vad)

上游 MIT 版权及许可原文保留在 `licenses/`。新增集成代码以 MIT 发布；第三方依赖、模型和在线服务各自遵循其许可/条款。这里不是官方仓库的完整 fork，未将上游整个演示界面或模型权重搬进来。

## 功能

- 浏览器一次接通、麦克风保持开启，不需按住说话。
- VAD 分轮、助手播放期间允许插话并截停旧播报。
- DeepSeek OpenAI 兼容 API，真实模型生成开场问候。
- MiniMax HTTP SSE 音频流，按句接入 LiveKit TTS StreamAdapter；保留 Mac Tingting 音色可手动切回，不静默回退。
- MiniMax `/v1/get_voice` 查询全部可用音色，前端分组、筛选、下拉选择和手填 voice_id。
- 黑白灰极简通话主页：纯色背景、细线圆形动效、下方滚动字幕、底部单个开始/挂断按钮；没有渐变、发光、装饰球、彩色强调、卡片或聊天气泡，挂断后字幕仍保留在当前页。动效仅表示会话状态，不是实时音量仪表。
- 界面参考 [apple-design](https://github.com/emilkowalski/skills) 的响应、克制、系统字体与可访问性原则；按压使用无回弹 spring，尊重减少动画/透明度和高对比度偏好。不是 Apple 官方界面或产品。
- 独立 `#settings` 设置页：本机/远程后端、访问口令、角色设定（Persona）、Key、TTS、账户地区、声音查询/筛选/选择、记忆开关；切页不销毁 LiveKit 会话。
- Persona 在开始通话时送给所选后端，作为该次 LiveKit `Agent.instructions` 的角色部分；开场跟随角色。最多 4000 字，留空使用默认中文助手，通话中锁定，下次重拨生效。设定存入本标签页的 sessionStorage 并发送给 DeepSeek，不进后端配置文件或日志。保留语音输出与安全边界，不能单凭人设获得工具、知识库或执行权限。
- 用 LiveKit `useTranscriptions` 按 segment 更新实时文字，不把诊断提示冒充聊天记录；连接/模型/TTS 错误独立显示。
- Key 从实际输入框读取，支持粘贴/自动填充；只有点击开始/查询时才向所选接口发送，不提前空请求。

**双工边界**：WebRTC 支持同时收发，应用允许常开麦和 barge-in。但识别 → 文本 LLM → TTS 仍是分轮流水线，不是原生双音频流模型；Whisper base CPU 识别有延迟，VAD 也可能误切分或误打断。

## 快速开始（Mac）

需要 Node.js 22.12+、Python 3.12、uv、LiveKit Server；Chrome 使用真实麦克风，建议戴耳机。

### 1. 安装 LiveKit Server

参考 [LiveKit 本机自部署文档](https://docs.livekit.io/transport/self-hosting/local/)。如果使用 Homebrew：

```bash
brew install livekit
livekit-server --version
```

部署时使用的 LiveKit Server 是 1.13.11。仓库不包含服务器二进制；也可自行下载/构建并用 `LIVEKIT_SERVER_BIN` 指定绝对路径。安装及下载依赖由使用者自行执行。

### 2. 安装后端、下载识别模型

```bash
cd backend
uv sync --frozen --python 3.12 --extra livekit
.venv/bin/python src/download_model.py
bash start.command
```

模型从 `Systran/faster-whisper-base` 下载到 `backend/whisper-base/`，不进 Git。启动脚本检查端口，随机生成当次 LiveKit 协作凭证，仅监听 `127.0.0.1`。不需要注册 LiveKit Cloud。

### 3. 启动前端（另一个终端）

```bash
cd frontend
npm ci
npm run dev
```

在 **运行后端的同一台 Mac 的 Chrome** 打开 `http://127.0.0.1:5173`。请使用这个主机名，不要改成 `localhost`，因为本机接口严格校验 Origin。

点击右上角“设置”，可先填写“角色设定”：描述身份、语气、回答习惯，留空为默认中文助手；设定保存后从下一通电话生效。再填 DeepSeek API Key。声音选择 MiniMax 时填 MiniMax Key、账户地区、模型；点击“查询可用声音”后选自己的克隆声音，点“保存并返回通话”。主页面只保留开始/挂断按钮与文字记录，点击“开始通话”并允许麦克风。未激活的快速克隆音色可能尚未出现在查询结果里，可先手填克隆时返回的 voice_id。

模型默认 `deepseek-flash`，TTS 默认 `speech-2.8-turbo`。这些是本次集成实际使用的配置，模型可用性受供应商及账号影响。DeepSeek 可通过 `DEEPSEEK_MODEL` 调整；若使用不兼容思考参数的模型，应同步修改 `backend/src/agent.py`。

## 发布到你自己的妙搭应用

此仓库未包含原测试应用 ID、发布 URL、账号资料或企业内部接口。需你自己的妙搭账号及前端部署入口。

1. 在妙搭创建/导入前端应用，将 `frontend/` 作为前端项目；自行创建 `spark.json`，可从 `docs/spark.example.json` 复制后填写自己的 app.id。
2. 构建产物分为 `dist/output/`（页面/routes）与 `dist/output_resource/`（JS/CSS）；构建链路可注入 `MIAODA_CLIENT_BASE_PATH` 和 `MIAODA_RESOURCE_CDN_PREFIX`。
3. 本机后端要把 Origin 设置成你的发布页的**来源**（协议 + 域名 + 可选端口，不包含路径）。

```bash
cd backend
VOICE_ALLOWED_ORIGIN=https://your-published-host.example bash start.command
```

4. **本机模式**：在同一台 Mac 的 Chrome 打开已发布页面，必要时允许本地网络访问和麦克风。Token/音色查询直连 `127.0.0.1:18787`，媒体连接 `ws://127.0.0.1:7880`、UDP 7882，没有公网入口。
5. **远程模式**：Windows 部署完成后，在设置选择远程后端、填写自己的 HTTPS API 地址与访问口令；后端返回配置的公网 WSS。按 [Windows 文档](docs/windows-public.md) 配置与验收。

仅发布前端不会自动成为公共可聊服务：还需要可用后端和网络入口。这份前端由本项目维护，不要求妙搭 AI 重新生成另一套代码。

## 网络部署与移动端排障

[`docs/deployment-cn.md`](docs/deployment-cn.md) 区分 LiveKit 媒体连通性和 WS 连通性，说明可信证书、完整 Origin 校验、采样率与移动端播放排障。网络入口由管理员按服务商规则配置；仓库不承诺免费、固定延迟或任何网络都可达，也不自动配置隧道。

`backend/src/voice_ws.py` 提供 16 kHz 上行、24 kHz 下行的 PCM WebSocket；支持常开麦、增量字幕和打断回收，仍是 VAD/Whisper/文本 LLM/TTS 分轮流水线。MiniMax 失败默认报错而不换音色。

## 零构建单文件前端

[`frontend/standalone/index.html`](frontend/standalone/index.html) 是一份不依赖 Vite / npm 的单页前端，
与 `docs/direct-websocket.md` 的协议一致：16 kHz PCM 上行、24 kHz 下行、角色设定、音色查询、语音引擎切换，
直接把文件丢进静态目录或反向代理即可对外。访问口令在页面里填写，源码中不含任何密钥或域名。
Key 保存在浏览器 `localStorage`（明文，个人设备适用），设置面板提供一键清除。

## 安全与费用

- DeepSeek/MiniMax Key 不写入后端文件、Git、日志或网页构建。默认仅页面内存和该次会话持有。
- 可主动勾选设置中的“本标签页记住 Key”，使用未加密 sessionStorage 保存 DeepSeek/MiniMax Key 和后端访问口令，最多两小时；不建议公用电脑使用。默认仅内存，设置页保存返回及挂断重拨不清空，刷新后需重填；非敏感音色/地区配置留在标签页会话。
- 麦克风原始音频由所选后端的 Whisper 识别；识别文本和对话发送至 DeepSeek，助手回复文本发送至所选地区 MiniMax 合成。Key 发往所选后端及对应供应商；只使用你信任的后端。
- 公网模式要求 HTTPS/WSS、至少 32 位访问口令、精确 Origin/Host 和有界并发；共享口令不是生产级账户鉴权，仍需受控试点、日志审计和网络加固。本机模式不要直接暴露。
- DeepSeek/MiniMax API 用量按你账户计费；模型/音色查询是否收费以供应商当前规则为准，不承诺免费。
- 克隆音色请仅使用本人或已明确授权的声音，不用于冒充、欺诈。

## 验证

```bash
cd frontend
npm run build
# 隔离前端回归：只用占位 Key，不开真实麦克风、不调用外部模型
VOICE_INPUT_REGRESSION=1 npm run dev

cd ../backend
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -v
# 可选：需本地 Whisper 模型、LiveKit 二进制和 Mac Tingting，使用模型替身
.venv/bin/python src/mac_pipeline_smoke.py
```

输入回归占位值：DeepSeek `sk-placeholder-input-test-not-a-real-key`，MiniMax `minimax-placeholder-input-not-real`。到设置页填测试 Key、查询模拟音色并选 `test-clone-voice`，保存后点击开始，主界面显示明确的模拟对话标记并可挂断；`/__input_regression/result` 仅返回布尔结果和模拟 voice_id。此模式 **只在显式开发开关启用**，生产构建不包含模拟行为；模拟按钮验证不等于真实语音通话验收。

现场原版本已由使用者确认通话可用，后续声音查询也确认可用；仓库导出进行了类型/构建及协议单测。自动测试使用合成中文和模型替身，不能代表每个使用者的真实 Key、麦克风、网络、克隆音色与插话体验均已验收。

## 项目结构

```text
frontend/             React/Vite 前端、输入和音色选择
backend/src/          LiveKit 本机桥接、Whisper、DeepSeek、MiniMax
backend/start.command 回环服务器与桥接启动
backend/tests/        无真实 Key 的协议测试
scripts/              发布前敏感信息扫描
licenses/             上游许可证原文
docs/                 架构、妙搭配置模板
```

## 已知限制

Mac 本机模式已验证；Windows 公网版提供原生启动适配，但实机安装、证书申请和外网媒体尚待验收。单通话最长一小时，Mac 默认运行八小时，Windows 监督程序运行至关闭终端。CPU/VAD性能与供应商限流会影响体验；未提供 TURN/TLS、开机服务、生产运维、逐用户计费/配额或原生语音双流模型。
