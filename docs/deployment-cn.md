# 国内网络落地实录：Cloudflare Tunnel / 樱花 frp / WSS 语音链路

> 本文记录把本项目部署到一台家用宽带 Windows 机器、并让国内手机能正常通话的完整过程。
> 所有密钥、隧道 ID、节点域名一律用占位符表示（`{{...}}`）。

## 0. 先说结论：WebRTC 为什么在国内难

本项目原本的媒体路径是 WebRTC（LiveKit SFU）。它要求 **客户端能直连到 SFU 的 UDP 端口**（默认 7882），或者有一个公网可达的 TURN。

国内家庭宽带 + 移动网络的真实情况：

- 出口几乎都在运营商 CGNAT（`100.64.0.0/10`）后面，家宽拿不到固定公网 IPv4；
- Cloudflare 隧道**只承载 HTTP/HTTPS/WebSocket，不转发 UDP**；
- 即使服务端 `use_external_ip` 主动向外打洞，对端在对称 NAT 下同样打不穿。

实测服务端 ICE 日志，18 组候选对全部失败：

```
"state": "failed", "requestsSent": 8, "responsesReceived": 0
```

结论：**不要把"国内能用"寄托在 NAT 穿透上**。要么有公网端口映射，要么有国内中转节点，要么换掉传输层。

## 1. 三条路线

| 路线 | 延迟 | 成本 | 代价 |
|---|---|---|---|
| Cloudflare Tunnel | 200–250 ms | 0 | 不需要公网 IP，但国际绕行，语音卡 |
| 樱花 frp TCP 隧道 + 自建 TLS | 40–65 ms | 0 | 需要国内节点中转，需要自签或 DNS-01 证书 |
| WSS 音频直连（不用 WebRTC） | 与隧道相同 | 0 | 退化成回合制，没有原生双工打断 |

可以叠着用：WSS 链路保证"任何网络都能通"，隧道决定"有多快"。

## 2. 路线 A：Cloudflare Tunnel 单域名部署

只用一个域名，靠 path 分流，避免 `voice-api.` / `voice-rtc.` 多子域。

```yaml
# config.yml
tunnel: {{TUNNEL_ID}}
credentials-file: /path/to/{{TUNNEL_ID}}.json

ingress:
  - hostname: {{DOMAIN}}
    path: ^/rtc                      # LiveKit 信令
    service: http://127.0.0.1:7880
  - hostname: {{DOMAIN}}
    path: ^/(token|health|minimax)   # 语音桥接 API
    service: http://127.0.0.1:18787
  - hostname: {{DOMAIN}}
    path: ^/voice($|\?)              # WSS 语音链路
    service: http://127.0.0.1:18787
  - hostname: {{DOMAIN}}
    service: http://127.0.0.1:8089   # 静态前端
  - service: http_status:404
```

```bash
cloudflared tunnel create {{TUNNEL_NAME}}
cloudflared tunnel route dns {{TUNNEL_NAME}} {{DOMAIN}}
cloudflared --config config.yml --protocol http2 --edge-ip-version 4 tunnel run {{TUNNEL_NAME}}
```

国内经验：

- `--protocol quic` 经常连不上，用 `--protocol http2`；
- 首次请求可能 20–30 秒才返回（边缘新建连接），不是服务挂了；
- 边缘节点通常被路由到 `lax`（洛杉矶），RTT 200 ms 左右，这是隧道方案的天花板。

## 3. 路线 B：WSS 语音直连（`backend/src/voice_ws.py`）

把音频改走同一条隧道的 WebSocket + 裸 PCM，彻底绕开 WebRTC 与 NAT。

```
浏览器麦克风 → 16 kHz mono PCM → wss://<host>/voice → 能量 VAD → Whisper → DeepSeek 流式
            ← 24 kHz mono PCM ← MiniMax TTS（无 Key 时回退内置音色）←
```

协议：

| 方向 | 内容 |
|---|---|
| 文本帧 | `{"type":"start","access":"{{ACCESS_KEY}}","deepseekKey":"sk-...","minimaxKey":"","region":"cn","model":"speech-2.8-turbo","voice":"...","persona":"","ttsEngine":"fast"}` |
| 上行 | 二进制帧，16 kHz 单声道 Int16LE PCM（建议 64–128 ms 一帧） |
| 下行文本 | `ready` / `state`(listening\|thinking\|speaking) / `final{text}` / `assistant_delta{text}` / `notice` / `error{code,detail}` |
| 下行二进制 | 24 kHz 单声道 Int16LE PCM，400 ms 一片 |
| 打断 | `{"type":"interrupt"}` |

实现要点：

- **VAD 用能量阈值**即可（本项目 `VPAD_THRESHOLD`、`SILENCE_HANG_S`），不必上 Silero：手机麦克风电平和桌面差很多，阈值取 0.008 左右；
- **句子级并行合成**：LLM 流式出的每个句子单独起一个 TTS 任务，由一个 sender 按顺序发送，首句出声时间从"整段合成完"降到"首句合成完"；
- **TTS 三级兜底**：MiniMax（用户自带 Key）→ edge-tts → Windows SAPI（完全离线）。任何一级失败都不该让用户听到沉默；
- 打断时取消 sender 与所有未完成的 TTS 任务。

## 4. 路线 C：樱花 frp TCP 隧道 + 自建 TLS

樱花（SakuraFrp）国内节点实测 RTT 40–65 ms。有两点必须先搞清楚：

### 4.1 HTTP 建站隧道要备案，TCP 隧道不要

面板原文：*"使用该节点建站时，需要到 用户信息→验证备案 页面完成验证才能创建 HTTP(S) 隧道"*。

没有 ICP 备案的域名只能用 **TCP 隧道**，拿到的是 `节点域名:远程端口` 的裸 TCP。浏览器又必须走 HTTPS（麦克风的前置条件），所以中间要自己加一层 TLS。

### 4.2 必须用樱花分发的 frpc

标准 frp 客户端连不上，认证会被拒：

```
[E] invalid configuration in upstream client, make sure token and user was set correctly
Error: unknown shorthand flag: 'f' in -f
```

启动参数是樱花私有的：

```bash
frpc -f {{ACCESS_TOKEN}}:{{TUNNEL_ID}}
```

版本号必须带 `sakura`（`frpc -V` 查看，0.51.0-sakura-14 以上）。官方下载入口在面板「软件下载」，`client.natfrp.com` 已经废弃。

### 4.3 本机 TLS 终止（Caddy）

```caddyfile
{
	admin off
	auto_https disable_redirects
}

{{DOMAIN}}:8088 {
	tls /path/{{DOMAIN}}.crt /path/{{DOMAIN}}.key

	@api path /voice /token /health /minimax/*
	handle @api {
		reverse_proxy 127.0.0.1:18787
	}
	handle {
		reverse_proxy 127.0.0.1:8089
	}
}

{{DOMAIN}}:8443 {
	tls /path/{{DOMAIN}}.crt /path/{{DOMAIN}}.key
	reverse_proxy 127.0.0.1:18787
}
```

樱花隧道本地端口指到 `8088`，静态站让到 `8089`。**注意不要把裸 `:8088` 和 `hostname:8088` 写在同一个站点块里**——会导致 SNI 匹配错乱、TLS 握手直接失败（`SEC_E_ILLEGAL_MESSAGE`）。

### 4.4 证书：私有 CA 进不了浏览器，必须公共 CA

自签证书在桌面浏览器可以手动信任，但在第三方页面（例如托管在别人域名下的前端）里**无法跳过校验**，WSS 会被直接拒绝。

用 lego 走 DNS-01（不需要 80 端口、不需要备案）：

```bash
export CLOUDFLARE_DNS_API_TOKEN={{CF_DNS_TOKEN}}
lego --accept-tos --email {{EMAIL}} \
     --domains {{DOMAIN}} \
     --dns cloudflare \
     --dns.resolvers 223.5.5.5:53 \
     --dns.propagation-wait 45s \
     --path ./lego-data run
```

两个坑：

- `--dns.resolvers 1.1.1.1:53` 在国内 UDP 53 直接超时，换 `223.5.5.5`；
- 不等待传播就去验证会得到 `NXDOMAIN looking up TXT for _acme-challenge...`，`--dns.propagation-wait` 必加；
- **CNAME 记录下的子域不能做 DNS-01**（`www` 是 CNAME 时，`_acme-challenge.www` 会跟随 CNAME）。所以证书签给**根域**，前端用 `https://{{DOMAIN}}:34173`。

## 5. 前端侧必须修的四件事

这几条在桌面 Chrome 上都不复现，只有手机上才暴露：

1. **采样率重采样**。`new AudioContext({sampleRate: 16000})` 在手机上常被忽略，实际给 48000。按 16 k 发过去，后端听到的是 3 倍慢放，Whisper 一个字都识别不出。必须在前端线性插值降到 16 k。
2. **麦克风授权带超时**。权限气泡没人点的时候 `getUserMedia` 会永久 pending，界面就永远停在"正在接通"。加 15 秒超时并给出可操作提示。
3. **播放上下文自动恢复**。`AudioContext` 被系统挂起后音频帧照样收、就是没声音。每次投递前检查 `state === 'suspended'` 并 `resume()`，再给一个"听不到声音？点这里"的兜底按钮。
4. **不要在构建产物里硬编码访问口令**。口令应该在运行时由用户填入（localStorage / 设置面板），构建产物一旦公开等于泄露，出事只能轮换。

## 6. 安全：Origin 与 Host 要分开校验

入口带非标准端口（`https://{{DOMAIN}}:34173`）时，`Origin` 和 `Host` 都带上了端口。用字符串全等比较会全部 403。

正确做法：

- **Host**：取 `request.url.host`（不含端口），与后端自身域名 + 节点域名白名单比较；
- **Origin**：解析出 hostname 后，与**独立的来源白名单**比较（第三方前端要单独加，例如 `https://bytedance.doubao.link`）；
- CORS 响应头回显经过校验的 Origin，而不是写死一个值。

```python
host = request.url.host
if host not in allowed_hosts:
    return 403
origin = request.headers.get('Origin')
if origin is not None and urlsplit(origin).hostname not in allowed_origins:
    return 403
```

WebSocket 握手无法携带 `Authorization` 头，所以 `/voice` 的鉴权放在首帧 `access` 字段里，中间件对 `/voice` 跳过 bearer 校验、但仍保留 Host/Origin 检查。

## 7. 踩坑清单

| 现象 | 原因 | 处理 |
|---|---|---|
| `frpc.exe` 启动即报 `The volume for a file has been externally altered` | 国产杀软（腾讯电脑管家/360）驱动层拦截远程控制类程序，与权限无关，高权限 `taskkill` 也杀不掉 | 关闭实时防护，或把整个部署目录加入信任区；改名、换目录、降版本都无效 |
| RustDesk 连上能看画面、鼠标键盘无效 | `RustDesk Service` 未运行，无服务时无法向安全桌面注入输入 | 以管理员启动服务（`sc start RustDesk`） |
| Cloudflare 首次请求 20–30 s 超时 | 边缘到源站新建连接 | 调大客户端超时，或保持连接池（`keepAliveConnections`） |
| 隧道 `501 Not Implemented` | 樱花节点拦截明文 HTTP，要求 HTTPS | 必须在本机做 TLS 终止 |
| WSS 在第三方页面里 403 | 没有把该页面来源加入 Origin 白名单 | 加 `VOICE_ALLOWED_ORIGINS` |
| 手机识别始终为空字符串 | 前端采样率不是 16 k | 前端重采样 |

## 8. 最终架构（本项目实际运行形态）

```
浏览器
 ├─ HTTPS/WSS  https://{{DOMAIN}}:34173   ── 樱花 TCP 隧道 34173 ──┐
 │                                                              │
 │                                       本机 Caddy :8088 (TLS) ─┤
 │                                         ├─ /voice /token …    → 18787 语音桥接
 │                                         └─ 其余               → 8089 静态前端
 │
 └─ 备用      https://cf.{{DOMAIN}}        ── Cloudflare Tunnel ──→ 8089 / 18787
```

保活用一个每 3 分钟跑一次的脚本，检查 `8089`（静态）、`8088`（Caddy）、`frpc`、`cloudflared`、`18787`/`7880`（语音后端），缺哪个补哪个。
