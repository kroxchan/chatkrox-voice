# 后端启动模式与迁移

## 三种模式

| 模式 | 启用路由 | 启动/加载 |
|---|---|---|
| livekit（默认） | /token、/health、/minimax/voices | LiveKit SDK、Silero、Whisper；启动器启动 LiveKit Server |
| ws | /voice、/health、/minimax/voices | 不导入 LiveKit/Silero、不启动 LiveKit Server；首次音频转写才加载 Whisper |
| both | 两套路由 | 共用一份 Whisper 模型和 CPU 执行队列、全局通话容量；媒体协议彼此独立 |

`VOICE_TRANSPORT` 是传输选择；`VOICE_PUBLIC_MODE` 是鉴权/暴露配置，两者不混用。默认 livekit 保持原启动路线；原来依赖无参数挂载 `/voice` 的部署需要明确选择 ws 或 both。

## 依赖安装（Python 3.12）

以下命令在 backend 目录执行，使用提交的 uv.lock。LiveKit SDK 版本保持不变。

- WS + MiniMax：`uv sync --frozen --python 3.12`
- WS + 在线内置音色：`uv sync --frozen --python 3.12 --extra edge`
- LiveKit：`uv sync --frozen --python 3.12 --extra livekit`
- both + 内置音色：`uv sync --frozen --python 3.12 --extra livekit --extra edge`

WS 基础安装不安装 LiveKit/Silero 依赖。可选 edge-tts 不等于离线 TTS；Windows SAPI 才是本机合成，且需安装声音。

然后运行 `python src/download_model.py`（使用当前虚拟环境中的 Python）。模型权重不进入 Git。

## 启动

Mac：

- `bash start.command livekit`
- `bash start.command ws`
- `bash start.command both`

通用 Python（需要自行管理反向代理与可选 RTC server）：

- `python src/local_miaoda_bridge.py --mode ws`
- 或设置 `VOICE_TRANSPORT=ws` 后运行入口。

CLI 参数优先于环境变量。Python 入口只运行桥接，不自行启动 LiveKit 二进制；Mac/Windows 监督启动器才负责该进程。

Windows：

- `powershell -File setup-windows.ps1 -Mode ws -DownloadTools`：只下载 Caddy，不下载 LiveKit。
- `start-windows.cmd --mode ws`
- 其他选择：`--mode livekit` / `--mode both`。

windows.private.json 的 `transport` 用于不带 CLI 参数时；CLI 覆盖它。WS 私有配置不要求 rtc_host/public_ipv4，生成 Caddy 模板只代理 /voice 与公共 API，不暴露 /token。它仍要求管理员已经提供真实可访问域名、可信 HTTPS 和网络入口；不创建公网 IP 或配置穿透。

## 配置与权限

- `VOICE_ALLOWED_ORIGIN`：默认完整来源，公网主来源必须 HTTPS。
- `VOICE_ALLOWED_ORIGINS`：逗号分隔额外完整来源（协议、域名、端口）；只显式列入的本机 HTTP 来源可放行。
- `VOICE_API_HOST` / `VOICE_EXTRA_HOSTS`：后端 Host 权威值。裸域名允许其任意入口端口；含端口则限制到该端口。
- `VOICE_ACCESS_KEY`：公网必须 32–256 字符，不能含空白；HTTP 使用 Bearer，WS 使用首帧 access。
- `VOICE_WS_AUTH_SECONDS`：首帧超时默认 8 秒，范围 0.1–30 秒。
- `VOICE_MAX_CALLS`：默认 1，范围 1–16；both 两路线共享，等待 WS 鉴权的连接也占容量。
- `VOICE_CALL_SECONDS`：默认/最大 3600 秒，最小 60 秒；挂断立即取消网络/合成任务。
- `LOCAL_VOICE_LIMIT`：默认运行 8 小时；0 表示持续至进程关闭。

共享口令不是逐用户身份与计费系统。请求预算覆盖 OPTIONS、HTTP 和 WS Upgrade，每分钟全局 60 次；它不替代反向代理连接限制和公网运维。

## WS 限制与回收

- 认证成功前不接受 PCM；错误/缺失/超时首帧立即以策略错误关闭。不能重复 start 修改本次 Key。
- 单帧 PCM 必须偶数字节、不超过 16000 字节（500 ms）；实际传输建议 64–128 ms。
- 音频平均输入预算按实时 PCM 速率的 1.5 倍，容许最多 2 秒突发；消息上限 120/s，语音轮次上限 30/min。
- 每段最大 25 秒，回复最多 2000 字，单句合成输入最多 200 字；单句解码音频最多 30 秒。
- 最多有限并行句子任务，发送严格有序；打断/断线/关闭回收 sender、合成和 LLM 流/客户端。
- 本机 Whisper 是不可强杀的原生线程：取消后保留 CPU 工作占位直至返回，不再堆积新线程；并发转写可能收到 stt_busy。both 共用该限制。模型加载/首次识别需等待，不冒充零延迟。
- MiniMax Key 验证类型/长度，不截断；Persona 两路线复用统一边界。
- MiniMax 失败默认不换声音。协议可显式传 `allowTtsFallback: true`；现有前端没有这个开关，因此保持关闭。fast 路线可使用 edge/SAPI，失败明确报错。
- 不打印识别文本、角色、Key 或上游原始异常。自动测试不是生产多租户安全审计。

## 验证与上线

完整依赖环境运行 `PYTHONPATH=src python -m unittest discover -s tests -v`。本次在云端分别验证了完整依赖与 WS 基础依赖；没有 extra 的 WS 测试跳过 RTC 专用测试，并检查干净进程没有导入 LiveKit 或 Whisper。

远端当前保留原 Actions 工作流：它只安装基础依赖，因此 RTC 专用测试会跳过。双依赖 CI 的扩展配置已在交付补丁中，但用于本次上传的 token 没有 workflow scope，未修改线上 workflow。不能把原 CI 通过视作 Windows 完整 LiveKit 路线已验收。

更新运行机前备份非公开配置。不要把本地 windows.private.json、模型目录、音频和缓存提交。前端协议字段未改变，不需要妙搭重新生成或发布页面；只是配置后端使用 WS 模式。真实 Windows/TLS/音色仍需由设备使用者验收。
