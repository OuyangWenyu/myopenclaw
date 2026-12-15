# 助手服务池化改造 — 交接说明（2026-12-02）

给下一个会话的背景材料。目标读者没有本轮的上下文，所以这里既写"改了什么"，也写"为什么这么改"以及"哪些是实测事实、哪些还没验"。

---

## 1. 目标与结论

**目标**：把"一个助手一个容器"（下称布局 A）改成"一个用户一个容器、容器内多个助手"（下称布局 C），解决容器数量随用户数线性膨胀的问题。

**结论**：
- 布局 A 已从代码中**整条删除**，只保留布局 C。
- 布局 C 的形态：**一个 owner（用户）一个容器**，容器内每个助手是一个 **profile**（`profiles/<8hex>/`），由**一个根网关**以 Hermes 的 multiplex 拓扑统一服务。
- 助手的身份单位是 **profile**，不是 home、不是容器。

---

## 2. 涉及仓库与分支

| 仓库 | 分支 | 说明 |
|---|---|---|
| `E:\code\myopenclaw` | `feat/pool-runtime` | 镜像侧 wrapper、binder、注册脚本、删除、MCP 开关 |
| `E:\code\myopenclaw` | `feat/pool-only`（已并入上者历史） | 先做"只保留池"，再做运行期支持 |
| `E:\code\agent-user-system` | `feat/feishu-user-id` | 身份（飞书企业内 user_id）、传参、失败标记 |

提交清单（按时间顺序）：

```
# myopenclaw（feat/pool-runtime，基于 handoff/81-20261201）
9b6c036  refactor(bind): 删除一助手一容器布局，只保留池（一容器多助手）
e3dbab7  fix(bind): 容忍带 BOM 的 --env-file
08cd375  feat(pool): wrapper 支持一容器多助手（HERMES_POOL=1）
b69593c  feat(pool): 热注册新 profile + 就绪判定读 served_profiles
497d9c9  feat(pool): 就绪判定改用 platforms[<profile>:feishu].state
e8de577  refactor(delete/mcp): 按 profile 删除与开关，不再假设一助手一容器
c1d2a8b  fix(mcp): 开/关 MCP 用 profile 级 rescan，不再重启整池容器
11a8949  feat(create): managed 创建走池并校验 owner/profile

# agent-user-system（feat/feishu-user-id，基于 agent-user-system@837bf82）
31ddf00  feat(identity): 登录时取飞书企业内 user_id，并派生池 owner 摘要
7760523  feat(identity): 池名直接用企业内 user_id
6ac0712  feat(create): 把池 owner 传到创建流程（owner_id）
5b04039  feat(reconcile): 池里失败只标状态不删目录
```

主工作树（`E:\code\myopenclaw`，分支 `fix/yuque-external-102`）**未被改动**；所有改动都在上述分支上。

---

## 3. 关键实测事实（这些是设计依据，别再猜）

全部在服务器 81（rootless docker，uid 1015 `agent-platform-pilot`）上用镜像 `myopenclaw/hermes:latest` 实测：

1. **一个容器一个网关进程**，以 multiplex 服务全部 profile。启动命令 `gateway run --replace`（根 profile）。
2. 根 `$HERMES_HOME/gateway_state.json` 里有两处关键字段：
   ```json
   {
     "served_profiles": ["default", "aaaa1111", "bbbb2222"],
     "platforms": {
       "api_server":        {"state": "connected"},
       "aaaa1111:feishu":   {"state": "connected"},
       "bbbb2222:feishu":   {"state": "retrying"}
     }
   }
   ```
   平台键就是 **`<profile>:feishu`**（default 用 `feishu`）。这是"某个助手是否在线"的唯一权威信号——容器日志是共享的，grep `connected to wss://` 会把别人的连接算进来。
3. **profile 的识别标记是 `SOUL.md`**（`container_boot._named_profile_dirs`），`profiles/default/` 是保留名（会被跳过）。
4. **profile 的配置会在 rescan 时重新加载**：`_start_one_profile_adapters` 每次调用 `_load_secondary_profile_config`，而它每次都执行新的 `_load_gateway_config()`。控制面 verb `rescan-profiles`（`gateway/control_socket.py:534`）实测返回：
   ```python
   {'multiplex': True, 'added': [], 'removed': [], 'rescanned': ['bbbb2222'],
    'parked': [], 'reason': 'control-socket', 'served_profiles': [...]}
   ```
   → **只重扫配置变了的 profile，容器不重启，其他助手连接不断**。
5. **wrapper 会破坏整池，除非 `HERMES_POOL=1`**：默认它删掉其他所有 profile 的 `gateway_state.json`（缺文件 → 不自动启动 → 重启后只剩一个助手），并 kill 掉非当前 profile 的网关槽位。
6. **飞书标识的维度**（决定哪些能换、哪些不能换）：

   | 用途 | 用什么 | 相对谁 |
   |---|---|---|
   | 助手容器的 `FEISHU_ALLOWED_USERS` | `open_id` | **助手自己的应用**（扫码 `registerApp` 返回） |
   | 用户系统登录身份 `users.subject` | `open_id` | **授权应用** `cli_ab8a…` |
   | 池名 / 目录名 / 容器名 | **飞书企业内 `user_id`** | 企业租户 |

   实测授权应用**已有通讯录权限**：`contact/v3/users` 返回 `code 0`，`user_id` 有值（8 位）。所以不需要新申请权限。
   **`FEISHU_ALLOWED_USERS` 不能改成 user_id**——飞书把事件投给助手应用，事件里的 sender 是该应用下的 open_id，Hermes 用它比对白名单。

---

## 4. 改了什么（按层）

### 4.1 镜像 entrypoint（`docker/hermes/entrypoint-wrapper.sh`）

新增 `HERMES_POOL=1` 开关，两处让路：

- **desired_state 段**：池模式不再删兄弟 profile 的 `gateway_state.json`，反而给每个带 `SOUL.md` 的 profile 补齐 `desired_state=running`；
- **网关隔离清扫**：池模式整段跳过（槽位交给 `container_boot` fold）。

非池模式行为一字未改。

### 4.2 绑定脚本（`scripts/bind_agent.py`）

现在是**池专用**，只保留三个入口：

```bash
--materialize-profile --root <pool-home> --profile-id <8hex> --owner-id <owner> \
                      --env-file <dotenv> --create-pool-home   # stdin: 飞书凭据 JSON
--pool-compose --root <pool-home> --owner-id <owner> --write    # 渲染池容器 compose
--mark-profile-failed --root <pool-home> --profile-id <8hex> --reason ...
```

写出的 profile 布局：

```
<pool-home>/                        ← 容器挂到 /opt/data
├── compose.yml                     根网关：command: gateway run --replace，HERMES_POOL=1
└── profiles/<8hex>/
    ├── config.yaml                 模型 / 记忆(builtin) / tts；**不写 gateway.standalone**
    ├── .env                        该助手的飞书凭据、模型 key、MCP key（0600）
    ├── SOUL.md                     profile 标记
    └── gateway_state.json          desired_state=running
```

- 删除的 A 模式代码：`materialize`、`_materialize_binding`、`_write_profile`、`_write_env`、home 扫描、shared compose、`launch_record`、`materialize_stdin`、`mark_failed`、`BindResult`、`PROFILE_CONFIG` 的 standalone 头。
- 保留并修好的细节：`.env` 读取容忍 UTF-8 BOM；`HERMES_PROFILE` 在池里改写为 profile 名（否则会沿用 `owner`）。

### 4.3 注册/创建脚本（`scripts/feishu_register_app.mjs`）

- `applyCredential` 走 `--materialize-profile`（`--owner-id` + `--profile-id`），home 为 `<root>/<owner>`；
- 成功后自动 `--pool-compose --write` + `docker compose up -d`，并 `docker exec <容器> hermes -p <id> gateway start` 热注册（失败只告警）；
- 就绪判定：`waitForPoolProfile(container, profile)`，读 `served_profiles` + `platforms["<id>:feishu"].state == "connected"`；
- 新增 CLI：`--pool-ready <容器> --profile-id <id>`（退出码 0 就绪 / 3 超时）；
- `managedScan`：`ownerId = job.owner_id || owner_digest[:16]`，`profileId = creation_id[:8]`，校验 `record.profile` 与 `record.container_name == hermes-pool-<ownerId>`；
- `markFailed` 改走 `--mark-profile-failed`。

### 4.4 删除（`scripts/delete_assistant.py`）

重写为按 profile 删除：

1. 按 `<root>/<owner>/profiles/<id>` 或直接传池 home 定位；
2. `docker exec <容器> hermes -p <id> gateway stop` 下线（容器停了也不阻塞）；
3. `profiles/<id>` → `profiles/.deleting-<id>` → 清空（root 占有的目录走一次性 root 容器 chown）；
4. **只有当它是池里最后一个 profile** 时才删容器、删 `compose.yml`、删池 home（`root` 本身是池 home 时保留它）。

### 4.5 MCP 开关（`scripts/manage_assistant_git_mcp.py`）

- `OWNER` 常量 → `PROFILE_ROOT` + `profile_paths(<id>)`；
- 容器名从池 `compose.yml` 解析，挂载源改为池 home，助手存在性用 `profiles/<id>/SOUL.md` 证明；
- 就绪判定 `profile_ready()` 读 `platforms["<id>:feishu"]`；
- **开/关 MCP 不重启容器**：`apply` 后调 `rescan_gateway_profiles(Path('/opt/data'))`，只有老网关缺该 verb 时才退回 `docker restart`。

### 4.6 用户系统身份（`agent_user_system/`）

- `contracts.FeishuIdentity` 新增 `tenant_user_id` / `tenant_key` / `pool_owner`；
- `feishu.py` 登录时读 `user_id`（`/authen/v1/user_info`），`pool_owner = user_id`（只接受 `[A-Za-z0-9_-]{1,64}`，否则退回 `owner_digest[:16]`）；
- `secure_store.py`：`users` 增列 `tenant_user_id` / `tenant_key`（新库建表自带，老库 ALTER 补列），注册写入、再登录回填；
- `AssistantExecution` 增 `owner_id`；`web.py` 填 `identity.pool_owner`；`myopenclaw_runner` 的 JSON 带 `"owner_id"`（为空则省略）。

### 4.7 失败处理（`agent_user_system/managed_creation_resources.py`）

`reconcile(keep=False)` 增加池分支，**命中即返回**：

```
定位 <root>/<owner>/profiles/<id>
  → park（best effort）
  → gateway_state.json: desired_state=stopped, status=failed, failure_reason=creation_failed
  → 返回，不再走"一助手一 home"的容器/卷/home 清理
```

**失败刻意不删目录**——`gateway_state.json` + 容器日志是排查"为什么失败"的唯一证据。删除是用户的显式动作（走 `delete_assistant.py`）。

---

## 5. 已验证 / 未验证

### 已验证（在 81 上真机）

| 项 | 证据 |
|---|---|
| wrapper 池模式 | 日志出现 `🧭 池模式：保留全部 profile 的 desired_state` 与 `跳过 gateway 隔离清扫` |
| 一个网关服务整池 | `served_profiles: ['default','aaaa1111','bbbb2222']` |
| 按 profile 的连接状态 | 真应用 `connected`、假应用 `retrying`，同一进程 |
| `--pool-ready` | 真 profile 退出 0；假 profile 退出 3 且 `reason` 指明 `retrying` |
| 重启存活 | `docker restart` 后两个 profile 仍在 `served_profiles`，真应用重新 `connected` |
| MCP rescan | `rescanned: ['bbbb2222']`、`StartedAt` 不变、兄弟 profile 全程 `connected` |
| 单元测试 | myopenclaw：池相关 5 项 + 删除 7 项 + wrapper 池模式 4 项（真 bash）全过；user-system：91 passed / 6 skipped |

### 未验证（下一步要先做）

1. **用户系统发起的完整创建链路**（浏览器扫码 → managedScan → 建池 → ready）没跑过——需要人工扫一次码；
2. `managedScan` 改成 `dryRun:false` 之后的那条路径（compose up + 热注册 + waitForPoolProfile）没真机跑过；
3. `delete_assistant.py` 与 `reconcile` 池分支只有单测，没连真容器跑过；
4. **镜像还没重建**——目前的验证都是把改过的 `entrypoint-wrapper.sh` 用 `-v` 挂载覆盖进容器的。正式部署需要重建 `myopenclaw/hermes:latest`，并把 `/opt/hermes/entrypoint-wrapper.sh` 的新版本打进去。

---

## 6. 下一步建议（按优先级）

1. **重建镜像**（把新 wrapper 打进去），去掉验证时的 `-v` 覆盖；
2. **真机跑一次完整创建**：部署两个分支 → 用浏览器扫码 → 确认 UI 到"已连上"、`served_profiles` 有该 profile；
3. **验证删除与 MCP**：删一个 profile（同池另一个仍在线）、开一个 MCP（容器不重启）；
4. **补 `--managed-v2` 的协议文档**（README/CLAUDE.md 里关于 hermes-bind 的段落已改述池布局，但用户系统侧的接口约定还没写）；
5. 视需要再处理：多租户时 `user_id` 只在企业内唯一 → 池名要改成 `tenant_key + user_id`。

---

## 7. 遗留问题与注意点

- **`users.subject` 仍是 open_id**（未动）。`UNIQUE(issuer, subject)` 决定"同一应用内一人一条"；要变成"企业内一人一条"需要改唯一约束并合并历史重复行——属于第二阶段迁移。
- **池里开/关 MCP 会让该 profile 的会话重建**（rescan 会重连其平台），但不是容器重启；其他助手不受影响。
- **重启池容器时 boot 可能慢 1–2 分钟**：wrapper 的邮箱初始化（`himalaya folder list`）在没有邮箱 env 时会等网络超时。池 compose 里设 `HERMES_PROFILE=default` 可跳过那段工具初始化（它本来就是根 profile）。
- **失败创建的 profile 会留在池里**（`desired_state=stopped`，静默、不占连接）。重新创建同 id 会命中 `assistant profile already exists`，需先走删除。
- 服务器 81 当前状态：**无任何容器**，`/var/lib/agent-platform-pilot/data/assistants/` 只有 `compose.yml`（用户自行清空过）。
