# 阿里云 ECS + OSS + 按需 GPU：飞书 Agent 的云上拓扑调研

> 调研时间：2026-11-25 · 约束：Mac 算力/存储不足；已有阿里云 ECS + OSS；GPU ECS 很贵、不能 7×24 挂 agent
> 方法：本机只读实测 + 官方文档；标注「实测」「文档」「推断」；不含 token/密钥。
> 前置：[agent-mobile-pc-bridge-research.md](agent-mobile-pc-bridge-research.md)（互通全景）· [local-agent-hub-research.md](local-agent-hub-research.md)（宿主 Hub）· [remote-compute-agent-topology.md](remote-compute-agent-topology.md)（远程执行面）

## 0. 结论先行

**不要在 ECS 上部署"整套 myopenclaw"，也不要在 GPU ECS 上常驻 agent。**
正确结构是三个平面：

| 平面 | 放哪 | 成本 | 说明 |
|---|---|---|---|
| **控制面** | Mac（免费）或**便宜 CPU ECS**（2C4G/2C8G，约 ¥200–420/月） | 低 | 飞书 bot、Hub、调度器、任务注册表；**永远不放 GPU** |
| **执行面** | **按需 GPU ECS**（跑完就停/释放），或 **PAI-DLC 竞价任务** | 按小时 | 只跑训练/推理脚本，**不常驻 LLM agent** |
| **存储面** | **OSS** + GPU/控制面的本地云盘 | 低 | 数据集/checkpoint/日志；OSS 同地域内网免流量 |

**两套栈怎么"知道对方"**：不要靠固定 IP 互相写死。**在 ECS 上放一个常驻 Hub（注册表 + 消息队列 + 路由）**，Mac 和 GPU 都作为**出站客户端**注册进来；发现 = 查 Hub 的注册表，任务 = Hub 队列 + 租约。Mac 在家庭 NAT 后，只能主动出站——这决定了"Hub 必须在 ECS，不能放在 Mac"。

**是否要在 ECS 上部署新 myopenclaw**：
- **不建议整套**。16 个服务里只有 2 个 agent + backup 适合上云；3 个 build context 在仓库外、Zotero 依赖桌面 GUI、端口默认全绑 `0.0.0.0`、2C4G 装不下 hermes+openclaw、全栈月成本约 ¥900–1400。
- **建议只部署"云控制节点"**：一个 Hermes bot（新飞书应用）+ Hub + backup；或干脆不部署 Hermes，只部署 Hub，手机仍用 Mac 的爱玛士（但 Mac 要开）。
- 现有 Mac 栈**不需要搬**；把它作为 Hub 的客户端接进来即可。

**最省钱的起步**：Mac 当控制面（已有栈）+ GPU ECS 按需 + OSS。**要摆脱 Mac 常开**时，再加一台 2C4G/2C8G 的 CPU ECS 跑 Hermes bot + Hub（约 ¥200–420/月）。**不要为了"云上有一套 myopenclaw"而上全栈。**

---

## 1. 三个平面与两条路径

### 路径 A：Mac 控制（最省钱，先做）

```mermaid
flowchart LR
  P[手机飞书] --> A[Mac 爱玛士/爱码士]
  A --> D[DSH / Hub]
  D -->|阿里云 OpenAPI + 云助手| G[按需 GPU ECS]
  G -->|checkpoint/日志| O[(OSS)]
  D -->|结果| A --> P
```

- 不需要新 ECS 常驻；控制面就是现有 Mac。
- GPU 只在任务期间存在；Mac 睡眠不影响远端任务（任务在 GPU 上）。
- 缺点：Mac 必须开着才能"提交/查询"。

### 路径 B：云控制节点（推荐目标，摆脱 Mac 常开）

```mermaid
flowchart LR
  P[手机飞书] --> C[便宜 CPU ECS<br/>Hermes bot + Hub]
  M[Mac 现有栈] -->|出站 WS 注册| C
  C -->|OpenAPI/云助手| G[按需 GPU ECS]
  G -->|OSS 内网| O[(OSS)]
  C -->|结果| P
  M -.->|可选 A2A/任务| C
```

- 控制面 7×24 在云上，便宜；手机随时可用。
- GPU 仍按需；没有"GPU 常开 agent"。
- Mac 变成可选客户端（出站注册，不开入站端口）。
- 成本：CPU ECS ¥200–420/月 + GPU 小时费 + OSS。

### 路径 C：全栈 myopenclaw 上 ECS（不推荐）

- 需要 4C16G、200G+ 盘、大量端口/凭据/镜像；月成本 ¥900–1400，且仍要 GPU。
- 3 个 build context 在仓库外（aisecretary / git-contribution-stats / yuque_mcp_server），**在 ECS 上 `docker compose build` 直接失败**。
- Zotero MCP 依赖宿主 Zotero Desktop（`host.docker.internal:23119`），ECS 无 GUI，**不可用**。
- `ghcr.io` 在国内 ECS 常拉不动；必须 Mac pull → ACR → ECS pull。
- 与仓库 `docs/server-deploy.md` 的既有约定冲突：个人 Hermes 栈不上团队服务器；要上也只能是**独立个人 ECS**，且只上最小子集。

---

## 2. "在 ECS 上部署新 myopenclaw"到底该怎么砍

### 2.1 16 个服务里能上云的

| 服务 | 上云 | 原因 |
|---|---|---|
| **hermes（default）** | ✅ | 飞书主 bot；2–4G 内存 |
| **openclaw-gateway** | ✅ | 飞书 bot；2G |
| **backup-cron** | ✅ | 备份是基础设施 |
| **uptime-kuma** | 🟡 建议 | 监控；0.5G |
| hermes-dashboard | 🟡 可选 | Web 看板 |
| tdai-memory | 🟡 可选 | +1G；跨机记忆需另设计 |
| **zotero-mcp** | ❌ | 依赖宿主 Zotero Desktop 本地 API，ECS 无 GUI |
| **claude-code / cc-connect** | ❌ | 4G + 交互；cc-connect 面向 Mac 侧 |
| aisecretary / repo-scanner / yuque-mcp | ❌ | build context 在仓库外；且各有数据/写者约束 |
| issue-notifier / server-health-notifier | ❌ | 依赖上述服务 |
| hermes-coder / finance / daoyuan | ❌ | 每个 profile 4G；凭据多 |

**最小组合**：`hermes + openclaw + backup-cron`（约 11–12 GB 镜像，内存上限 6.6G，实际 RSS 3–4G）→ **2C8G 起**。
**只跑一个 bot**：2C4G 可以（约 ¥170–250/月），但别同时跑 hermes+openclaw。

### 2.2 如果真要整套

- 规格：4C16G 起；系统盘 60G ESSD PL0 + 数据盘 100G ESSD PL1。
- 镜像：Mac build → push **ACR 个人版** → ECS 用 `registry-vpc.<region>.aliyuncs.com` 内网拉取（免流量费）。
- 端口：**全部改绑 `127.0.0.1`**（主 compose 默认 `0.0.0.0`，公网等于把 11 个面板暴露给全网）；安全组入方向 0 条。
- 备份：`ossutil`/`rclone` 到 OSS；**不要用 ossfs 挂 SQLite**（WAL/随机写/rename 语义不支持）。
- 月成本约 ¥900–1400；仍要另付 GPU。
- 版本 pin：三栈 OpenClaw 必须同版本（仓库有 9 文件 pin 守卫）；漏改会静默跑旧版。

> 结论：**与其上整套，不如只上"一个 Hermes bot + Hub"**；其余留在 Mac。

---

## 3. 两套栈怎么互相"知道对方"

### 3.1 先看 NAT 方向（决定谁能当服务端）

| 节点 | 入站 | 出站 | 结论 |
|---|---|---|---|
| Mac（家庭 NAT） | ❌ | ✅ | 只能主动连别人，不能当服务端 |
| ECS（有公网 IP/EIP） | ✅（安全组控制） | ✅ | 适合当 Hub |
| GPU ECS（按需，VPC 内） | ⚠️ 有/无 EIP | ✅ | 启动时主动注册 |

所以：
- **A2A server 放 Mac**：ECS 永远拉不到它的 Agent Card → 不可行（除非 Tailscale/隧道）。
- **Hermes `peer` 从 ECS 叫 Mac**：不可行；反过来 Mac→ECS 可行。
- **OpenClaw node 从 ECS 连 Mac gateway**：方向反了；node 要连可达的 gateway。
- **Mac 主动出站 WebSocket 到 ECS Hub**：可行，且 Hub 可以在这条连接上反向推任务——这就是 Hub 模式。

### 3.2 推荐：ECS Hub + 注册表 + 队列

Hub 的六件事：

1. **接入鉴权**：TLS + 每客户端 token（或 mTLS）。
2. **注册表**：`agent_id, instance_id, capabilities(GPU/型号/工具), endpoint, boot_id, last_heartbeat, lease_expiry`。
3. **心跳/租约**：WS ping + 应用心跳；3 次未续判离线；租约过期释放任务。
4. **路由**：按 capability/标签选 worker；没有可用 GPU 时排队。
5. **离线队列**：任务持久化（SQLite/Postgres/NATS JetStream）；客户端重连按 cursor 拉取，**ack 后删除**。
6. **幂等**：`task_id` 去重 + 状态机 `queued→leased→running→done/failed` + 超时重投。

**发现**：Mac/GPU 启动即 `REGISTER`；调用方 `GET /agents` 或 `POST /route`。**A2A Agent Card 由 Hub 聚合**（对外只暴露 Hub 的卡，Worker 无常不影响发现）；A2A 本身没有注册表/TTL，不能单独当发现层。

**动态 GPU 的注册/注销**：

| 层 | 机制 | 延迟 | 用途 |
|---|---|---|---|
| L1 优雅 | systemd `ExecStop` / shutdown hook → `DELETE /workers/{id}` | 秒 | 正常停机 |
| L2 租约 | 心跳 30s×3 未续判离线 | 分钟 | 崩溃/断网/抢占 |
| L3 云事件 | ECS `Instance:StateChange` / 抢占中断事件 → EventBridge/FC → Hub | 秒–分钟 | 权威对账 |
| L4 编排 | 弹性伸缩生命周期挂钩（`Pending Remove`，最长 6h） | 可配 | drain + 注销 + 备份 |
| L5 兜底 | Tailscale ephemeral 节点 30–60 分钟自动移除 | 30–60 分钟 | 身份清理 |

> 关键：**不要依赖 WebSocket 关闭事件**判死（NAT 超时/被 kill 可能没有 FIN）；以**租约**为主判据。

**协议草案（最小）**：

```jsonc
// Mac / GPU → Hub：注册 + 心跳
{"type":"register","agent_id":"mac-dsh","instance_id":"mac-01",
 "capabilities":["dsh","repo"],"lease_s":90}
{"type":"heartbeat","agent_id":"mac-dsh","lease_s":90}

// 控制面 bot → Hub：派活（Hub 路由到在线 worker）
{"type":"task","task_id":"t-001","target":"mac-dsh",
 "body":{"kind":"shell","cmd":"ssh gpu ..."},"timeout_s":600}

// GPU 启动时（cloud-init/云助手）注册
{"type":"register","agent_id":"gpu-i-xxxx","instance_id":"i-xxxx",
 "capabilities":["gpu:a10:1"],"lease_s":60}

// 结果回传（worker → Hub → 调用方）
{"type":"result","task_id":"t-001","status":"done","summary":"...","artifact":"oss://..."}
```

Hub 持久化任务表，`ack` 后才删除；worker 重连按 cursor 补发。

### 3.3 备选：Tailscale / Headscale 覆盖网

- 所有节点（Mac/ECS/GPU）加入同一 tailnet；MagicDNS 名字互相可达；ACL 控制谁能连谁；GPU 用 ephemeral auth key 加入，销毁后自动清理。
- 适合：**必须让 Mac 被反向访问**（例如 ECS 的 A2A 要调 Mac 的 MCP server）；或想省掉 Hub 的 WebSocket 实现。
- 风险：Tailscale 官方控制面/DERP 在国内可达性不稳定；长期方案是 ECS 上自建 **Headscale + DERP**（自运维）。
- 不建议为 3 台机器上阿里云 VPN Gateway/CEN/SAG（贵且重）；单台 Mac 入 VPC 优先 Tailscale 或 SSL-VPN。

### 3.4 其他方式为什么不够

| 方式 | 问题 |
|---|---|
| **Hermes peer** | 需对端 `api_server` 入站；ECS→Mac 不可达；无离线队列 |
| **A2A 直连** | 需要稳定 HTTPS 端点；动态 GPU 没有注册/TTL；Mac 不可达 |
| **飞书群/多 bot** | 自定义机器人只能发；bot 间消息投递不可靠；不能当机器总线 |
| **OSS 当共享状态** | 不是消息总线；轮询慢、无租约/ack；只适合数据 |
| **静态配置 IP** | GPU 实例每次启动 IP 变；停机后固定公网 IP 也会变 |

---

## 4. GPU ECS 怎么做到"不常开"

### 4.1 核心：GPU 上不放常驻 agent

- **agent 在控制面**（Mac 或 CPU ECS）；GPU 只跑**任务脚本/容器**。
- 控制面用**阿里云 OpenAPI + 云助手**完成：起实例 → 跑脚本 → 查状态/日志 → 停/释放。**不需要 SSH、不需要 GPU 有公网 IP、不需要在 GPU 上放 AK**。
- 如果任务需要"agent 调试"，也只起**临时 worker**（任务期间），任务结束即停；不要 7×24 挂 LLM agent。

### 4.2 三种执行方式

| 方式 | 适用 | 成本/特点 |
|---|---|---|
| **按量 GPU ECS + 节省停机** | 需要完全控制环境/自定义驱动 | 停机释放 GPU/vCPU/内存；云盘/EIP 继续计费；重启可能 `NoStock`；固定公网 IP 会变 |
| **抢占式 GPU ECS** | 可 checkpoint/可中断的训练 | 最高省 90%，回收前约 5 分钟通知；`SpotInterruptionBehavior=Stop` 保云盘；配 `AutoReleaseTime` |
| **PAI-DLC 竞价任务** | 每周几次、每次几小时的训练 | **按任务分钟计费**、原生挂 OSS、无需管实例；竞价被回收=任务失败，需 checkpoint/自动容错 |

> 对"每周几次、每次几小时"：**优先 PAI-DLC 竞价**（最省心、天然起停）；需要自定义驱动/内核再用抢占式 GPU ECS。**不建议包年包月 GPU**，也**不建议按量 7×24**。

### 4.3 成本量级（务必用价格计算器核对）

假设单卡 A10（gn7i 级）按量约 **¥10.5/小时**：

| 场景 | 月成本量级 |
|---|---|
| GPU 7×24 按量 | ≈ ¥7,500/月（不可接受） |
| 每周 4 次 × 4 小时按量 | ≈ ¥670/月 |
| 同上，抢占式（约 35%） | ≈ ¥235/月 |
| CPU ECS 2C8G 常开 + 盘 + 流量 | ≈ ¥350–420/月 |
| 只跑一个 Hermes bot 的 2C4G | ≈ ¥170–250/月 |
| 整套 myopenclaw（4C16G） | ≈ ¥900–1400/月 |
| OSS 标准存储 | ≈ ¥0.12/GB/月；同地域内网流量免费 |

**结论**：真正的成本敌人是"GPU 常开"和"全栈上云"；控制面越薄越好。

### 4.4 必须做的成本/稳定性措施

1. **`AutoReleaseTime`**：起实例时就设"现在 + 最大运行时长"（最短 +30 分钟）；即使控制面崩了也会释放。
2. **应用内 watchdog**：GPU 脚本到点保存 checkpoint 并自杀；控制面超时强制 `StopInstance(StopCharging)`。
3. **预算告警**：阿里云预算管理只告警不阻断，必须配合 1/2。
4. **checkpoint 到 OSS**：每 N step；抢占回收/实例故障后可续。
5. **镜像预装**驱动/CUDA/依赖，减少冷启动 5–15 分钟。
6. **OSS 同地域内网 endpoint**：免流量费；跨地域走公网会产生流出费。
7. **配额**：GPU vCPU/GPU 卡配额默认可能为 0，**提前在配额中心申请**。
8. **库存**：节省停机后重启可能 `NoStock`；多可用区/多规格候选 + 失败回落按量。
9. **固定公网 IP**：GPU 机最好**不给公网 IP**，全走内网 + 云助手 + Session Manager；需要保 IP 用 EIP（停机仍收费）。

### 4.5 如果继续用 OpenResearch（orx）

- **控制面装 orx CLI**，用 `--backend ssh` 指向 GPU 实例的**私网 IP**（同 VPC）：GPU 只跑 job，orx 不常驻 GPU；`--remote-root` 指实例本地 scratch。
- 或 **GPU 实例启动后临时跑 orx**：`ORX_DATA_DIR` 指本地 scratch，`orx exp run --backend local`，跑完把 `run-logs/artifacts` 同步到 OSS，实例销毁。**不要让 orx data dir 留在 Mac**（worktrees 会涨）。
- **PAI-DLC 场景**：orx 的 `hf/modal` 后端不覆盖 DLC；用 DLC 自己的作业提交，或把 orx 只当控制面/记录层。
- 飞书侧**不要**把 orx 暴露成 MCP 给容器；由控制面 agent 调 `orx` CLI，凭据留在控制面。
- 数据/checkpoint 一律 OSS；orx 的 `worktrees/`、`local-runs/` 随实例销毁，别当持久存储。

---

## 5. 推荐落地顺序

### P0（0.5 天）：验证阿里云侧能力（只读）

```bash
# 在 Mac 或控制面 ECS
aliyun ecs DescribeRegions
aliyun ecs DescribeInstances --RegionId cn-hangzhou
# 检查配额（GPU 卡/vCPU）
aliyun ecs DescribeAccountAttributes --RegionId cn-hangzhou
# OSS 同地域 bucket / 内网 endpoint
aliyun oss ls
```

确认：GPU 配额是否 >0、目标地域是否有库存、OSS bucket 与 ECS 同地域、安全组能否 0 入站。

### P1（1–2 天）：路径 A（Mac 控制）

- Hub/DSH 侧加一个 `gpu_job` 工具：调 OpenAPI 起 GPU → 云助手跑脚本 → 查状态 → 停/释放。
- 数据/checkpoint 写 OSS；Mac 只拉摘要。
- 验收：手机 → 飞书 → DSH → GPU ECS 跑 `nvidia-smi`/短训练 → 结果回飞书；实例自动停。

### P2（2–3 天）：路径 B（CPU ECS 控制节点）

- 买 2C4G/2C8G CPU ECS（Ubuntu 24.04、60G PL0 + 100G PL1、固定公网 IP 按流量、安全组 0 入站）。
- 装 **一个 Hermes bot**（新飞书应用）+ Hub + backup；不装整套 myopenclaw。
- Mac 栈作为 Hub 客户端出站注册（可选）。
- 验收：Mac 关机，手机仍能通过云 bot 提交/查询 GPU 任务。

### P3（可选）：Mac 与云栈互通

- Mac agents → ECS Hub 注册（出站 WS）；Hub 统一发现/路由。
- 需要 Mac 被反向访问时，再加 Tailscale/Headscale。
- 团队 bot（天一/知汛）不要混部；个人 ECS 与团队服务器分开。

---

## 6. 安全清单

- [ ] ECS 安全组入方向 **0 条规则**；飞书是出站长连接，不需要入站。
- [ ] compose 端口全部绑 `127.0.0.1`（默认 `0.0.0.0` 是公网事故）。
- [ ]  `.dockerignore` 排除 `.env*`（当前 `claude-code` 的 `context: .` 会把 `.env` 打进构建上下文）。
- [ ] OSS 用**实例 RAM 角色**（STS 自动轮换），不在磁盘放 AK。
- [ ] 密码/密钥 `chmod 600`；不要在 `docker inspect` 可见的 env 里放高价值 key（可用 secrets 文件）。
- [ ] GPU 实例不给公网 IP；用云助手/Session Manager。
- [ ] Hub 公网入口：TLS + 每客户端 token/mTLS + 限流 + 审计；任务队列幂等。
- [ ] 飞书 bot 用**独立应用**，与 Mac/团队 bot 不共用 app_id。
- [ ] 会话库定期 prune + VACUUM；日志轮转；磁盘/inode 告警。
- [ ] 备份：逻辑备份（sqlite3 .backup + rclone→OSS）+ 云盘快照；快照不能替代逻辑备份。
- [ ] 不要在 ossfs 上跑 SQLite（WAL/随机写/rename 不支持）。

---

## 7. 决策树

```
Mac 是否经常开着/愿意开着？
├─ 是 → 路径 A：Mac 控制 + GPU 按需 + OSS（最省钱，1–2 天）
└─ 否 → 路径 B：2C4G/2C8G CPU ECS（Hermes bot + Hub）+ GPU 按需 + OSS
        ├─ 有长期训练/可中断 → PAI-DLC 竞价 或 抢占式 GPU ECS
        └─ 需要自定义环境 → 按量 GPU ECS + 节省停机

是否要在 ECS 上部署整套 myopenclaw？
└─ 不建议；最多 hermes + openclaw + backup（2C8G），其余留 Mac
```

---

## 8. 仍待确认

1. 现有阿里云 ECS 是 **CPU 还是 GPU**？规格/地域/带宽/磁盘？
2. GPU 配额（GPU 卡/vCPU）是否为 0？目标地域/规格有库存吗？
3. OSS bucket 与 ECS 是否同地域？数据量/增长？
4. Mac 是否愿意常开？还是必须"手机随时可用"？
5. 是否接受**新增一个飞书应用/GPU bot**（不能与现有爱玛士共用 app_id）？
6. GPU 任务类型：训练/推理/批处理？能否 checkpoint/被抢占？
7. 是否已有 PAI/ACK/ACK-ECI 等云原生资源，还是只有 ECS+OSS？

---

## 9. 参考

**阿里云**
- ECS 计费：https://help.aliyun.com/zh/ecs/billing-overview
- 节省停机：https://help.aliyun.com/zh/ecs/user-guide/economical-mode
- 抢占式实例：https://help.aliyun.com/zh/ecs/user-guide/what-is-a-spot-instance
- GPU 规格族：https://help.aliyun.com/zh/egs/gpu-accelerated-compute-optimized-instance-families
- 云助手：https://help.aliyun.com/zh/ecs/user-guide/overview-10
- 实例 RAM 角色：https://help.aliyun.com/zh/ecs/user-guide/attach-an-instance-ram-role-to-an-ecs-instance
- Session Manager：https://help.aliyun.com/zh/ecs/user-guide/connect-to-an-instance-by-using-session-manager-2
- AutoReleaseTime：https://help.aliyun.com/zh/ecs/developer-reference/api-ecs-2014-05-26-modifyinstanceautoreleasetime
- 配额：https://help.aliyun.com/zh/ecs/user-guide/quota-management
- PAI-DLC 计费：https://help.aliyun.com/zh/pai/product-overview/billing-of-dlc
- PAI-DLC 竞价：https://help.aliyun.com/zh/pai/user-guide/use-preemptible-job
- OSS 流量费：https://help.aliyun.com/zh/oss/traffic-fees
- ACR 计费：https://help.aliyun.com/zh/acr/product-overview/billing-description
- ossfs 2.0 限制：https://help.aliyun.com/zh/oss/developer-reference/configure-local-temp-directory-for-random-write-for-ossfs-2-0
- 预算管理：https://help.aliyun.com/zh/user-center/how-to-manage-a-budget
- ECS 事件通知：https://help.aliyun.com/zh/ecs/user-guide/overview-35
- 弹性伸缩生命周期挂钩：https://help.aliyun.com/zh/auto-scaling/user-guide/overview-10

**协议/连接**
- A2A 发现：https://a2a-protocol.org/latest/topics/agent-discovery/
- A2A 流式/异步：https://a2a-protocol.org/latest/topics/streaming-and-async/
- Hermes A2A：https://hermes-agent.nousresearch.com/docs/user-guide/messaging/a2a
- Hermes Relay（出站 WS + 缓冲重放）：https://hermes-agent.nousresearch.com/docs/user-guide/messaging/relay
- OpenClaw Nodes：https://docs.openclaw.ai/nodes
- Tailscale 连接类型：https://tailscale.com/docs/reference/connection-types
- Tailscale ephemeral：https://tailscale.com/docs/features/ephemeral-nodes
- NATS JetStream：https://docs.nats.io/concepts/jetstream
- etcd lease：https://etcd.io/docs/v3.5/learning/api/
- MQTT v5：https://docs.oasis-open.org/mqtt/mqtt/v5.0/os/mqtt-v5.0-os.html

**本仓**
- `docs/server-deploy.md`（服务器侧只放团队 bot；个人栈不部署）
- `docs/linux-server-setup.md`（ECS 部署记录）
- `docker-compose.yml`（端口/内存/服务清单）
- `scripts/backup-all.sh`、`scripts/lib/backup-prune.sh`（备份/热备规则）