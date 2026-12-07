# Windows 公网后端（原生 Windows x64）

这份版本提供 Windows 启动适配和公网模式，不等于你的电脑已经部署成功。未在 Windows 实机执行安装或真人通话验收；已做 Python 单测、前端构建和接口安全回归。现有 Mac 本机模式仍保留。

## 模式选择

下文默认 LiveKit 路线。新增 **ws / livekit / both**，详见 [模式迁移](backend-modes.md)。只用 WS 时安装不加 livekit extra，配置不要求 rtc_host/public_ipv4，启动器只启动 Python/Caddy、不检查或占用 RTC 端口；仍需真实可达的 HTTPS/WSS 入口。WS + MiniMax 使用 `uv sync --frozen --python 3.12`；内置在线音色加 `--extra edge`。初始化 `setup-windows.ps1 -Mode ws -DownloadTools`，启动 `start-windows.cmd --mode ws`。前端选“直连 WebSocket”并填写 `/voice` WSS 地址。

## 前提

- Windows 10/11 x64，建议 4 核、8GB 内存起做单通话测试；并发能力要以 Whisper 实测为准。
- 自己的、真正公网可达的 IPv4，以及两个域名，例如 `voice-api.example.com` 和 `voice-rtc.example.com`。
- 域名应解析到你的源站公网 IP，不是 Cloudflare 边缘 IP。仅有 Cloudflare 域名或 cloudflared 并不满足媒体条件。本方案不配置/启动内网穿透。
- 你或网络管理员负责确认 TCP 80/443、媒体 TCP 7881、UDP 7882 的公网可达性。不自动修改 Windows 防火墙、路由器或现有端口规则。
- MiniMax Key 必须可用。Windows 公网模式不支持 Mac Tingting，也不会静默回退。

LiveKit 官方要求：信令域名使用可信 CA 的 TLS 证书，ICE/UDP 与 ICE/TCP 是独立媒体端口。参考 [部署说明](https://docs.livekit.io/transport/self-hosting/deployment/) 和 [端口说明](https://docs.livekit.io/transport/self-hosting/ports-firewall/)。

## 1. 拉取与安装

在 Windows 安装 Git、uv 和 Python 3.12。服务器只运行后端，不必安装 Node 或本地前端。

```powershell
git clone https://github.com/kroxchan/livekit-miaoda-voice.git
cd livekit-miaoda-voice\backend
uv sync --frozen --python 3.12 --extra livekit
.\setup-windows.ps1 -DownloadTools
```

`setup-windows.ps1` 只下载官方固定版本的 LiveKit Server 1.13.11、Caddy 2.11.9 并对照官方 SHA256 校验；下载 Whisper base 模型，创建私有配置。不要随意全局关闭脚本执行策略；若被系统策略拦截，请在允许执行脚本的终端或由管理员处理。

若不使用下载脚本，可自行从官方发行页下载 Windows x64 包，把 `livekit-server.exe` 和 `caddy.exe` 放到 `backend/tools/`，然后运行：

```powershell
.venv\Scripts\python.exe src\download_model.py
.venv\Scripts\python.exe src\windows_server.py --init
```

## 2. 编辑私有配置

首次初始化会生成 `backend/windows.private.json`（已被 Git 忽略，不要上传或分享）。修改以下字段：

- `api_host`：API 域名，不包含协议、端口、路径。
- `rtc_host`：LiveKit 信令域名，不能与 API 域名相同。
- `public_ipv4`：你这台电脑的源站公网 IPv4，不要填域名解析到的 Cloudflare IP。
- `allowed_origin`：妙搭发布页的来源，只写协议与域名，不带 `/app/...` 路径。
- `access_key`：初始化随机生成的后端访问口令。保留它，交给获准测试的人；泄露后更换并重启。它不是模型/TTS Key。
- `max_calls`：默认 1，可设 1–16。这是保护上限，不是硬件性能承诺；先单通话验收后再提高。
- `call_seconds`：每通最多秒数，默认 3600，可设 60–3600。

不用将任何 DeepSeek/MiniMax Key 写入此文件。使用者仍在妙搭设置页自填自己的 Key。不要用敏感业务资料做首次公网测试。

## 3. 启动

双击 `backend/start-windows.cmd`，或运行：

```powershell
.\start-windows.cmd
```

启动器运行三个子进程：LiveKit、Python 语音 Agent、Caddy HTTPS 反向代理。保持该窗口开启，Ctrl+C 停止本启动器创建的子进程。没有安装开机服务，睡眠/关机后不能聊天；不要将它当生产高可用方案。

Caddy 为两个域名申请可信 HTTPS 证书。前提是域名与 80/443 的访问条件满足；证书失败不是“启动成功”。已有程序占用端口时启动器会退出，不停止你的其他软件。

桥接接口仅监听回环 18787，通过 Caddy 暴露 `/token`、`/minimax/voices`、`/health`。LiveKit 信令监听 7880；网络管理员应限制该明文端口的公网访问，只让 HTTPS 代理访问。不要把 Caddy 管理端口、文件目录或私有配置开放出去。

## 4. 在妙搭选择远程后端

任何测试者在自己的 Chrome 打开同一个妙搭应用：

1. 设置 → 后端连接 → 远程 Windows / 公网后端。
2. 填 `https://你的API域名` 和私有配置中的 `access_key`。
3. 点击“检查后端连接”。成功仅证明 HTTPS、鉴权和配置接口；还不代表 WebRTC 音频可达。
4. 填自己的 DeepSeek/MiniMax Key、查询音色、选 Persona，保存。
5. 点击开始通话，允许麦克风，听到开场后回答，再测试插话与挂断。

后端固定在响应中返回你的公网 WSS，客户端不能任意指定另一个 RTC 服务器。访问口令放在 Authorization 请求头，不放 URL。默认 Key 和口令仅在内存；主动勾选“记住 Key”才写入本标签页未加密会话存储，最多两小时。

## 5. 公网验收与已知边界

- 用手机移动网络或另一台外网电脑测试，不要只在服务器本机测。
- HTTPS 接口正常但 Agent 无法加入：检查 LiveKit 进程与域名/证书。
- Agent 加入但听不到/识别不到：检查源站 IP、媒体端口和网络回程。某些公司网络只允许 TLS 443，需要额外 TURN/TLS。当前启动器没有内置 TURN/TLS，不承诺这类网络可用；单 IP 的 HTTPS 与 TURN/TLS 443 还需要独立 IP/四层代理或专门设计。
- 共享访问口令仅用于小范围受控试点，不是用户账户、逐用户配额、计费或完整防滥用系统。接口每分钟全局最多 60 次请求，包括鉴权失败请求。
- 每通独立随机房间、Agent、Persona、TTS Key 和 VAD流；模型权重共享。创建连接串行防抖，已有通话不阻止后续连接，只受 `max_calls` 上限影响。
- 未加入的会话最多等待 30 秒后释放；单通话达到时间上限关闭。会话生成、房间和媒体行为仍沿用 LiveKit。
- 客户端 Key 经你的服务器传给供应商；后台只输出错误类型，不故意打印 Key/Persona。供应商 SDK 日志与整机权限仍须审计，不作完整安全保证。

## 6. 测试状态

Python 安全/协议/Persona 单测与前端构建通过。测试不使用真实用户 Key。Windows 二进制实际启动、TLS申请、外网双向音频、并发和持续运行必须在目标 Windows 上完成；不能把单测通过当作公网部署已完成。
