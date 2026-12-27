# git-contribution-stats MCP 仓库级 ACL（阶段 1 / B+）

日期：2026-12-27。状态：已上线，8767 生效。

相关：git-contribution-stats issue #12；阶段 0（public-only）commit `0248de8`；阶段 1（ACL）commit `fe3d39f`（git-stats 仓库 `E:\code\服务改造部署\git-contribution-stats`）。

## 规则

- **认证**：`GIT_STATS_API_KEYS_FILE`（`/run/secrets/auth_keys.json`）的 `key → label`。任何有效 key 都可以调用 8767（无 key / 坏 key → 401）；**不要求**在用户系统 `users` 表里。
- **默认可见**：所有 `visibility='public'` 仓库（2026-12-27：63 个）。
- **private**（2026-12-27：47 个）只有 ACL 授权的 label 可见。
- **`visibility='unknown'` 或缺失 → 永远不可见**（即使 ACL 里有匹配 pattern）。
- **ACL 主体是 label**（不是 user_id）；用户系统 16 人与 label 的对应只用于展示/审计。

## 授权名单（2026-12-27 用户给定）

13 个 label 可看**全部 private**（`"*"`，含以后动态发现的新 private）；其余 41 个 label 只能 public。

| # | label |
|---|---|
| 1 | `zhangyimeng` |
| 2 | `qupengfei` |
| 3 | `zhuxinkai` |
| 4 | `zhaiziyu` |
| 5 | `zhaoyubo` |
| 6 | `houruoyu` |
| 7 | `iHeadwater-bot` |
| 8 | `openclaw-zhixun` |
| 9 | `server-health-notifier` |
| 10 | `legacy-shared` |
| 11 | `songjiaxin` |
| 12 | `zhuanglaihong` |
| 13 | `ouyangwenyu` |

> 说明：`iHeadwater-bot` / `openclaw-zhixun` / `server-health-notifier` / `legacy-shared` 是 bot / 共享账号，用户提供的名单里明确包含；其中 `openclaw-zhixun` 是群开放机器人。

## 数据与部署（81）

- ACL 文件（宿主机）：`/home/gaoyu/.myagentdata/repo-scanner/repo_acl.json`（0644，gaoyu）；容器内 `/data/repo_acl.json`。
- 环境变量：`GIT_STATS_REPO_ACL_FILE=/data/repo_acl.json`。
- 镜像：`local/mcp-git:stage1-fe3d39f`（revision `fe3d39f…`），容器 `git-contribution-stats-mcp`，healthy。
- 回滚：`git-contribution-stats-mcp-before-stage1-20261227`（stage0 镜像，已 exited）。
- 文件格式：

  ```json
  {"version": 1, "private_grants": {"<label>": ["*"]}}
  ```

  pattern 还支持 `platform/owner/repo`、`owner/repo` 和通配符（如 `dlut-water/zhixun-*`）；`*` = 全部 private。
- ACL 变更：编辑 81 上的该文件即可，服务按 (dev, ino, mtime_ns, ctime_ns, size) 判文件变化并**自动重载**，不用重启。

## 语义 / 实现（git-stats 侧）

- 请求 label 来自 `core/access.py` 的 `current_user` ContextVar（由 `mcp_server.server` 的 auth middleware 设置，原 `_current_user` 同一个对象）。
- `resolve_repo_scope(public_only=True)` = `public ∪ (visibility='private' ∧ 匹配该 label 的 private pattern)`；查询参数只能在这个 scope 内继续缩小。
- 5 个工具（`get_daily_report` / `query_commits` / `query_authors` / `get_issue_events` / `list_repos`）以及所有聚合都走同一个 scope。
- ACL 文件缺失 / JSON 非法 → 记 warning，**退化为无 private 授权（仍 public-only）**，不会 fail-open。
- `core/repo_acl.py` 解析/匹配；测试 `tests/test_repo_acl.py`、`tests/test_repo_filter.py` 覆盖：缺失/非法 fail-closed、重载、`*` 对新增 private 生效、跨 label 不越权、unknown 不可见。

## 运维注意

- **不要把 ACL 写进 `auth_keys.json`** —— 该文件会被 81 上的 `mcp_authority_81` 发布器整份重写。ACL 独立文件，重启/发布不覆盖。
- 离职 / 吊销：在用户系统 / 统一凭据库里吊销 key（从 `auth_keys.json` 移除）即失效（401）；ACL 里残留的授权行无害，可顺手删。反过来只删 ACL 不会让已发出的 key 失效。
- 用户系统 `users` 16 人 ↔ 54 个 label：**不是** ACL 的门槛；38 个没有用户系统账号的 label 也可以被单独授权（本次 13 个里就包括 `houruoyu`、`songjiaxin`、`zhuanglaihong`、`ouyangwenyu` 等未在 users 的）。
- 用户系统 16 个 user 能对上的 label 关系（2026-12-27 通过 authority identity→digest→label 核对，仅展示/审计用）：张义猛=`zhangyimeng`、曲鹏飞=`qupengfei`、朱欣凯=`zhuxinkai`、翟紫宇=`zhaiziyu`、赵宇博=`zhaoyubo`、李子林=`lizilin`、秦家骏=`qinjiajun`、赵利欣=`zhaolixin`、郭中基=`guozhongji`、闫永斌=`yanyongbin`、马昊然=`mahaoran`、`ymg`=`ymg`、王硕=`agent-38af34acd83784a6ccdf323c72572d6f`、韦佳安=`agent-4310682b64565b80bd65fb07555dc925`、王宣淇=`agent-5999b373d62a0f9565af19b3d24d8ed5`、王亚妮=`agent-b5cb221a7cff7fc97a45e946ef93b62d`。

## 验证记录（2026-12-27）

- 用真实 key 调 8767：
  - 授权 label 例 `zhuxinkai` → `list_repos` **110** 条（63 public + 47 private）。
  - 未授权 label 例 `lizilin` → `list_repos` **63** 条（全 public）；用私有仓库 `gitcode/dlut-water/IdP` 过滤 `query_commits` → **0** 条。
- ACL 文件 13 个 label 与授权名单一致；容器 env / 镜像已确认。
- 本地测试：**344 passed / 1 failed**（唯一失败为 Windows 上 `os.fsync` 的旧环境问题；Windows 不支持 `test_env_loading.py` 的 `os.geteuid`，跳过）。

---

## 阶段 2（A）：myopenclaw MCP 网关（2026-12-27 上线）

- 入口不变：`https://jupyterhub.waterism.com:8767/mcp` 和 `http://10.48.0.81:8767/mcp` 都仍用「URL + 每用户 key」：
  - 客户端发 `Authorization: Bearer <per-user key>` → **myopenclaw 网关**（81 的 `git-stats-gateway.service`，`/home/zhangyimeng/gitstats-gateway`，监听 `10.48.0.81:8767`）
  - 网关：`key → label`（读同一份 `auth_keys.json`，54 把 key 全认）→ label 的策略（`config/git-stats-repo-acl.json` 的部署副本 `/home/zhangyimeng/gitstats-gateway/policy.json`）→ scope
  - 网关去掉客户端自带的 `X-MyOpenClaw-*`，用 **service token** + `X-MyOpenClaw-Scope`（base64url JSON：`{"v":1,"include_public":true,"private_grants":["*"]}`）+ `X-MyOpenClaw-Label`（仅审计）调 git-stats。
  - git-stats（stage2 commit `c42461f`，镜像 `local/mcp-git:stage2-c42461f`，容器名 `git-contribution-stats-mcp`，healthy）**只监听 127.0.0.1:18767**，只认 service token；缺/坏 scope → 403；per-user key 直连 → 401。
- **service token**：`/var/lib/docker/volumes/git-contribution-stats-config/_data/git_stats_service_token`（host）↔ `/run/secrets/git_stats_service_token`（容器，600）。只在网关 ↔ git-stats 之间用，**不发给用户**。
- **回滚**：stage1 容器已停并改名 `git-contribution-stats-mcp-stage1-rollback-20261227`（镜像 `stage1-fe3d39f`）；stage0 回滚容器也在；stage1 的 `/data/repo_acl.json` 保留作回滚。
- **验收（2026-12-27，切换后）**：两条 URL 都测过——`zhuxinkai`（授权）→ `list_repos` **110**（63 public + 47 private）；`lizilin`（未授权）→ **63**；无 key → 401；客户端伪造 `X-MyOpenClaw-Scope`（`["*"]`）+ 未授权 key → 仍 63（网关剥离）；直连 18767 用 per-user key → 401；5 个工具正常（daily/commits/authors 等）。
- **更新 policy**：改 `config/git-stats-repo-acl.json` 并同步到 81 的 `/home/zhangyimeng/gitstats-gateway/policy.json`（网关每请求读，无需重启）；或直接改 81 上那份网关 policy。改 8767 的入口/端口前先看本文件。
- **网关代码**：`services/git-stats-gateway/`（`gateway.py`、`README.md`、`requirements.txt`）；测试 `tests/test_git_stats_gateway.py`（7 例）。
- 注意：现在 stage1 的 `/data/repo_acl.json` 已不参与网关模式（scope 由网关按 `policy.json` 算出）；`auth_keys.json` 仍由用户系统发布器整份重写，不受影响。
