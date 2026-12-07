# 直连 WebSocket 语音后端

前端新增 `ws` 连接模式，兼容本文明确描述的 PCM 协议；不是将任意 WebSocket 服务当作 LiveKit。原本机/远程 LiveKit 模式保留。仓库已提供 `--mode ws` 独立后端，见 [启动方式](backend-modes.md)。不自动修改已有运行服务或网络入口，也不跳过浏览器 TLS 检查。

## 设置

在设置页选择“直连 WebSocket 语音后端”，填写 HTTPS 基址、完整 WSS 地址（含端口和 `/voice`）、后端访问口令及自己的 DeepSeek Key。MiniMax Key 可以在“后端内置音色”模式留空；选 MiniMax 引擎时必须填写。Persona、地区、TTS模型与音色仍可配置。

后端访问口令和模型Key只能由使用者输入，默认只保存在内存；主动记忆才进入标签页会话存储。禁止将口令写进首页JS、源码、公开配置或GitHub。后端首页硬编码的访问口令也必须去掉并轮换。

## 必须满足的服务端条件

1. 服务证书被使用者的浏览器信任。网页里的 fetch/WebSocket 没有“跳过验证”选项；不应全局关闭证书验证。推荐服务使用公开可信CA证书。若私有CA，只有明确核验来源/指纹后才由设备管理者决定是否信任。
2. `/health` 和 `/minimax/voices` 允许确切的前端 Origin、HTTPS Host（含非标准端口），预检允许 Authorization。
3. `/voice` 握手允许同一前端来源，但浏览器握手不携带 Authorization；在首帧验证 access 后才接受音频和模型配置。避免将口令放在URL查询参数。
4. 证书下载路径必须真的返回证书，不是SPA回退的HTML。下载成功状态码本身不能证明拿到了证书。

## 协议

浏览器连接 WSS 后，首条文本消息为 JSON，字段：

- type: start
- access: 后端入口口令
- deepseekKey / minimaxKey: 调用者自己的Key
- region / model / voice / persona / ttsEngine

收到 `ready` 后才发送音频，不能把 WebSocket open 当作已接通。`ready` 仅证明后端接受了开始请求，不保证模型 Key 有效或已完成语音识别/合成；真人双向音频需另测。

访问口令轮换后，前端升级会清除旧版本口令的标签页记忆，需在设置填写新口令一次。口令仍不随页面发布。

- 上行：单声道、有符号16位、小端PCM，16000Hz，二进制帧。AudioWorklet采集，带跨块状态的重采样。
- 下行：单声道PCM16小端，24000Hz，二进制帧。Web Audio按时间排队播放，不把PCM当MP3。
- 文本事件：ready、state（listening/thinking/speaking）、final（用户整句）、assistant_delta（助手增量）、notice、error。
- 用户说话时，客户端停止排队音频并发送 `{"type":"interrupt"}`。音量阈值是客户端启发式，不保证在外放/噪声下没有误打断；服务端也必须取消旧生成与音频。
- 挂断：关闭WS、停止麦克风轨道、断开Worklet、关闭AudioContext、清空待播音频。字幕仍留在本页。

如果服务端使用不同采样率、JSON音频包、压缩音频或不同事件字段，需要额外适配，不自动猜协议。当前接口与PCM适配的模拟测试通过；真实后端的TLS/Origin被拒时，不能宣称已接通或真人出声。

## 开发验证

```bash
cd frontend
npm run test:direct
npm run build
```

测试只使用模拟AudioContext、模拟WebSocket和无效占位Key，不开麦、不调用模型、不接真实后端，不代表真人通话验收。
