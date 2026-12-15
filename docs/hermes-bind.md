# 扫码新增 Hermes

飞书扫一次码，就在这台机器上多一个只负责聊天的 Hermes。它不进现有四个 profile，也不写进主栈的 `docker-compose.yml`。

个人栈仍然是爱玛士、爱码士、道元、finance，共用 `~/.hermes`。扫码创建的助手各自一份目录，compose 项目名是 `hermes-bind`。

## 扫一次

先确认这台机器上有三样东西（都不是本功能新引入的依赖）：

- Node.js ≥ 18（页面用了 `fetch`）
- `uv`（脚本内部用它跑 Python）
- 仓库根 `.env` 里的 `DEEPSEEK_API_KEY`（必需；`GLM_API_KEY` 可选，只是兜底模型）

SDK 装一次，版本由 `services/agent-bind` 的 lockfile 锁定，不要装到全局 Node：

```bash
npm ci --prefix services/agent-bind
node scripts/feishu_register_app.mjs
```

浏览器打开 `http://127.0.0.1:8766/`。页面只听本机回环，二维码大约 10 分钟、只能用一次。用飞书扫它，确认页只有「新建应用」。扫码的飞书账号要能新建企业自建应用（管理员或被授权），否则确认页会被拒绝。

扫成功后，同一个进程做两件事：

1. 把这个助手写成池里的一个 profile：`~/.hermes-agents/local/profiles/<id>/`。
2. 渲染 `~/.hermes-agents/local/compose.yml` 并 `docker compose -f … -p hermes-pool-local up -d` —— 一个 owner 一个容器，容器里由根网关服务池内所有 profile。

页面变成「已连上，可以私聊」时，脚本已经在容器日志里看到飞书长连接。成功页保留 10 分钟，终端 Ctrl-C 可提前结束。应用密钥只进该 profile 权限 600 的 `.env`，页面和终端日志都不出现。

不要用 `scripts/start.sh` 拉这个助手，也不要在仓库目录里裸跑 `docker compose up`。那两步管的是主栈。

同一个 profile id 再扫一次会被拒绝（`assistant profile already exists`）；同一个飞书应用绑到池里第二个 profile 也会被拒绝。飞书没有返回 `open_id` 时，profile 不会创建。

## 用户系统接入

`node scripts/feishu_register_app.mjs --managed-v1` 供同一主机上的用户系统后端调用。后端从标准输入传入会话绑定的身份摘要、任务截止时间和部署方指定的目录。执行器从标准输出返回二维码、私聊核验提示和任务状态。应用密钥由执行器传给已有的 `bind_agent.py`，不会进入网页接口。

在助手容器可直达 81 的受信内网试点中，启动用户系统时设置 `AGENT_ASSISTANT_MCP_PRIVATE=1`。此时新启用或重新启用的五个 MCP 使用 81 的固定内网 HTTP 入口，并通过原有只读工具验收。默认连接使用域名 HTTPS。

收到来自扫码人且匹配网页登录身份的私聊验证码后，执行器等待后端确认任务仍有效，再启动对应的 Hermes 容器。看到飞书长连接后，执行器等待后端保存助手归属。如果启动、连接或归属保存失败，执行器尝试停止本次新建的容器，并记录失败状态。

使用独立的助手目录和用户系统单进程执行器。依赖沿用 `services/agent-bind` 锁定版本和 `uv`。已有受控 Python 环境时，可通过 `AGENT_BIND_PYTHON` 选择包含 PyYAML 的解释器。`AGENT_BIND_PACKAGE_ROOT` 可指向安装了同版本 Node 依赖的包目录。

## 连不上怎么办

`up -d` 之后脚本会轮询容器日志，最多 90 秒，看到 `connected to wss://` 才算成功。超时或容器起不来时：

1. 停掉这次启动的容器；
2. 把 `~/.hermes-agents/<id>/bind.json` 的 `status` 写成 `failed`，并记下 `failure_reason`；
3. 页面显示失败原因，进程退出码 1。

排查用 `docker logs hermes-bind-<id>`，修好后重新扫码即可（同一应用不会建第二份目录，容器也会被重新拉起）。

端口 `8766` 被占用时脚本直接退出，不再进入扫码流程；占用进程用 `lsof -nP -iTCP:8766 -sTCP:LISTEN` 查。

默认权限只到聊天：收发私聊、群里被 @ 时回答、读群名与被引用消息，外加一条**只写**的表情回复权限。更早创建的助手只申请了收消息与发消息：日志里会持续出现 `99991672`（缺 `im:chat:readonly` / `im:message:readonly`），而且**收到的消息上不会出现「打字中」表情**——Hermes 用消息表情做回执，缺 `im:message.reactions:write_only` 时那次调用只在 DEBUG 级别报错，界面上看起来就是「它没收到」。到开发者后台按日志里的链接补权限即可，不用重建容器；补完权限要发一个新版本，表情回执才会生效。

## 它能做什么

默认只聊天。配置在 `agents/hermes-bind/defaults.yaml`。

| 有 | 没有 |
|---|---|
| 自己的目录，挂到容器 `/opt/data` | `~/.hermes`、`~/.myagentdata` |
| 内置记忆 `MEMORY.md` / `USER.md`（`provider: builtin`，每个助手一份，互不可见） | `memory_tencentdb`：五个 agent 共用的 TDAI 长期记忆（L0→L3） |
| 扫码人是唯一白名单；群里要 @ 才回答 | 空白名单（那是配对模式，谁都能说话） |
| 模型 `deepseek-flash`，兜底 `zai/glm-5.3-flash` | 邮箱、GitHub、GitCode、飞书 CLI |
| 2G 内存、1 个 CPU，加入 `myopenclaw-net` | 看板派发、论文、事务库，以及个人栈里那些团队能力客户端 |
| 卡片和公式开关与现有 Hermes 相同 | 宿主端口 |

`hermes memory status` 会把内置值 `builtin` 当成"未安装的插件"再提示一次安装 —— 那是 CLI 只认插件的措辞问题，内置记忆照常工作，忽略即可。

两把模型钥匙只从仓库根 `.env` 读取：`DEEPSEEK_API_KEY`、`GLM_API_KEY`。

## 网关拓扑：一个池容器一个根网关

池容器的数据目录里，**根 profile**（`config.yaml` / `.env`）归容器本身，每个助手是 `profiles/<id>/` 下的一个 profile。占住飞书长连接的是容器里的**根网关**（`command: gateway run --replace`），它按 multiplex 拓扑服务池内全部 profile：

- profile 的 `config.yaml` **不写 `gateway.standalone`**：v0.23 里 `standalone` 是"这个 profile 自己起一个网关"的 opt-in（临时兼容垫片），池里写了它就会退回「一个 profile 一个网关」，那个独立网关会和根网关抢同一个飞书 app_id，抢到失败一方以 `feishu_app_lock` 退出（正是 #96 的形态）。
- 飞书凭据（`FEISHU_APP_ID` / `FEISHU_APP_SECRET` / `FEISHU_ALLOWED_USERS` 等）写在 **`profiles/<id>/.env`**，不写容器级 `.env` —— 容器级 env 对每个 profile 可见，根网关会拿它去连，把该 profile 挤掉。
- `platforms.api_server` 关掉：容器里根网关已经占了 8642，profile 再绑会冲突。

一个飞书应用只能有一条长连接，所以池里**同一个 app 只能属于一个 profile**；`bind_agent.py` 在创建时就拒绝重复绑定。

容器里的隔离清扫（entrypoint）仍在按「只留 `HERMES_PROFILE`」写死，而 v0.23 的 multiplex 需要「保留所有 profile」——见本文末节与 `fix/hermes-bind-96` 的 `be3f7a7`。

## 池布局（唯一布局）

一个 owner 一个容器：一个 home、多个 profile、**一个**根网关服务全部 profile（Hermes 的 multiplex 拓扑）。`bind_agent.py` 只做两件事：

```bash
# 往池里加一个助手（stdin 传飞书凭据 JSON）
uv run --with pyyaml python3 scripts/bind_agent.py \
  --materialize-profile --root /srv/pools/<owner> \
  --profile-id a1b2c3d4 --owner-id <owner> --env-file model.env --create-pool-home < cred.json

# 生成这个池容器的 compose（一个 service、根网关）
uv run --with pyyaml python3 scripts/bind_agent.py \
  --pool-compose --root /srv/pools/<owner> --owner-id <owner> --write

# 创建失败时只停这一个 profile 的开机 fold，不动同池其他助手
uv run --with pyyaml python3 scripts/bind_agent.py \
  --mark-profile-failed --root /srv/pools/<owner> --profile-id a1b2c3d4 --reason "..."
```

加完的目录形如：

```
/srv/pools/<owner>/            ← 容器挂到 /opt/data
├── compose.yml                根网关：command: gateway run --replace
└── profiles/
    └── a1b2c3d4/
        ├── config.yaml        模型 / 记忆(builtin) / tts；**不写 gateway.standalone**
        ├── .env               该助手的飞书凭据、模型 key、MCP key（0600）
        ├── SOUL.md            profile 标记，缺了它开机不认这个 profile
        └── gateway_state.json desired_state=running（container_boot 据此 fold 进根槽位）
```

四条约定，都是刻意的：

- **不写 `gateway.standalone`**：池里由根网关服务所有 profile；写了 standalone 就退回「一个 profile 一个网关」，正是 #96 的冲突源。
- **凭据只写 `profiles/<id>/.env`**：池容器没有 `env_file`，容器级 env 对每个 profile 都可见，会让根网关抢走某个助手的 app_id。
- **不设 `HERMES_PROFILE`**：wrapper 按 `default` 保留根槽位，命名槽位由 `container_boot` fold 进去；profile 自己的 `.env` 里 `HERMES_PROFILE` 必须等于它的 profile 名。
- **设 `HERMES_POOL=1`**：wrapper 因此保留整池每个 profile 的 `desired_state`（不删兄弟的 `gateway_state.json`），并跳过「只留本 profile」的网关清扫。**少了它，重启后只有第一个助手上线**。

「一助手一容器」那套（独立 home + `gateway.standalone` + 每助手一份 compose 服务）已经从代码里删除，不再有第二条创建路径。

新增 profile 后，脚本会立刻 `docker exec <容器> hermes -p <id> gateway start` 让根网关接管（不等 30s 重扫，失败只告警）；就绪判定读**根** `gateway_state.json` 的两处结构化字段——`served_profiles` 含本 profile，且 `platforms["<id>:feishu"].state == "connected"`（multiplex 下平台键就是 `<profile>:feishu`，没有 per-profile 状态文件）。可单独复检：

```bash
node scripts/feishu_register_app.mjs --pool-ready <容器名> --profile-id <id> --timeout-ms 90000
# 退出码：0 就绪 / 3 超时（输出 {"ok":false,"served":…,"platform":"retrying","reason":…}）
```

删除一个助手就是删一个 profile（`scripts/delete_assistant.py`）：

1. 先在池容器里 `hermes -p <id> gateway stop` 让它下线（容器停了也不阻塞删除）；
2. 把 `profiles/<id>` 改名成 `.deleting-<id>` 再删（容器用户占有的目录用一次性 root 容器 chown 后清）；
3. 只有当**这是池里最后一个** profile 时，才 `docker rm -f` 容器、删 `compose.yml`、删池 home（`root` 本身就是池 home 时保留它）。

MCP 开关（`scripts/manage_assistant_git_mcp.py`）也按 profile 走：`profile_paths(<id>)`、`platforms["<id>:feishu"]` 判就绪、容器与挂载从池 compose 解析。**开/关一个 MCP 不重启容器**：改完 `profiles/<id>/config.yaml` 后调控制面 `rescan-profiles`，host 网关会重新进入 `_load_secondary_profile_config`（每次都是新的 `_load_gateway_config`），只重载这一个 profile 的 `mcp_servers`；老网关缺这个 verb 时才退回重启容器（兜底，会波及整池）。

还没有做的：

1. 用户系统：寻址从 container 改成 `(container, profile)`，`assistant_creations` 增加 `container_id` / `profile`。

## 从布局 A 迁移（旧 home → 池）

早期扫码创建的助手是布局 A：`~/.hermes-agents/<8hex>/` 一个独立 home（`bind.json` + 根 `.env` 里的飞书凭据 + `profiles/owner/` 运行时数据），容器 `hermes-bind-<id>`、`command: gateway run --profile owner`。`scripts/migrate_bind_to_pool.py` 把它们读入一个池 home（默认 `~/.hermes-agents/local`，容器 `hermes-pool-local`），旧目录**只读、不改也不删**。

前提：hermes 镜像必须是 **v0.23.0**（根网关 multiplex、`_config_version: 52`、`memory.provider: builtin` 都是 v0.23 才有的）；迁移前必须停旧容器（释放飞书长连接 + 冻结 SQLite），脚本检测到旧容器还在跑会拒绝，`--stop-legacy` 可代停：

```bash
docker compose -f ~/.hermes-agents/compose.yml -p hermes-bind stop
uv run --with pyyaml python3 scripts/migrate_bind_to_pool.py \
  --root ~/.hermes-agents --owner-id local --env-file .env
docker compose -f ~/.hermes-agents/local/compose.yml -p hermes-pool-local up -d
```

脚本每个旧 agent 做四件事：

1. 从旧根 `.env` + `bind.json` 取凭据（`FEISHU_APP_ID/SECRET`、白名单里的 `open_id`）和旧 `model` 块，调用 `bind_agent.materialize_profile` 生成规范的 `profiles/<id>/`（`.env` 的 `HERMES_PROFILE=<id>`、SOUL.md、`gateway_state.json`、0600 权限）。
2. 复制旧 `profiles/owner/` 的运行时数据：sessions、memories、skills、cron（含 `jobs.json`）、`state.db*`、`response_store.db*`、`runs_idempotency.db*`、logs、bin、`SOUL.md` 等；**不**复制 `config.yaml`/`gateway_state.json` 和过期 `gateway.pid/lock/sock`。
3. 以旧 profile 的 `config.yaml` 为底改 v0.23 池布局：`_config_version: 52`、`memory.provider: builtin`、`platforms.api_server.enabled: false`、去掉 `gateway.standalone`；保留模型/兜底/语音/`platforms.feishu.home_channel` 等自定义项，并跑一遍 `voice_config` 补全语音能力。
4. 渲染池 `compose.yml`（`gateway run --replace` + `HERMES_POOL=1` + `com.myopenclaw.pool-owner` 标签）。

验证就绪：读池 home 根 `gateway_state.json` 的 `served_profiles` 含各 `<id>` 且 `platforms["<id>:feishu"].state == "connected"`（或 `node scripts/feishu_register_app.mjs --pool-ready hermes-pool-local --profile-id <id>` 退出码 0）。

**回滚**：`docker compose -f ~/.hermes-agents/local/compose.yml -p hermes-pool-local down`，再 `docker compose -f ~/.hermes-agents/compose.yml -p hermes-bind start`——旧 home 没动过。确认新池正常后把旧容器 `docker rm hermes-bind-<id>`，并把 `~/.hermes-agents/compose.yml` 改名（防误 `up`）。

## 停和删

停容器：

```bash
docker compose -f ~/.hermes-agents/compose.yml -p hermes-bind stop
```

飞书里的应用已经启用时，开发者后台的「删除应用」是灰的。用创建者账号打开飞书管理后台，进入 **工作台 → 应用管理**，找到该应用，在配置里把它从已启用拨到停用。回到开放平台的 **凭证与基础信息**，底部的删除才会可点。`~/.hermes-agents` 留在磁盘上，不会因为停容器被删掉。

## 备份

`hermes/scripts/backup.sh` 把 `~/.hermes-agents` 另存到 `$BACKUP_ROOT/hermes-agents/`。`.env` 和 `secrets/` 不进快照。对话和 `config.yaml` 在快照里。换一台机器要重新扫码，应用密钥不会从云盘恢复。详见 [备份系统](backup.md)。
