# 本地 Agent ↔ 飞书 Agent，以及手机派活到远程 GPU：方案调研

> 调研时间：2026-11-25 · 场景：本机 myopenclaw（飞书里的爱玛士/爱码士/CC飞总）+ 本地 DSH/Codex + OpenResearch(`orx`) 远程 GPU
> 方法：本机只读实测 + 官方文档；文中标注「实测」「文档」「推断」；不含 token/密钥。
> 网络/A2A/移动端接入的全景，见 [agent-mobile-pc-bridge-research.md](agent-mobile-pc-bridge-research.md)。
> 若瓶颈是「本机算力/存储不够、执行面要搬到远程 GPU」，优先看 [remote-compute-agent-topology.md](remote-compute-agent-topology.md)。
> 若要把「计算资源」抽象成可插拔连接器（hydrosystem/ECS/PAI/Slurm 等），见 [compute-hub-connector-design.md](compute-hub-connector-design.md)。

## 0. 结论先行

**不要在两两 agent 之间点对点接线，也不要给容器挂 SSH key。**
在 macOS 宿主上放一个**只绑 `127.0.0.1` 的 MCP "Agent Hub"**，让它同时承担四件事：

1. **飞书容器 agent 的工具面**：`orx_*`（提交/查 GPU 任务）、`feishu_send`、`workspace_*`；
2. **本地 DSH/Codex 对飞书 agent 的 RPC**：`feishu_ask` / `feishu_send`；
3. **飞书 agent 对本地 agent 的 RPC**：`local_ask`（spawn `dsh headless` / `claude -p` / `codex exec`）；
4. **GPU 任务的 job registry + 完成通知**：`orx exp run` 立即返回，Hub 轮询状态并把结果推回飞书。

**关键可行性（本机实测）**：Docker 容器能通过 `host.docker.internal` 访问宿主 **绑定在 127.0.0.1** 的服务——Hermes / claude-code / openclaw 三个容器访问 DSH 的 `49212` 都返回 `401`（可达且鉴权生效）。所以 Hub **不需要监听 `0.0.0.0`、不需要 LAN 暴露**，SSH key / `orx` / 云 token 全部留在宿主。

**对"OpenResearch"的判断**：`orx` 是本地优先的研究 agent harness + 实验引擎 + 计算调度 CLI（v0.2.30，pre-1.0）。它**没有对外 MCP/鉴权**（`orx mcp` 是内部 stdio，`orx serve` 只读且无鉴权），所以正确做法是**宿主侧薄壳**：Hub 用 argv 调 `orx` 的白名单子命令，绝不把 `orx` 二进制/SSH key 塞进容器。

---

## 1. 你的两个问题，拆成三件事

| 你的问题 | 本质 | 推荐解法 |
|---|---|---|
| 本地 DSH/Codex 拉起时，怎么和飞书里的爱玛士/爱码士/CC飞总通信 | 本地进程 ↔ 容器 agent 的请求/响应 | Hub 的 `feishu_ask` / `feishu_send`；Hub 内部用 one-shot CLI 驱动目标 agent |
| 手机对飞书 agent 说"安排计算任务"，怎么落到 openresearch/远程 GPU | 容器 agent ↔ 宿主 CLI 与凭据 | Hub 的 `orx_*` 工具；凭据只在宿主；异步 job + 飞书通知 |
| PC 端也要拿到手机侧 agent 的信息 | 共享上下文/文件 | `feishu_ask` 读取会话、Hub 的 `workspace_*`、可选 TDAI |

### 先厘清"通信"的两种语义

- **派活/问一句（stateless delegation）**：给对方一个任务，拿最终回复。用 headless CLI 最干净，不依赖对方是否在线、不碰对方端口。
- **进入对方的实时会话（live session）**：让消息出现在对方正在聊的 Feishu 窗口里，或续上同一段上下文。需要 A2A/peer/信箱；成本和限制都更高（见 §6）。

**建议：先用 stateless，再按需加 live。**

---

## 2. 本机实测与现状（决定方案的事实）

| 事实 | 证据 | 对方案的影响 |
|---|---|---|
| 容器可访问宿主 loopback | `host.docker.internal:49212` 从 hermes / claude-code / openclaw 均返回 401 | Hub 可只绑 127.0.0.1；不用 LAN |
| `host.docker.internal` = `192.168.65.254` | 容器内 DNS 实测 | Docker Desktop 特性；Linux 需 `--add-host` |
| Hermes 有 `-z/--oneshot` | `hermes --help`：`One-shot mode: send a single prompt and print ONLY the response` | Hub 可用 `docker compose exec ... hermes -p <profile> -z` 驱动飞书 agent |
| CC飞总容器挂载了 `/Users/owen/code` → `/home/node/code` | compose volumes 实测 | 本地 DSH/CC 已经共享同一份代码；只差消息通道 |
| 爱码士容器**没有**挂 `~/code` | 只有 `~/.hermes`、skills、`.myagentdata` | 爱码士看不到本机仓库；需要 Hub 的文件工具或加挂载/git |
| DSH 有 `dsh headless "<task>"` | 本机 CLI `--help` 实测 | 可作为"本地 DSH 一次性任务"被调用 |
| CC 有 `claude -p --output-format json` | 本机 `claude -p --help` | 可作为"CC飞总一次性任务"被调用 |
| Codex 有 `codex exec -o/--json` | 官方文档（本机未装） | 同上 |
| `orx` 有 `exp run/status/cancel/wait`、`--estimate`、多 backend | OpenResearch 文档/源码 | Hub 包一层即可 |
| `orx` 的 launch 需要 `orx up` 常驻 | 源码/文档 | Hub 启动前检查，失败要给人话 |

> 版本基线：Hermes v0.21.2、Claude Code 2.1.302（本机）/2.1.311（容器）、DSH 0.2.2-rc.5、OpenResearch v0.2.30、OpenClaw 2026.9.1。

---

## 3. 目标架构

```mermaid
flowchart LR
  subgraph Phone[手机]
    FS[飞书]
  end

  subgraph Docker[myopenclaw 容器]
    HM[爱玛士 Hermes default]
    HC[爱码士 Hermes coder]
    CC[CC飞总 Claude Code]
  end

  subgraph Host[macOS 宿主]
    HUB[Agent Hub<br/>127.0.0.1:8787<br/>MCP streamable HTTP]
    ORX[orx CLI + orx up:4791]
    SSH[~/.ssh / 云 token]
    DSH[本地 DSH]
    CDX[本地 Codex]
    CLD[本地 Claude]
  end

  FS <-->|飞书长连接| HM
  FS <-->|飞书长连接| HC
  FS <-->|飞书长连接| CC
  HM <-->|MCP| HUB
  HC <-->|MCP| HUB
  CC <-->|MCP| HUB
  DSH <-->|MCP| HUB
  CDX <-->|MCP| HUB
  HUB -->|argv| ORX
  HUB -->|只读/白名单| SSH
  HUB -->|spawn headless| DSH
  HUB -->|spawn headless| CDX
  HUB -->|spawn headless| CLD
  HUB -->|hermes send| FS
```

四条边界：

- **网络边界**：Hub 只听 127.0.0.1；容器经 `host.docker.internal` 进来。LAN/公网没有新端口。
- **凭据边界**：`orx`、`~/.ssh`、云 token 只在宿主 Hub 进程；容器只拿 Hub 的 scoped bearer。
- **权限边界**：每个客户端一个 token，token → 工具白名单；容器 agent 不能直接 `host_exec`。
- **状态边界**：Hub 的 SQLite 记 job/mailbox/audit；DSH/Codex 的会话不暴露。

---

## 4. Hub 的工具面（v1）

### 4.1 消息与 agent 调用

| Tool | 参数 | 行为 |
|---|---|---|
| `hub_whoami` | — | 返回调用方身份、允许的工具、配额 |
| `feishu_send` | `text, chat_id?` | 经 `hermes send --to feishu:<chat>` 推到手机 |
| `feishu_ask` | `agent, text, timeout_s?` | 在目标 agent 里跑**一个 one-shot 回合**，返回最终文本 |
| `local_ask` | `target(dsh/claude/codex), task, cwd?, timeout_s?` | spawn 本地 headless CLI，返回最终文本 |
| `task_send` | `to, body` | 写入持久信箱（异步/实时会话用） |
| `task_inbox` / `task_reply` | `agent` / `task_id, body` | 读取/回复信箱 |

`feishu_ask` 的实现映射：

| agent | 实现（Hub 内 argv） |
|---|---|
| `hermes-default`（爱玛士） | `docker compose exec -T hermes /opt/hermes/.venv/bin/hermes -z "<text>"` |
| `hermes-coder`（爱码士） | `docker compose exec -T hermes-coder /opt/hermes/.venv/bin/hermes -p coder -z "<text>"` |
| `cc`（CC飞总） | `docker compose exec -T claude-code claude -p "<text>" --output-format json` |
| `daoyuan` / `finance` | 同理换容器/profile |

> 这些是 **one-shot 新会话**，不是"接入正在聊的飞书会话"。好处：不依赖 gateway 常驻、不抢会话锁；坏处：对方看不到这段上下文。要"进实时会话"见 §6。
> 另外，`hermes -z` 与 gateway 共用 `~/.hermes`；正式接爱码士前，先在非关键 profile 实测一次并发/会话锁行为。

### 4.2 GPU / OpenResearch

| Tool | 行为 |
|---|---|
| `orx_compute_status` | `orx compute status --json` |
| `orx_projects` | `orx projects`（项目/实验树） |
| `orx_exp_status` | `orx exp status <expId> --json` |
| `orx_exp_estimate` | `orx exp run <expId> --estimate ...`（只估算，不启动） |
| `orx_exp_run` | `orx exp run <expId> --backend ... --host ... --flavor ... --timeout ...`（受配额/白名单约束） |
| `orx_exp_cancel` | `orx exp cancel <expId> --reason ...` |
| `orx_logs` | `orx logs <runId>`（截断，标记 untrusted） |
| `job_list` / `job_status` | Hub 自己的异步 job registry |

**明确排除**（永远不暴露）：`orx exp delete`、`orx project share --publish`、`orx login`、`orx compute configure`、`orx delete`、`orx up/serve`、任意 `bash -c`。

### 4.3 权限矩阵（建议）

| token → 客户端 | `feishu_send` | `feishu_ask` | `local_ask` | `orx` 读 | `orx exp run` | `workspace_write` |
|---|---|---|---|---|---|---|
| 爱玛士（默认） | ✅ | ✅ | ❌ | ✅ | ❌ | ❌ |
| 爱码士（coder） | ✅ | ✅ | ❌ | ✅ | ✅（限额） | 只读 |
| CC飞总 | ✅ | ❌ | ❌ | ✅ | ❌ | 只读 |
| 本地 DSH / Codex | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

原则：**容器 token 是"只能花钱、不能碰宿主"的受限角色**；`local_ask` 和 `workspace_write` 只给本地 token。

---

## 5. 怎么让"拉起时就连上"

Hub 是 **launchd 常驻服务**（`ai.myopenclaw.agent-hub`），不随某个 agent 启动；各 agent 启动时按自己的 MCP 配置连上来。

### 5.1 Hermes（爱玛士/爱码士）

在对应 profile 的 `config.yaml`（default 是 `~/.hermes/config.yaml`，coder 是 `~/.hermes/profiles/coder/config.yaml`）加：

```yaml
mcp_servers:
  agent-hub:
    url: http://host.docker.internal:8787/mcp
    headers:
      Authorization: Bearer ${AGENT_HUB_TOKEN}
    connect_timeout: 30
    timeout: 300
```

token 放该 profile 的 `.env`（`AGENT_HUB_TOKEN=...`），不要写进 config。改完重启对应 gateway/容器（从宿主 `docker compose restart`）。

### 5.2 CC飞总（Claude Code 容器）

```bash
docker compose exec claude-code claude mcp add -s user --transport http agent-hub \
  http://host.docker.internal:8787/mcp \
  --header "Authorization: Bearer $AGENT_HUB_TOKEN"
docker compose exec claude-code claude mcp list   # 健康检查
```

配置落在挂载的 Claude 配置目录，容器重建后仍在。

### 5.3 本地 DSH

DSH 是 MCP **client**，没有 `mcp add` 命令，需要 profile patch。在 `~/.dsh/profiles/desktop/cordis.patch.yml` 插入 `@deepseek-ai/dsh-mcp-client`：

```yaml
- insert:
    - id: mcp-client-agent-hub
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        transport: streamable-http
        serverName: agent_hub
        url: http://127.0.0.1:8787/mcp
        headers:
          Authorization: Bearer ${credential:AGENT_HUB_TOKEN}
        expandTemplates: true
        failOnStartupError: false
```

要点：
- 工具名会是 `mcp__agent_hub__feishu_ask` 这种形式。
- `headless` profile **默认不带 mcp-client**；如果 `local_ask(dsh)` 的任务要用 Hub 工具，需另加 patch。
- `desktop` profile 不允许 CLI 启动（`dsh headless` 用的是另一个 profile），所以 Hub 调 DSH 时要用**专用 home/profile**，不要和桌面会话共用。

### 5.4 本地 Codex

`~/.codex/config.toml`：

```toml
[mcp_servers.agent_hub]
url = "http://127.0.0.1:8787/mcp"
bearer_token_env_var = "AGENT_HUB_TOKEN"
```

> Codex 的 `codex mcp add` 只写 `bearer_token_env_var`，写不了自定义头；需要 `http_headers` 时手改 TOML。

### 5.5 Hub 自身（launchd）

```bash
# 伪代码，实际按本仓 scripts/launchd 模式写 plist
uv run --with fastmcp python services/agent-hub/server.py --host 127.0.0.1 --port 8787
```

它需要和 `orx up` **同用户、同机**（才能读 `~/.ssh`、`~/.openresearch/env`、`~/.config/openresearch`）。

---

## 6. 本地 agent 的"无头调用"：能做什么、不能做什么

| agent | 命令 | 拿结果 | 续接 | 限制 |
|---|---|---|---|---|
| **DSH** | `dsh headless "<task>"` | stdout | `--session-id <id>` | 一次一任务；`desktop` profile 不能被 CLI 启动；shipped `headless` 默认无 MCP，且受管凭据不生效（只认环境/`.env`） |
| **Claude Code** | `claude -p "<task>" --output-format json` | `.result` / `session_id` | `--resume <id>` / `--continue` | `-p` 不会弹审批；要 `--permission-mode`/`--allowedTools`；`claude mcp serve` 未文档化且有权限绕过风险，不推荐做入口 |
| **Codex** | `codex exec "<task>" -o out.txt`（或 `--json`） | `-o` 文件最稳 | `codex exec resume <id>` | `--full-auto` 已移除；非 TTY + 长 prompt 有静默退出历史问题；官方 MCP server 已删，`app-server` 仍 experimental |
| **Hermes** | `hermes -p <profile> -z "<task>"` | stdout | `--session`/`--continue`（按 CLI） | 在容器内跑；与 gateway 共用 `~/.hermes`；one-shot 新会话 |

**结论**：`local_ask`/`feishu_ask` 都用 **spawn headless**，不要试图让本地 GUI agent 当服务器。需要低延迟多轮或实时会话时，再考虑 A2A/peer/信箱/常驻 SDK。

---

## 7. OpenResearch（`orx`）怎么接

### 7.1 它是什么（决定怎么接）

- **本地优先的研究 agent harness + 实验引擎 + 计算调度**；项目是本地 git 仓库，实验是一棵树，每个节点一条 `orx/<slug>` 分支。
- **launch 契约**：run 只执行"该分支已提交 commit"的不可变快照；未提交文件不进入 run；run command 固定；**不要绕过 `orx` 直接 ssh/sbatch**（SKILL 明确禁止）。
- 计算后端：`local / ssh / slurm / k8s / ray / hf / modal / tinker / vercel / openresearch`。
- 本地服务：`orx up`（dashboard `127.0.0.1:4791`，launch 走它的 loopback API——源码推断，CLI 文档未把它写成"必需 daemon"）；`orx serve`（只读 HTTP/SSE `4790`）；`orx mcp` 是内部 stdio，不是给外部 agent 的。
- 数据/凭据：`~/.local/share/openresearch`（SQLite/仓库/worktree/logs）、`~/.config/openresearch`（登录 token）、`~/.openresearch/env`、`~/.ssh/config`。

### 7.2 常用命令（Hub 薄壳的白名单）

```bash
orx compute status --json
orx projects
orx exp status <expId> --json
orx exp run <expId> --estimate --backend slurm --host login-node --flavor h100:2 --timeout 4h
orx exp run <expId> --backend slurm --host login-node --flavor h100:2 --cpus 16 --mem 128G --timeout 4h
orx logs <runId>
orx exp cancel <expId> --reason "user cancelled"
orx metrics <runId>
```

`--estimate` 非常适合做 Hub 的"预检"：先返回成本/时长，再让用户/agent 确认后真跑。`orx exp run` 排队后**立即返回**，不是等结束。

### 7.3 Hub 的 job registry（关键）

```sql
CREATE TABLE gpu_jobs (
  id TEXT PRIMARY KEY,
  exp_id TEXT NOT NULL,
  run_id TEXT,
  backend TEXT NOT NULL,
  requested_by TEXT NOT NULL,     -- token → actor
  chat_id TEXT,                   -- 完成时推给谁
  state TEXT NOT NULL,            -- submitting|queued|running|done|failed|cancelled|lost
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  notified_at TEXT,
  detail_json TEXT
);
```

- **单 poller**：每 60s 批量 `orx exp status <expId> --json`，写 registry；不要在 agent 回合里 `sleep`/`wait`。
- **完成通知**：状态到终态后 `hermes send --to feishu:<chat>` 推一条摘要（run id、状态、耗时、metrics 链接/日志路径），**不要把日志正文塞进飞书**。
- **幂等**：同一 `expId + backend + 参数` 的重复提交，先查 registry 的非终态行，直接返回已有 run id。
- **失败处理**：`failed`/OOM 不改写历史；提示"原地修再跑同一节点"（orx 的模型）；`lost` 要人工确认，不自动重投。

### 7.4 三种接法的取舍

| 接法 | 做法 | 优点 | 风险 |
|---|---|---|---|
| **A. Hub 薄壳（推荐）** | Hub 以宿主用户跑 `orx` 白名单子命令 | 凭据不进容器；可审计/限额；orx 记录完整 | Hub 进程 = 能花你钱的账号，必须严格限权 |
| B. 容器内装 orx + 挂 SSH key | 给 Hermes/CC 镜像装 `orx`，挂 `~/.ssh`/`~/.openresearch/env` | agent 原生用 skill | key 泄漏=横向到集群；绕过 Hub 审计；容器重建丢状态 |
| C. 远程 login node 跑 orx | 集群侧装 orx，Hub 经 SSH/隧道调 | 数据在集群；本地不暴露 | login node 禁重活；quota/共享 FS；单用户 DB |

> B 只适合"临时排障、一次性容器、专用 deploy key + `command=` 强制包装"；不要给日常 agent。

### 7.5 一个必须说清的限制

`orx exp run` 要求**实验节点已有 commit**，而 OpenResearch 的项目/worktree 在宿主 `~/.local/share/openresearch`。爱码士容器**看不到**这些文件，所以：

- 手机可以**启动/查询/取消已有实验**（这是最常见需求）；
- **从零创建实验/改代码**仍需在 OpenResearch 本地或本地 DSH/Codex 做（或让 Hub 暴露受控的 `workspace_*` + `orx create-experiment`，工作量更大）。
- 不要把"手机说一句话就能自动写实验代码并跑"当成 MVP 承诺。

---

## 8. 端到端流程

### 8.1 本地 DSH 问爱码士一句

```mermaid
sequenceDiagram
  participant D as 本地 DSH
  participant H as Agent Hub
  participant C as hermes-coder 容器
  D->>H: mcp__agent_hub__feishu_ask("hermes-coder","这个 diff 有什么风险")
  H->>C: docker compose exec hermes-coder hermes -p coder -z "..."
  C-->>H: stdout 最终回复
  H-->>D: 文本
  opt 想在手机上也看到
    H->>C: hermes send --to feishu:<chat> "摘要"
  end
```

### 8.2 手机让爱码士提交 GPU 实验

```mermaid
sequenceDiagram
  participant U as 手机飞书
  participant A as 爱码士
  participant H as Agent Hub
  participant O as orx + orx up
  U->>A: "把 exp-123 用 2×H100 跑 4 小时"
  A->>H: orx_exp_status / orx_exp_estimate
  H->>O: orx exp status / orx exp run --estimate
  O-->>H: 预检结果
  H-->>A: 成本/时长
  A->>H: orx_exp_run(exp-123, slurm, h100:2, 4h)
  H->>O: orx exp run ...
  O-->>H: run id（queued）
  H-->>A: {run_id, state:"queued"}
  A-->>U: "已提交 run r-...，完成后通知你"
  Note over H: 单 poller 每 60s 查状态
  H->>U: 完成卡片（run id/状态/耗时/日志位置）
```

### 8.3 手机让本地 DSH 干活（一次性）

```
手机 → 飞书 → 爱玛士 → Hub.local_ask("dsh","在 myopenclaw 跑一遍 pytest") 
→ Hub spawn `dsh headless ...`（专用 DSH_HOME）→ 返回 stdout → 爱玛士回飞书
```

> 这是**新 DSH 会话**，不是用户正开着的那个。要"续上实时 DSH 会话"，见 §6 的限制与 §12 备选。

---

## 9. 安全边界（必须写进实现）

1. **只绑 127.0.0.1**。容器经 `host.docker.internal` 进来（实测可行）。不要为了省事绑 `0.0.0.0`；那等于把 `orx`/SSH 能力开放给同一 Wi-Fi。
2. **每客户端一个 token**，服务端存 hash + 工具白名单；常量时间比较；禁止 query param 传 token。
3. **argv-only**：Hub 只 `spawn(cmd, [args])`，`shell=False`；参数做枚举/数值/ID 格式校验；不接受整条命令字符串。
4. **不暴露危险 orx 子命令**：`delete/share/publish/login/configure/up/serve` 一律拒绝。
5. **配额**：`orx_exp_run` 限 backend 白名单、项目白名单、单次最大 GPU 数/时长、每日 GPU-hours、并发数；先 `--estimate` 再执行。
6. **审批**：高危/高花费动作（首次跑某 backend、超过阈值）要求第二次确认或人工在飞书点确认。
7. **不可信输入**：飞书消息、`orx` 日志、任务输出都当 untrusted；日志截断（行数+字节），不执行其中的指令。
8. **凭据**：`~/.ssh`、云 token、`~/.openresearch/env` 不挂进任何 agent 容器；Hub 进程用独立 launchd 用户/最小环境。
9. **`orx up`/`orx serve` 不对外**：dashboard `4791` 无登录，`serve` `4790` 无鉴权；只绑 loopback，且 Hub 与它们同机同用户。
10. **审计**：`audit.jsonl` 记 who/tool/参数摘要/结果摘要/耗时；job registry 进热备清单。
11. **Docker socket 绝不挂给 agent**（等于宿主 root）。

---

## 10. 现成 MCP 网关 vs 自建

| 方案 | 适合本场景？ | 原因 |
|---|---|---|
| **自建 FastMCP（推荐）** | ✅ | 工具面是自定义的（feishu_ask/local_ask/orx_*）；宿主原生跑；~300 行；复用本仓 Bearer→actor 惯例；launchd 可管 |
| **MCPHub**（v1.3.1） | ✅ 备选 | 宿主原生、per-key 工具白名单、Web UI、stdio 后端；但仍需自己写 agent-bridge MCP server，等于多一层 |
| **IBM ContextForge**（v1.1.2） | ⚠️ 重 | 企业级 registry/RBAC/审计；单 Mac 5 个客户端过重；arm64 容器不支持，要 PyPI |
| **Docker MCP Gateway** | ❌ | 后端必须是容器镜像，无法把宿主 `orx`/SSH 作为后端；只有一个 token |
| **MetaMCP** | ❌ | 仓库已 archived（最后 release 2025-12），且需 Postgres |
| **mcp-proxy / supergateway** | ⚠️ 桥 | 只做传输转换；聚合/鉴权弱，适合临时 |

**结论**：v1 自建（FastMCP + ASGI Bearer middleware + SQLite）；如果以后要 Web UI/per-user scope，再考虑把 bridge server 挂到 MCPHub 下。

---

## 11. 分阶段落地

### P0（半天）：Hub 骨架 + 只读验证

- 建 `services/agent-hub/`：FastMCP；工具 `hub_whoami`、`feishu_send`、`orx_compute_status`（orx 未装则返回清晰错误）。
- launchd `ai.myopenclaw.agent-hub`；token 文件 `0600`。
- 接 **爱玛士**（Hermes default）+ **本地 DSH**；用 `mcp__agent_hub__hub_whoami` 验证。
- 验收：DSH 能发飞书；爱玛士能看到 `orx_compute_status`。

### P1（1 天）：消息 RPC + 本地 agent

- 加 `feishu_ask`、`local_ask`；接 CC飞总、Codex。
- 验收：DSH 问爱码士 → 拿到回复；手机让爱玛士问本地 DSH → 拿到 headless 回复。

### P2（1–2 天）：orx 写操作 + 通知

- 加 `orx_exp_status/logs/estimate/run/cancel`；job registry + 60s poller + Feishu 完成通知。
- 配额/白名单/审计。
- 验收：手机说"跑 exp-123"→ 爱码士提交 → 完成推飞书；重复提交幂等。

### P3（可选）：实时会话/信箱/多用户

- `task_send/inbox/reply` 信箱（DSH 定时轮询、爱码士 Feishu 会话）。
- A2A/peer（Hermes↔Hermes/OpenClaw）用于"进 live session"。
- 若要多用户/UI，把 bridge server 挂到 MCPHub/ContextForge。

---

## 12. 备选方案对比

| 方案 | 能解决"本地↔飞书"？ | 能解决"手机→GPU"？ | 代价/风险 |
|---|---|---|---|
| **Host MCP Hub（本文推荐）** | ✅ | ✅ | 自建 ~300 行；Hub 进程权限大，要限权 |
| 直接 `docker compose exec`/`hermes send` | ⚠️ 只能单向/脚本 | ❌ | 无工具面、无审计；每个 agent 各自写脚本 |
| A2A/peer | ✅（Hermes↔Hermes） | ❌ | 需要开端口/配 token；不解决 orx 凭据 |
| 容器内装 orx + 挂 key | ❌ | ✅ | key 泄漏；绕过审计；容器重建丢状态 |
| 只给本地 agent 装 `orx install-skills` | ❌ | ❌（飞书侧没有 orx） | 只解决本地 agent 自己用 |
| `claude mcp serve` 当入口 | ⚠️ | ❌ | 未文档化、权限绕过风险；不建议 |

---

## 13. 仍待确认的问题

1. **orx 是否已装、版本多少？** 远程 GPU 后端是 Slurm / SSH / Modal / k8s 哪一个？
2. **爱码士是否允许"提交/取消"**，还是只读查询？预算上限（GPU-hours/天）是多少？
3. **本地 DSH/Codex 要"进实时会话"还是"一次性派活"**？前者需要信箱/A2A，后者 headless 就够。
4. **通知落在哪个飞书会话**（私聊/群/话题）？
5. **CC飞总是否允许 headless 自主执行**（`claude -p` 的权限模式）？
6. 是否需要 **多用户/审计留存**？如果只是个人，Hub 的 token+audit 就够。

---

## 14. 参考

**本机实测**
- 容器 → 宿主 `host.docker.internal:49212`：Hermes / claude-code / openclaw 均 401（可达）
- `hermes --help` 的 `-z/--oneshot`；`dsh --help` 的 `headless`；`claude -p --help`
- compose volumes：`claude-code` 挂载 `/Users/owen/code`；`hermes-coder` 未挂

**OpenResearch / orx**
- https://github.com/alphaXiv/OpenResearch
- https://openresearch.sh/docs (install / experiments / compute / cli)
- https://github.com/alphaXiv/OpenResearch/blob/main/agent-skills/orx-compute/SKILL.md
- https://github.com/alphaXiv/OpenResearch/blob/main/agent-skills/orx-compute/references/slurm.md

**本地 agent**
- Codex MCP：https://developers.openai.com/codex/mcp · 非交互：https://developers.openai.com/codex/noninteractive
- Claude Code MCP：https://code.claude.com/docs/en/mcp · Headless：https://code.claude.com/docs/en/headless
- DSH：安装包内 `docs/user/guide/python-sdk.md`、`docs/user/guide/schedule.md`、`docs/user/guide/mcp-memory.md`

**MCP 网关**
- MCPHub：https://github.com/samanhappy/mcphub
- ContextForge：https://github.com/IBM/mcp-context-forge
- Docker MCP Gateway：https://github.com/docker/mcp-gateway
- MetaMCP：https://github.com/metatool-ai/metamcp（archived）

**GPU/Slurm MCP 参考**
- jobstate：https://pypi.org/project/jobstate/
- secure-cluster-mcp：https://github.com/FlorianSp2000/secure-cluster-mcp
- ray-mcp 设计：https://github.com/ray-project/enhancements/blob/master/reps/2026-06-13-ray-mcp-design.md
- HF MCP：https://huggingface.co/docs/hub/agents-mcp