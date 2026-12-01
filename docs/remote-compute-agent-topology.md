# 算力/存储不够：飞书 Agent ↔ 本地 Harness ↔ 远程 GPU 的拓扑调研

> 调研时间：2026-11-25 · 约束：本机 Mac 算力/存储不足，GPU 与数据必须放远程服务器
> 方法：本机只读实测 + 官方文档；标注「实测」「文档」「推断」；不含 token/密钥。
> 前两篇：网络/A2A 全景见 [agent-mobile-pc-bridge-research.md](agent-mobile-pc-bridge-research.md)；宿主 MCP Hub 细节见 [local-agent-hub-research.md](local-agent-hub-research.md)。
> 把计算资源抽象成连接器/Compute Hub 的设计，见 [compute-hub-connector-design.md](compute-hub-connector-design.md)。

## 0. 结论先行

**你现在的核心约束不是"Mac 和远程怎么连"，而是"执行面（agent + GPU + 数据）到底放哪"。**
算力和存储都不够时，**最合理的不是把远程当工具，而是把执行面搬到远程**。但"飞书由谁接"和"Mac 是否参与"有两个完全不同的答案，取决于远程服务器允许什么。

| 远程环境 | 推荐拓扑 | 一句话 |
|---|---|---|
| **允许长驻用户进程 + 能出站访问飞书** | **T3b：远程专用 GPU bot**（新飞书应用 + Hermes + orx 同机） | 手机 → 远程 bot → 本机 GPU/存储；Mac 不参与，最省事 |
| **只给 SSH/Slurm，不让长驻服务** | **T1：Mac 编排**（飞书 agent → Hub → DSH → SSH/Slurm/orx） | Mac 是控制面；任务提交到远端 tmux/Slurm；数据留远端 |
| **Mac 必须保留 DSH 上下文** | **T1 + T3b 并存** | 手机找 GPU bot；Mac DSH 用 A2A/peer 找它；两边各司其职 |

**不推荐**：把 DSH 放到远程当"飞书入口"。DSH 没有入站飞书网关（官方 Feishu connector 是 **DSH → 飞书** 的出站能力，且只支持 macOS/Windows），`dsh web` 是单 owner、无稳定外部 API；社区 bridge 版本敏感。

**最小落地顺序**：
1. **T1 先跑通（1–2 天）**：飞书 agent ↔ 本地 DSH（Hub 两个工具），DSH 用 SSH 在远端跑任务；数据/GPU 留在远端。这一步就解决"飞书能指挥 DSH、DSH 能用远程算力"。
2. **T3b 作为目标（约 1 周）**：在 GPU 服务器上装一个**新的** Hermes bot（专用飞书应用）+ orx，手机直接找它；Mac 变成可选。
3. 若远程只允许 Slurm、不允许长驻进程，就停在 T1，用 `sbatch`/tmux；接受"Mac 要开着"。

---

## 1. 先把目标简化成三件事

1. **执行面**：GPU、数据集、checkpoint、日志 → 远程服务器。
2. **控制面**：谁接飞书？谁决定"跑什么"？→ 远程 bot / Mac bot / 两者都有。
3. **凭据面**：SSH key、云 token、飞书 secret、模型 key 放哪？→ 尽量只放执行面。

把这三件事定下来，方案就唯一了；否则会在"Hub/A2A/MCP/Tailscale"里打转。

---

## 2. 本机与远程现状

### 2.1 本机（实测）

- Mac 跑着 myopenclaw 栈：Hermes ×4（爱玛士/爱码士/道元/finance）、OpenClaw ×3、Claude Code（CC飞总）、TDAI、DSH Desktop。
- 飞书入口已通；爱码士/CC飞总都能从手机聊。
- **CC飞总容器挂载了 `/Users/owen/code`**，和本地 DSH 共享同一份代码；**爱码士没有挂**，它看不到本机仓库。
- 本机 `~/.hermes` 数据目录已约 19 GB、`state.db` 860 MB（前次实测）——这本身就是"存储不够"的一部分。
- 本机没有 Tailscale、没有 orx；SSH 只有一个 `jupyterhub.waterism.com` 别名。
- DSH 可以 `dsh headless` 一次性跑任务；Desktop 不能被 CLI 启动。

### 2.2 远程（未知，必须先确认）

| 问题 | 为什么决定方案 |
|---|---|
| 是否允许**长驻用户进程**（tmux/systemd --user/`orx up`）？ | 允许 → T3b；只给 Slurm/批处理 → T1 |
| 是否有 `systemd --user` 或 `--system`？ | 决定 Hermes/orx 能否常驻 |
| 是否有 Slurm？`sbatch/squeue/sacct` 可用？ | 决定任务是"提交队列"还是"tmux 直跑" |
| 家目录/scratch 配额多大？共享盘还是本地 NVMe？ | 决定 orx data dir、数据集、checkpoint 放哪 |
| 能否出站访问飞书（`open.feishu.cn`、`msg-frontier.feishu.cn`）与模型 API？ | 决定远程 Hermes bot 是否可行 |
| 是否允许装 Docker/conda/uv？ | 决定环境隔离方式 |
| 是登录节点还是独占 GPU 机？ | 登录节点通常禁长驻/禁重活 |

> 这张表没填之前，任何"最终架构"都是猜。下面的 T1/T3b 是两种确定的答案，按这张表选。

---

## 3. 四种拓扑

### T0：现状（不解决问题）

```
手机飞书 → Mac 容器 agent → 本机 CPU/磁盘（不够）
```

### T1：Mac 编排，远程执行

```mermaid
flowchart LR
  P[手机飞书] --> A[爱玛士/爱码士<br/>Mac 容器]
  A --> H[Agent Hub<br/>Mac 127.0.0.1]
  H --> D[DSH<br/>Mac]
  D -->|SSH / sbatch / orx| R[GPU 服务器<br/>数据/checkpoint]
  R -->|状态/摘要| D
  D --> H --> A --> P
```

- **飞书 agent 不动**；新增 Hub 只做两件事：`ask_harness`（调 DSH）、`feishu_send`。
- DSH 用 SSH 提交任务到远端 tmux/Slurm，或远端 `orx`；数据不落 Mac。
- **Mac 必须开着**；远端任务本身可在 Mac 睡眠后继续（tmux/Slurm/orx）。
- 适合：远程只给 SSH/Slurm；或你必须用 DSH 的项目上下文。

### T2：Mac 控飞书，远程 worker 执行

```mermaid
flowchart LR
  P[手机飞书] --> A[Mac 飞书 agent]
  A --> H[Hub / A2A / MCP]
  H --> W[远程 worker<br/>Hermes or DSH headless]
  W --> R[本机 GPU/存储]
```

- Mac 只是薄控制面；远程 worker 常驻或按任务起进程。
- 若 worker 用 **Hermes**，它自己就能接飞书，Mac 其实多余 → 退化成 T3b。
- 若 worker 用 **DSH headless**，它没有飞书入口，仍需 Mac Hub 转发；且 DSH 的 web/权限模型不适合常驻服务。
- 适合：远程允许长驻、但你想让 Mac 保留统一入口/审计。

### T3b：远程专用 GPU bot（推荐目标）

```mermaid
flowchart LR
  P[手机飞书] -->|WebSocket 出站| G[远程 Hermes GPU bot<br/>新飞书应用]
  G --> O[orx / Slurm / SSH]
  O --> R[同机 GPU + 数据]
  M[Mac DSH] -.->|A2A / peer / ssh -z| G
```

- 在 GPU 服务器上装 **Hermes**（官方脚本 + systemd），接一个**新的飞书应用**（不要和现有爱码士抢同一个 app_id）。
- GPU、数据、orx、agent 同机；手机 → 远程 bot → 本机 GPU，**Mac 完全不参与**。
- 飞书是**出站 WebSocket**：不需要公网 IP、不需要入站端口（Hermes 官方文档明确）。
- Mac DSH 需要上下文时，用 A2A/peer 或 `ssh gpu 'hermes -z ...'` 找它；代码用 git 同步。
- 适合：远程允许长驻 + 能出站飞书；这是"手机直接调远程算力"最简洁的形态。

### T4：双 bot 分工

- Mac 保留爱玛士/爱码士（个人事务、本机文件、CC飞总）；远程新增 GPU bot（训练/实验）。
- 手机在飞书里 @ 不同的 bot；两个 bot 之间用 A2A/peer 或共享群协作。
- 适合：既想保留现有个人 agent，又想算力远程；代价是"两个入口"。

---

## 4. 推荐：T1 先做，T3b 为目标

### 为什么不是直接上 T3b

- T3b 需要远程装 Hermes、建新飞书应用、配 key、配 systemd、处理安全边界；在"远程环境未知"时容易翻车。
- T1 只需要 **Hub 两个工具 + 一条 SSH**，1–2 天就能验证"手机 → 飞书 → DSH → 远程 GPU"整条链路，且不移动任何现有数据。
- T1 跑通后，T3b 只是"把执行面和飞书入口一起搬过去"，风险可控。

### 为什么 T3b 是目标

- 你的瓶颈是**算力和存储**；T1 里 Mac 仍是控制面，DSH 会话/日志仍长在 Mac，且 Mac 必须开着。
- T3b 把 agent 和 GPU 放同一台机器：没有跨机延迟、没有"Mac 睡眠导致 bot 掉线"、没有把数据集同步回 Mac 的诱惑。
- 飞书长连接是出站的，远程机器不需要公网 IP——这点已被 Hermes 官方文档确认。

### 什么情况停在 T1

- 远程是**共享登录节点**，明令禁止长驻进程/端口/后台服务。
- 远程只给 Slurm，没有可用的 `systemd --user`/tmux 权限。
- 你不希望把 Feishu app secret / 模型 key 放到共享集群。
- 这时 T1 + Slurm 是最合适的；接受 Mac 要开着。

---

## 5. T1 详细设计（最小可用）

### 5.1 两个工具就够

| Tool | 行为 | 谁用 |
|---|---|---|
| `ask_harness(task, timeout?)` | Hub 在 Mac 上起 `dsh headless "<task>"`（专用 `DSH_HOME`），返回最终文本 | 爱玛士/爱码士/CC飞总 |
| `feishu_send(text, chat_id?)` | `hermes send --to feishu:<chat>` | DSH/Codex |

> 不需要把 `orx` 暴露给容器；DSH 在 Mac 上直接 `ssh gpu 'orx ...'` 即可。Hub 只是"飞书 ↔ DSH"的桥。

> Hub 调 `dsh headless` 需要模型凭据：headless **不吃 GUI 受管凭据**，要用环境变量/专用 `.env`；建议独立 `DSH_HOME`，不要和桌面会话共用。

### 5.2 DSH 怎么用远程算力

原则：**提交即返回，任务托管在远端**；不要用 DSH 的 bash 阻塞等待训练。

```bash
# 远端是否有 GPU / 环境
ssh <gpu-host> 'nvidia-smi; df -h; df -i'

# 方式 1：tmux 直跑（独占 GPU 机）
ssh <gpu-host> 'tmux new -d -s exp1 "cd ~/proj && python train.py --config cfg.yaml > run.log 2>&1"'
ssh <gpu-host> 'tmux capture-pane -pt exp1 | tail -40'

# 方式 2：Slurm（共享集群）
ssh <gpu-host> 'cd ~/proj && sbatch --gres=gpu:h100:2 --time=4:00:00 run.sbatch'
ssh <gpu-host> 'squeue -u $USER; sacct -j <jobid> --format=JobID,State,Elapsed,MaxRSS'

# 方式 3：orx 在远端（推荐，若已装）
ssh <gpu-host> 'cd ~/proj && orx exp status <expId> --json'
ssh <gpu-host> 'cd ~/proj && orx exp run <expId> --backend local   # 或 slurm'
```

要点：
- **SSH ControlMaster** 把高频 `ssh` 的连接开销压到一次 RTT；Mac 睡眠会断，但远端 tmux/Slurm 不受影响。
- DSH 的 shell 有超时；长任务必须 `tmux`/`sbatch`/`orx` 异步化，然后轮询。
- **数据不落 Mac**：数据集/checkpoint/日志都在远端；Mac 只 `git` 代码、拉 metrics/摘要。
- 爱码士看不到本机仓库；如果它要参与代码，用 Hub 的文件工具或 git，不要给它挂 `~/code`。

### 5.3 Hub 部署

- `launchd` 常驻，`127.0.0.1:8787`；容器经 `host.docker.internal` 进来（实测可达）。
- 只给 Hermes 侧 `ask_harness`；`feishu_send` 给 DSH/Codex。
- token：Hermes 一个、DSH/Codex 一个；只存 hash。
- 审计：`~/.myagentdata/agent-hub/audit.jsonl`。

### 5.4 验收

1. 手机飞书："让 PC 看一下 GPU 服务器还剩多少显存" → 爱码士 → Hub → DSH → `ssh gpu nvidia-smi` → 回复。
2. DSH："把这个 diff 给爱码士看看" → `feishu_send` / `ask_harness` 反向。
3. 手机飞书："在 GPU 上起一个 4 小时的训练" → 爱码士 → DSH → `ssh gpu tmux ...` → 返回 job/session 名；完成后 DSH 推飞书。

---

## 6. T3b 详细设计（目标形态）

### 6.1 远程 Hermes 部署

| 步骤 | 要点 |
|---|---|
| 系统 | Ubuntu 22.04/24.04（官方 Tier 1 是最新 Ubuntu）；专用非 root 用户 `hermes`，无 sudo、不入 docker 组 |
| 安装 | 官方脚本 `curl -fsSL https://hermes-agent.nousresearch.com/install.sh \| bash`；`hermes doctor` |
| 飞书 | **新建飞书应用**（与现有爱码士不同 app_id）；`FEISHU_CONNECTION_MODE=websocket`（纯出站，无需公网） |
| 安全 | `FEISHU_ALLOWED_USERS=<owner open_id>`（非空）、`FEISHU_GROUP_POLICY=allowlist`、`FEISHU_REQUIRE_MENTION=true`、`.env` 600 |
| 常驻 | `sudo hermes gateway install --system`；`hermes gateway status`；`journalctl -u hermes-gateway -f` |
| 会话 | `sessions.auto_prune: true` + `retention_days: 90` + `vacuum_after_prune`（否则 state.db 会长到 GB 级） |
| 版本 | 远端与 Mac **不要长期混版本**；v0.23.x 默认"单网关多路复用"，v0.21.x 是"一 profile 一 gateway"，别照抄 |

> 资源：agent 本身不占 GPU；空闲约 0.5–1 GB 内存，峰值可能几 GB；给 2–4 GB / 2 核的 cgroup 或独立用户，别和训练共享同一 cgroup。

### 6.2 orx 同机（推荐）

- 在服务器装 **CLI**（musl 静态，不需要 glibc/FUSE；桌面 AppImage 才需要）。
- `ORX_DATA_DIR` 指到 **NVMe/scratch**；data dir 是 0700，存 `orx.db`、worktrees、run-logs、artifacts、agent homes。
- `orx compute default set local`：orx 已在 GPU 机，`local` 就是本机 GPU，最少活动部件。
- **launch 需要 `orx up` 的 loopback 服务**（源码推断）；headless `orx up` 在没有 run 时会自动退出。用 tmux/systemd 起 `orx up --no-open`，或按官方 `--remote` 方式。
- **数据增长的真实大头**：`worktrees/`（每个 chat 一份仓库）、`local-runs/`、`run-logs/`、`files/`（artifacts）。官方只清"每项目最新 3 个远端 run 目录"，worktrees/artifacts **不会自动清**；要自己归档/删旧。
- 通知：orx **没有 webhook 回调**；飞书侧只能轮询 `orx exp status`/`orx runs`，或 `ssh -L 4790` 后消费 `orx serve` 的 `/event` SSE（只读、无鉴权，必须 loopback/隧道）。

### 6.3 手机 → 远程 bot 的链路

```
手机飞书 → 远程 Hermes（WS 出站）
  → orx/Slurm/SSH（同机）
  → 本机 GPU + 数据
  → 结果/状态回飞书
```

- 不需要 Mac、不需要 Tailscale、不需要公网 IP。
- 需要：远程能出站到 `open.feishu.cn` / `msg-frontier.feishu.cn` 与模型 API。
- 模型 key 只放远程；Mac 不存。
- 现有爱码士不迁移（避免 19 GB 数据搬迁和 app_id 冲突）；新建一个 **GPU bot**，手机 @ 它。

### 6.4 Mac DSH 如何参与

- **代码**：git push/pull（Mac 与远端同一仓库）；不要用 sshfs 做训练 IO。
- **问一句**：`ssh gpu 'hermes -z "看一下 exp-123 的状态"'`（one-shot，返回文本）。
- **自动化**：远端 Hermes 开 A2A（或 api_server + peer），Mac DSH 用 A2A/HTTP 调；需 Tailscale/SSH 隧道，且只给 loopback/tailnet。
- **不需要**把 DSH 放到远端当飞书入口。

---

## 7. 为什么不让 DSH 当远程飞书入口

| 事实 | 影响 |
|---|---|
| DSH 官方 Feishu connector（0.2.3-alpha.2）是 **DSH → 飞书**（读写飞书文档/消息），**不是飞书消息驱动 DSH**；且只支持 macOS/Windows | 不能在 Linux GPU 服务器上"装个 connector 就接飞书" |
| `dsh web` 是**单 owner**、无多用户/无 logout；`/api` 是内部契约、无版本承诺 | 不适合给飞书 bot/调度器当稳定入口 |
| 社区 bridge（`hermes-dsh-bridge`、`dsh-session-inject`）依赖内部 service，版本一升就可能坏 | 可以玩，不宜作为生产入口 |
| DSH 官方稳定程序化面：ACP stdio、SDK JSON-RPC stdio、`dsh headless` 一次性进程 | DSH 适合做**远程 worker**，不适合做常驻聊天入口 |

**结论**：飞书入口用 **Hermes**（官方飞书网关、出站、成熟）；DSH 留在 Mac 做创作/编排，或作为远程一次性 worker。

---

## 8. 连接与存储

### 8.1 连接

| 方案 | 适用 | 备注 |
|---|---|---|
| **SSH + ControlMaster** | 已有 SSH 别名（你本机有 `jupyterhub.waterism.com`） | 零新增依赖；高频命令复用连接；Mac 睡眠会断，重开即可 |
| **Tailscale** | 多设备（Mac/手机/远程）互访、无公网 IP | 需两端安装；Serve 只开 tailnet；不建议 Funnel |
| **Cloudflare Tunnel + Access** | 必须给外部 webhook/无客户端访问 | 需域名；流量过 CF；大文件不宜 |

**若远程只给 SSH**：T1 足够；T3b 需要远程能出站飞书，SSH 本身不影响。

### 8.2 存储

- **数据集/checkpoint/日志留远端**：scratch 或对象存储（S3/OSS/HF Hub）。
- **Mac 只留代码 + 摘要**：metrics JSON、曲线 PNG、日志尾部；用白名单 rsync/rclone，不要全量同步。
- **orx data dir 放远端**：`worktrees/` 会随 chat 增长；`local-runs/`、`run-logs/`、`files/` 不会自动清；定期归档/删旧。
- **不要把 SQLite/orx data dir 放共享网络盘**：WAL/锁对网络 FS 不友好；同一 data dir 只能一个 engine。
- **对象存储兜底**：checkpoint 从远端 scratch → S3/OSS，永不经过 Mac。

---

## 9. 安全边界

### T1（Mac 编排）
- Mac 持 SSH key / orx 凭据；容器不挂 `~/.ssh`。
- Hub 只绑 127.0.0.1；容器 token 只能 `ask_harness`/`feishu_send`。
- DSH 的 `ssh` 用专用 deploy key（限定命令/主机），不要用日常主 key。
- 远端只给最小权限账号；别把 Mac 的 `docker.sock`/ssh-agent 转进去。

### T3b（远程 bot）
- 服务器同时有 Feishu secret + 模型 key；**agent 的 terminal 以运行用户身份执行，能读 `~/.hermes/.env`** → 一次提示注入可能外带 key。
- 专用非 root 用户；**训练任务用另一个用户**，agent 只通过固定脚本/队列触发；敏感目录对 agent 只读/不可见。
- `approvals.mode: manual`（或 smart）；危险命令硬黑名单；不要让 agent 自由拼 `sbatch`/`ssh`。
- 会话库定期 prune + VACUUM；监控 `state.db` 大小。
- 飞书 allowlist 非空；群聊仅 @；不要留空（不同版本文档口径不一致，留空可能是 pairing/开放）。
- 远程 bot 的飞书 app_id 与 Mac 爱码士**必须不同**（同一 app_id 同时只能一个实例）。

---

## 10. 分阶段落地

### P0（0.5 天）：确认远程环境

在远端跑（只读）：

```bash
ssh <gpu-host> 'uname -a; nvidia-smi; df -h; df -i; quota -s 2>/dev/null'
ssh <gpu-host> 'command -v tmux sbatch squeue systemctl; systemctl --user status >/dev/null && echo user-systemd-ok'
ssh <gpu-host> 'curl -s -o /dev/null -w "%{http_code}\n" https://open.feishu.cn/'
```

产出：远程是否允许长驻、是否有 Slurm、磁盘配额、能否出站飞书 → 选 T1 或 T3b。

### P1（1–2 天）：T1 最小闭环

- Hub：`ask_harness` + `feishu_send`；launchd；Hermes 爱玛士连上。
- DSH：`ssh gpu 'nvidia-smi'`、`tmux` 起任务、轮询。
- 验收：手机 → 爱玛士 → DSH → 远端 GPU → 飞书回复。

### P2（2–3 天）：orx 上远端

- 远端装 orx CLI；`ORX_DATA_DIR` 指 scratch；`orx compute default set local`。
- 起 `orx up --no-open`（tmux/systemd）；DSH `ssh gpu 'orx exp status/run'`。
- 验收：手机 → DSH → 远端 orx 提交/查询；结果推飞书。
- 数据治理：worktrees/artifacts 清理脚本；checkpoint 到对象存储。

### P3（约 1 周）：T3b 远程 GPU bot

- 新建飞书应用 → 远程装 Hermes → systemd → allowlist → 验证 WS 连上。
- orx 同机；手机直接 @ GPU bot；Mac 不参与。
- Mac DSH 用 `ssh gpu 'hermes -z'` 或 A2A/peer 参与。
- 验收：手机关掉 Mac（或 Mac 睡眠）仍能提交/查询 GPU 任务。

### P4（可选）：双 bot 协作

- Mac 爱玛士 ↔ 远程 GPU bot：A2A/peer；共享飞书群；代码 git 同步。

---

## 11. 方案对比

| | T1 Mac 编排 | T2 远程 worker | T3b 远程 bot | T4 双 bot |
|---|---|---|---|---|
| Mac 必须常开 | ✅ 是 | ✅ 是（控制面） | ❌ 否 | ⚠️ 取决于入口 |
| GPU/数据位置 | 远程 | 远程 | 远程（同机） | 远程 |
| 飞书入口 | Mac 爱玛士/爱码士 | Mac 飞书 agent | 远程新 bot | 两个 bot |
| 新增部署 | Hub + SSH | Hub + 远程 worker | 远程 Hermes + 飞书应用 | T3b + Mac 现有 |
| 断线/Mac 睡眠 | 任务在远端可继续，但控制中断 | 同左 | 不受影响 | 不受影响 |
| 存储压力 | Mac 仍存会话/日志（小） | Mac 小，远程大 | 全在远程 | 同 T3b |
| 安全面 | Mac 持 key；容器不持 | 远程持 key | 远程持 key + Feishu secret | 两套 |
| 适合 | 远程只给 SSH/Slurm；要 DSH 上下文 | 想保留 Mac 统一入口 | **算力/存储瓶颈 + 远程可长驻** | 个人 + 计算分离 |

---

## 12. 仍待确认

1. **远程到底是什么**：独占 GPU 机、共享登录节点、还是 JupyterHub？能否 `tmux`/`systemd --user`/`sbatch`？
2. **能否出站飞书**（`open.feishu.cn` / `msg-frontier.feishu.cn`）与模型 API？
3. **磁盘配额**：home 多少、scratch 多少、是否共享 FS？
4. **是否接受新增一个飞书 bot**（GPU bot），还是必须复用现有爱码士？
5. **Mac 是否必须常开**？如果经常睡眠，T3b 明显更稳。
6. **orx 是否已装/准备装**？远程 GPU 是 Slurm 还是 SSH 直连？
7. **数据现状**：数据集/checkpoint 现在在 Mac 还是已经在远端？迁移量多大？

---

## 13. 参考

**Hermes 远程部署/飞书**
- 安装：https://hermes-agent.nousresearch.com/docs/getting-started/installation
- 飞书：https://hermes-agent.nousresearch.com/docs/user-guide/messaging/feishu
- 网关/systemd：https://hermes-agent.nousresearch.com/docs/user-guide/messaging/
- Profiles/多网关：https://hermes-agent.nousresearch.com/docs/user-guide/profiles · https://hermes-agent.nousresearch.com/docs/user-guide/multi-profile-gateways
- 安全：https://hermes-agent.nousresearch.com/docs/user-guide/security
- Sessions/prune：https://hermes-agent.nousresearch.com/docs/user-guide/sessions

**DSH**
- Python SDK：https://github.com/deepseek-ai/deepseek-harness/blob/dsh-v0.2.2-rc.5/docs/user/guide/python-sdk.md
- Headless：https://github.com/deepseek-ai/deepseek-harness/blob/dsh-v0.2.2-rc.5/packages/bundle/headless/README.md
- Public deployments：https://github.com/deepseek-ai/deepseek-harness/blob/dsh-v0.2.2-rc.5/docs/user/guide/public-deployments.md
- 官方 Feishu connector（出站，mac/win）：https://github.com/deepseek-ai/deepseek-harness/blob/HEAD/packages/connector/feishu/README.md

**OpenResearch/orx**
- 仓库：https://github.com/alphaXiv/OpenResearch
- 安装：https://openresearch.sh/docs/install
- 计算：https://openresearch.sh/docs/compute
- 数据/存储：https://github.com/alphaXiv/OpenResearch/blob/main/arc/storage.md
- 远端：https://github.com/alphaXiv/OpenResearch/blob/main/arc/remote.md

**连接/执行/存储**
- SSH：https://man.openbsd.org/ssh_config
- Tailscale：https://tailscale.com/docs/features/tailscale-serve · https://tailscale.com/docs/features/tailscale-ssh
- Cloudflare Tunnel：https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/
- Slurm：https://slurm.schedmd.com/sbatch.html
- rclone：https://rclone.org/docs/
- MCP over SSH/HTTP：https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/stdio
- A2A：https://a2a-protocol.org/latest/specification/