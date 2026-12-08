
仓库里另有一份**零构建单文件前端** [`frontend/standalone/index.html`](frontend/standalone/index.html)：
不依赖 Vite / npm，浏览器直接打开即可，与 `docs/direct-websocket.md` 的协议一致。
它把 Key 存进 `localStorage`（明文，适合个人电脑），自带角色设定、音色查询、语音引擎切换，
适合把静态文件丢给任何反向代理或隧道直接对外。访问口令在页面里填写，不写进源码。
