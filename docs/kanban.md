# Kanban（多 profile 协作）

Kanban 是 Hermes 自带的任务看板：**不是独立应用、不需要额外起服务**。它就是 `~/.hermes/kanban.db` 一个 SQLite 文件，四个 profile（爱玛士 `default` / 爱码士 `coder` / 道元 `daoyuan` / `finance`）共用同一块板——这是它们"互相派活"的物理基础。

## 三扇窗，同一个库

| 入口 | 用什么 | 适合 |
|---|---|---|
| 飞书（主入口） | 聊天里发 `/kanban …` | 日常建卡、看板、催卡 |
| 网页 | `http://localhost:9119/kanban`（`hermes-dashboard` 容器，一直在跑） | 看全局、拖拽、读评论线程 |
| CLI | `docker compose exec hermes /opt/hermes/.venv/bin/hermes kanban …` | 排障、脚本、cron |

`kanban` toolset 是**关闭**的（`hermes tools list` 显示 `✗ disabled`）——这不影响使用：`/kanban` 和 CLI 走的是同一套 `kanban_db`，不需要模型有工具。要开（会让爱玛士多出 30+ 工具）：

```bash
docker compose exec hermes /opt/hermes/.venv/bin/hermes tools enable --platform feishu kanban
```

## 概念

| 词 | 含义 |
|---|---|
| **板 board** | 默认一块 `default`。一个项目/工作流一块板，板之间互不干扰 |
| **卡 task** | 一行数据：标题 + body + 状态 + `assignee` + 评论线程 + 若干次 run |
| **状态** | `triage → todo → ready → running → blocked / review → done`（另有 `scheduled` 表示等时间而非等人） |
| **assignee** | **profile 名**（`coder`、`daoyuan`、`finance`），不是模型名。一张卡一次只归一个身份 |
| **dispatcher** | 常驻在 `hermes` 根网关里的循环，默认 60 秒扫一次：回收超时 claim → `todo` 转 `ready` → 原子抢占 → 在同一个容器里拉起 worker。worker 只把卡交给本机回环上的 profile owner，真正执行发生在根网关容器内 |
| **workspace** | `scratch`（默认，跑完即删）/ `dir:<路径>` / `worktree[:路径]`（git 分支） |
| **run** | 一次执行尝试。一张卡可以有多轮 run（被打回、换人重做） |
| **交接** | 靠**评论线程**：worker 重新被调度时会把整条评论读进上下文 |

两个容易混的邻近机制：`delegate_task` 是进程内 fork→join（子代理匿名、无记忆），适合"我需要个短答案才能继续"；kanban 是**跨进程、跨 profile、持久化**的队列，适合"这活交给另一个身份慢慢干"。

## 日常：飞书里三行搞定

```
/kanban list                                     # 看板
/kanban show t_7dbb550e                          # 一张卡的 body / 评论 / run
/kanban create 标题 --assignee coder --body "…"   # 建卡（单行 body，别换行）
/kanban runs t_xxx                               # 每次尝试的耗时与结论
/kanban block t_xxx --reason "…"                 # 卡住时人工介入
/kanban unblock t_xxx                            # 放开重跑
```

`/kanban create` 会**自动把当前飞书会话订阅到这张卡**（`notify+wake`）：卡跑完你会在这个会话里收到结果。用 CLI 建的卡**不会**自动订阅，要补：

```bash
hermes kanban notify-subscribe <task_id> --platform feishu --chat-id <oc_…> \
  --notifier-profile default --delivery-mode notify+wake
```

## 四条硬约定

1. **卡里必须写明产物的绝对路径**。默认 `scratch` workspace 跑完就删，worker 的"临时目录"不会留下来。写 `/opt/data/tmp/xxx.md` 这种。
2. **报问题的人和修问题的人不是同一身份**。`default`（爱玛士）握着 server-monitoring / aisecretary 等 MCP，真正干活的 `coder` 有另一套。所以**卡里必须自带证据**（报错原文、容器名、时间戳），worker 无法借用你的上下文。
3. **只有 `hermes` 根网关跑 dispatcher**。别为了"让 coder 的网关起来"在兄弟容器里再起一个网关——v0.23 一个 `HERMES_HOME` 只该有一个 multiplex 根网关，重复启动会抢同一个 profile 和同一条飞书连接，出现重复回复和 `gateway_state.json` 双写。（根网关怎么确认、出现「某 bot 完全没反应」怎么定位，见 [Hermes 拓扑](hermes-topology.md#网关归属一个根网关服务四个-profile)。）
4. **worker 跑在派发容器 `hermes` 里**，与聊天回合同一套 `profile-gate.sh` 软隔离。profile 密钥仍来自各 profile。这就是下一节那条约定存在的原因。

## 角色归角色，机制归机制

**`default`（爱玛士）是总管**：它决定做什么、把活拆成卡、指派给谁、卡住时定夺、最后验收。这个权威跟"哪个进程跑派发循环"无关 —— 谁建卡、谁指派、谁看板，谁就是总管。

**派发执行器（工头）是另一回事**：它是个 60 秒的机械循环，只做四件事 —— 回收超时 claim、把 `todo` 抬成 `ready`、原子抢占、spawn 进程。它不做任何判断。

两者必须分开看，因为它们受不同的物理约束：

| | 总管（`default` / 爱玛士） | 派发执行器 |
|---|---|---|
| 干什么 | 拆活、建卡、指派、验收、答疑 | 扫板、抢占、spawn worker |
| 在哪 | `hermes` 容器（根 multiplex 网关） | 同一 `hermes` 根网关内的循环 |
| 受什么约束 | 无 | worker 是它的子进程，跑在 `hermes` 容器里 |

### 为什么工头必须在根网关容器里

v0.23 的看板 worker 只向本机回环上的 profile owner 提交任务。根网关的 API 只绑在 `hermes` 容器的 `127.0.0.1`，所以 worker 必须和根网关在同一个容器里，否则交接会 connection refused。`hermes-coder` 不再跑 `kanban daemon`，只 `sleep infinity` 待命，方便 exec/debug。

看板 worker 与聊天回合使用同一套 `profile-gate.sh` 软隔离：按 `HERMES_HOME` 判定当前 profile，非默认身份拿不到邮箱 / OneDrive / 钉钉能力。profile 密钥仍来自各 profile 自己的配置。

所以 `docker-compose.yml` 里 `hermes-coder`、`hermes-daoyuan`、`hermes-finance` 都设了：

```yaml
- HERMES_KANBAN_DISPATCH_IN_GATEWAY=0
```

`hermes` 根网关**不设**这个变量，走 Hermes 默认（派发开启）。爱玛士照旧建卡派活 —— 它建完卡，最长 60 秒后由根网关里的循环接手。

守卫：`tests/test_hermes_kanban_wiring.py`（断言恰好一个容器开着派发，且是 `hermes` 根网关）。

### 当前只有一个工人身份

工人跑在 `hermes` 容器里，profile 密钥仍来自各 profile。**今天只有 `coder` 适合当 assignee** 仍是业主的选择，不是因为工人还落在 coder 容器。

> **2026-11-12 决定（业主）：暂时保持"单工人 = coder"，不扩。**
> 理由是当前 95% 值得排队的活都是 coder 的。
> **这不是待修的缺陷，是明确的选择** —— 除非出现"必须由 daoyuan/finance 身份做、且超过 10 分钟、要留痕"的活（累计 ≥3 次），否则不要动它。
> 真要扩有三条路：① 凭据下沉到 `~/.hermes/profiles/<p>/.env`（`override=True`，单派发器即可派多身份；代价是凭据落在共享卷上）；② 把四个 gateway 收回一个容器（最接近官方，但容器级隔离全没了）；③ 新建只装工人凭据的容器（保留 boss/worker 隔离，工人间凭据互通）。

### 兜底

`hermes` 根网关停机时**不会有**自动派发。手动推一轮（必须在 `hermes` 容器里跑，worker 才会落在根网关旁边）：

```bash
docker compose exec hermes /opt/hermes/.venv/bin/hermes kanban dispatch
```

> ⚠️ 在兄弟容器里用 CLI 建卡时，可能会打一句 `No gateway is running — the task will sit in 'ready'`。**这是误报**：根网关写在 `hermes` 容器的 `gateway_state.json`。卡的创建本身正常；真正派发要等 `hermes` 根网关里的循环接手。

## 排障

| 症状 | 先看什么 |
|---|---|
| 卡在 `ready` 一直不动 | 谁在派发：`grep -i "dispatcher" ~/.hermes/profiles/*/logs/gateway.log` 里的 `holding singleton dispatcher lock` / `will NOT dispatch`；再看 `docker compose ps hermes` |
| 卡 `blocked` 且带 `Auto-blocked` | 连续 2 次 spawn 失败（`failure_limit=2`）触发熔断。看 `hermes kanban log <id>` 找真正的报错，修完 `unblock` |
| 卡 `done` 但产物不见了 | 用了 `scratch` workspace。产物必须写在 db 外面（`/opt/data/…`） |
| worker 说某个 MCP 连不上 | worker 落在了没有该凭据的容器。确认派发者是 `hermes` 根网关 |
| 飞书里同一个 bot 回两遍 | 有重复网关：兄弟容器不应再跑 `gateway run` |
| 想看 worker 干了什么 | `hermes kanban log <id>`（工具流）/ `hermes kanban show <id>`（评论与 run）/ `~/.hermes/kanban/logs/<id>.log` |

常用巡检：

```bash
docker compose exec hermes /opt/hermes/.venv/bin/hermes kanban stats      # 各状态计数 + 最老 ready 年龄
docker compose exec hermes /opt/hermes/.venv/bin/hermes kanban list
docker compose exec hermes /opt/hermes/.venv/bin/hermes kanban diagnostics
```

## 网页看板

`http://localhost:9119/kanban`，用户名 `admin`，密码是 `~/.hermes/config.yaml` 里 `dashboard.basic_auth` 配的那个。忘了密码就重算一个 hash 填回去：

```bash
docker compose exec hermes /opt/hermes/.venv/bin/python -c \
  "import sys; sys.path.insert(0,'/opt/hermes'); from plugins.dashboard_auth.basic import hash_password; print(hash_password('新密码'))"
# 把输出的 scrypt$… 写进 config.yaml 的 dashboard.basic_auth.password_hash，重启 hermes-dashboard
```

## 进阶（用熟之后）

- **review 流**：`request-review` 把卡挪到 `review`，reviewer（另一个 profile）可以 `request-changes` 打回原实现者，或直接完工。默认 `kanban.review_dispatch: true`。
- **拆解**：`--triage` 建卡停在 `triage`，由 specifier 补全规格后升 `todo`；`hermes kanban decompose` 把一张卡拆成依赖图。
- **并行编排**：`hermes kanban swarm` 生成"并行 worker → verifier → synthesizer"的图。
- **可见性**：`hermes kanban watch` 实时跟事件流；`hermes kanban tail <id>` 跟单卡。

## 不在本文范围

- 事件（GitHub webhook / server-monitoring 告警 / cron）自动转成卡——需要先有一张"授权判定表"（哪些信号该开卡、哪些只播报、哪些丢弃），属于下一阶段。
- A2A（跨进程/跨机器的 Agent-to-Agent 协议）：同机多 profile 不需要它，kanban 更省事。
