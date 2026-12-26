# 备份系统

backup-cron 容器每天凌晨 2:00 对所有持久化数据做快照备份到云盘（`BACKUP_CRON` 可改）。频率与 AgentOps 备份过期阈值（24h）对齐。

## ⚠️ 备份根目录与守卫

备份往哪写由**宿主机环境变量 `BACKUP_ROOT`** 决定，而它是 `scripts/start.sh` 解析 `.cloud.conf` 后 `export` 的。`docker-compose.yml` 里写的是：

```yaml
- ${BACKUP_ROOT:-/tmp/myopenclaw-backups}:/backup:rw
```

也就是说，**不经 `start.sh` 直接跑 `docker compose up -d backup-cron`，compose 会静默回退到 `/tmp/myopenclaw-backups`** —— 而 macOS 每天清理 `/tmp` 里 3 天以上未访问的文件，备份会被系统删掉且毫无报错。（2026-09-13 实测踩中。）

因此容器启动时由 `docker/backup-cron/check-cloud-root.sh` 校验备份根目录里的标记文件 `.myopenclaw-backup-root-v2`（由 `start.sh` 写入，内容为解析出的宿主机路径）。**旧名 `.myopenclaw-backup-root` 仍被接受**（向后兼容还没重跑 `start.sh` 的机器），但新部署一律写 `-v2`。

- **有标记** → 打印 `☁️ 备份根目录已配置: /backup → <宿主机路径>` 后正常启动
- **无标记** → **拒绝启动并退出**，日志给出修复命令
- **标记存在但读不出来** → 视为云盘幽灵项（Google Drive 上实测：`stat` 有大小、读取 I/O error、写入 `Resource deadlock`、`rm` 永久失败，原地无法修复），同样拒绝启动并提示修复

> **为什么标记名带 `-v2`**：旧名文件在 Google Drive 上可能变成幽灵 inode（2026-11-30 实测踩中），只能换名绕开。遇到幽灵标记时：重跑 `./scripts/start.sh`（会写 `-v2`），或到云盘网页端删掉幽灵文件后重跑。

标记校验的是「该目录经过配置」，**与是否云盘无关** —— 本地目录（`.cloud.conf` 的 `CLOUD_PROVIDER=custom`）同样合法。

**容器重启不会删除快照**：启动时的初始备份带 `BACKUP_SKIP_PRUNE=1`，保留策略只由 02:00 的定时任务执行，重启这一运维动作不携带删除副作用。

## 备份管线

```
backup-all-docker.sh
  ├── hermes/scripts/backup.sh     → Hermes 数据，另存 ~/.hermes-agents
  ├── openclaw/scripts/backup.sh   → OpenClaw 数据
  ├── claude/scripts/backup.sh     → Claude Code + cc-connect 数据
  ├── scripts/backup-data.sh       → ~/.myagentdata
  ├── tdai-memory/scripts/backup.sh → TDAI Memory 数据
  └── uptime-kuma/scripts/backup.sh → Uptime Kuma kuma.db（sqlite3 .backup 热备）
```

每个脚本做选择性 rsync 到时间戳快照目录，维护 `latest/` **目录**（`rsync -a --delete` 同步，**不是软链接** —— 云盘本来就不同步符号链接）。失败跟踪：单步失败不中断，最终汇总退出码。

跑完会写一份心跳到 `~/.myagentdata/agentops/backup-heartbeat.json`（逐服务成功/失败），供 AgentOps 判断备份新鲜度。心跳**不放云盘目录**：云盘对宿主进程的可见性按进程上下文分裂（launchd 能列目录却读不了文件，交互式 shell 反过来），放本地才两头都读得到。心跳写失败只告警，不影响备份本身。

## 备份内容

| 范围 | 内容 |
|------|------|
| Hermes | `config.yaml`、`SOUL.md`、`memories/`、`skills/`、`hooks/`、`cron/`、`.contacts/`、`.config/himalaya/`、`.config/ortie/`（Outlook OAuth token） |
| 扫码 Hermes | `~/.hermes-agents/` 另存到 `$BACKUP_ROOT/hermes-agents/`。对话和 `config.yaml` 在快照里。每个 `.env` 和 `secrets/` 排除，换机要重新扫码。见 [扫码新增 Hermes](hermes-bind.md) |
| Claude Code | `settings.json`、`projects/`、`skills/`、`plans/`、`tasks/`、cc-connect `config.toml` |
| OpenClaw | `openclaw.json`、`agents/`（会话库热备）、`flows/`、`extensions/`、`memory/main.sqlite` + `memory-tdai/memories.sqlite`（热备份；2.0 迁移后本机已不存在） |
| TDAI Memory | `memories.sqlite`（sqlite3 热备）、`scene_blocks/`、`persona.md`、`checkpoint.json` |
| Data | `~/.myagentdata/` 整目录 rsync（论文清单 `paper-queue/queue.sqlite` 与 `-wal`/`-shm` 除外 —— 它单独用 `sqlite3 .backup` 热备；语雀 `yuque-mcp/change_data/` 的正文快照随 rsync 上云、`change_summary.db` 同样走热备；myhealth 的 `~/.myagentdata/myhealth/private/ledger.sqlite` 与 `data/inbox.sqlite` 同样走热备） |
| Uptime Kuma | `~/.uptime-kuma/kuma.db`（备份时短暂 `docker stop uptime-kuma` → `sqlite3 .backup` → `docker start`；跨容器并发读 WAL 会得到坏快照；快照 `PRAGMA quick_check` 验收；默认保留 7 天，约 120MB/天）。2026-11-08 / 2026-12-02 两次 `SQLITE_NOTADB` 后收编 |

> **活库热备**（2026-09-21 事故 + 全量审计固化）：被备份的活 SQLite 原则上都走
> 热备清单（所在脚本的 rsync 里排除裸库与 sidecar）；已知例外见下：
> - `data`（backup-data.sh）`HOT_DBS_RW`（WAL 模式，读者也要写 `-shm` ⇒ 各有一条
>   compose 窄 rw 挂载）：`paper-queue/queue.sqlite`、`tdai-memory/vectors.db`、
>   `tdai-memory/memories.sqlite`（尚未出现，先收编）、`repo-scanner/repos.sqlite`；
>   `HOT_DBS_RO`（回滚模式，`-readonly` 即可）：`aisecretary/transactions.sqlite`、
>   `dailyinfo/freshrss/data/users/*/db.sqlite`、`yuque-mcp/change_data/change_summary.db`
>   （2026-10-09 语雀 MCP 本机化收编；正文快照 `snapshots/` 与 `backup/` 随 rsync 上云）、
>   `myhealth/private/ledger.sqlite`、`myhealth/data/inbox.sqlite`（myhealth 的 compose
>   把数据目录绑定到 `~/.myagentdata/myhealth/{private,data}`）
> - `hermes`：`cron/executions.db`（WAL ⇒ `~/.hermes/cron` 一条窄 rw 挂载）、
>   `cron/notepad.db`（`-readonly`）
> - `openclaw`：`agents/*/agent/openclaw-agent.sqlite`（146MB 级）、`memory/main.sqlite`
>   与 `memory-tdai/memories.sqlite`（`-readonly`；2.0 迁移后本机已不存在）
> - `uptime-kuma`（`uptime-kuma/scripts/backup.sh`）：`kuma.db`（WAL ⇒
>   `~/.uptime-kuma` 一条 rw 挂载；`.backup` 先落 `/tmp` 再入快照，快照立即
>   `PRAGMA quick_check`，非 `ok` 即删快照并 fail loud）
>
> 已知例外（待收编）：dailyinfo 的 `conference/conference.sqlite3` 为 WAL，当前
> 仍随 `~/.myagentdata` 整目录 rsync，未进 `HOT_DBS_*`；`conference/stats/conference_stats.sqlite3`
> 是 DELETE 模式、由 dailyinfo 原子替换，可安全 rsync。
>
> 三条规则：① 热备**先写 `.tmp`、成功才 `mv`** —— `.backup` 会先建目标文件再读源，
> 失败时直接写最终名会留下 0 字节假库（恢复方读成「是空的」，比缺文件更阴险）；
> ② 带 `-cmd .timeout 5000` 拿锁，撞上写事务提交不硬失败；③ 源库旁边若躺着**真的**
> hot journal（上次写崩留下的），只读热备会响亮拒绝 —— fail-loud，别改成静默跳过。
> 0 字节的 `*.lock` 与 4KB 空库（generation-writer）是占位文件，裸 rsync 即忠实还原。
>
> **生产 vs 测试的 sqlite3 不是同一个**（2026-11-16 排查「macOS 专属红」时确认）：
> 生产热备跑在 `backup-cron`（Alpine，`sqlite3 3.45.3`）；而 `tests/test_ops_defaults.py`
> 里的行为用例是**在宿主机直接 `bash hermes/scripts/backup.sh`**，用的是 PATH 上的
> `sqlite3` —— macOS 是 Apple 的 `/usr/bin/sqlite3`（3.54.0），CI 是 `ubuntu-latest`
> 自带的 3.45.x。两者的**偶然行为**不同（例：普通读写打开 WAL 库后关闭时，Apple 版
> 会留下 0 字节 `-wal` + `-shm`，Ubuntu 版会清理），所以行为断言不能依赖这种副作用
> —— 读快照副本一律走 `file:<path>?immutable=1`。另注：`hermes` 镜像里**没有**
> `sqlite3` 二进制（只有 python 的 libsqlite3），热备脚本只该在 `backup-cron`
> 或宿主机手动跑（缺 sqlite3 时脚本 fail-loud，不做 `cp` 兜底）。
>
> **热备的行为契约在生产镜像里验**：`tests/test_ops_defaults.py` 有两条互补用例 ——
> `TestHermesCronDbHotCopy`（宿主快速预检）与 `TestHermesCronDbHotCopyInContainer`
> （把同一场景塞进 `backup-cron` 镜像跑，种子库与副本校验都用镜像自带的 sqlite）。
> 后者是契约、前者只是快检；镜像缺失时后者 skip，CI 会先
> `docker build -t myopenclaw-backup-cron:ci ./docker/backup-cron` 再跑。
> 新加的行为用例请照这个形状写：**不要断言宿主工具链的偶然副作用**。

## 不备份的内容

- 大型缓存、临时会话、日志
- `~/.config/gh`、`~/.config/opencode` 中的敏感内容（需重新配置）
- `~/.hermes/secrets/`（API Key 文件）
- 扫码助手目录里的 `.env` 和 `secrets/`（应用密钥与模型钥匙不进云盘）
- 其他 auth token（Outlook 的 ortie token 例外：恢复后无需重新浏览器授权）

## 手动备份

```bash
docker compose exec backup-cron /scripts/backup-all-docker.sh
```

## 快照管理

快照保存在：`<云盘路径>/myopenclaw-backups/<类别>/<时间戳>/`

每个快照为独立时间戳目录，`latest/` 目录同步为最新一份的内容（**某个服务失败时它不推进** —— 保留上一份完整快照，与时间戳目录存在时间差，以心跳/退出码为准）。超过 `BACKUP_KEEP_DAYS`（默认 30 天）的旧快照自动清除 —— 按**目录名里的时间戳**判定，不按文件系统 mtime（`rsync -a` 会把目标目录的 mtime 覆盖成源目录的）。

## 恢复

```bash
./scripts/restore.sh all latest            # 恢复全部最新快照
./scripts/restore.sh hermes latest         # 恢复单个
./scripts/restore.sh uptime-kuma latest    # 恢复 Kuma（自动停/起容器）
./scripts/restore.sh claude 2026-04-23_090000  # 指定时间戳
```

> 如果恢复了 `~/.openclaw/openclaw.json` 或 `~/.cc-connect/config.toml`，start.sh 不会覆盖它们（只在文件不存在时从模板创建）。

## 配置

在 `.env` 中调整：

```bash
BACKUP_CRON="0 2 * * *"    # cron 表达式（默认每天凌晨 2:00）
BACKUP_KEEP_DAYS=30        # 快照保留天数
UPTIME_KUMA_BACKUP_KEEP_DAYS=7  # Kuma 快照保留天数（库约 120MB/天，默认 7）
```

`.cloud.conf` 中的 `BACKUP_ROOT` 指定云盘路径（Google Drive / OneDrive / 自定义）。

已有部署若 `.env` 仍是 `BACKUP_CRON=0 2 * * 0`（每周日），改完需要重建容器才会换上新 crontab：

```bash
./scripts/start.sh                     # 推荐：会一并导出 BACKUP_ROOT
```

> ⚠️ **不要**用裸的 `docker compose up -d backup-cron` —— 它拿不到 `BACKUP_ROOT`，
> 会静默回退到 `/tmp/myopenclaw-backups`（见文首「备份根目录与守卫」）。容器现在
> 会拒绝在这种状态下启动，但直接用 `start.sh` 更省事。
