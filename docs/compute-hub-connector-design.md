# 计算连接器 / Compute Hub 架构设计调研

> ⚠️ **2026-12-17 状态：等待更新。** `myloop` 已改名为 **`myruntime`**；本稿基于旧命名与旧分析，**暂缓据此落地**。
> 待收到用户的 PPT 与周六汇报（最新分析）后，再对齐命名、模块归属与架构，再更新本文。
>
> 调研时间：2026-11-25 · 背景：Mac 算力/存储不足；已有阿里云 ECS + OSS；GPU ECS 按需；hydrosystem 是执行引擎；希望"agent 不管在哪，都能连到计算资源"
> 方法：本机只读实测 + 官方文档 + 本机 `myloop`/`hydrosystem` 既有契约；标注「文档」「实测」「推断」；不含 token/密钥。

## 0. 结论先行

**你的直觉是对的：把"计算资源"抽象成连接器（Provider），让所有 agent 连一个稳定的 Compute Hub，比"每个 agent 分别对接每台机器"简单一个数量级。**
但有一个关键修正：

> **hydrosystem 应该是 Provider，不是 Hub。**
> Hub 只做"鉴权、注册、排队、路由、配额、审计、事件"；hydrosystem 继续做"数据授权、模型执行、内容寻址产物、模型评估预算账本"。
> 一旦让 hydrosystem 兼任 Hub，就会出现**两个调度器、两本账**——这正是 `myloop/docs/decisions/0001-hydrosystem-as-execution-engine.md` 明确要避免的。

**一句话架构**：

```
任意 agent（Mac DSH / 云上 Hermes / 手机飞书 bot / Codex / Claude）
        │  MCP（主）/ REST（日志/产物）/ A2A（可选 v2）
        ▼
Compute Hub（薄控制面：注册表 + 队列 + 状态机 + 鉴权 + 配额 + 审计 + 事件）
        │  Provider 接口（capabilities/submit/status/logs/cancel/release/estimate）
        ▼
Providers：hydrosystem · 本地 Mac · GPU ECS 按需 · PAI-DLC · SSH/Slurm · K8s
        │
        ▼
数据面：OSS（输入/产物/日志引用）+ 各 provider 本地 scratch
```

**为什么更简单**：
- 集成从 **N 个 agent × M 个资源** 变成 **N + M**；
- agent 不需要知道 GPU 在哪、怎么开机、怎么连 SSH；只需要 Hub URL + token；
- 新增资源 = 新增一个 Provider，不动 agent；
- GPU 可以按需起停，Hub 负责供给/回收；
- 鉴权/配额/审计集中在一处；
- 社区版可以只发布 Hub + Provider SDK，资源方自己接。

**代价**：多一个常驻服务（Hub）要运维；Provider 适配器有状态机/资源泄漏/对账问题；数据面要设计 OSS 引用。**但这些都是可控的，且比"每个 agent 一套脚本"更可维护。**

---

## 1. 先把角色摆清楚

| 角色 | 负责 | 不负责 |
|---|---|---|
| **Agent**（DSH/Hermes/OpenClaw/Codex/Claude/飞书 bot） | 理解意图、决定"要跑什么"、调用 Hub 工具、把结果讲给人 | 不开机器、不拿云 AK、不直连 GPU |
| **Compute Hub** | 注册表、任务队列、状态机、鉴权、配额、审计、事件、路由 | 不跑模型、不算指标、不记第二本预算账 |
| **Provider / Connector** | 把 Hub 的任务翻译成具体后端动作（起 ECS、调 DLC、跑 hydrosystem、SSH/Slurm） | 不决定"该跑什么" |
| **数据面（OSS）** | 输入、checkpoint、产物、日志的持久层 | 不当消息总线、不挂 SQLite |
| **hydrosystem** | 数据/模型授权、模型执行、内容寻址产物、模型评估预算账本 | 不做通用调度、不做多资源路由、不做 agent 接入 |

### 1.1 为什么 hydrosystem 不能当 Hub

`myloop` 的决策记录已经把边界写死：

- MyLoop 拥有：研究问题、假设、预注册标准、**人类 spend gate**、不可变 iteration record、独立指标复算；
- hydrosystem 拥有：数据/模型是否可跑、模型执行、任务复用、**权威预算账本**、内容寻址产物；
- **不要复制引擎账本**，不要从 MyLoop 改 hydrosystem，不要用第二份 ledger。

如果 hydrosystem 兼任 Hub：
- 它要新增通用资源注册/队列/多租户/鉴权/审计；
- 它会与自己的 model-evaluation 账本产生"第二本账"；
- 它会把领域逻辑（profile、NPZ、NSE、预算单位）泄进调度层；
- 社区版用户想接自己的 GPU/集群时，会被迫理解 hydrosystem 的领域模型。

**正确做法**：Hub 把 hydrosystem 的请求当作**不透明 payload**转发；hydrosystem 返回什么账本/产物，Hub 只存**引用**，不重算、不记账、不解释 NPZ。

### 1.2 myloop 做 Hub 模块：可以，但要独立子包

**结论：可以，但不要放进 `src/myloop/research`。** 用 `packages/hub`（或独立仓 `myloop-hub`）承载，`myloop` 核心保持 "no scheduler / no job queue"。

理由：
- `myloop/AGENTS.md` 明确："There is no scheduler here, no job queue, and no autonomous execution loop."；Hub 是有状态、长驻、要鉴权/审计/升级的基础设施，生命周期和研究循环不同。
- Hub 需要独立安全边界（token、配额、provider 凭据）和独立发布节奏；混进 research 包会让"记录不可变"的测试/审计变复杂。
- myloop 仍按 decision 0001 直连 hydrosystem；Hub 是**其他 agent 的入口**，也是可选的多用户/多节点控制面。myloop 要用就当客户端，不 import hub 内部。

目录建议：

```
myloop/
  src/myloop/            # research loop，保持无 scheduler
  packages/hub/          # myloop-hub: FastAPI/MCP + provider SDK
  packages/hub-providers/hydrosystem/
```

或独立仓 `myloop-hub`，myloop 只依赖 `myloop-hub-client`。社区版可以把 hub 作为**可选组件**发布。

### 1.3 从 Co-Scientist / Coscientist 借什么（先澄清两个系统）

- **Google Co-Scientist**（Nature 2026；arXiv 2502.18864）：Gemini 多智能体；Supervisor + Generation/Reflection/Ranking/Evolution/Proximity/Meta-review；核心是**异步任务执行框架 + worker queue + context memory + Elo 锦标赛 + test-time compute scaling + human-in-the-loop + safety**。
- **CMU Coscientist**（Nature 2023）：GPT-4 + Planner + 4 类命令（Google 搜索 / Python 执行 / 文档检索 / 实验机器人）；单 agent 工具循环 + 文档 embedding + 机器人闭环。核心是**工具命令化 + 计划/执行分离 + 实验即工具**。
- 二者不是同一个系统；都对我们有启发，但用途不同。

| 它们的机制 | 我们的对应物 | 借什么 | 不借什么 |
|---|---|---|---|
| Supervisor + worker queue + 异步任务 | Hub 的 dispatcher/队列 | 提交即返回、worker 异步执行、任务依赖、失败重试 | 不做 hypothesis 生成/辩论 |
| Context memory（统计/状态/历史） | Hub DB + provenance | 任务/产物/事件可追溯；只给 agent 蒸馏状态 | 不把聊天全文塞进 Hub |
| Tool registry + 文档检索 | Provider capabilities + resources/runbooks | 类型化工具 + 文档资源；agent 不必懂后端 | 不做任意 shell |
| Ranking/Elo 锦标赛 | 可选 `evaluation` 服务 / batch jobs | 多候选并行 + 结果排序（超参/多模型） | 不放进 Hub 核心 |
| Reflection/Meta-review | myloop 的 criteria/cross-check | 预注册标准 + 独立复算 | 不让 Hub 判断科学结论 |
| Human-in-the-loop | `estimate → submit → 人工批准` | 昂贵/危险任务需人确认；反馈可回写 | 不阻塞普通短任务 |
| Test-time compute scaling | 并发任务/批量 fan-out | 配额内并行；按预算扩缩 | 不做无界自动扩张 |
| Coscientist 的 4 类命令 | Provider 的 typed tools | 搜索/执行/文档/实验各自类型化 | 不给通用命令透传 |
| Planner/Executor 分离 | Agent 规划 / Hub 执行 | 职责清晰；Hub 不替 agent 决定研究 | Hub 不做 LLM 规划 |

**对设计的直接增量（MVP 就要）**：
1. **异步队列**：submit 立即返回，worker 后台执行；不要一个 tool call 等 4 小时。
2. **任务依赖**：`depends_on`（preflight → calibrate → validate）；首版可只支持链式。
3. **context/provenance**：job/task/artifact/engine_commit/request_hash 全落库；agent 查蒸馏状态。
4. **human gate**：`estimate` 后可选 `approve`；昂贵 GPU 任务默认要确认。
5. **typed tools**：不要 `run_shell`；provider 提供结构化命令模板。
6. **可选 evaluation/ranking**：批量任务结果按指标排序；独立服务，不塞进 Hub 核心。

---

## 2. 四层架构

### 图 0：一句话（先看这张）

```mermaid
flowchart LR
  A[Agents<br/>DSH / Hermes / 飞书 / Codex] --> H[Compute Hub]
  H --> C[Compute<br/>hydrosystem / ECS / Slurm]
```

### 图 1：Hub 内部（薄控制面）

```mermaid
flowchart TB
  API[API<br/>MCP / REST] --> REG[Provider Registry]
  API --> JOB[Job Queue + State]
  JOB --> AUTH[Auth / Quota / Audit]
  JOB --> EV[Events → 飞书/webhook]
```

Hub 只做四件事：**收任务、选 provider、记状态、发事件**。

### 图 2：Compute 内部（hydrosystem 负责多节点）

```mermaid
flowchart LR
  H[Hub] --> HY[hydrosystem<br/>执行引擎 / 预算 / 产物]
  HY --> N1[本地 / 服务器]
  HY --> N2[GPU ECS]
  HY --> N3[Slurm / PAI]
  HY --> O[(OSS)]
```

**多节点选择留在 hydrosystem**；Hub 只路由到某个 hydrosystem endpoint/cluster，不做节点级调度。

> 三张图分别回答：**谁连谁（图 0）→ Hub 里有什么（图 1）→ 计算怎么组织（图 2）**。不要把 agent 群、5 个 provider、OSS、鉴权全塞进一张图。

### 2.1 Hub 的职责（只做这些）

1. **Provider 注册表**：每个 provider 自报能力（GPU 型号/数量、CPU/内存、镜像、超时、是否可取消、计费单位、软件/license）。
2. **任务队列**：`QUEUED → DISPATCHING → RUNNING → 终态`；按 provider/能力/优先级路由。
3. **状态机 + 原因码**：归一化各后端状态；`LOST` 单独一态，进对账队列。
4. **鉴权**：每 agent 一个 token → actor；scopes（read/submit/cancel/admin/manage）。
5. **配额**：并发、GPU-hours、单任务上限、每日提交数；服务端强制，不靠 prompt。
6. **审计**：每次 submit/status/cancel/权限变更一条不可变记录。
7. **事件**：状态跃迁推飞书/webhook；不在 MCP 里做 server push。
8. **数据引用**：只存 OSS URI + 校验和，不搬字节。

### 2.2 Provider 接口（最小 7 个方法）

```python
class ComputeProvider:
    def capabilities(self) -> ProviderCapabilities: ...
    def estimate(self, envelope) -> Estimate: ...
    def submit(self, envelope) -> ProviderJobRef: ...
    def status(self, ref) -> NormalizedStatus: ...
    def logs(self, ref, cursor=None) -> LogChunk: ...
    def cancel(self, ref) -> CancelResult: ...
    def release(self, ref) -> None: ...       # 资源回收/半成品清理
    # 可选：provision(spec) -> handle；artifacts(ref) -> list[ArtifactRef]
```

要点：
- **能力查询与执行分开**（SkyPilot 的 `Cloud` 抽象、Nomad 的 Driver 都是这个形状）。
- **submit 带幂等键**：`client_request_id` + `spec_hash`；重复提交返回同一 job。
- **status 返回归一化状态 + reason**，不要把原始 JSON 丢给 agent。
- **logs 带 cursor**，支持断线续读；双上限截断（行数 + 字节）。
- **cancel 幂等**；终态再取消返回当前状态而不是报错。
- **release 必须幂等**，并与 Hub 的 finalizer/清扫任务配合，防止 ECS 实例/临时目录泄漏。

### 2.3 状态机

```
QUEUED → DISPATCHING → RUNNING → SUCCEEDED / FAILED / CANCELLED / LOST
              ↘ 提交失败 → FAILED（可重试则回 QUEUED）
```

- `DISPATCHING` 是关键：请求已发出、`provider_job_id` 未知；只能靠幂等键 + 对账恢复（PAI-DLC 的 "unknown"、Ray 的 submission id 都是同一问题）。
- `LOST`：provider 查不到/心跳过期；不等于失败，进对账。
- 每个终态带 `reason`（Slurm 的 reason code 是范本），agent 才能决定"重跑/改资源/放弃"。

---

## 3. 对 agent 暴露什么

### 3.1 主接口：MCP tools（7–9 个）

| Tool | 作用 |
|---|---|
| `hub_capabilities` | provider 列表、GPU 型号、限额、scopes、支持的 provider |
| `hub_resources` | 实时可用性（空闲卡数、队列深度、价格量级） |
| `hub_estimate` | 跨 provider 预估起跑时间/费用（不提交） |
| `hub_submit` | 提交，立即返回 `job_id`；带 `client_request_id` 幂等键 |
| `hub_status` | 蒸馏状态 + 一行 summary + 下一步建议 |
| `hub_wait` | **有界**等待（≤30s，`until=running|terminal`）；不阻塞长任务 |
| `hub_logs` | 尾部日志，行数+字节双上限，标记 untrusted，带 cursor |
| `hub_cancel` | 幂等取消 |
| `hub_artifact_url` | 短期签名 URL（可选） |

**不要**：`run_shell` 任意命令透传；`poll` 无限阻塞；把 20+ CLI 子命令 1:1 包成工具。

### 3.2 REST / 事件 / A2A

- **REST**：日志流、产物下载、Web 控制台；给 curl/浏览器用。
- **事件**：Hub 状态跃迁 → 飞书卡片/webhook；agent 不需要长连接。
- **A2A**：v2 可选。只有当调用方想"把整段意图委派给 Hub 侧 agent"时才需要；当前 Hub 没有 agent loop，先不做。A2A 的 Agent Card 可以聚合 Hub 的 skills，但内部仍调同一批 MCP tools。

### 3.3 认证/配额

- 每 agent 一个 **Bearer token**，Hub 侧 token → actor 绑定；忽略客户端自报身份。
- scopes：`hub:read` / `hub:submit` / `hub:cancel` / `hub:admin` / `hub:manage`；**cancel 单独**（它会杀别人的任务）。
- 配额：并发、GPU-hours/天、单任务 walltime、产物字节；超额 429 + `Retry-After`。
- **agent 永远拿不到云 AK**；provider 用实例 RAM 角色/服务凭据。

### 3.4 幂等

- `hub_submit(client_request_id)`：飞书场景直接用 `message_id`；Mac DSH 用会话+任务摘要 hash。
- 重复提交返回同一 `job_id`。
- `cancel`/`release` 幂等。

---

## 4. hydrosystem 作为 Provider

### 4.1 它已经是一个很好的 provider 契约

`myloop/docs/hydrosystem-adapter.md` 已经记录了 265 行逐字段契约：`study`/`hydromodel` 命令、请求 JSON、响应必填字段、artifact ref（`path + content_hash + schema`）、预算账本、provenance（engine commit+dirty）。**当前 pin：hydrosystem v0.2.0 / commit `52ac1e3`（2026-11-16）**。所以**适配器只做翻译，不做增强**。

### 4.2 Provider 适配器暴露的 8 组字段

1. **engine identity**：`name + version + commit + dirty + image_digest`。
2. **capability/profile**：`hydromodel.conceptual/v2`、`hydroutils.basic-plots/v1`、每个 profile 的操作。
3. **参数 schema**：按 profile 版本化的 JSON Schema；未知字段拒绝。
4. **数据引用**：`dataset_id / basin_id / period / data_role`；**授权在引擎侧**，Hub 不缓存"已授权"。
5. **run 模板**：`argv + cwd + env + timeout + 资源需求`；Hub 原样执行，不拼命令。
6. **生命周期**：`submit/status/logs/cancel`；状态映射到 Hub 状态机。
7. **产物清单**：`path + sha256 + schema + format + bytes`；Hub 只存引用。
8. **计量与血缘**：`usage{actually_used,reused}`、`budget{used,limit,remaining}`、`request_hash`、`engine_commit`。

### 4.3 三条硬规矩

- **Hub 不解析 NPZ、不算 NSE、不记第二本预算账**；`study status` 的账本是权威，Hub 只存快照 + 差值用于审计。
- **Hub 不拼 hydrosystem 命令行**；provider 提供 run 模板，Hub 只做参数校验和外层路由。
- **契约不匹配 fail loud**（`ENGINE_CONTRACT_MISMATCH`），不要猜字段；hydrosystem 升级时先跑 canary preflight。

### 4.4 版本与幂等

- pin `hydrosystem` commit；每次 run 记录 `engine_commit`。
- `request_canonical_hash` 是天然幂等键；同 hash 重复提交应返回同一 `task_ref`、`actually_used=0`。
- `calibrate` 不是幂等操作（会扣 model_evaluations）；自动重试只能走"同 hash → 复用"路径，未知是否扣费时先 `study status` 对账。

### 4.5 多节点：Hub 不抢 hydrosystem 的调度

你说 hydrosystem 可以调多个计算资源、要为多节点考虑——那**节点级选择就留在 hydrosystem**。Hub 只做两件事：

- 注册/发现多个 hydrosystem endpoint/cluster（`provider_id + endpoint + cluster + capabilities`）；
- 按 agent 的 locality/capability/配额，把任务路由到某个 endpoint。

Hub 的 hydrosystem provider 只需要 `submit/status/logs/cancel` + 返回 `cluster/node/usage/artifact refs`；**不做**节点排队、GPU 选型、跨节点数据搬运。`hub_resources` 展示 cluster 能力；`hub_estimate` 委托 hydrosystem。

MVP：一个 endpoint；表结构预留 `provider_id/cluster/endpoint`，多节点时再加路由。

---

## 5. 其他 Provider

### 5.1 本地 Mac / 服务器（local/ssh）

- 用途：开发、轻量任务、hydrosystem 本地引擎。
- `submit` = 起子进程/容器；`status` = 进程/容器状态；`logs` = 文件/容器日志；`cancel` = SIGTERM→SIGKILL。
- 资源限制：cgroup/容器；工作目录 per-job；跑完清理。
- 这台 provider 可以跑在 Mac 上，通过**出站**连 Hub（不需要 Mac 开端口）。

### 5.2 GPU ECS（阿里云）

- `provision`：`RunInstances`/`StartInstance`（抢占式 + `SpotInterruptionBehavior=Stop` + 实例 RAM 角色 + `AutoReleaseTime`）。
- `submit`：云助手 `RunCommand` 跑任务脚本（免 SSH、免公网 IP）。
- `status/logs`：`DescribeInvocationResults` 或让任务把日志写 OSS。
- `cancel/release`：`StopInstance(StoppedMode=StopCharging)` 或 `DeleteInstance`；watchdog + `AutoReleaseTime` 双重兜底。
- 成本：**不要常开**；按量/抢占；GPU 配额提前申请；库存不足时 `estimate` 返回不可用。
- 细节见 [aliyun-ecs-gpu-architecture.md](aliyun-ecs-gpu-architecture.md)。

### 5.3 PAI-DLC

- 官方 CLI/SDK/OpenAPI；按任务分钟计费、原生挂 OSS；适合"每周几次、每次几小时"的训练。
- `provision` 可省略（托管）；`submit` = `CreateJob`；`status` = `GetJob`；`logs` = 日志接口；`cancel` = `StopJob`。
- 竞价资源被回收 = 任务失败，需 checkpoint/自动容错；Hub 侧可检测失败并重提。

### 5.4 SSH/Slurm/K8s

- 用 provider 适配器封装；Slurm 的 `sbatch/squeue/sacct/scancel` 是最成熟的作业面。
- 池内调度交给 Slurm/K8s；Hub 只选 provider/队列。
- 不要把 SkyPilot/Nomad 当 Hub；可以把它们作为某个 provider 的实现细节（SkyPilot 无阿里云 provider、无 OSS、无官方 MCP，见 §8）。

---

## 6. 数据面：OSS 是引用层，不是消息层

- 任务输入：`inputs: [oss://bucket/datasets/...]`；provider 在本地 scratch 拉取/缓存。
- 任务产物：`outputs: [oss://bucket/runs/<job_id>/...]`；provider 上传后返回 `sha256 + bytes`。
- 日志：写本地 + 上传 OSS；Hub 只存 `logs_uri` + 尾部摘要。
- **大文件不经 Hub**；Hub 只传 URI/签名 URL。
- OSS 用**同地域内网 endpoint**（免流量费）+ 实例 RAM 角色；不要用 ossfs 挂 SQLite。
- 清理：OSS 生命周期 + Hub 的产物保留策略；`worktrees/`/`local-runs/` 随实例销毁。

---

## 7. 部署与"agent 随便在哪"

### 7.1 Hub 放哪

- **便宜 CPU ECS 或团队服务器**，常开；不要放 GPU ECS。
- 单机：FastAPI/MCP + SQLite/Postgres + Redis（可选）；先单租户。
- 公网 TLS + token；Provider 出站连 Hub（不需要入站端口）。
- Hub 状态全落库，进程无状态，可重启/双副本。

### 7.2 Agent 怎么接

| Agent | 接入 |
|---|---|
| Mac DSH | `@deepseek-ai/dsh-mcp-client` profile patch，URL 指 Hub `/mcp`，header 带 token |
| Hermes/OpenClaw | `mcp_servers.hub`（HTTP + headers） |
| Claude Code | `claude mcp add --transport http hub https://hub/mcp --header ...` |
| Codex | `[mcp_servers.hub]` + `bearer_token_env_var` |
| 飞书 bot | 通过 Hermes/OpenClaw 的 MCP 配置；bot 本身不需要懂 Hub |

- 所有 agent 只改一行 MCP 配置；不装 compute SDK、不拿云 AK。
- Mac 在 NAT 后也没问题：MCP client 主动出站到 Hub。

### 7.3 Provider 怎么接

- **出站注册**：provider 启动时 `REGISTER` + 心跳；Hub 任务经已建立连接下发。
- 云 provider（ECS/DLC）也可以由 Hub 直接调 OpenAPI（Hub 持 RAM 角色），不一定要有常驻 provider。
- 本地 provider 跑在 Mac/服务器；hydrosystem provider 跑在引擎所在机器。
- GPU 实例启动时 cloud-init/云助手注册；销毁靠租约+云事件。

---

## 8. Build vs Adopt

| 方案 | 能否当 Hub | 判断 |
|---|---|---|
| **自建薄 Hub + Provider SDK** | ✅ 推荐 | 资源异构（阿里云/hydrosystem/本地）、需要 MCP 面、需要领域不透明 payload；成本约 1–2k 行 |
| SkyPilot | ⚠️ 只做 provider | 无阿里云 provider、无 OSS、无官方 MCP；YAML 抽象不适合领域引擎；适合包 K8s/Slurm/SSH 池 |
| Nomad | ⚠️ 只做 provider | Driver 模型很好，但接入 PAI-DLC/hydrosystem 要写重 driver；运维重 |
| Kubernetes/Argo | ⚠️ 未来工作流层 | 资源不在 K8s 时不适合当 Hub；可用于多步 DAG |
| PAI-DLC | ❌ 只能 provider | 只管自家资源 |
| MLflow | ❌ 不当 Hub | 可做产物/指标旁路 |
| **OGC API - Processes** | 📐 借词汇 | `/processes`、`/jobs` 的资源模型值得抄；不必实现整套 |

**结论**：自建薄 Hub；把成熟系统降级成 provider 的实现细节。核心不是调度算法，而是**注册表 + 状态机 + 幂等 + 对账 + 鉴权 + 事件**。

---

## 9. 分阶段落地

### P0（1 周）：契约 + 假 provider

- 在 myloop 仓新建 `packages/hub`（独立 `pyproject.toml`/tests/入口），**不改 `src/myloop/research`**。
- 定 `Provider` 接口、`JobEnvelope`、状态机、幂等键；异步队列（先 `asyncio`/SQLite 即可）。
- 写一个 `fake` provider + MCP skeleton（7 tools）。
- 用 curl/DSH 调通 submit/status/logs/cancel。
- 验收：同一 `client_request_id` 重复提交只产生一个 job。

### P1（1–2 周）：local + hydrosystem

- `local` provider（Mac/服务器子进程）。
- `hydrosystem` provider（CLI 适配器，按 `myloop` 的契约；不解析 NPZ/不记第二本账）。
- OSS 输入/产物引用；Feishu 完成通知。
- 验收：手机飞书 → Hub → hydrosystem calibrate/simulate → OSS 产物 → 飞书卡片；重复请求复用。

### P2（1–2 周）：GPU ECS + PAI-DLC

- `aliyun-ecs-gpu` provider：OpenAPI 起停 + 云助手执行 + AutoRelease + watchdog。
- `pai-dlc` provider：CreateJob/GetJob/StopJob + OSS 挂载。
- `hub_resources`/`hub_estimate` 接真实可用性/价格。
- 验收：GPU 按需起停；失败/超时自动回收；成本可估。

### P3（社区版）

- 单租户 → `tenant_id` + 配额 + 审计 + token 轮换。
- Provider SDK 文档 + 示例 provider（local/ssh）。
- Hub 部署脚本（Docker/compose/systemd）+ 备份。
- 验收：第三方能按 SDK 接一个自己的资源。

---

## 10. 风险与取舍

| 风险 | 缓解 |
|---|---|
| Hub 单点 | 状态全落库、无状态进程、双副本；Hub 挂了已提交任务仍在 provider 跑 |
| 两本账 | hydrosystem 账本权威；Hub 只存快照+差值；不复制/不重算 |
| 两个调度器 | Hub 只做"选 provider/队列"，池内调度交给 Slurm/K8s/DLC |
| Provider 资源泄漏 | release 幂等 + finalizer + 周期清扫；`AutoReleaseTime` 兜底 |
| 状态漂移 | 幂等键 + `DISPATCHING/LOST` + 周期对账（Hub vs provider） |
| 数据搬运 | 只传 URI/签名 URL；大文件走 OSS，不经 Hub |
| 过度通用化 | 首版只支持 3 个 provider；领域 payload 不透明；不做 DAG |
| 版本漂移 | provider pin SDK/engine commit；契约测试 + canary |
| 多租户成本 | 首版单租户，表结构预留 `tenant_id`；身份/配额/审计四件套后补 |
| Agent 误用 | 工具 risk 分档；cancel 单独 scope；危险操作二次确认；日志 untrusted |

---

## 11. 待确认

1. Hub 是独立服务，还是放进 hydrosystem 社区版的 `hub` 模块？（建议独立仓库/独立进程，hydrosystem 不改）
2. hydrosystem 部署在一台服务器还是多台？它的 job 是长任务还是短任务？预算单位是什么？
3. 社区版的"租户"是谁：单团队、多团队、还是公开用户？决定是否首版就做多租户。
4. 数据面：OSS bucket/region、数据量、是否需要跨地域；GPU 与 OSS 是否同地域。
5. Agent 协议：只做 MCP，还是也要 A2A？飞书 bot 是否直接调 Hub，还是经 Hermes？
6. 是否允许 Hub 直接持阿里云 RAM 角色/云 AK，还是所有云操作都走一个 provider 进程？
7. MyLoop 是否也改用 Hub，还是继续直连 hydrosystem？（建议 MyLoop 保持直连，避免把研究循环耦合进 Hub）
8. 现有 `myloop` 的 `spend-intent`/预算语义是否要上移到 Hub？**不建议**——预算归 hydrosystem，Hub 只做资源配额。

---

## 12. 参考

**本机既有契约（最重要）**
- `~/code/myloop/docs/hydrosystem-adapter.md`（CLI/请求/响应/artifact/预算/幂等）
- `~/code/myloop/docs/architecture.md`（MyLoop vs hydrosystem 信任边界）
- `~/code/myloop/docs/decisions/0001-hydrosystem-as-execution-engine.md`（不要第二本账/第二个调度器）
- `~/code/myloop/AGENTS.md`（不可修改 hydrosystem、记录不可变、预算对账、"no scheduler/no job queue"）

**科学发现/多智能体（Co-Scientist / Coscientist）**
- Google Co-Scientist（arXiv 2502.18864）：https://arxiv.org/abs/2502.18864
- Nature 2026：https://doi.org/10.1038/s41586-026-10644-y
- DeepMind blog：https://deepmind.google/blog/co-scientist-a-multi-agent-ai-partner-to-accelerate-research/
- Google Cloud 文档：https://docs.cloud.google.com/gemini/enterprise/docs/co-scientist
- CMU Coscientist（Nature 2023，别与 Google Co-Scientist 混淆）：https://www.nature.com/articles/s41586-023-06792-0
- 第三方实现计划（异步队列/context memory 的参考）：https://github.com/llnl/open-ai-co-scientist

**控制面/Provider 架构**
- Kubernetes components：https://kubernetes.io/docs/concepts/overview/components/
- Nomad architecture：https://developer.hashicorp.com/nomad/docs/architecture
- Nomad scheduling：https://developer.hashicorp.com/nomad/docs/concepts/scheduling/scheduling
- Slurm overview：https://slurm.schedmd.com/overview.html
- Ray Jobs REST API：https://docs.ray.io/en/latest/cluster/running-applications/job-submission/rest.html
- HTCondor ClassAds：https://htcondor.readthedocs.io/en/latest/classads/classad-mechanism.html
- OpenJobDescription：https://github.com/OpenJobDescription/openjd-specifications
- SkyPilot API server：https://docs.skypilot.ai/en/latest/reference/api-server/api-server.html
- SkyPilot existing machines：https://docs.skypilot.ai/en/latest/reservations/existing-machines.html
- PAI-DLC：https://help.aliyun.com/zh/pai/user-guide/use-preemptible-job

**Agent 接口**
- MCP 2026-07-28：https://modelcontextprotocol.io/specification/2026-07-28/changelog
- MCP Tasks 扩展：https://modelcontextprotocol.io/extensions/tasks/overview
- A2A vs MCP：https://a2a-protocol.org/latest/topics/a2a-and-mcp/
- A2A 异步/推送：https://a2a-protocol.org/latest/topics/streaming-and-async/
- Ray MCP 设计：https://github.com/ray-project/enhancements/blob/master/reps/2026-06-13-ray-mcp-design.md
- jobstate：https://pypi.org/project/jobstate/
- secure-cluster-mcp：https://github.com/FlorianSp2000/secure-cluster-mcp

**阿里云/数据面**
- ECS OpenAPI：https://help.aliyun.com/zh/ecs/developer-reference/api-ecs-2014-05-26-startinstance
- 云助手：https://help.aliyun.com/zh/ecs/user-guide/overview-10
- 实例 RAM 角色：https://help.aliyun.com/zh/ecs/user-guide/attach-an-instance-ram-role-to-an-ecs-instance
- OSS 流量：https://help.aliyun.com/zh/oss/traffic-fees
- AutoReleaseTime：https://help.aliyun.com/zh/ecs/developer-reference/api-ecs-2014-05-26-modifyinstanceautoreleasetime