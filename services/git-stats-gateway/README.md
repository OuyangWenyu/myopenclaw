# git-stats MCP gateway（阶段 2 / A）

`myopenclaw` 侧的 MCP 网关：对外保持「URL + 每用户 key」不变，对内用服务 token + scope 调
git-stats（阶段 2，只监听 `127.0.0.1:18767`）。

## 调用链

```
外部用户 / WorkBuddy / 池化助手
  URL: https://jupyterhub.waterism.com:8767/mcp  或  http://10.48.0.81:8767/mcp
  Authorization: Bearer <用户自己的 per-user key>
        ↓
此网关（81 上，监听 0.0.0.0:8767）
  key -> label (auth_keys.json)
  label -> scope (config/git-stats-repo-acl.json)
  去掉客户端自带的 X-MyOpenClaw-*；加服务 token + scope
        ↓
git-stats MCP 127.0.0.1:18767（只认服务 token；按 scope 过滤）
```

## 环境变量

| 变量 | 说明 |
|---|---|
| `GATEWAY_AUTH_KEYS_FILE` | `key -> label` JSON；与 git-stats 阶段 1 用同一份 `auth_keys.json`（81 上是 `/var/lib/docker/volumes/git-contribution-stats-config/_data/auth_keys.json`） |
| `GATEWAY_POLICY_FILE` | myopenclaw 拥有的策略（仓库内 `config/git-stats-repo-acl.json` 的部署副本）：`{"version":1,"private_grants":{label:[pattern...]}}` |
| `GATEWAY_SERVICE_TOKEN_FILE` | 服务 token 文件（单行；只网关与 git-stats 可读） |
| `GATEWAY_UPSTREAM` | `http://127.0.0.1:18767`（git-stats 仅回环端口） |
| `GATEWAY_BIND_HOST` / `GATEWAY_BIND_PORT` | 默认 `0.0.0.0` / `8767` |
| `GATEWAY_TEST_ONLY_LEGACY_AUTH=1` | **仅测试**：把用户 key 原样转给 stage1 上游（不替换成服务 token、不带 scope）。生产禁用。 |

## 上游（git-stats gateway 模式）契约

- `Authorization: Bearer <service token>`（只认这个）
- `X-MyOpenClaw-Scope: base64url(JSON, 无 padding)`，例如
  `{"v":1,"include_public":true,"private_grants":["*"]}`
  - `include_public` bool；`private_grants` pattern 数组（同 stage-1 `*` / `platform/owner/repo` / `owner/repo` / glob）
  - 有效范围 = `(include_public ? all public : ∅) ∪ (visibility='private' ∧ matches private_grants)`
  - `visibility='unknown'` 永不可见；查询参数只能在范围内缩小
  - scope 缺失/非法 → git-stats 必须拒绝（403）
- `X-MyOpenClaw-Label: <label>`：仅审计，不参与授权

## 启动（81）

```bash
# 源码与依赖
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt

export GATEWAY_AUTH_KEYS_FILE=/var/lib/docker/volumes/git-contribution-stats-config/_data/auth_keys.json
export GATEWAY_POLICY_FILE=/home/zhangyimeng/gitstats-gateway/policy.json
export GATEWAY_SERVICE_TOKEN_FILE=/var/lib/docker/volumes/git-contribution-stats-config/_data/git_stats_service_token
export GATEWAY_UPSTREAM=http://127.0.0.1:18767
python gateway.py --host 0.0.0.0 --port 8767
```

切到生产前，可先 `--port 18768` + `GATEWAY_TEST_ONLY_LEGACY_AUTH=1`（对当前 stage1 8767）
验证 MCP 透传；阶段 2 上游就绪后去掉该测试开关，网关正式接管 8767。

## 安全

- **服务 token 不发给用户**：用户仍用自己的 per-user key；token 只在网关 → git-stats 一段。
- 网关总是删除客户端带来的 `X-MyOpenClaw-*` 再计算自己的 scope。
- policy 缺失/非法：记 warning，退化为 public-only（不给 private）；auth_keys 读不到：503。
- 网关需以能读 `auth_keys.json` 的账号/权限运行（当前该文件 `lizilin 0600`）。
