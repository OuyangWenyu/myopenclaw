# 外部 MCP 热附着（通用）

`scripts/external_mcp.py` 提供合同 `schema_version: "1"` 的通用外部可信 MCP 附着运行时（Phase 1 + Phase 2）。独立 Compose 项目自行管理镜像、数据卷、网络和凭据，只需要提供一份**不含原始密钥**的外部服务描述符，再由宿主机私有信任层完成一次显式配对；运行时不修改社区默认配置，也不把任何具体服务名写进仓库。

## 定位与边界

当前已实现：

- 宿主机私有信任层（配对记录 + 描述符副本 + `secret_ref` → 宿主机文件映射）
- 一次性显式配对 `pair`
- 启动/重载前的失败即关闭校验（`MATCH_*` 原因码）
- 热附着 `apply`：`docker network connect`、目标 profile `.env` 托管键、`mcp_servers` 托管块、plugin reload
- 校验失败自动吊销 `detach` / `unpair`
- `start.sh` 启动完成后自动 `apply`（空信任层为 no-op；失败不阻塞主栈启动；容器重建后自动补网络）
- Hermes 构建期补丁让 `reload-plugins` 同时刷新目标 profile 已缓存 agent 的工具表（回执 `mcp_agents_refreshed`），`apply` 后已打开会话在下一轮即可见新工具（需要重建 `hermes` 镜像后生效）

Phase 3 非目标（尚未实现）：

- 社区自有 Hermes 运行时钩子与按会话门（非 `dm`、话题、会话类型缺失、子代理 → `MATCH_SESSION_DENIED`）
- 真正的 `[OWNER_OK]` 自检（当前仅做配置级校验：owner 存在、格式、sha256 与配对记录一致）
- 守卫插件文件自动安装/升级（当前只校验已安装的插件与钩子）

没有配对记录时，运行时不触碰 Docker、不修改任何配置，`start.sh` 也不会产生任何额外输出；未配对用户的默认栈行为完全不变。

## 私有信任层

根目录由 `MYOPENCLAW_EXTERNAL_MCP_STORE` 指定，缺省 `${XDG_CONFIG_HOME:-$HOME/.config}/myopenclaw/external-mcp`。创建时目录权限 `0700`，所有写入文件权限 `0600`，采用同目录临时文件 + `os.replace` 原子替换。

```text
<store>/
├── descriptors/<service_id>.json   # 规范化后的描述符（不含原始密钥）
└── pairs/<service_id>.json         # 一次性显式配对记录 + 完整指纹 + secret_ref 映射
```

`pairs/<service_id>.json` 记录服务 ID、档位、目标 profile、目标容器、`secret_files` 映射、`owner_binding_sha256`（仅哈希，无 owner 原文）、完整指纹与 `fingerprint_sha256`。

## 描述符 schema（`schema_version: "1"`）

描述符是 JSON（也支持可选 PyYAML 解析的 YAML），顶层字段固定为：

`schema_version`、`service_id`、`protocol`、`endpoint`、`transport`、`no_proxy_hosts`、`dashboard`（可选）、`owner_binding`、`tiers`。

示例（占位值，不含任何真实服务信息）：

```json
{
  "schema_version": "1",
  "service_id": "example-service",
  "protocol": {"type": "mcp", "transport": "streamable_http", "stateful": false},
  "endpoint": {
    "url": "http://example-service:8787/mcp",
    "healthcheck_url": "http://example-service:8787/healthz",
    "tls_required": false
  },
  "transport": {"kind": "docker_internal", "network_name": "example-service-agents", "internal": true},
  "no_proxy_hosts": ["example-service"],
  "owner_binding": {"required": true, "format": "<platform>:<sender_id>"},
  "tiers": {
    "draft": {
      "secret_ref": "file:///run/secrets/example_token",
      "required_guard": null,
      "host_config": {"agent.image_input_mode": null, "delegation.inherit_mcp_toolsets": null},
      "session_policy": {
        "allowed_chat_types": ["dm"],
        "deny_groups": true,
        "deny_topics": true,
        "deny_missing_chat_type": true,
        "deny_subagents": true
      },
      "server_discovered_tools": ["draft_reading", "revise_draft"],
      "model_allowlist_tools": ["draft_reading", "revise_draft"],
      "forbidden_in_allowlist": []
    }
  }
}
```

关键约束：

- `secret_ref` 只写 `file://` 引用，禁止原始令牌；描述符字符串值若命中原始密钥启发式（长 hex / 长 base64），整体按 `MATCH_SCHEMA_INVALID` 拒绝。
- `dashboard`（可选）是档位外唯一允许的凭据引用，`agent_access` 必须为 `forbidden`，看板凭据**永不注入任何 agent**。
- `tiers` 是对象映射；每个档只包含 `secret_ref`、`required_guard`、`host_config`、`session_policy`、`server_discovered_tools`、`model_allowlist_tools`、`forbidden_in_allowlist`。
- `model_allowlist_tools` 必须是 `server_discovered_tools` 的子集；`forbidden_in_allowlist` 中的工具即使服务端返回也禁止进入模型白名单。
- `required_guard` 非空时核验插件清单（`plugin`、`min_version`、`hooks`）、`plugin_settings` 与 `host_config`；需要 owner 绑定时从目标 profile 的 `plugins.entries.<plugin>.settings.owner` 读取本人标识并存 `sha256`。
- 描述符副本与配对记录都不包含原始令牌或 owner 原文。

## CLI 用法

全局选项：`--store PATH`、`--hermes-root PATH`（缺省 `$HERMES_ROOT` 或 `~/.hermes`）、`--json`（各子命令均支持）。输出从不打印令牌值或 owner 原文。

```bash
# 1. 一次性显式配对（可重复执行，覆盖即重新批准）
python3 scripts/external_mcp.py pair \
  --service example-service \
  --descriptor /path/to/descriptor.json \
  --tier chat \
  --profile default \
  --container hermes \
  --secret-file 'file:///run/secrets/example_chat=/path/on/host/chat-secret'

# 2. 热附着（可指定一个服务；空清单时是 no-op）
python3 scripts/external_mcp.py apply
python3 scripts/external_mcp.py apply --service example-service --dry-run --json

# 3. 状态（不打印任何取值）
python3 scripts/external_mcp.py status --json

# 4. 撤销附着但保留配对（容器重建后可重新 apply）
python3 scripts/external_mcp.py detach --service example-service

# 5. 撤销并删除配对记录与描述符副本
python3 scripts/external_mcp.py unpair --service example-service
```

- **空信任层 / 无配对**：`apply` 打印 `no paired external MCP services` 并退出 0，不调用 `docker`、不创建目录、不写任何文件；`--json` 模式下输出空结果对象（`results`/`services` 为空，`message` 保留同一提示）。
- **`--dry-run`**：静态校验（描述符/漂移/凭据/守卫/owner/工具集静态一致性/命名冲突）照常执行；网络、代理、探针与工具集实际观察标记为 `skipped`；不产生 Docker 变更与文件写入，也不调用 reload。
- **`--no-reload`**：只写网络/凭据/配置（单次写入，不做两段式移除-重加），不调用网关 reload，也不输出 `/reload-mcp` 提示。供启动脚本在 `hermes` 容器刚被创建/重建时使用（网关启动时会直接读取落盘的最终配置）。
- **退出码**：`0` 全部成功；`1` 有服务校验失败；`2` 用法或存储错误。

`apply` 有变更时会提示：如当前有已打开的会话，请在目标 profile 的私聊发 `/reload-mcp` 刷新工具表。若目标网关已打上会话刷新补丁（回执 `mcp_agents_refreshed: true`），提示不再输出、`--json` 也不再带 `hint`。

## 启动自动 apply

`scripts/start.sh` 在 `docker compose up` 与 Hermes 重启完成后、Uptime Kuma 初始化之前执行一段可选的热附着：

- 先按 `MYOPENCLAW_EXTERNAL_MCP_STORE` / `${XDG_CONFIG_HOME:-$HOME/.config}/myopenclaw/external-mcp` 定位信任层；`pairs/*.json` 不存在时整段跳过，**不调用 python/docker、不输出任何内容**。
- 存在配对记录时，最多等待 30 秒确认 `hermes` 容器处于 `Up`，然后执行 `python3 scripts/external_mcp.py apply`。若 `hermes` 的 `StartedAt` 与本次启动前不同（容器刚被创建/重建），追加 `--no-reload`：此时网关尚未/正在启动，会直接读取落盘配置，避免无意义的重载告警；容器未重建时走正常 `apply`（含 reload 与会话刷新）。
- 返回 `0` 打印完成；返回非零（校验失败或存储错误）只打印 `MATCH_*`/`LOCAL_*` 告警，**不阻塞主栈启动**，该服务保持未附着。
- `docker network connect` 是运行时状态，容器重建后会丢失；下次 `start.sh` 自动 `apply` 会把它接回并补齐配置。
- 该段不含任何具体服务名；手工执行与 `start.sh` 走同一份信任层与 `apply` 逻辑。

## 自动刷新会话工具表

Hermes 网关的 `reload-plugins` 控制接口只重新发现插件并增删 MCP 服务器，已打开会话的 agent 仍持有建会话时的工具快照。镜像构建期补丁 `docker/hermes/patch-mcp-agent-refresh.py` 在该控制接口的 reconcile 之后调用与 `/reload-mcp` 相同的 `_mcp_reload_refresh_cached_agents`（多路复用下进入目标 profile 的 `_profile_runtime_scope`），并在回执里新增 `mcp_agents_refreshed` 字段：

- 新镜像：`apply` 触发 reload 后，目标 profile 已打开的会话在下一轮即使用新工具表；`ServiceResult.agents_refreshed` 为真，`--json` 结果条目包含该字段，CLI 不输出 `/reload-mcp` 提示。
- 旧镜像（未重建，或刷新调用失败）：回执缺少该字段或为 `false`，`apply` 增加本地警告 `LOCAL_AGENT_REFRESH_UNAVAILABLE` 并保留 `/reload-mcp` 提示，行为与 Phase 1 一致。
- 两段式 reload（移除后重建托管块）以**最后一次** reload 的回执为准。
- 补丁锚点失配时 `docker compose build hermes` **构建失败**（fail-loud），不会静默出厂未打补丁的镜像。升级上游 base 后需重跑 `tests/test_hermes_mcp_agent_refresh_patch.py` 对齐锚点。
- 该补丁需重建镜像（`./scripts/start.sh --build`）后才在运行栈生效。

## 迁移已有手工条目

之前手工写进 profile `config.yaml` / `.env` 的外部 MCP 条目，先转为托管状态再由运行时接管：

1. 先执行一次 `pair`，生成配对记录与描述符副本。
2. 删除 `config.yaml` 中旧的 `mcp_servers.<service_id>` 块，或把它改成带 `managed_by: external-mcp` 的等价结构（缺该标记会让 `apply` 以 `LOCAL_CONFIG_CONFLICT` 拒绝改写，且不会自动覆盖）。
3. 删除 `.env` 中旧的自定义令牌键；由 `apply` 写入托管键 `MYOPENCLAW_EXTERNAL_<SERVICE_SLUG>_TOKEN`。
4. 执行 `apply`，再执行一次应返回 `unchanged`；之后 `start.sh` 会自动维持该服务。

## 校验顺序与原因码

对每个已配对服务按以下顺序检查，返回首个失败（失败即关闭，并自动吊销该服务的托管配置）：

1. 描述符载入/解析、档位存在、完整指纹一致
2. 档位 `secret_ref` 可解析、文件为常规文件、内容去首尾空白后无空白/控制字符且长度 16–512；不同 `secret_ref` 解析出的值不得相同（含 `dashboard.secret_ref`），档位 `secret_ref` 也不得与 `dashboard.secret_ref` 相同
3. 目标容器运行、网络存在且 `internal` 与描述符一致、必要时把目标容器接入网络；健康检查与 MCP `initialize` 可达
4. 目标容器若设置了任一 `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY`（大小写不敏感），`NO_PROXY` 与 `no_proxy` 都必须非空并覆盖全部 `no_proxy_hosts`
5. 守卫插件清单存在且包含全部必需钩子；版本 `>= min_version`；`plugin_settings` 与 `host_config` 类型敏感相等
6. owner 绑定：配置中的 `settings.owner` 存在、格式合法且 sha256 与配对记录一致
7. `tools/list` 与 `server_discovered_tools` 精确集合相等；白名单不含 `forbidden_in_allowlist`；观察到的工具减去白名单必须全部落在 `forbidden_in_allowlist` 内

| 原因码 | 含义 |
| --- | --- |
| `MATCH_UNPAIRED` | 没有用户配对记录（或指定服务未配对） |
| `MATCH_SCHEMA_INVALID` | 描述符缺失、schema 不符、含原始密钥，或无法解析 |
| `MATCH_PAIRING_DRIFT` | 完整配对指纹变化（服务 ID、endpoint.url、transport、tier、目标 profile、required_guard、host_config、owner 哈希），或档位不存在 |
| `MATCH_SECRET_INVALID` | 凭据不可解析、缺失、为空、格式/长度非法、initialize 401/403，或不同引用同值 |
| `MATCH_NETWORK_UNREACHABLE` | 容器未运行、网络缺失或 `internal` 不符、健康检查非 200、MCP 连接错误或 `initialize` 未返回结果 |
| `MATCH_PROXY_BYPASS_MISSING` | 容器已设代理，但 `NO_PROXY` 或 `no_proxy` 缺失或未覆盖全部主机 |
| `MATCH_GUARD_MISSING` | 插件清单缺失、必需钩子缺失、`plugin_settings` 或 `host_config` 不一致 |
| `MATCH_GUARD_VERSION_LOW` | 插件与钩子齐全，但版本低于 `min_version` |
| `MATCH_OWNER_UNBOUND` | owner 未绑定、格式非法或哈希不一致；`detail.guard_reason` 为 `OWNER_UNSET` / `OWNER_INVALID` / `OWNER_MISMATCH` |
| `MATCH_TOOLSET_MISMATCH` | `tools/list` 与 `server_discovered_tools` 不一致、出现重复项、存在额外的非禁止工具，或 `initialize`/`tools/list` 返回非 401/403 的失败状态 |
| `MATCH_FORBIDDEN_TOOL_EXPOSED` | 生效白名单包含 `forbidden_in_allowlist` 中的工具 |
| `MATCH_SESSION_DENIED` | 保留给后续阶段（Phase 3）的主机通用按会话门 |

本地错误码（非合同匹配原因码）：

| 本地码 | 含义 |
| --- | --- |
| `LOCAL_DOCKER_UNAVAILABLE` | 无法调用 docker 或 docker 不可用；失败时仍尽力清理本地托管配置 |
| `LOCAL_CONFIG_CONFLICT` | 同名 `mcp_servers` 条目已存在但无 `managed_by: external-mcp` 标记，或目标配置无法被外科式安全改写；不会改动非托管条目 |
| `LOCAL_WRITE_FAILED` | 写入目标配置或环境文件失败 |
| `LOCAL_RELOAD_UNAVAILABLE` | reload 接口不可用或返回未重载；仅告警，不回滚已通过校验的配置 |
| `LOCAL_AGENT_REFRESH_UNAVAILABLE` | reload 回执缺少 `mcp_agents_refreshed`（旧镜像/无补丁）或为 `false`；仅告警，保留 `/reload-mcp` 提示 |

## 热附着行为

`apply` 行为：

1. 若目标容器尚未接入描述符声明的网络，执行一次 `docker network connect`（已接入则跳过）。
2. 在目标 profile 的 `.env` 写入托管键 `MYOPENCLAW_EXTERNAL_<SERVICE_SLUG>_TOKEN`（0600；替换同名行或追加；拒绝换行/NUL）。
3. 在目标 profile 的 `config.yaml` 写入 `mcp_servers.<service_id>` 托管块：`url`、`protocol: handshake`、`Authorization: Bearer ${...}`、`tools.include`（精确等于 `model_allowlist_tools`）、`resources: false`、`prompts: false`、`connect_timeout: 60`、`timeout: 120`、`enabled: true`、`managed_by: external-mcp`。已有同名非托管条目会拒绝改写。
4. 任一校验或写入失败时自动吊销：删除托管条目、删除托管环境键、尽力断开网络并尽力 reload。

幂等性：条目、环境键与网络状态都与目标一致时不写文件、不重连网络、不调用 reload。

已有托管条目且任一项发生变化（配置块内容变化、托管环境键/令牌轮换，或网络重新接入）时采用两段式 reload：先写「移除」版本并 reload，再写目标版本并 reload，促使网关重新建立 MCP 连接（避免条目名不变但令牌已换时旧连接继续复用旧令牌）；不需要重建容器。若 reload 接口不可用，仅输出 `LOCAL_RELOAD_UNAVAILABLE` 警告；若回执没有 `mcp_agents_refreshed: true`，另加 `LOCAL_AGENT_REFRESH_UNAVAILABLE` 警告并保留 `/reload-mcp` 提示。

## 运行边界与安全注意

- **网络接入是运行时状态**：`docker network connect` 不持久化；容器重建后会掉网，`start.sh` 末尾的自动 `apply` 会补回（信任层为空时整段跳过）。
- **MCP 配置刷新**：`apply` 重载插件并（新镜像）刷新已缓存 agent 的工具表；未打补丁的旧镜像仍会告警 `LOCAL_AGENT_REFRESH_UNAVAILABLE`，需在目标 profile 私聊发送 `/reload-mcp` 刷新。
- **仅目标 profile/容器**：一个服务只附着到配对时批准的那一个 profile 与容器；兄弟 profile 与容器不受影响。重新 `pair` 覆盖配对记录不会自动撤销旧目标 profile/容器上已写入的托管配置；改变 tier、目标 profile 或目标容器前，先对旧配对执行 `detach`。
- **`dashboard.secret_ref` 永不注入**任何 agent 容器、环境或 MCP 头。
- **文件权限**：信任层目录 `0700`、记录与描述符副本 `0600`、目标 `.env` `0600`；`config.yaml` 保持原有权限；目标配置文件不存在或无法解析时拒绝改写（`LOCAL_CONFIG_CONFLICT`）。
- **令牌与身份**：令牌只作为 stdin JSON 传给容器内探针脚本（不进 `docker exec` 参数、不进日志），owner 只保存 `sha256`；CLI 输出、状态与错误详情均不含令牌或 owner 原文。
- **验证探针**：`DockerCLI.probe` 通过 `docker exec -i <container> <python> -c <内置探针>` 运行探针（healthcheck GET → `initialize` → `tools/list`，兼容 JSON 与 SSE `data:` 行），探针参数（含令牌）只经 stdin 传入；依次尝试 `/opt/hermes/.venv/bin/python3`、`/opt/hermes/.venv/bin/python`、`python3`。
- **离线/无 PyYAML**：运行时模块导入不依赖 PyYAML；读取 `config.yaml` / `plugin.yaml` 使用纯文本路径读取，写 `config.yaml` 使用外科式文本改写。只有 YAML 描述符解析需要可选的 PyYAML；建议使用 JSON 描述符。
- **测试与冒烟**：`tests/test_external_mcp_schema.py`、`tests/test_external_mcp_checks.py`、`tests/test_external_mcp_render.py`、`tests/test_external_mcp_validate.py`、`tests/test_external_mcp_apply.py`、`tests/test_external_mcp_docker.py`、`tests/test_external_mcp_start_wiring.py` 与 `tests/test_hermes_mcp_agent_refresh_patch.py` 使用虚构服务名 `example-service`，覆盖 schema、指纹、凭据、代理、守卫、owner、工具集、幂等、令牌轮换与两段式 reload、失败吊销、CLI、Docker 适配器白名单、start.sh 自动 apply 与构建期刷新补丁。
