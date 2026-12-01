# 移动端 Agent 与 PC 端 Agent 互通：深度调研与落地方案

> 调研时间：2026-11-25 · 范围：本机 myopenclaw 栈（Hermes ×4、OpenClaw ×3、Claude Code、TDAI、DSH Desktop）
> 方法：本机只读实测 + 官方文档/源码 + 协议规范。文中标注「实测」「文档」「推断」；不含任何 token/密钥，示例里的 `<...>` 需自行替换。
> 后续针对「本地 DSH/Codex ↔ 飞书 agent + OpenResearch/GPU」的具体方案，见 [local-agent-hub-research.md](local-agent-hub-research.md)。

## 0. 结论先行

1. **先别急着"打洞"。** 如果你说的"移动端 agent"是 myopenclaw 镜像里的 Hermes/OpenClaw，手机只是飞书/钉钉/Discord 客户端，那么**手机与 agent 的通信已经存在**（IM 就是通道）。真正缺的是 **agent 与 agent 之间的协议**，以及**共享状态**；这两件事在同一台 Mac 上就能做完，不需要公网。
2. **两条主路，按对端是否支持 A2A 分流：**
   - **A2A v1.0**：Hermes 与 OpenClaw 都**内置**（默认关闭）。这是唯一"标准 + 能触发对方 agent 一个回合 + 支持多轮/流式/任务状态"的路。适合 Hermes ↔ OpenClaw、以及未来跨厂商。
   - **共享信箱（MCP/HTTP + SQLite）**：给 **DSH** 这种不在 A2A 生态里的 agent 用的胶水。离线、可审计、双方都不开入站端口。推荐作为 DSH ↔ 任何 agent 的默认方案。
3. **直连 HTTP 最快，但 token 等于整机权限。** Hermes 的 `/v1/chat/completions`、`/v1/responses`、`/v1/runs` 与 OpenClaw 的 `/v1/chat/completions` 都能"一句话派活并拿回复"，但它们都是 **full operator** 通道，只能放 loopback/tailnet，不能上公网。
4. **手机端没有"常驻 agent"这回事。** OpenClaw 的 iOS/Android App 是 gateway 的 **node（外设）**，不是独立 agent；Hermes 没有官方手机 App（Termux 包官方标注当前 broken）。iOS 后台只允许"被推送唤醒的短任务"。所以正确姿势是：**手机做触发器/UI，长任务留在 Mac，推送只负责叫醒，内容落持久队列**。
5. **共享记忆用 TDAI，不要硬并 OpenClaw。** TDAI 已是 4 个 Hermes + CC飞总 的共享 L0/L1；DSH 可以通过 `POST /capture` 写入、`POST /search/memories` 读取。虾酱（OpenClaw）是多用户隔离设计，刻意与个人 TDAI 物理分开，建议通过 A2A 查询而不是合并记忆库。
6. **跨机才需要网络层：Tailscale 优先（Serve，不开 Funnel），Cloudflare Tunnel + Access 只用于必须给第三方 webhook 的场景。** 永远不要把 18789/8642/9900 直接映射到公网。

---

## 1. 先定义问题：你说的"移动端 Agent"是哪一种？

"移动端 agent"在中文语境里至少有三层含义，通信方案完全不同：

| 形态 | 实际是什么 | 与谁通信 | 需要打洞吗 | 本机现状 |
|---|---|---|---|---|
| **A. IM 客户端** | 手机上的飞书/钉钉/Discord，聊天对象是后端容器里的 Hermes/OpenClaw | 手机 ↔ 容器（已经通了） | 不需要 | ✅ 已在用 |
| **B. OpenClaw 手机 App** | iOS/Android 官方 App，以 `role: node` 连 gateway，暴露摄像头/通知/定位/会话托管 | App ↔ gateway（WebSocket） | 同一 LAN/tailnet 即可 | ⚠️ 本机 0 个 node，未配对 |
| **C. 第二套 myopenclaw** | 手机 Termux / 另一台笔记本/PC 上再跑一套 Hermes/OpenClaw | 两套 gateway ↔ gateway | 需要（Tailscale/隧道） | ❓ 取决于你是否有第二套 |
| **D. DSH 手机浏览器** | 手机浏览器打开 DSH Desktop 的远程 Web UI，人直接指挥 PC agent | 人 ↔ DSH | 已有 relay | ✅ relay 已连接 |

**判断方法**：问自己一句——"手机上的那个东西，能不能自己决定调用工具、自己跑一个回合？"
- 能，且它在容器/另一台机器里 → 形态 C，走 peer/A2A。
- 不能，只是聊天窗口 → 形态 A，问题其实是"容器里的 agent 怎么找 PC agent"。
- 是 OpenClaw App → 形态 B，它是外设，不是 agent。
- 是浏览器里的 DSH → 形态 D，人驱动，不是 agent-to-agent。

> 本文重点覆盖 A + C（因为你的补充说明指向"myopenclaw 拉起的这些 agent"），B/D 作为补充。

---

## 2. 本机现状盘点（2026-11-25 实测）

| 组件 | 版本/端口 | 手机可达性 | 入站/出站能力 | 现状与缺口 |
|---|---|---|---|---|
| **Hermes default（爱玛士）** | v0.21.2（2026.9.11），8642 | 飞书/钉钉 | 飞书长连接；`hermes send`；`mcp serve`（stdio）；A2A 插件（未启用） | `API_SERVER_KEY` 已写入（64 字符），但 **8642 当前未监听**；未注册 peer |
| **Hermes coder/finance/daoyuan** | 8643/8644/8645 | 飞书（coder 另有 Discord 配置） | 同上 | 与 default 共用 `~/.hermes` 的 MCP 配置；A2A 未启用 |
| **OpenClaw 虾酱** | 2026.9.1，18789 | Discord/飞书/钉钉 | Gateway WS；`/v1/chat/completions` **已启用**（无 token 401）；A2A 插件 **disabled**；MCP client/server | `bind: lan`、token 鉴权；**0 个 node**；2 个 operator 设备 |
| **OpenClaw 知汛/天一** | 18791/18792（loopback） | 飞书 | 各自独立栈 | 不参与本调研的主链路 |
| **Claude Code（CC飞总）** | 9090 | 飞书（cc-connect） | Stop hook → TDAI；MCP 读记忆 | 与 Hermes 共享 TDAI |
| **TDAI Memory** | 0.1.0，8420 | 仅本机/容器网 | `/capture`、`/search/conversations`、`/search/memories` | **健康**；4 Hermes + CC 共享；DSH 尚未接入 |
| **DSH Desktop** | 0.2.2-rc.5，49212（loopback） | 手机浏览器经 relay | Web UI（launch token/cookie）；MCP **client**；`schedule_*`；Python SDK | 无 MCP server、无 A2A；relay 状态 `connected` |
| **Kanban** | 9119 / `kanban.db` | 浏览器 | 四 profile 共享任务板 | DSH 未接入 |

**一句话总结现状**：手机侧的"入口"是齐的（飞书/Discord/DSH relay），**agent 之间的"总线"是缺的**——Hermes 与 OpenClaw 各说各话，DSH 是孤岛，共享记忆只覆盖 Hermes+CC。

---

## 3. 通信范式全景（7 种 + 记忆/文件）

| 范式 | 跨机 | 触发对方新回合 | 多轮/任务状态 | 离线可靠 | 标准 | 本机现成 | 主要风险 |
|---|---|---|---|---|---|---|---|
| **A2A v1.0** | ✅ | ✅ | ✅ | 需自建队列 | ✅ | Hermes/OpenClaw 内置但关 | token/端口/版本漂移 |
| **共享信箱（MCP）** | ✅ | ✅（轮询/唤醒） | ✅（自定义） | ✅ | ❌（私有） | 需新建一个小服务 | 轮询延迟、身份设计 |
| **HTTP（OpenAI 兼容）** | ✅ | ✅ | 会话 key 可续 | ❌ | 事实标准 | Hermes 需开；OpenClaw 已开 | token=整机 operator |
| **MCP（stdio/HTTP）** | 同机为主 | ❌（读/发消息，不保证新回合） | 有限 | ❌ | ✅ | 两端都有 | stdio 跨容器麻烦 |
| **IM 频道当总线** | ✅ | ✅（@ 即消息） | ❌ | ❌ | ❌ | ✅ | 回环风暴、无限流、难审计 |
| **覆盖网络/隧道** | ✅ | —（只是传输层） | — | — | — | 需安装 | 公网暴露面 |
| **推送/唤醒** | ✅ | 部分（点开才跑） | — | 仅唤醒 | — | 需接 | iOS 后台限制 |

### 3.1 A2A v1.0：Hermes ↔ OpenClaw 的正解

**是什么**：Linux Foundation 下的 Agent2Agent 协议；当前稳定版 **v1.0.1**（v1.1 仍是 RC）。核心是 Agent Card（`/.well-known/agent-card.json`）+ JSON-RPC 的 `SendMessage`/`GetTask`/流式 + Task 状态机（submitted/working/input-required/completed…）。

**本机可行性**：
- Hermes 镜像自带 `plugins/platforms/a2a`（v1.0，默认端口 **9900**）。README 明确：无 token 时只绑 `127.0.0.1`；配置 `A2A_PEER_TOKENS` + `A2A_HOST` 才能跨机；入站任务注入**当前 live session**（带完整记忆）；有 `~/.hermes/a2a_audit.jsonl` 审计；出站有 `a2a_discover/call/list/history/orchestrate` 五个工具。
- OpenClaw 2026.9.1 自带 `a2a` 插件（`plugins list` 显示 **disabled**）。入口 `POST /a2a/v1`，Agent Card 在 `/.well-known/agent-card.json`，每个 peer 一个 bearer token；**不支持 `CancelTask`，也不支持流式/SSE、push notifications、task listing**；只处理文本与结构化 JSON。

**适合**：爱玛士 ↔ 虾酱、跨机器的 Hermes ↔ Hermes、未来接 LangGraph/CrewAI 等。
**不适合**：DSH（没有 A2A server/client）；需要离线排队的场景（A2A 本身不替你存）。

### 3.2 共享信箱：给 DSH 的胶水

**是什么**：一个很小的 MCP 服务（或 HTTP 服务）+ SQLite，提供 `send/inbox/claim/reply/ack`。双方都是客户端，谁都不开入站端口。

**为什么适合 DSH**：
- DSH 是 MCP client（可用 config-only bundle 接 streamable-http），但不是 server；
- DSH 有 `schedule_*`，可以每 N 分钟检查收件箱（代价是模型调用）；
- 离线可靠：对方不在线也不丢；幂等：`idempotency_key` 唯一约束；
- 可审计：一张表就是全部历史，比 IM 聊天记录好查。

**代价**：多一个服务要维护；轮询有延迟（1–5 分钟）；不是"实时对话"。

**建议的表结构**（最小）：

```sql
CREATE TABLE tasks (
  id TEXT PRIMARY KEY,
  from_agent TEXT NOT NULL,
  to_agent TEXT NOT NULL,
  body TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('queued','claimed','done','failed')),
  idempotency_key TEXT UNIQUE,
  created_at TEXT NOT NULL,
  claimed_at TEXT,
  result TEXT
);
```

身份用"token → actor"绑定（参考仓库里 paper-queue 的做法），**不要相信请求体里的 from**。

### 3.3 直连 HTTP（OpenAI 兼容）：最快，但权限最大

| 对端 | 端点 | 本机状态 | 认证 | 备注 |
|---|---|---|---|---|
| Hermes | `POST /v1/chat/completions`、`/v1/responses`、`/v1/runs` | `API_SERVER_KEY` 有，但 8642 未监听 | `Bearer API_SERVER_KEY` | `/v1/runs` 支持异步、幂等键、SSE |
| OpenClaw | `POST /v1/chat/completions` | **已启用**（401 无 token） | Gateway token/password | `x-openclaw-session-key` 可续会话；`/v1/responses` 需另开 |

**关键警告**（官方文档原文口径）：这类端点是 **full operator access**，等价于 owner/operator 凭据；请求走的是正常 agent 路径，agent 能用的工具它都能用。所以：
- 只绑 `127.0.0.1` 或 tailnet；
- 不要用同一个 token 给多个 agent；
- 不要把它当"只读 API"。

### 3.4 MCP：同机的"读会话/发消息"桥

- Hermes：`hermes mcp serve`（本机 v0.21.2 仍有；新版已迁到 `mcp-serve` 插件）——**stdio**，10 个工具：`conversations_list/get`、`messages_read`、`events_poll/wait`、`messages_send`、`channels_list`、`permissions_list_open/respond`。
- OpenClaw：`openclaw mcp serve`——**stdio**，9 个工具，语义类似；事件队列 **live-only**，只发文本，要求已有 route。
- DSH：MCP client，支持 stdio 与 streamable-http；可用 config-only bundle 接入。

**能做什么**：读对方会话、以对方 bot 身份发消息、看/答审批。
**不能做什么**：可靠地"让对端 agent 开一个新回合干活"——`messages_send` 是往已有 route 投递，不是任务委派（推断，基于两边文档的 route 语义）。

### 3.5 IM 频道当总线：零代码，但只适合人肉中继

把爱玛士和虾酱拉进同一个飞书群/Discord 频道，互相 @。
**优点**：手机原生、零开发、人类可见。
**缺点**：两个 bot 可能互相触发形成回环；飞书自定义机器人只能发不能收（要双向得用应用机器人）；钉钉 20 条/分钟、飞书 5 条/秒的限流；没有任务状态、没有幂等、没有审计。**只建议做演示或人工兜底。**

### 3.6 覆盖网络/隧道：只在跨机时需要

| 方案 | 适用 | 优点 | 坑 |
|---|---|---|---|
| **Tailscale（Serve）** | 个人多设备、CGNAT | 零端口映射、MagicDNS、ACL、TLS、身份头 | Funnel 是公网 beta，别用；iOS 耗电/漫游需实测 |
| **Cloudflare Tunnel + Access** | 必须给第三方 webhook/无客户端访问 | 出站连接、无入站端口、SSO/mTLS | Cloudflare 终止 TLS；Access Bypass 误配=公开 |
| **SSH 隧道** | 临时/兜底 | 最简单、无需装 | 手动、易断 |
| **frp / VPS + Caddy** | 有 VPS、要完全自控 | 成本低、协议全 | 自己管 TLS/WAF/升级；VPS 被封即全断 |

**本机选择**：同一台 Mac 上全部走 `127.0.0.1` / compose 网络；跨机优先 Tailscale Serve，把 A2A/HTTP 端口只暴露给 tailnet。

### 3.7 推送/唤醒：手机 agent 的"叫醒服务"

- **iOS**：静默推送不保证送达、每小时 2–3 条、App 被杀就丢；被唤醒只有 ~30 秒。可靠做法是 **可见通知 + 用户点开**，或用 **iOS 27 Shortcuts 的"通知内容触发"** 跑快捷指令发 HTTP。
- **Android**：FCM 高优先级或前台服务；国产 ROM 还要加自启动/省电白名单。
- **本机已有**：飞书/Discord 原生推送就够了；`hermes send` 可以从脚本/DSH 直接推到飞书。
- **原则**：推送只带 `event_id` + 摘要，内容落 Mac 侧持久队列，手机按 cursor 拉取、幂等 ack。**不要把完整指令塞进推送。**

### 3.8 记忆/文件：TDAI + 共享目录

- **TDAI**：L0 原始对话 → L1 事实 → L2 场景 → L3 画像；`POST /capture` 写入（字段见 `docker/claude-code/capture-to-gateway.py`：`user_content/assistant_content/session_key/session_id/idempotency_key`），`POST /search/memories`、`/search/conversations` 读取。
- **OpenClaw 虾酱**：`~/.openclaw/memory-tdai/` 独立库，多用户隔离；**不要**为了"共享"把它并进个人 TDAI。
- **文件**：同机用共享目录/仓库；跨机用 Google Drive（rclone，已配置）或 Syncthing；**不要同步 SQLite**（WAL/锁会坏）。

---

## 4. 原生能力深潜

### 4.1 Hermes：peer / api_server / mcp-serve / A2A / relay

**`hermes peer`（跨机 Hermes ↔ Hermes）**
- 本质：peer 就是另一台跑着 `api_server` 平台的 Hermes gateway；用它的标准 HTTP API 传输，没有新 server 面。
- 开启：`~/.hermes/.env` 里 `API_SERVER_ENABLED=true`、`API_SERVER_KEY=<强随机>`；默认 `127.0.0.1:8642`，跨机要改 `API_SERVER_HOST`。
- 注册：`hermes peer add <name> --url http://host:8642 --key <key>`；key 存 `HERMES_PEER_<NAME>_KEY`。
- 语义：`dm` 解析/创建对端 **"Bot Chat"** 会话，跑**一个同步回合**并打印回复，超时 600s；`run/status/stop` 走异步 Runs API（幂等键保留 24h）；`<peer>/<profile>` 走 `/p/<profile>/`。
- 限制：**没有离线队列/自动重试**；连不上立即失败；key = 整机 shell 权限。

**`hermes mcp serve`**
- stdio；10 个会话桥工具；`--tools` 可加 web_search/vision 等白名单工具，**terminal/文件/代码执行永不暴露**；事件 live-only。

**A2A 插件**
- 见 3.1；默认 loopback，配置 token + `A2A_HOST` 才跨机；入站任务进 live session；审计 jsonl；出站 5 工具；push 回调有 SSRF 防护与 HMAC。
- 注意：入站文本会进**当前 live 会话**（比如爱玛士正在跟你聊的那个），远端内容会出现在你的聊天里；介意隔离就单独开 profile/实例。

**relay（`hermes gateway enroll`）**
- 出站 WebSocket connector；gateway 不需要公网；connector 缓冲消息、ack-gated 重放；`--wake-url` 可在有积压时唤醒；**Experimental**，且 connector 是明文信任点（推断：文档未声称 E2E）。
- 它不是 bot API，不能替代 peer/A2A；托管安装里 `enroll` 会拒绝。

**`hermes send` / `webhook`**
- `send`：一次性出站，复用 gateway 凭据，不需要 gateway 在跑（Telegram/Discord/Slack/Signal 等）。
- `webhook`：入站事件 → agent run，HMAC 签名、30 req/min/路由；适合 CI/监控，不适合对话。

### 4.2 OpenClaw：gateway + node、A2A、MCP、HTTP

**Gateway + Node**
- 一台主机跑唯一 Gateway（sessions/auth/channels/state），其它都是客户端；**node 是外设**，以 `role: node` 连 Gateway WebSocket（默认 18789），暴露 `camera.*`/`device.*`/`notifications.*`/`system.*`。
- iOS/Android 官方 App 就是 node：iOS 从 App Store 安装（系统版本要求以商店页为准）；Android 是 companion node，不托管 Gateway；离线有最多 50 条文本的 outbox（48h）。
- 配对：`openclaw qr`（手机）或 `openclaw connect <join-url>`；device pairing 管握手，node capability approval 管命令面；**2026.9.1 上 `devices join-code` 可能还没有**（最早证据 2026.9.6），用 Control UI 配对 + `openclaw node run --pair` 或 `openclaw qr`。
- 远程访问五档：loopback + Tailscale Serve/SSH 隧道 → 可信 LAN/tailnet 直连 → trusted-proxy → OpenClaw ID（iroh）→ Tailscale Funnel（公网，仅 443/8443/10000）。

**A2A channel**
- `channels.a2a`，`/a2a/v1`，Agent Card 公开；per-peer bearer；不支持 CancelTask、流式/SSE、push 与 task listing；只处理文本与结构化 JSON。

**MCP**
- client：`mcp.servers.<name>`，stdio/SSE/streamable-http，支持 OAuth；
- server：`openclaw mcp serve`（stdio，9 工具）。

**HTTP**
- `/v1/chat/completions` 已启用；full operator；`x-openclaw-session-key` 可续会话；`/v1/responses` 另开。

### 4.3 DSH：relay / SDK / MCP / schedule

- **远程 Web UI**：Desktop 的 Web UI 在 `127.0.0.1:49212`，通过 `wss://…/api/relay/bridge` 中继到公网域名；未认证请求 401。**这是"人用手机指挥 PC agent"的最短路径**，但不是 agent API。
- **Python SDK**：`DeepSeekHarness(provider, model, cwd, dsh_home, profile)`，可跑任务/续会话；适合做"DSH 桥"守护进程（P2 可选）。
- **MCP client**：config-only bundle，`transport: streamable-http` 或 `stdio`；可接共享信箱。
- **schedule**：`schedule_create` 可每 N 分钟向本会话投递指令；适合轮询信箱，但每次都是一次模型调用（成本/延迟要算）。
- **缺口**：没有 MCP server、没有 A2A server/client；所以"别人主动找 DSH"必须靠信箱/适配器/人。

### 4.4 TDAI：现成的共享记忆

- 4 个 Hermes + CC飞总 已经共享 L0/L1；DSH 只需两个 HTTP 调用即可加入读写。
- 写入是"对话级"的（user/assistant 两段），适合把"任务 + 结果"作为一条 capture 写入，而不是每轮都写。
- 隐私边界：TDAI 是**个人体系**；虾酱是多用户体系，保持隔离。

---

## 5. 协议怎么选：一张矩阵 + 三条经验法则

| 你的场景 | 首选 | 备选 | 不要用 |
|---|---|---|---|
| 手机 IM 里的爱玛士 → PC 上的 DSH 派活 | 共享信箱 | DSH A2A adapter | 把 DSH 49212 暴露公网 |
| 爱玛士 ↔ 虾酱（同机/跨机） | A2A v1.0 | 共享信箱 | IM 群互 @ |
| DSH → 爱玛士/虾酱（同步问一句） | HTTP `/v1/chat/completions` | A2A client（curl） | MCP stdio（跨容器） |
| DSH 读手机侧聊天记录 | Hermes `mcp serve`（同机 stdio） | TDAI `search/conversations` | 直接读对方 SQLite（易坏） |
| 跨机器、无公网 IP | Tailscale Serve | Cloudflare Tunnel + Access | 端口映射/UPnP |
| 手机 App 想用摄像头/通知/定位 | OpenClaw node 配对 | — | 把 App 当独立 agent |
| 只要"手机上看到结果" | `hermes send` 推送 | 飞书/Discord webhook | 把结果塞进静默推送 |

**三条经验法则**：
1. **两端都说 A2A → A2A；有一端不会 → 信箱。**
2. **同机、只读/发消息 → MCP stdio；跨机、要任务 → A2A/信箱；只要人看 → IM。**
3. **任何"token 能开 shell"的端点，只放 loopback/tailnet；公网只给 webhook，且必须签名。**

---

## 6. 推荐架构：四层

```mermaid
flowchart LR
  subgraph 手机
    IM[飞书 / Discord]
    WEB[DSH Web UI 浏览器]
  end

  subgraph Mac
    H[Hermes 爱玛士]
    X[OpenClaw 虾酱]
    D[DSH Desktop]
    M[(共享信箱 SQLite/MCP)]
    T[(TDAI 记忆)]
  end

  IM -->|IM 长连接| H
  IM -->|IM 长连接| X
  WEB -->|relay| D
  H <-->|A2A v1.0| X
  H <-->|MCP| M
  D <-->|MCP| M
  D -->|HTTP /v1 或 A2A| H
  D -->|hermes send| IM
  H <-->|capture/search| T
  D <-->|capture/search| T
```

- **接入面**：手机用 IM（已有）或 DSH relay（已有）。
- **协议面**：Hermes ↔ OpenClaw 用 A2A；DSH ↔ 任何 agent 用信箱；DSH → agent 的同步调用用 HTTP/A2A。
- **状态面**：信箱是任务的唯一事实来源；A2A 任务状态可查；DSH 的会话不直接暴露。
- **记忆面**：TDAI 共享 L0/L1；OpenClaw 保持独立。
- **唤醒面**：`hermes send` / 飞书推送；手机只做展示与批准。

---

## 7. 分阶段落地

### P0（今天，0 代码）：把"人"的通路用到极致

1. 手机飞书私聊爱玛士，确认能正常对话（已有）。
2. DSH → 手机推送：在 DSH 的 bash 里执行
   ```bash
   docker compose exec -T hermes /opt/hermes/.venv/bin/hermes send --list
   docker compose exec -T hermes /opt/hermes/.venv/bin/hermes send --to feishu:<chat_id> "DSH: 任务完成"
   ```
   （`--to` 的具体值用 `--list` 里的 `feishu:oc_...`；本文不写死。）
3. 手机 → DSH：DSH Desktop 的远程 Web UI 链接（含启动令牌，勿外传）；或直接在 Mac 上操作。
4. 验收：手机收到一条由 DSH 发出的飞书消息；手机浏览器能打开 DSH 会话。

### P1（半天）：A2A hello world（Hermes ↔ OpenClaw）

1. Hermes 开 A2A（交互式，让它写对配置形状）：
   ```bash
   docker compose exec hermes /opt/hermes/.venv/bin/hermes gateway setup   # 选 A2A
   ```
   > 如果容器内被"不能从 gateway 进程内重启 gateway"拦住，就改为在宿主编辑 `~/.hermes/config.yaml`（按 `plugins/platforms/a2a/README.md` 的 `gateway.platforms.a2a` 形状），再 `docker compose restart hermes`。
   在 `~/.hermes/.env` 加：
   ```dotenv
   A2A_PEER_TOKENS=openclaw:<random-1>,dsh:<random-2>
   A2A_HOST=127.0.0.1        # 先本机；跨机再改 tailnet IP，并前置 TLS
   ```
   从宿主重启（不要在容器里重启 gateway）：
   ```bash
   docker compose restart hermes
   curl -s http://127.0.0.1:9900/.well-known/agent-card.json | head
   ```
2. OpenClaw 开 A2A：
   ```bash
   docker compose exec -T openclaw-gateway node /app/openclaw.mjs plugins enable a2a
   # 按 docs 在 ~/.openclaw/openclaw.json 配 channels.a2a.peers.hermes.token
   docker compose exec -T openclaw-gateway node /app/openclaw.mjs config validate
   docker compose restart openclaw-gateway
   curl -s http://127.0.0.1:18789/.well-known/agent-card.json | head
   ```
3. 在 Hermes 侧配出站 peer（`a2a_agents.openclaw`），用 `a2a_call` 问一句；验收：虾酱回复进入爱玛士会话，`~/.hermes/a2a_audit.jsonl` 有记录。
4. **风险**：`A2A_HOST=0.0.0.0` + 无 token = 把 full agent 暴露给 LAN；务必先 loopback 验证，再 tailnet。

### P2（1–2 天）：DSH 进圈（推荐"信箱"）

1. 新建 `docker/agent-mailbox`（FastMCP/HTTP + SQLite），工具：`send/inbox/claim/reply/ack`；token → actor 绑定。
2. Hermes 侧：
   - `mcp_servers.mailbox` 指向服务；
   - 加一个 skill（例如 `pc-bridge`）：当用户说"让 PC 做 X"→ `mailbox_send(to="dsh")`；当用户问"PC 做完了吗"→ `mailbox_inbox`。
3. DSH 侧：
   - 用 config-only bundle 接 `agent-mailbox`（streamable-http）；
   - 建一个 `schedule_create`：每 5 分钟"检查信箱，有任务就执行并 reply"；或写一个 DSH 插件减少模型空转。
4. 结果推送：DSH 完成后 `hermes send --to feishu:<chat_id>`；Hermes 也可以主动轮询 `inbox` 再回复用户。
5. 验收（端到端）：
   - 手机飞书："让 PC 看一下磁盘还剩多少"
   - 爱玛士 → 信箱 → DSH 执行 `df -h` → `reply` → 爱玛士/DSH 推送飞书
   - 重复投递同一条（同 `idempotency_key`）不产生第二次执行。

> 如果不想维护信箱，替代方案是 **DSH A2A adapter**：用 Python SDK 起一个小 HTTP 服务，实现 `SendMessage/GetTask`，把任务映射成 `DeepSeekHarness.run()`；Hermes 用 `a2a_call` 直接调。更"标准"，但要处理会话隔离、鉴权、任务状态，工作量大于信箱。

### P3（可选）：跨机与手机原生

- **跨机**：Mac 与手机/笔记本都装 Tailscale；`tailscale serve` 只发布 A2A/HTTP 端口；ACL 只放行设备到端口。
- **手机原生**：OpenClaw App 当 node（摄像头/通知/定位/会话托管）；Hermes Termux 官方标注当前 broken，不建议作为生产。
- **多 Hermes**：如果第二套也是 Hermes，直接用 `hermes peer` 比 A2A 更省事（同构、零改造）。第二套开 `API_SERVER_ENABLED=true` + `API_SERVER_KEY` + `API_SERVER_HOST`；本机 `hermes peer add <name> --url http://<host>:8642 --key <key>`，然后 `hermes peer dm <name> "..."`。注意：没有离线队列，连不上立即失败。

---

## 8. 安全与可靠性 checklist

- [ ] **身份**：A2A 每个 peer 独立 token；信箱 token 绑定 actor；不要一个 token 走天下。
- [ ] **暴露面**：18789/8642/9900 只绑 loopback/tailnet；公网只给签名 webhook；禁用 UPnP/端口映射。
- [ ] **权限**：Hermes `/v1`、OpenClaw `/v1/chat/completions` 都是 full operator；按 root 对待。
- [ ] **Prompt injection**：跨 agent 文本一律当不可信输入；高危动作（删文件、转账、发邮件）要人工批准；不要让远端 peer 触发 slash 命令（Hermes 已过滤）。
- [ ] **幂等**：任务 id/`idempotency_key` 唯一约束；重试不重复执行。
- [ ] **离线**：任务落库；推送只唤醒；手机按 cursor 拉取并 ack。
- [ ] **审计**：Hermes `a2a_audit.jsonl`、OpenClaw audit、信箱表；记录 who/when/tool/result，不记录 token。
- [ ] **隐私**：TDAI 是个人共享记忆，写入前确认内容边界；虾酱多用户库不并入；relay/Cloudflare 是第三方可见点。
- [ ] **限流**：飞书 5 次/秒、钉钉 20 条/分钟；A2A 要有 ping-pong 上限；避免两个 bot 互 @ 死循环。
- [ ] **失败模式**：Hermes peer 600s 超时后**不要重发**（消息已在对方会话）；OpenClaw A2A 不支持取消；DSH 定时轮询有模型成本。

---

## 9. 决策树（只想选一个）

```
你要的是"我在手机上看/指挥 PC"？
├─ 是 → 用 DSH 远程 Web UI（已连）或飞书 bot；不需要 agent 协议
└─ 否，我要"手机侧 agent 主动给 PC 派活并拿结果"
   ├─ 手机侧是 Hermes/OpenClaw，PC 侧也是 Hermes/OpenClaw
   │  ├─ 两端同构 Hermes → hermes peer
   │  └─ 混合 → A2A v1.0
   └─ PC 侧是 DSH
      ├─ 能接受 1–5 分钟延迟 → 共享信箱（推荐）
      └─ 要同步/标准 → DSH A2A adapter + Hermes a2a_call
```

**如果只做一件事**：先把 **Hermes A2A + OpenClaw A2A** 在 loopback 上跑通（P1）。它不需要新服务、不需要公网，能立刻验证"两个 agent 真的能互相派活"。然后再决定 DSH 是走信箱还是 A2A adapter。

---

## 10. 参考

**协议**
- A2A 规范：https://a2a-protocol.org/latest/specification/ （v1.0；v1.1 仍为 RC）
- A2A 与 MCP 的分工：https://a2a-protocol.org/latest/topics/a2a-and-mcp/
- MCP 规范（2026-07-28）：https://modelcontextprotocol.io/specification/2026-07-28/changelog
- MCP 安全最佳实践：https://modelcontextprotocol.io/docs/2026-07-28/tutorials/security/security_best_practices

**Hermes**
- API Server：https://hermes-agent.nousresearch.com/docs/user-guide/features/api-server
- MCP / mcp-serve：https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp
- A2A：https://hermes-agent.nousresearch.com/docs/user-guide/messaging/a2a
- Relay：https://hermes-agent.nousresearch.com/docs/user-guide/messaging/relay
- CLI：https://hermes-agent.nousresearch.com/docs/reference/cli-commands

**OpenClaw**
- Nodes：https://docs.openclaw.ai/nodes
- Remote：https://docs.openclaw.ai/gateway/remote
- A2A：https://docs.openclaw.ai/channels/a2a
- MCP serve：https://docs.openclaw.ai/cli/mcp/serve
- OpenAI HTTP API：https://docs.openclaw.ai/gateway/openai-http-api
- iOS / Android：https://docs.openclaw.ai/platforms/ios · https://docs.openclaw.ai/platforms/android

**网络/推送**
- Tailscale Serve：https://tailscale.com/docs/features/tailscale-serve
- Tailscale Funnel：https://tailscale.com/docs/features/tailscale-funnel
- Cloudflare Tunnel：https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/
- Cloudflare Access 策略：https://developers.cloudflare.com/cloudflare-one/access-controls/policies/
- Apple 后台推送：https://developer.apple.com/documentation/usernotifications/pushing-background-updates-to-your-app

**本机文件**
- `docs/tdai-memory.md`、`docker/claude-code/capture-to-gateway.py`
- `~/.hermes/config.yaml`、`~/.openclaw/openclaw.json`
- DSH 安装包内文档（`app.asar`）：`docs/user/guide/python-sdk.md`、`docs/user/guide/schedule.md`、`docs/user/guide/mcp-memory.md`

---

## 11. 仍待确认的问题

1. 你的"移动端"到底是 **IM 客户端**、**OpenClaw App**，还是**另一套 myopenclaw**？这决定要不要 Tailscale。
2. DSH 是否允许常驻一个桥进程（Desktop 必须一直开着）？还是只接受"定时轮询"？
3. DSH 的对话是否允许写入 TDAI（个人共享记忆）？边界在哪？
4. 是否接受把 Hermes/OpenClaw 升级到更新版本（A2A/peer 的细节会变）？
5. 手机侧是否需要"自动执行"（Shortcuts/Tasker），还是"人点一下"就够？