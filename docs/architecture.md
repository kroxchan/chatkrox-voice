# 架构与部署边界

```mermaid
flowchart LR
  Browser[Chrome / 妙搭前端] <-->|WebRTC 常开麦与下行音频| RTC[本机 LiveKit Server]
  Browser -->|POST Key & settings| Bridge[127.0.0.1:18787 本机代理]
  RTC <--> Session[LiveKit AgentSession]
  Session --> VAD[Silero 分轮 / 插话检测]
  VAD --> STT[Whisper base 中文识别]
  STT --> LLM[DeepSeek 文本流]
  LLM --> TTS[MiniMax SSE TTS / Mac Tingting]
  TTS --> RTC
  Browser -->|查询 /minimax/voices| Bridge
  Bridge -->|get_voice all| Voices[MiniMax 音色查询]
```

## 保留的上游结构

- React Starter 的 `AgentSessionProvider` 会话包装；媒体渲染由 `RoomAudioRenderer` 完成。
- Python Starter 的 `Agent` / `AgentSession`；`room_io` 处理麦克风输入、助手音频、状态属性。
- LiveKit 的信令、Opus 编解码、WebRTC 双向媒体、参与者与短期 token。
- 本项目不自己实现 SDP/ICE/RTC，也不把一个静态录音播放器叫作双工。

## 增量集成

- 代理精确校验来源与回环 Host。启动时随机 LiveKit 共享凭证，仅 Agent 有权限更新 `lk.agent.state`。
- DeepSeek Key 在前端实际密码框读取，入房前检查 `/models`，开场由真实模型生成。
- 原 Starter 云端 ASR/TTS 被本机 Whisper+Silero / MiniMax 替换。MiniMax Python 插件的可用发行版与现有 SDK 依赖不兼容，因此本项目使用独立、很小的 HTTP SSE TTS 适配器，不降级已运行的 LiveKit。
- MiniMax 请求 `stream=true` 与 `exclude_aggregated_audio=true`，避免最后聚合片段重复播报。Hex MP3 输入 LiveKit 解码器。StreamAdapter 按句合成，打断会取消播报及请求；这不是 WebSocket 原生文本双向流式。
- `get_voice` 查询保留 ID、名称、类别、描述，并去重；无音频下载，也不触发克隆、激活、删除。
- 前端 Key/地区变化清理旧列表；未激活克隆音色可手填。选择声音只影响下一次通话。

## 端口与运行方式

- 7880 TCP：本机 LiveKit HTTP/WebSocket 信令。
- 7882 UDP：本机媒体；`lo0`、`enable_loopback_candidate=true`，不开放公网。
- 18787 TCP：本机 Key/配置代理和音色查询。
- 5173 TCP：本地开发前端。

默认允许来源只有 `http://127.0.0.1:5173`；妙搭发布时手动通过 `VOICE_ALLOWED_ORIGIN` 改为自己的 HTTPS 来源。无通配 CORS。前端发布不带原部署应用标识。

## Windows 直接公网模式

`windows_server.py` 监督 LiveKit、Python桥接与Caddy，私有配置生成短期LiveKit协作凭证。接口通过HTTPS代理只开放指定路径；中间件精确校验Origin/Host、公用访问口令与请求预算。公网模式只接受MiniMax，返回配置的公网WSS；不在前端拼接用户任意提供的RTC地址。

每通独立房间/Agent/VAD/TTS/Persona与Key，共享Whisper模型，`max_calls`有界默认1。新连接初始化串行，完成后不阻塞已有通话。没有多租户账户或逐用户配额，不等于可直接大规模公开。

媒体TCP7881和UDP7882直接对客户端可达；HTTPS只能承载接口/信令。此方案不配置穿透，不含TURN/TLS或开机服务。Windows实机/证书/外网音频未验收。见 [Windows指南](windows-public.md)。

## 测试信号不可混用

收到固定本机问候不能证明 LLM 成功。当前开场生成走 DeepSeek，模型错误/TTS 错误在页面分开显示。协议模拟测试只能证明解析、提交与解码；真人 Chrome、有效 Key、真实音色出声和插话必须单独验收。

## 服务文档

- [LiveKit Agent Starter React](https://github.com/livekit-examples/agent-starter-react)
- [LiveKit Agent Starter Python](https://github.com/livekit-examples/agent-starter-python)
- [LiveKit 自部署](https://docs.livekit.io/transport/self-hosting/local/)
- [轮次与插话](https://docs.livekit.io/agents/logic/turns/)
- [DeepSeek API](https://api-docs.deepseek.com/)
- [MiniMax HTTP TTS](https://platform.minimaxi.com/docs/api-reference/speech-t2a-http.md)
- [MiniMax 查询声音](https://platform.minimaxi.com/docs/api-reference/voice-management-get.md)
