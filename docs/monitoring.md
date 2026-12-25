# 服务监控体系

双层监控：Uptime Kuma（服务级，Docker 容器）+ Healthchecks.io（主机级，云端死信开关）。

## 架构

```
Layer 1: Uptime Kuma (Docker 容器)
  ├── HTTP 监控: 各服务端点
  ├── Docker 容器监控: 容器运行状态
  └── 告警 → 飞书群机器人 Webhook

Layer 2: Healthchecks.io (云端)
  ├── 宿主机 launchd 每 60s ping
  ├── 整机/Docker 全崩时，Healthchecks.io 检测 silence
  └── 告警 → 邮件
```

两层独立：Layer 1 自身挂了，Layer 2 仍能告警。

## Uptime Kuma

### 容器配置

`docker-compose.yml` 中 `uptime-kuma` 服务：

| 配置项 | 值 |
|--------|-----|
| 镜像 | `louislam/uptime-kuma:latest` |
| 端口 | `${UPTIME_KUMA_PORT:-3001}` |
| 数据卷 | `~/.uptime-kuma:/app/data` |
| Docker socket | `/var/run/docker.sock:ro` (容器状态监控) |
| 资源限制 | 512M 内存 / 0.5 CPU |

### 首次设置

1. 启动服务：
   ```bash
   cd ~/code/myopenclaw && ./scripts/start.sh
   ```

2. 访问 Web UI：
   ```
   http://localhost:3001
   ```

3. 创建管理员账号（用户名 + 密码）。

4. 设置中文（可选）：Settings → Language → 中文。

### 添加监控目标

**自动方式（推荐）**：运行注册脚本，把脚本内置的监控项清单（HTTP + Docker 容器）批量写入 Uptime Kuma 的 SQLite：

```bash
bash scripts/setup-uptime-kuma.sh
```

脚本**直接操作 `~/.uptime-kuma/kuma.db`，不需要 API 凭证**，也不会提示输入账号密码。前提是库里已有管理员账号——没有的话它会提示后退出，先去 http://localhost:3001 创建账号再重跑。`start.sh` 在主栈起来后会自动调用一次（`--quiet`）。

幂等运行——已存在的监控会自动跳过。**监控项清单是脚本里的 `MONITORS` 数组**（不是从 `docker-compose.yml` 动态读取），新增服务后要同步补一行再重跑。

**手动方式**（备选）：在 Uptime Kuma Web UI 逐一添加。

**HTTP 监控**（类型选择 "HTTP(s)"，脚本统一用 `interval=60`）：

| 名称 | URL | 状态码 | 说明 |
|------|-----|--------|------|
| Hermes Dashboard | `http://hermes-dashboard:9119` | 200-299, 300-399 | 监控面板（basic auth admin/admin） |
| OpenClaw Gateway | `http://openclaw-gateway:18789/healthz` | 200-299 | 有 /healthz 端点 |
| aisecretary | `http://aisecretary:8000/health` | 200-299 | 事务数据库 MCP 服务 |
| TDAI Memory | `http://tdai-memory:8420/health` | 200-299 | Agent 长期记忆 Gateway |
| Repo Scanner MCP | `http://repo-scanner-mcp:8001/health` | 200-299 | 研发日报数据服务 |
| FreshRSS | `http://host.docker.internal:8081` | 200-399 | RSS 聚合（dailyinfo 独立栈，宿主机 loopback） |
| Yuque MCP | `http://yuque-mcp:18001/sse` | **仅 401** | 语雀知识库 MCP（本机 SSE）。不带 token 探针得到 401 —— "容器活着 + key 已配置"的双重信号。**刻意不接受 2xx**：key 为空时上游是无认证直通（200），接受 2xx 会让这个 fail-open 状态永远显示绿 |

> **注意**：myopenclaw 自己的服务用 Docker 内部 DNS（容器名）；dailyinfo 是独立 compose 栈，FreshRSS 走 `host.docker.internal:8081`（宿主机 loopback），Docker 监控仍可按容器名 `dailyinfo-freshrss` / `dailyinfo-scheduler` 覆盖。

**Docker 主机配置**（Docker 容器监控的前置条件）：

首次使用 Docker 监控前，需要在 Uptime Kuma 中配置 Docker 连接：
1. Settings → Docker Hosts → Setup Docker Host
2. Socket Type: Unix Socket
3. Socket Path: `/var/run/docker.sock`
4. Name: Mac mini Docker

或者直接插入数据库（自动脚本会尝试自动处理）：
```bash
docker compose exec uptime-kuma sqlite3 /app/data/kuma.db \
  "INSERT INTO docker_host (user_id, docker_daemon, docker_type, name) VALUES (1, '/var/run/docker.sock', 'socket', 'Mac mini Docker');"
```

**Docker 容器监控**（类型选择 "Docker"）：

| 名称 | 容器名 |
|------|--------|
| Docker: hermes | hermes |
| Docker: hermes-coder | hermes-coder |
| Docker: hermes-finance | hermes-finance |
| Docker: hermes-daoyuan | hermes-daoyuan |
| Docker: hermes-dashboard | hermes-dashboard |
| Docker: claude-code | claude-code |
| Docker: openclaw-gateway | openclaw-gateway |
| Docker: uptime-kuma | uptime-kuma |
| Docker: backup-cron | backup-cron |
| Docker: aisecretary | aisecretary |
| Docker: tdai-memory | tdai-memory |
| Docker: repo-scanner-mcp | repo-scanner-mcp |
| Docker: zotero-mcp | zotero-mcp |
| Docker: yuque-mcp | yuque-mcp |
| Docker: dailyinfo-freshrss | dailyinfo-freshrss |
| Docker: dailyinfo-scheduler | dailyinfo-scheduler |

**Ping 监控**（可选，脚本不创建，需在 Web UI 手动添加）：

| 名称 | 目标 |
|------|------|
| Host Ping | `host.docker.internal` |

### 配置飞书告警

1. 在飞书创建一个群组（如 "myopenclaw-monitoring"），可以只有你一个人。

2. 群组设置 → 群机器人 → 添加机器人 → 自定义 Webhook。

3. 设置机器人名称（如 "Uptime Kuma Alert"），复制 Webhook URL：
   ```
   https://open.feishu.cn/open-apis/bot/v2/hook/xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
   ```

4. 在 Uptime Kuma Web UI → Settings → Notifications → Add Notification：
   - Type: 选择 "Feishu (飞书)"
   - Name: "飞书告警"
   - Webhook URL: 粘贴上面复制的 URL
   - 点击 "Test" 验证

5. 返回监控目标列表，为每个监控目标关联此通知渠道（Edit → Notifications → 勾选 "飞书告警"）。

### 告警调优建议

首次配置后，建议在 Settings → Notifications → "飞书告警" 中设置：

- **Resend Notification every**: 30 分钟（避免重复告警刷屏）
- **Max retries**: 3（临时故障不告警，连续失败才告警）

### 升级 Uptime Kuma

```bash
docker compose pull uptime-kuma
docker compose up -d uptime-kuma
```

升级前建议备份数据：
```bash
cp -r ~/.uptime-kuma ~/.uptime-kuma.bak
```

## Healthchecks.io

Healthchecks.io 是 Uptime Kuma 的**独立保险**。当整台 Mac mini 死机或 Docker 全部崩掉时，Uptime Kuma 自身也挂了，无法告警。Healthchecks.io 运行在云端，检测宿主机的心跳 silence。

> Healthchecks.io 心跳是宿主机定时任务之一，详见 [调度系统](scheduling.md)。

### 首次设置

1. 注册 https://healthchecks.io（免费版：20 个 Check）。

2. 创建 Check：
   - Name: "Mac mini heartbeat"
   - Period: 1 minute
   - Grace: 5 minutes（连丢 5 次 ping 才告警，避免网络抖动误报）
   - Schedule: Simple

3. 复制 Ping URL：
   ```
   https://hc-ping.com/xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
   ```

4. 填入 `.env`：
   ```bash
   HEALTHCHECKS_PING_URL=https://hc-ping.com/xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
   ```

5. 安装宿主机定时 ping 任务：
   ```bash
   cd ~/code/myopenclaw
   ./scripts/launchd/install-healthchecks-ping.sh
   ```

6. 验证：
   ```bash
   launchctl list | grep healthchecks
   tail -f logs/healthchecks-ping.log
   ```

   去 healthchecks.io Dashboard 应该能看到 "Last Ping: just now"。

### 配置邮件告警

在 healthchecks.io → Integrations → Email，添加你的邮箱。Check 超过 Grace 时间未收到 ping 时会发邮件。

### Ping 数据

每次 ping 附带系统信息（hostname、uptime、disk、load），在 healthchecks.io Dashboard 点击 Check → "Ping Body" 可查看。异常时可用于事后排查。

### 卸载

```bash
launchctl unload -w ~/Library/LaunchAgents/ai.myopenclaw.healthchecks-ping.plist
rm ~/Library/LaunchAgents/ai.myopenclaw.healthchecks-ping.plist
```

## 日常操作

```bash
# 查看监控面板
open http://localhost:3001

# 查看 Healthchecks 心跳日志
tail -f ~/code/myopenclaw/logs/healthchecks-ping.log

# 手动触发心跳
launchctl start ai.myopenclaw.healthchecks-ping

# 检查心跳任务状态
launchctl list | grep healthchecks
```

## 数据备份与完整性

Uptime Kuma 所有数据存储在 `~/.uptime-kuma/kuma.db`（SQLite）。2026-12-02 发生
`SQLITE_NOTADB`（page 1 被清零）后已纳入自动备份：

- **每日热备**：`backup-cron` 在每日 02:00 运行 `uptime-kuma/scripts/backup.sh`，
  先短暂 `docker stop uptime-kuma`（跨容器并发读 WAL 会得到坏 b-tree），再用
  `sqlite3 .backup` 热备，快照立即 `PRAGMA quick_check` 验收，然后 `docker start`；
  默认保留 **7 天**（约 120MB/天）。Kuma 停机仅数秒。
- **恢复**：`./scripts/restore.sh uptime-kuma latest`（自动停/起容器）。
- **写库硬闸**：`./scripts/setup-uptime-kuma.sh` **先停 Kuma**，再执行
  `PRAGMA quick_check` 与后续查询/写入（Trap 在退出时拉起）；坏库直接拒绝写入并
  打印恢复指引。
- **每日巡检**：`scripts/collect_agentops.py` 在 `uptime-kuma` 容器内执行
  `quick_check`（**不要从宿主直接打开 live WAL 库**：kuma.db 位于 Docker
  Desktop 的 virtiofs 挂载上，跨 VM 访问 WAL 的共享内存可能损坏 b-tree；
  2026-12-23 实测从宿主 `quick_check` 一次后 8 分钟就报 `SQLITE_CORRUPT`）。
  非 `ok` 产出 `Uptime Kuma 数据库完整性异常` 信号，随 morning-triage 进入简报。

⚠️ 根因提示（2026-12-23）：kuma.db 以 WAL 模式存放在 Docker Desktop 的
virtiofs 宿主 bind mount 上，跨 VM 的 WAL shared-memory 并不可靠（同类问题见
openclaw#120597）。即使只有 Kuma 一个写者，写压力下也可能损坏页；宿主侧任何
sqlite3 访问都会放大风险。因此当前纪律是「宿主访问前先停容器、巡检在容器内」；
长期根治方向是把 `/app/data` 迁到 Docker named volume（VM 内 ext4）。

手动验证：

```bash
docker exec uptime-kuma sqlite3 -cmd ".timeout 5000" /app/data/kuma.db "PRAGMA quick_check;"
docker compose exec -T backup-cron env BACKUP_ROOT=/backup UPTIME_KUMA_DATA=/uptime-kuma \
  bash /uptime-kuma-scripts/backup.sh manual-test
sqlite3 "$HOME/Google Drive/我的云端硬盘/myopenclaw-backups/uptime-kuma/latest/kuma.db" "PRAGMA quick_check;"
```

## 故障排查

### Uptime Kuma 无法启动

```bash
docker compose logs uptime-kuma
docker compose ps uptime-kuma
```

常见原因：端口 3001 被占用。改 `.env` 中 `UPTIME_KUMA_PORT` 为其他端口。

若日志出现 `SQLITE_NOTADB` / `file is not a database`：

1. 立即 `docker compose stop uptime-kuma`，不要让它继续写坏库。
2. `sqlite3 ~/.uptime-kuma/kuma.db "PRAGMA quick_check;"` 确认损坏。
3. 优先用热备恢复：`./scripts/restore.sh uptime-kuma latest`。
4. 没有热备时，按 `docs/backup.md` 的 `uptime-kuma` 快照/历史文件处理；原始文件先复制到
   `~/.uptime-kuma/recovery-<date>/`，不要删除。
5. 恢复后 `./scripts/setup-uptime-kuma.sh --quiet` 对齐监控项。

### 飞书收不到告警

1. 在 Uptime Kuma → Settings → Notifications → 点击 "Test" 测试 Webhook
2. 确认 Webhook URL 正确（飞书群 → 设置 → 群机器人 → 复制 Webhook 地址）
3. 确认机器人未从群中移除
4. 检查 DNS（容器内 `curl https://open.feishu.cn` 看能否解析）

### Healthchecks.io 停止报告

1. 检查心跳日志：
   ```bash
   tail -20 ~/code/myopenclaw/logs/healthchecks-ping.log
   ```
2. 检查 launchd 任务是否运行：
   ```bash
   launchctl list | grep healthchecks
   ```
3. 手动触发看报什么错：
   ```bash
   launchctl start ai.myopenclaw.healthchecks-ping
   ```
4. 确认 `.env` 中 `HEALTHCHECKS_PING_URL` 正确配置

### 监控到问题后的处理

1. 收到告警 → 检查 `docker compose ps` 确认哪些服务挂了
2. 查看对应容器日志：`docker compose logs <service>`
3. 尝试重启：`docker compose restart <service>`
4. 如果重启无效 → 检查 `.env` 配置、磁盘空间、内存

## Gateway 错误循环检测

OpenClaw 配置兼容性问题可能导致日志刷屏（历史事故：3 个月 762MB）。提供检测脚本：

```bash
# 人类可读
./scripts/check-gateway-errors.sh

# JSON 输出（适合 cron/AgentOps）
./scripts/check-gateway-errors.sh --json
```

此检测已纳入 [AgentOps 健康采集](agentops.md)，每天自动运行。如果检测到错误循环，晨间四签报告会包含告警。
