# Hermes 拓扑：容器 × profile × `.env`

这张机器的**个人栈**跑着 **5 个容器、4 个身份、1 块看板、1 个根网关**。三者分别是什么、谁决定什么，是排查问题的第一块地基。扫码新建的助手不在这组数字里，见文末。

## 一句话

> **profile 是"谁"，容器是"在哪"，gateway 是"活着的那一份"。**
> 身份（配置/记忆/会话）跟着磁盘走。聊天和看板 worker 都跑在 `hermes` 根网关所在的容器里；兄弟容器继续挂着原来的遮蔽卷，但不再各自起网关。

## 容器与身份

Hermes v0.23 默认 multiplex：同一个 `HERMES_HOME` 只跑一个根网关。四个私人助手的聊天、飞书连接和 cron 都由 `hermes` 容器里的这个根网关服务。

| 容器 | 启动命令 | 角色 | 飞书 App（来源 env 变量） |
|---|---|---|---|
| `hermes` | `gateway run`（实际进程是 `gateway run --replace`） | multiplex 根网关，服务 **default / coder / daoyuan / finance** | 根网关按 profile 分别使用 `FEISHU_APP_ID`、`CODER_FEISHU_APP_ID`、`DAOYUAN_FEISHU_APP_ID`、`FINANCE_FEISHU_APP_ID` |
| `hermes-coder` | `sleep infinity` | 待命，可 `exec` 排障；`HERMES_SKIP_INIT=1`，`HERMES_KANBAN_DISPATCH_IN_GATEWAY=0` | 不连飞书 |
| `hermes-finance` | `sleep infinity` | 待命，可 `exec` 排障；`HERMES_SKIP_INIT=1`，`HERMES_KANBAN_DISPATCH_IN_GATEWAY=0` | 不连飞书 |
| `hermes-daoyuan` | `sleep infinity` | 待命，可 `exec` 排障；`HERMES_SKIP_INIT=1`，`HERMES_KANBAN_DISPATCH_IN_GATEWAY=0` | 不连飞书 |
| `hermes-dashboard` | `dashboard --host 0.0.0.0` | **无**（只读网页 UI，不跑 agent） | — |

四个 agent 容器**都挂载同一个宿主目录**：`~/.hermes` → 容器内 `/opt/data`（读写）。根网关的 `gateway_state.json` 写在 `hermes` 容器的 `/opt/data/gateway_state.json`，`served_profiles` 应为 `default`、`coder`、`daoyuan`、`finance`。

`hermes` 设 `HERMES_MULTIPLEX_OWNER=1`，并且**不设** `HERMES_KANBAN_DISPATCH_IN_GATEWAY`，看板派发留在这个根网关里。

## 三个概念

| | 是什么 | 存在哪 | 换掉它会怎样 |
|---|---|---|---|
| **profile** | 身份：人格、模型、技能、记忆、会话、MCP 声明 | `~/.hermes/`（default）或 `~/.hermes/profiles/<name>/` | 换成另一个人 |
| **容器** | 身体：能看到哪些文件、有哪些环境变量、能连哪些网 | `docker-compose.yml` | 同一个人，能力变了 |
| **gateway** | 根网关进程。v0.23 下它同时服务四个身份的飞书入口 | `hermes` 容器里的 `gateway run --replace` | 四个助手一起下线 |

身份隔离仍然按 profile 分开：人格、记忆、会话、各 profile 的 `config.yaml` 与 `.env`、以及哪一个飞书 bot 回复，都不因为共用一个网关进程而合并。

v0.23 用 `HERMES_HOME` 识别当前回合的身份，而不是只看 `HERMES_PROFILE`：default 是 `/opt/data`，具名 profile 是 `/opt/data/profiles/<name>`。

## 两个正交性（最容易混的地方）

**① 任何容器都能跑任何 profile 的 CLI** —— 四份 `config.yaml` 都在同一个共享目录里：

```bash
# 在 hermes 容器里指定身份；聊天回合本身已经由根网关按 profile 分开
docker compose exec hermes /opt/hermes/.venv/bin/hermes -p coder chat
```

兄弟容器现在是 `sleep infinity`，适合排障，不负责收飞书消息。

**② 同一个 `HERMES_HOME` 再起一个网关会抢连接** —— 2026-11-11 的真实事故是：`hermes` 容器里被手工拉起了一个额外的 `gateway-coder`，和当时 `hermes-coder` 里的同名网关并存，两条飞书连接、双写 `profiles/coder/gateway_state.json`。v0.23 之后，私人四助手只允许 `hermes` 里那一个根网关。不要在兄弟容器里再执行 `gateway run`，也不要在 `hermes` 里用 `s6-svc -u` 去补一个 `gateway-<profile>`。

## 四份 `.env`，谁读谁

| 路径 | 谁读它 | 决定什么 |
|---|---|---|
| `<仓库>/.env` | **`docker compose`** | 插值 compose 里的 `${VAR}` → 变成**容器环境变量** |
| `~/.hermes/.env`（容器内 `/opt/data/.env`） | **Hermes**（default 身份） | default 的环境变量 |
| `~/.hermes/profiles/<name>/.env` | **Hermes**（`-p <name>` 时） | 那个身份的环境变量 |
| compose 的 `environment:` 段 | 容器 PID 1 | 进程环境变量 |

前两份**互不相干**：compose 不知道 `~/.hermes/.env`，Hermes 不知道仓库 `.env`。

### 优先级（`hermes_cli/env_loader.py:363`）

```
$HERMES_HOME/.env   (override=True)   ← 最高，能盖掉容器注入的值
      ↓
容器 / 进程 env（compose 注入）
      ↓
.op.env（override=False）
```

⚠️ **踩坑预警**：因为 `override=True`，改了 compose 里的值但 `~/.hermes/.env` 里有同名键时，**你的修改不会生效，也不会报错**。改完务必用下面的办法确认生效值。

```bash
# 容器注入值 vs 文件值（只输出判定，不回显密钥）
docker compose exec hermes sh -lc 'v=某变量名; \
  a=$(printenv "$v"); b=$(grep -E "^$v=" /opt/data/.env | head -1 | cut -d= -f2- | tr -d "\"\r "); \
  [ -z "$b" ] && echo "文件里没有 → 用容器的" || { [ "$a" = "$b" ] && echo 一致 || echo "⚠ 不一致：文件会覆盖容器"; }'
```

## 能力矩阵

聊天和看板 worker 都在 `hermes` 容器里执行，所以它们看得到这个容器的挂载。正常 CLI 路径由 `profile-gate.sh` 按 `HERMES_HOME` 放行或拒绝（exit 126）。这是软隔离：同一 UID 下，shell 仍可能直接读到已挂载的文件。

兄弟容器仍保留原来的容器级遮蔽，方便 `exec` 排障；它们当前不服务聊天。

| 项 | `hermes` 聊天宿主 | 兄弟容器 `exec` 视图 |
|---|---|---|
| 真邮箱配置 / ortie token | default 的 `HERMES_HOME` 可用；coder / daoyuan / finance 的正常 CLI 为 exit 126 | 空卷遮蔽，邮件命令仍是拒绝桩 |
| OneDrive（`/opt/onedrive`） | 只挂给 `hermes`。default 可用；非 default 的显式 OneDrive 访问为 exit 126，`gdrive:` 改走共享配置 | 不挂载 |
| 钉钉 `dws` | default 可用；非 default 的正常 CLI 为 exit 126 | 配置目录为空 |
| `paper-queue` 数据库目录 | `paper-queue-mask` 盖住 `/opt/myagentdata/paper-queue`；道元走 MCP | `hermes-daoyuan` 不挂这个目录。`hermes-coder` 仍能看到队列文件，这是已记录的残留 |
| gitcode 配置目录 | 道元与 coder 的 profile home 使用 | coder / daoyuan 容器仍挂着，finance 不挂 |
| 飞书收发 | 根网关按 profile 分发 | 兄弟容器不连飞书 |

空的、未设置的、未知的，或含 `..` 的 `HERMES_HOME` 一律 fail closed，exit 126。

## 看板与这三层的关系

- 板是**一个文件**（`~/.hermes/kanban.db`），四个 profile 共读共写 —— 这是唯一的交接介质
- `assignee` 只是卡上的一个字符串，**被指的 agent 全程不知情**
- 全机**只有一个** dispatcher（60s 扫板），住在 `hermes` 根网关进程里
- worker 由这个根网关在同一个容器里拉起，按 assignee 的 `HERMES_HOME` 走 `profile-gate.sh`
- **worker 不启动容器，也不另起 gateway**

详见 [docs/kanban.md](kanban.md)。

## 网关归属：一个根网关服务四个 profile

私人四助手现在只有 `hermes` 容器里的一个 multiplex 根网关。`hermes-coder`、`hermes-daoyuan`、`hermes-finance` 使用 `HERMES_SKIP_INIT=1` 和 `sleep infinity`，避免再次各自拉起网关、去抢同一把 profile 锁。

基础镜像的 s6 仍可能在 `hermes` 容器里留下 `gateway-coder`、`gateway-daoyuan`、`gateway-finance` 的服务槽。这些槽当前是 down。判断是否多了一个网关，看的是进程和 `gateway_state.json`，不是槽位还在不在。

```bash
# 根网关是否只在 hermes，且服务四个 profile
docker compose exec -T hermes sh -lc 'ps -eo pid,user,args | grep "[g]ateway run"'
docker compose exec -T hermes python3 -c 'import json; d=json.load(open("/opt/data/gateway_state.json")); print(d.get("pid"), d.get("served_profiles"))'

# 兄弟容器应只有 sleep，不应出现 gateway run
for c in hermes-coder hermes-daoyuan hermes-finance; do
  docker compose exec -T "$c" sh -lc 'tr "\0" " " < /proc/1/cmdline; echo'
done

# s6 槽位；s6-svstat 不在默认 PATH 里
docker compose exec -T hermes sh -lc 'for d in /run/hermes-service/gateway-*; do printf "%-16s %s\n" "$(basename "$d")" "$(/command/s6-svstat "$d")"; done'
```

若某个 bot 完全没反应，先确认它的平台仍由这个根网关连着，并且兄弟容器没有第二个 `gateway run`。不要靠再起一个网关来“补连接”。

历史上，每个容器各自跑一个 profile 网关，并由 `entrypoint-wrapper.sh` 清扫多余的 s6 槽。那套“一个容器一个网关”的处置口诀不再描述当前私人栈。

## 排查命令

```bash
# 谁在派发：只看 hermes 根网关日志
docker compose exec -T hermes sh -lc 'grep -i "kanban dispatcher" /opt/data/logs/gateway.log | tail -5'

# 容器状态 / 根网关进程
docker compose ps hermes hermes-coder hermes-daoyuan hermes-finance
docker compose exec -T hermes sh -lc 'ps -eo pid,ppid,args | grep hermes | grep -v grep'

# 每个 profile 有没有自己的 .env（决定"钥匙挂身份"还是"挂容器"）
ls ~/.hermes/.env ~/.hermes/profiles/*/.env 2>/dev/null
```

注意：`/opt/data` 是共享卷，`/opt/data/*/logs/gateway.log` 这种通配会**读到别人的日志**。查某个 profile 必须指到它自己的路径。根网关自己的日志在 `/opt/data/logs/gateway.log`。

## 服务定义从哪来

四个 hermes 服务的 compose 段不是手写的。来源是 `agents/hermes/`：

- `base.yaml`：四个服务相同的字段、环境变量、挂载目录，以及被多个 agent 共用的变量组
- `<agent>.yaml`：端口、`profile`、飞书应用前缀、要启用的变量组、`mcp` 列表、自己独有的环境变量、挂载。`HERMES_PROFILE` 和 `FEISHU_APP_ID` / `FEISHU_APP_SECRET` 由前两项推导，不手写
- `mcp` 列表同时决定容器环境变量，和 `start.sh` 读的 `agents/hermes/mcp.tsv`。paper-queue 在表里是 `late`：token 写入 `.env` 之后才注册
- 环境变量的输出顺序由渲染器固定：公共变量、所选变量组、所选 MCP、推导出的变量、agent 自己的变量。这个顺序不进入配置哈希
- 挂载按清单顺序输出，顺序变了会重建容器

改完清单后重新生成，不要改 `docker-compose.yml` 里 `>>> GENERATED` 和 `<<< GENERATED` 之间的内容，也不要手改 `mcp.tsv`：

```bash
uv run --with pyyaml scripts/render_agents.py          # 写回 compose 和 mcp.tsv
uv run --with pyyaml scripts/render_agents.py --check  # 只检查有没有人改过生成结果
```

加一个 hermes agent：新增一个清单文件，把它的名字加进 `base.yaml` 的 `order`，再跑上面的命令。挂载顺序会进入 Docker 的配置哈希，顺序变了就会重建容器。

`hermes-dashboard` 不在这套清单里，仍然手写。

## 已知的历史包袱

- `~/.hermes/profiles/default/` 只有一个空的 `pairing/` —— **废弃空壳**。root profile 的 home 是 `~/.hermes` 本身，Hermes 启动时会 warn 并跳过这个目录
- 2026-11-11 清理过一个手工拉起的 `gateway-coder` 残留（双写 `gateway_state.json`）。现在同样不要在兄弟容器或 `hermes` 里再起第二个网关
- `CLAUDE.md` 曾说 coder 的 Zotero 查询走共享 zotero-mcp，实际 `hermes -p coder mcp list` 只有 `server-monitoring`（coder 是拿 `ZOTERO_API_KEY` 走 API/pipeline，不是 MCP）

## 扫码新增的助手

扫码创建的 Hermes 不是 `~/.hermes/profiles/` 里的第五个身份，也不进上面这张表。每个 owner 一个池容器，数据在 `~/.hermes-agents/<owner>/`，容器由另一份 compose 项目拉起，里面跑该池自己的 multiplex 根网关。它不服务 coder、daoyuan、finance。操作步骤、默认能力和停用方式见 [扫码新增 Hermes](hermes-bind.md)。
