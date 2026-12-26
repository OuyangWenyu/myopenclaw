# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

myopenclaw is a Docker-based deployment for running Hermes Agent (with opencode and gh CLI), Claude Code (with cc-connect for Feishu integration), and OpenClaw gateway, with automated cloud-backup snapshots and dailyinfo MCP consumption. All persistent data lives on the host (`~/.hermes`, `~/.openclaw`, `~/.myagentdata`, `~/.claude`, `~/.cc-connect`); this repo only holds configuration, Dockerfiles, and shell scripts.

## Common Commands

```bash
./scripts/start.sh           # Start all services (reads .env + .cloud.conf)
./scripts/start.sh --build   # Start with image rebuild (required after Dockerfile changes)
./scripts/stop.sh            # Stop all services

# Service status & logs
docker compose ps
docker compose logs -f hermes
docker compose logs -f claude-code
docker compose logs -f openclaw-gateway

# Manual backup (inside backup-cron container)
docker compose exec backup-cron /scripts/backup-all-docker.sh

# Restore from snapshot
./scripts/restore.sh all latest
./scripts/restore.sh claude 2026-04-23_090000

# OpenClaw CLI (one-shot)
docker compose --profile cli run --rm openclaw-cli

# member-check — 成员接入自检（成员直连三项团队能力 MCP 握手 + token 校验；token 不回显）
cp .env.member.example .env.member       # 填成员直连三项的 URL/token（.env.member 已 gitignore）
./scripts/member-check.sh                # 退出码 0=通过（⚪ 跳过允许）/ 1=有失败 / 2=配置错误
# Windows 只用 Docker（命令见 docs/member-check.md）；测本机主栈服务加 MEMBER_CHECK_DOCKER_NETWORK=myopenclaw_myopenclaw-net
uv run --with pytest pytest tests/test_member_check.py -q    # 检查器纯函数单测（64 项）

# 论文清单（虾酱只记不下 → ~/.myagentdata/paper-queue/queue.sqlite，mylibrary 读取）
python3 scripts/check_paper_queue.py                 # 只读自检（不经模型、不依赖虾酱在线）
python3 scripts/check_paper_queue.py --json          # JSON + 退出码（0 正常 / 1 不一致 / 2 脚本错误）
docker compose exec openclaw-gateway node /app/openclaw.mjs mcp doctor paper-queue --probe  # MCP 连通性（保存配置不证明连通）
python3 scripts/ensure_openclaw_paper_queue.py ~/.openclaw/openclaw.json  # 幂等重装配置（日常跑 ./scripts/start.sh 即可）

# cc-connect web admin
open http://localhost:9090

# Claude Code development environment (Python 3.12 + uv + build-essential)
docker compose exec claude-code python3 --version    # Python 3.12.x
docker compose exec claude-code uv --version          # uv package manager
docker compose exec claude-code claude --version      # Claude Code CLI（版本 pin 在 docker/claude-code/Dockerfile）
docker compose exec claude-code cc-connect --version  # cc-connect（二进制由 npm postinstall 下载）
docker compose exec claude-code git clone https://github.com/OuyangWenyu/torchhydro.git ~/code/OuyangWenyu/torchhydro  # Private repo clone (GITHUB_TOKEN auth)

# Google Drive papers (rclone — scoped to target folder)
docker compose exec hermes rclone ls gdrive:                    # List papers
docker compose exec hermes rclone copy paper.pdf gdrive:         # Upload a paper
docker compose exec hermes rclone deletefile gdrive:paper.pdf    # Delete a paper

# Cardamum contacts CLI
docker compose exec hermes cardamum addressbook create "contacts"    # Create addressbook (first use, auto-done by entrypoint)
docker compose exec hermes cardamum card list                        # List all contacts (uses addressbook.default)
docker compose exec hermes cardamum card read <id>                   # Read contact details
echo 'BEGIN:VCARD
VERSION:4.0
FN:Name
EMAIL:email@example.com
END:VCARD' | docker compose exec -T hermes cardamum card create -   # Add contact via stdin

# Himalaya email CLI (QQ / DLUT password + Outlook OAuth via ortie)
docker compose exec hermes himalaya account list
docker compose exec hermes himalaya envelope list --page-size 5          # default (QQ)
docker compose exec hermes himalaya envelope list -a dlut --page-size 5
docker compose exec -u hermes -it hermes ortie auth get -a outlook                  # one-time Outlook OAuth
docker compose exec -u hermes hermes himalaya envelope list -a outlook --page-size 5

# Zotero CLI + paper pipeline → migrated to ~/code/mylibrary
# Zotero MCP — 共享文献查询与分析服务（端口 8002，streamable HTTP）
# 独立 Docker 服务，CC飞总 / Hermes / 未来文献 agent 均可通过 http://zotero-mcp:8002/mcp 连接。
# 双通道：Web API (api.zotero.org) 搜索/元数据 + Local API (host.docker.internal:23119) 全文/PDF。
# 需要宿主机 Zotero Desktop 运行并开启 "Allow other applications to communicate with Zotero"。
# 环境变量: ZOTERO_API_KEY + ZOTERO_LIBRARY_ID + ZOTERO_LIBRARY_TYPE + ZOTERO_LOCAL_API_URL
# MCP server: mylibrary 的 hydrolitagent/zotero/server.py（FastMCP + pyzotero + httpx，12 tools），构建时拷入镜像
docker compose exec zotero-mcp python3 -c "print('healthy')"  # Zotero MCP 健康检查
docker compose exec hermes /opt/hermes/.venv/bin/hermes mcp test zotero  # MCP 连接测试（Hermes → zotero-mcp）

# aisecretary — 事务数据库 MCP 服务
curl -s http://localhost:8000/health                           # Health check
docker compose exec hermes /opt/hermes/.venv/bin/hermes mcp test aisecretary  # MCP 连接测试
docker compose exec hermes /opt/hermes/.venv/bin/hermes mcp list             # MCP tools 列表
docker compose exec aisecretary python3 -c "import sqlite3; conn=sqlite3.connect('/data/transactions.sqlite'); print(conn.execute('SELECT COUNT(*) FROM transactions').fetchone()[0])"  # 事务计数
./scripts/test-aisecretary-integration.sh                      # 集成验证（9 项检查）
./scripts/setup-uptime-kuma.sh                       # Uptime Kuma 监控项幂等注册（直接 SQLite，无需 API 凭证）
./scripts/restore.sh uptime-kuma latest              # 恢复 kuma.db 热备（自动停/起容器）
sqlite3 ~/.uptime-kuma/kuma.db "PRAGMA quick_check;" # Kuma DB 完整性（ok 才算健康）
docker compose exec -T backup-cron env BACKUP_ROOT=/backup UPTIME_KUMA_DATA=/uptime-kuma bash /uptime-kuma-scripts/backup.sh manual-test  # 手动热备
./scripts/setup-openclaw-memory.sh                    # 虾酱 (Discord) OpenClaw memory plugin（local 模式）

# TDAI Memory Gateway（Agent 长期记忆，5 agent（4 Hermes profile + CC飞总）双向共享 L0→L3）
curl -s http://localhost:8420/health                           # Health check
docker compose logs -f tdai-memory                            # Gateway 日志
# 查记忆（L0 原始对话 / L1 结构化事实）
curl -s -X POST http://localhost:8420/search/conversations -H 'Content-Type: application/json' -d '{"query":"关键词","limit":5}'
curl -s -X POST http://localhost:8420/search/memories -H 'Content-Type: application/json' -d '{"query":"关键词","limit":5}'
# CC飞总 capture 心跳日志（成功/失败诊断）
docker compose exec claude-code tail -f /home/node/.myagentdata/tdai-memory/capture-hook.log
./scripts/setup-openclaw-memory.sh                             # 虾酱 OpenClaw memory plugin（独立体系 local 模式）

# Paper pipeline — mylibrary (hydrolitagent) build-time install, local-first + git fallback
# run_paper_pipeline.sh installed from mylibrary source at build time.
# Uses python3 -m hydrolitagent.zotero.paper_to_zotero internally.
docker compose exec hermes /opt/hermes/scripts/run-paper-pipeline.sh '<DOI>'       # One-shot pipeline
docker compose exec hermes /opt/hermes/scripts/run-paper-pipeline.sh --dry-run '<DOI>'  # Preview only
docker compose exec hermes /opt/hermes/scripts/run-paper-pipeline.sh --help          # Direct invocation

# 道元 (daoyuan) — 文献学者 Agent，飞书 bot，Zotero 只读
# 聊天由 hermes 根网关按 daoyuan profile 服务；hermes-daoyuan 只 sleep infinity
docker compose exec hermes /opt/hermes/.venv/bin/hermes -p daoyuan mcp test zotero   # MCP 连接测试
docker compose exec -it hermes /opt/hermes/.venv/bin/hermes -p daoyuan               # 交互式终端
docker compose logs -f hermes                                                         # 根网关日志；道元回合细节在 /opt/data/profiles/daoyuan/logs/
# 道元飞书配置: DAOYUAN_FEISHU_APP_ID/SECRET + 仅指定用户可用 (FEISHU_GROUP_POLICY=allowlist + FEISHU_ALLOWED_USERS；群聊仅 @)
# 道元 Zotero 查询走 zotero-mcp；DAOYUAN_ZOTERO_API_KEY 未接线
# 道元仓库 issue（gh/gc，39 仓白名单，详见 docs/repo-issue-intake.md）
# file_issue.py 按 HERMES_HOME 判定道元；hermes 容器默认 HERMES_HOME=/opt/data 会被拒绝
docker compose exec -T hermes sh -lc 'HERMES_HOME=/opt/data/profiles/daoyuan python3 /opt/hermes-skills/repo-issue-intake/scripts/file_issue.py --list-targets'  # 白名单
docker compose exec -T --user hermes hermes sh -lc 'HOME=/opt/data/profiles/daoyuan/home env -u GH_TOKEN -u GITHUB_TOKEN gh auth status'  # gh（模拟 terminal：token 已被剥离）
docker compose exec -T hermes gc auth status                                                          # gitcode-cli
docker compose exec -T hermes /opt/hermes/.venv/bin/hermes -p daoyuan skills list | grep repo-issue-intake

# dailyinfo（独立 compose 栈：FreshRSS + scheduler + 只读 MCP；调度不在本仓）
# cd ~/code/dailyinfo && docker compose ps
# cd ~/code/dailyinfo && docker compose exec scheduler python -m scripts.scheduler status
# 本仓只注册 MCP 客户端：道元（Hermes daoyuan）+ 虾酱（OpenClaw 主网关）
# 三路推送自检（每天 07:45 launchd；DSH 同一时刻做根因诊断）
python3 scripts/check_dailyinfo_push.py          # 只检查：0=三路 ok / 1=有失败 / 2=配置错误
python3 scripts/check_dailyinfo_push.py --fix    # 检查 + 幂等补救（重跑 job / 发布 / digest）+ 复检
tail -f logs/dailyinfo-push-check.log            # 状态另存 logs/dailyinfo-push-check.json

# Morning triage — Hermes cron skill (morning-triage-v2)
docker compose exec hermes /opt/hermes/.venv/bin/hermes cron list | grep "Daily Command"  # 查看 cron 状态
docker compose exec hermes /opt/hermes/.venv/bin/hermes cron run <job_id>                 # 手动触发

# 语雀 MCP（默认外部接入团队服务，见 #102；自建模式 --profile embedded-yuque 才有本地容器）
docker compose exec hermes /opt/hermes/.venv/bin/hermes mcp list | grep yuque-mcp   # 客户端已注册？（指向 .env 的 YUQUE_MCP_URL）
docker compose exec hermes /opt/hermes/.venv/bin/hermes mcp test yuque-mcp          # 连通测试（含 get_change_summary）
docker compose --profile embedded-yuque logs -f yuque-mcp                           # 仅自建模式：服务端日志（06:00 快照 / 07:00 报告）
docker compose --profile embedded-yuque exec -T yuque-mcp ...                        # 仅自建模式：容器内排障
# 自建模式升级上游（pin 6cb21df，无 tag）：审查上游 diff → 改 pin（tests/test_yuque_mcp_local.py）→ 重建
# 语雀每日变更推送 — Hermes cron skill (yuque-daily-digest, 需 .env 配置 YUQUE_DAILY_PUSH_REPOS)
docker compose exec hermes /opt/hermes/.venv/bin/hermes cron list | grep yuque-daily-digest  # 查看 cron 状态（每日 8:10 北京推送）
docker compose exec hermes /opt/hermes/.venv/bin/hermes cron run <job_id>                    # 手动触发（会真实投递，2026-10-10 实测；in-flight 时会被拒；投递查 executions.db 的 delivery_outcome）
bash skills/yuque-daily-digest/test-cron-config.sh                                           # cron 配置静态断言
python3 skills/yuque-daily-digest/test-skill.py                                              # skill 自包含静态断言

# 千问办公 AI听记 MCP（qwennote，仅默认 profile 爱玛士 —— 其余 profile 刻意不注册）
./scripts/bootstrap_hermes_qwennote.py                           # 幂等注册（--dry-run 预览 / --disable 移除）
docker compose cp scripts/qwennote_oauth_login.py hermes:/tmp/ && \
  docker compose exec hermes /opt/hermes/.venv/bin/python3 /tmp/qwennote_oauth_login.py   # 一次性 OAuth（浏览器授权后粘贴回调 URL）
docker compose exec hermes /opt/hermes/.venv/bin/hermes mcp test qwennote                 # 验证（16 tools）
docker compose exec hermes /opt/hermes/.venv/bin/hermes -p coder mcp list           # 隔离自检：不应出现 qwennote

# 听记 → 事务库（挂在现有 10 分钟「钉钉听记自动整理」cron 的 commit 之后）
docker compose exec -T hermes /opt/hermes/.venv/bin/python3 /opt/data/scripts/minutes_ingest_hook.py \
  --uuid <uuid> --md "/opt/data/会议纪要/<file>.md" --dry-run   # 单场预览（不写库）
docker compose exec -T hermes /opt/hermes/.venv/bin/python3 /opt/data/scripts/minutes_ingest_hook.py \
  --uuid <uuid> --md "/opt/data/会议纪要/<file>.md"             # 单场真跑
docker compose exec -T hermes sh -lc 'cat /opt/data/state/minutes_ingest_retry.json'  # 失败重试队列

# Hermes web_search (ddgs, no API key)
docker compose exec hermes /opt/hermes/.venv/bin/python3 -c "import ddgs; print('ok')"
docker compose exec hermes /opt/hermes/.venv/bin/hermes tools | grep -i search

# Gateway error loop detection（检测 OpenClaw 配置兼容性导致的日志刷屏）
./scripts/check-gateway-errors.sh            # 人类可读
./scripts/check-gateway-errors.sh --json     # JSON 输出（适合 cron/监控）

# Monitoring（Uptime Kuma + Healthchecks.io）
open http://localhost:3001                                    # Uptime Kuma 监控面板
./scripts/launchd/install-all-schedulers.sh                   # 一键安装所有宿主机定时任务
./scripts/launchd/install-healthchecks-ping.sh                # 单独安装 Healthchecks.io 心跳任务
launchctl start ai.myopenclaw.healthchecks-ping               # 手动触发心跳
tail -f logs/healthchecks-ping.log                            # 查看心跳日志

# AgentOps auto-collection（morning-triage 数据采集）
python3 scripts/collect_agentops.py                           # 手动运行采集
python3 scripts/collect_agentops.py --dry-run                 # 预览模式（不写入 ledger）
./scripts/launchd/install-collect-agentops.sh                 # 安装每天 7:45 定时采集
launchctl start ai.myopenclaw.collect-agentops                # 手动触发采集
tail -f logs/collect-agentops.log                             # 查看采集日志

# Repo scanner — git-contribution-stats（40 仓库每日采集 + 研发日报推送）
# ⚠️ 每日全量采集由容器 repo-scanner-mcp 的 07:45 daily sync 负责（唯一写者）。
# 宿主 launchd 任务已于 2026-11-03 退役：它与容器同时写同一 SQLite，跨 virtiofs
# 双写会在每日 07:45 损坏库（database disk image is malformed）。
cd ~/code/git-contribution-stats && python3 scripts/collect.py --dry-run # 预览模式（不写库）
cd ~/code/git-contribution-stats && python3 scripts/collect.py           # 手动全量采集（仅容器停止时用！）
python3 ~/code/git-contribution-stats/core/report.py                     # 查看日报数据
tail -f ~/code/git-contribution-stats/logs/collect.log                   # 历史宿主采集日志

# issue/PR 分配变动 → 飞书群（issue-notifier，预报系统群）
docker compose logs -f issue-notifier                                    # notifier 日志
docker compose exec issue-notifier python /app/main.py --once            # 手动跑一轮
docker compose exec repo-scanner-mcp python scripts/watch_issues.py --once  # watcher 单次轮询
docker compose exec issue-notifier cat /data/status.json                 # 最近成功/游标/待重发
# 注意：watcher 与 MCP 合并为 repo-scanner-mcp 容器；数据目录是 rw（WAL + 快照），
# MCP 工具读 /data/repos.readonly.sqlite 不可变快照（不是第二份源数据）。

# Daily dev report — Hermes skill（研发日报 MCP + LLM + 飞书推送）
docker compose exec hermes /opt/hermes/.venv/bin/hermes cron list | grep daily-dev  # 查看 cron 状态
docker compose exec hermes /opt/hermes/.venv/bin/hermes mcp list | grep repo-scanner  # 查看 MCP 连接
docker compose exec repo-scanner-mcp python3 -c "from core.report import daily_report_as_dict; print(daily_report_as_dict())"  # 查看日报数据
cat /tmp/report.txt | docker compose exec -T hermes python3 /opt/hermes-skills/daily-dev-report/tools/send_card.py  # 手动推送测试

# zhixun 飞书机器人（知汛助手）— 独立 Compose 栈，水文查询专用
# 使用独立的 .env.zhixun-bot 配置 + docker-compose.zhixun-bot.yml
# 默认连远程 water MCP（Bearer，团队服务器新版 zhixun-agent / zhixun-core）；
# 本机 zhixun-water-mcp 容器仅在 --with-local-mcp 调试时启动（需要 ../zhixun-agent）
./scripts/start-zhixun-bot.sh                                # 启动（默认，远程 MCP）
./scripts/start-zhixun-bot.sh --with-local-mcp --build       # 本地 MCP 调试（构建 MCP 镜像 + 拉取 OpenClaw）
docker compose --env-file .env.zhixun-bot -f docker-compose.zhixun-bot.yml ps     # 服务状态
docker compose --env-file .env.zhixun-bot -f docker-compose.zhixun-bot.yml logs -f openclaw-zhixun  # 网关日志
docker compose --env-file .env.zhixun-bot --profile local-water-mcp -f docker-compose.zhixun-bot.yml logs -f zhixun-water-mcp  # 本地 MCP 日志（调试）
docker compose --env-file .env.zhixun-bot -f docker-compose.zhixun-bot.yml exec openclaw-zhixun node /app/openclaw.mjs mcp probe water_unified --json  # MCP 工具列表（远程服务）
docker compose --env-file .env.zhixun-bot -f docker-compose.zhixun-bot.yml stop   # 停止服务

# tianyi 飞书机器人（天一研发助手）— 独立 Compose 栈，GitHub/GitCode 仓库访问专用
# 使用独立的 .env.tianyi-bot 配置 + docker-compose.tianyi-bot.yml
# 前提：需要主栈已启动（共享 myopenclaw-net，复用 repo-scanner-mcp）
./scripts/start-tianyi-bot.sh --build                        # 首次启动
./scripts/start-tianyi-bot.sh                                # 启动（使用已有镜像）
docker compose --env-file .env.tianyi-bot -f docker-compose.tianyi-bot.yml ps     # 服务状态
docker compose --env-file .env.tianyi-bot -f docker-compose.tianyi-bot.yml logs -f openclaw-tianyi  # 网关日志
docker compose --env-file .env.tianyi-bot -f docker-compose.tianyi-bot.yml exec openclaw-tianyi node /app/openclaw.mjs mcp probe repo-scanner --json  # MCP 连接测试
docker compose --env-file .env.tianyi-bot -f docker-compose.tianyi-bot.yml exec openclaw-tianyi node /app/openclaw.mjs mcp probe server-monitoring --json  # 监控 MCP（可选，见 docs/server-monitoring-mcp.md）
uv run scripts/check_server_monitoring_mcp.py --json                 # 监控链路只读冒烟（TLS+鉴权+12 工具（9 运行 + 3 交付）；token 只回显长度）
uv run scripts/server_monitoring_summary.py                          # 服务器监控总结（模板直出；--json 供 cron/下游消费）
docker compose --env-file .env.tianyi-bot -f docker-compose.tianyi-bot.yml exec openclaw-tianyi gh --version  # gh CLI 版本
docker compose --env-file .env.tianyi-bot -f docker-compose.tianyi-bot.yml exec openclaw-tianyi gc --version  # gitcode-cli 版本
docker compose --env-file .env.tianyi-bot -f docker-compose.tianyi-bot.yml stop   # 停止服务
```

## ⚠️ OpenClaw 配置安全规则

OpenClaw 网关（Docker 镜像, 端口 18789）负责 虾酱 Discord 主机器人。配置文件 `~/.openclaw/openclaw.json` 通过 volume mount 挂载到容器内。

**禁止从 host 运行任何会写入配置的 openclaw 命令**，必须在 Docker 容器内操作：

```bash
# ❌ 禁止（host 的 npm 版本可能与 Docker 镜像版本不同，写出的配置格式 Docker 不认识）
openclaw doctor --fix
openclaw config set ...

# ✅ 正确（在容器内操作，使用 Docker 镜像的版本）
docker compose run --rm --entrypoint "node" openclaw-gateway openclaw.mjs doctor --fix
docker compose run --rm --entrypoint "node" openclaw-gateway openclaw.mjs config set ...
```

**原因**：2026.3.31 因为 host 上运行的 `openclaw doctor --fix` 写出了 Docker 不认识的 streaming 配置格式，导致 gateway.err.log 在 3 个月内增长到 762MB（2380 万行重复错误），无人察觉。

**升级流程**（当前 pin **`2026.9.1`**；三栈版本必须一致，守卫 `tests/test-openclaw-pins.sh` 钉着 **9 个文件**的 pin + 实际部署版本）：

```bash
# 1. 先在数据目录副本上演练迁移 —— 不过就不升
#    ⚠️ 只覆盖主网关（~/.openclaw）；两个 bot 的数据目录按第 4 步各自演练
#    退出码：0 = 通过，1 = 迁移校验失败，2 = 脚本自身错误（源配置缺失/镜像拉取失败）
#    换目标版本：OPENCLAW_REHEARSE_TAG=<tag> bash scripts/rehearse-openclaw-migration.sh
bash scripts/rehearse-openclaw-migration.sh

# 2. 一次性更新全部 9 个文件的 pin（漏改不会报错，只会静默跑旧版本）：
#    3 个 .env          .env / .env.zhixun-bot / .env.tianyi-bot
#    3 个 .example      同上三者（模板是新部署的唯一来源，漏改则新机跑旧版）
#    3 个 compose 兜底   主 compose + 两个 bot compose 的 ${VAR:-默认值}
bash tests/test-openclaw-pins.sh          # 改的过程中它会红，全改完才绿

# 3. 主网关：停 → doctor --fix **连跑两遍** → validate → 起
#    第一遍常报 "Legacy session store requires migration" 且 "could not complete
#    maintenance"，第二遍才 "Doctor complete." —— 只跑一遍会留下未完成的迁移。
docker compose stop openclaw-gateway
docker compose run --rm --entrypoint "node" openclaw-gateway openclaw.mjs doctor --fix
docker compose run --rm --entrypoint "node" openclaw-gateway openclaw.mjs doctor --fix
docker compose run --rm --entrypoint "node" openclaw-gateway openclaw.mjs config validate
docker compose up -d openclaw-gateway

# 4. 两个 bot 栈同理（先 stop 再 doctor 再 up），最后各自确认飞书已连。
#    ⚠️ tianyi 的 compose 带 `user: root`（zhixun 没有）—— 裸 `compose run` 会以 root
#    写数据目录，与「tianyi exec 必须 --user node」的既有经验冲突。跑 doctor 时显式加
#    `--user node`：
#      docker compose --env-file .env.tianyi-bot -f docker-compose.tianyi-bot.yml \
#        run --rm --user node --entrypoint "node" openclaw-tianyi /app/openclaw.mjs doctor --fix
```

**2.0 迁移实战踩过的坑（都已固化进脚本/守卫）**：

- ⚠️ 演练**必须复制整个数据目录**（含 `extensions/`、`npm/`）。只挂一个配置文件的隔离演练里，doctor 找不到磁盘上的插件，会把插件提供的通道（钉钉，连同 `clientId`/`clientSecret`）当孤儿配置清掉 —— 那是**演练假象**，用完整目录重跑就完好
- **doctor 要跑两遍**：第一遍报 `Legacy session store requires migration` 并说 "could not complete maintenance"，第二遍才 `Doctor complete.`（会话 `sessions.json` → `agents/<n>/agent/*.sqlite`，**降级不自动转换**，升级前务必整目录备份）
- **插件必须与核心同版本**（本次踩得最惨的一条，同类炸了两次）：官方插件（`@openclaw/*`）与核心**同版本号配套发布**，升核心时必须一并升插件：
  - `@openclaw/discord` 2026.7.1 → 插件加载失败（`plugin-sdk/security-runtime` 无 `privateFileStore` 导出），**虾酱的 Discord 通道直接不可用**
  - `@openclaw/feishu` 2026.7.1 → 插件要求 `channels.feishu.streaming` 是**布尔**、核心要求**对象**，**两个校验器要求相反**：写对象则通道崩溃重启，写布尔则 `config validate` 报 invalid
  - 第三方插件同理（`@dingtalk-real-ai/dingtalk-connector` 0.8.20 → 0.8.26，后者声明 `openclaw >= 2026.8.1`）
  - 守卫：`tests/test-openclaw-plugin-versions.sh`（三栈官方插件 vs 核心版本）
  - ⚠️ **鸡生蛋陷阱**：若旧插件的 schema 校验与核心冲突，`plugins install` 会因「配置无效」被拒 ——
    绕法是在**同一个容器里**先临时移走冲突的配置段（如 `delete c.channels.feishu`），装完让 entrypoint 重渲染恢复
- **崩溃-重启会触发 crash-loop breaker**，之后通道**不再自动启动**（日志：`channel autostart suppressed by crash-loop breaker`）。补救：`gateway call channels.start --params '{"channel":"feishu"}'`，或等窗口（300s）过期后重启
- **bot 的渲染产物必须带 `meta`，但不要声明版本**：2026.9.1 会把「没有 `meta` 的配置写入」判为可疑（`missing-meta-vs-last-good`）并回滚到上一份好配置 ⇒ **每次启动的渲染都被静默丢弃**，改模板、轮换 `.env.*-bot` 里的凭据都不会生效（实测：数据目录出现 `openclaw.json.clobbered.<ts>`）。用 `meta: {}` 即可 —— 判据只要求 `meta` 是对象。**但不要填 `lastTouchedVersion`**：那是「未来版本保护」的判据，比当前二进制新会让网关**拒绝启动**（服务模式 exit 78），于是「升级出问题 → 回滚镜像 tag」这最后一条退路会失效。
- **渲染脚本决定形状的字段，只有目标版本的校验器说了算**：`render-config.mjs` 写 `channels.feishu.streaming`，2026.9.1 把它从布尔改成对象后，**每次渲染都是 schema-invalid**（模板里当时也有一份布尔 `"streaming": true`，已一并修正 —— 静态守卫本该抓到，只是当时没有针对该键的断言）。可靠断言是真跑一次目标版本的 `config validate`：守卫 `tests/test-bot-rendered-config.sh`（渲染两种取值再送校验，按**退出码 + 文本**双条件判定）。
- 2.0 的 schema 重命名（守卫 `tests/test_openclaw_schema.py`，钉的是「**旧名即 invalid**」那几条）：`messages.tts`→**顶层 `tts`**、`gateway.nodes.denyCommands`→`gateway.nodes.commands.deny`、`agents.list`→按 id 键控的 `agents.entries`、`channels.feishu.streaming` 布尔→`{mode: partial|off}`。另有一条**性质不同、别混进来**：`tools.exec{security,ask}`→`{mode}`（`ask` ≡ `allowlist`/`on-miss`，见镜像内 `docs/tools/permission-modes.md`）—— 旧键**仍然合法**（实测 `config validate` 不把它列为 retired），`doctor --fix` 只是把配置**归一**成 canonical 的 `{"mode": "ask"}`。两个模板已改用新形式，由 `tests/test_ops_defaults.py` 断言 `mode == "ask"` 钉住（防新部署比线上更松）

**zhixun bot 配置独立**：zhixun 飞书机器人使用独立的 `openclaw.json`（位于 `~/.openclaw-zhixun/`），不与虾酱主配置共享。配置由 `render-config.mjs` 从 `openclaw.json.template` 渲染生成，凭据从 `.env.zhixun-bot` 注入。修改 zhixun bot 配置需在容器内操作：
```bash
docker compose --env-file .env.zhixun-bot -f docker-compose.zhixun-bot.yml run --rm --entrypoint "node" openclaw-zhixun openclaw.mjs config validate
```

## Architecture

**16 Docker services** orchestrated by `docker-compose.yml` on a shared `myopenclaw-net` bridge network (17 total including the profile-gated `openclaw-cli`). Plus two **separate bot stacks**: **zhixun** (`docker-compose.zhixun-bot.yml`, isolated `zhixun-bot-net`) and **tianyi** (`docker-compose.tianyi-bot.yml`, shares `myopenclaw-net`).

0. **uptime-kuma** — Official `louislam/uptime-kuma:latest` image. Port 3001. Monitors all service HTTP endpoints + Docker container status via mounted Docker socket (ro). Alerts to Feishu group webhook. Resource limits: 512M/0.5 CPU. Full setup: `docs/monitoring.md`.

1. **hermes** — Custom image (`docker/hermes/Dockerfile`) extending `nousresearch/hermes-agent:latest` with gh CLI, opencode-ai, himalaya (CLI email client), ortie (OAuth token broker for Outlook), cardamum (CLI contact manager), lark-cli (Feishu CLI), dws (钉钉 CLI，**只给默认 profile**，见 [docs/dingtalk-cli.md](docs/dingtalk-cli.md)), rclone (Google Drive), and mylibrary (hydrolitagent, build-time install). Entry point is `entrypoint-wrapper.sh` which symlinks gh/himalaya/ortie/cardamum/lark-cli config dirs, auto-initializes lark-cli/himalaya/ortie/cardamum/zot configs from env vars, and sets `OPENCODE_CONFIG_DIR` before handing off to the original Hermes entrypoint. Profiles: default (爱玛士, port 8642, Feishu), coder (爱码士, 8643, Discord + 独立飞书应用 `CODER_FEISHU_*`（2026-10-13 起）, paper injection), finance (8644, Feishu). Hermes v0.23 下，这四个身份的聊天、飞书和 cron 都由 `hermes` 容器里的 multiplex 根网关服务（`HERMES_MULTIPLEX_OWNER=1`，进程为 `gateway run --replace`）。`hermes-coder`、`hermes-daoyuan`、`hermes-finance` 为 `HERMES_SKIP_INIT=1` + `sleep infinity`，不跑网关。四个 hermes 服务的 compose 定义由 `agents/hermes/` 渲染进 `docker-compose.yml` 的 GENERATED 区间（`uv run --with pyyaml scripts/render_agents.py`）；不要手改该区间。

2. **claude-code** — Custom image (`docker/claude-code/Dockerfile`) based on `ubuntu:24.04` with Python 3.12, uv, build-essential, Node.js 22 (tarball), Claude Code CLI (`@anthropic-ai/claude-code@2.1.311`), cc-connect (`1.5.0`), git, and gh CLI (direct binary). 四个 npm 工具（claude-code / cc-connect / codegraph / gitcode-cli）**全部显式 pin**，守卫 `tests/test-cc-version-pin.sh`（Dockerfile pin ↔ 容器实跑版本）；升级流程见 Key Design Decisions。 Creates a `node` user for volume mount compatibility. cc-connect bridges Claude Code to Feishu via WebSocket (no public IP needed). Entry point is `entrypoint.sh` which symlinks config dirs, sets up git credential helper (GITHUB_TOKEN for private repo access), creates code directory skeleton (`~/code/opensource/`, `~/code/OuyangWenyu/`, `~/code/iHeadWater/`), 按 `CLAUDE_MODEL_KEY_ENV` 取模型钥匙（缺省回落 `DEEPSEEK_API_KEY`）、sets `ANTHROPIC_BASE_URL`（当前源的 Anthropic 兼容端点，见 `config/models.toml`）, bootstraps ECC on first run, then runs `cc-connect` as the main process. Claude Code uses `deepseek-flash` as the default model; all tiers (Haiku/Sonnet/Opus/Fable) map to it via `ANTHROPIC_DEFAULT_*_MODEL` (see entrypoint). Port 9090 (cc-connect web admin).

3. **openclaw-gateway** — Stock `ghcr.io/openclaw/openclaw:2026.9.1` image（版本由 `.env` 的 `OPENCLAW_IMAGE` 钉住，勿用 `latest` —— 2.0 的配置 schema 有 breaking change，混版本会让同一份模板在不同栈上有不同解释）。Port 18789. Has healthcheck via `/healthz`. 三栈版本一致性由 `tests/test-openclaw-pins.sh` 守卫。

4. **backup-cron** — Alpine image (`docker/backup-cron/Dockerfile`) with rsync + sqlite3. Runs crond with a single job calling `backup-all-docker.sh`. Also executes an initial backup on container startup.

5. **hermes-dashboard** — Stock Hermes image running `dashboard --host 0.0.0.0`. Read-only, shares the hermes data volume.

6. **tdai-memory** — Custom image (`docker/tdai-memory/Dockerfile`) based on `ubuntu:24.04` with Node.js 22 and `@tencentdb-agent-memory/memory-tencentdb@0.3.6`. Port 8420. Provides shared L0→L3 memory pipeline (Gateway HTTP API) for personal agents. LLM backend: DeepSeek (`TDAI_LLM_API_KEY` env). Data stored at `~/.myagentdata/tdai-memory/`. Resource limit 1G (OOM at 512M during large-JSON init). 5 agents (4 Hermes profiles + CC飞总) share this Gateway bidirectionally — see **Agent Memory (TDAI)** design decision below.

7. **repo-scanner-mcp** — Custom image from `../git-contribution-stats` (`docker/issue-watcher/Dockerfile`) using `python:3.12-slim` + `mcp==1.28.1`. Port 8001. **合并服务**：FastMCP streamable HTTP（`get_daily_report` / `query_commits` / `query_authors` / **`get_issue_events`**）+ 后台 issue/PR watcher（默认 600s）。数据源 `~/.myagentdata/repo-scanner/repos.sqlite`（**rw**，WAL 唯一源）；MCP 工具读 `/data/repos.readonly.sqlite`（每次 poll 后由 `sqlite3.backup` 原子刷新的不可变快照，避免同进程 WAL `-shm` 争用导致 `disk I/O error`）。每日 07:45 在服务内跑全量采集（`REPO_SCANNER_WATCH_OWNS_ISSUES=1` 时只采 commits/branches，issue/PR 由 watcher 独占）。Used by Hermes via MCP client (`~/.hermes/config.yaml` → `mcp_servers.repo-scanner`). Resource limits: 384M/0.5 CPU.

- **issue-notifier** — Custom image (`docker/issue-notifier/`) using `python:3.12-slim` + `mcp==1.28.1`. 消费 `repo-scanner-mcp` 的 `get_issue_events`（60s 游标轮询），按 `~/.myagentdata/issue-notifier/config.toml` 人员映射过滤，渲染飞书卡片，经 **hermes-coder 应用**发到 **预报系统群**（`ISSUE_NOTIFIER_FEISHU_CHAT_ID`）。本地 `state.sqlite` 存游标/已发 `event_key`/失败 outbox（rollback journal，进 `HOT_DBS_RO`）。首次运行跳到 `latest_event_id`，不补发历史；MCP 调用 30s 超时；通知路径不经过 LLM。Resource limits: 128M/0.25 CPU.
- **server-health-notifier** — Optional `server-health-notifier` Compose profile; consumes remote `get_health_events` with independent SQLite cursor/outbox, deterministic cards and shared `notifier_delivery.py`. No people mapping, no LLM. Source watcher freshness is distinct from poll success. Deployed on 81 with app-mode Feishu delivery enabled after two labelled test cards were accepted; see `docs/server-health-notifier.md` and `docs/deployment-20261102-health-notifier.md`.

8. **zotero-mcp** — Custom image (`docker/zotero-mcp/Dockerfile`) using `python:3.12-slim` + `mcp` + `httpx` + `pyzotero`. Port 8002. Streamable HTTP MCP server exposing 12 tools:
   - Web API (api.zotero.org): `zotero_search` / `zotero_fulltext_search` / `zotero_search_by_tag` / `zotero_get_item` / `zotero_get_attachments` / `zotero_get_annotations` / `zotero_get_recent` / `zotero_get_collection_items` / `zotero_get_collections` / `zotero_get_tags`
   - Local API (host.docker.internal:23119): `zotero_get_fulltext` / `zotero_get_file_info`
   Requires Zotero Desktop running on host with local API enabled. Accessible by any agent on `myopenclaw-net` via `http://zotero-mcp:8002/mcp`. Source code owned by mylibrary, consumed at build time. Resource limits: 256M/0.5 CPU.

9. **hermes-daoyuan** (道元·文献学者) — 容器仍在，但命令是 `sleep infinity`，飞书由 `hermes` 根网关按 daoyuan profile 服务。Port 8645 不再表示这个容器自己在跑网关。Connected to Feishu via independent bot (`DAOYUAN_FEISHU_APP_ID/SECRET`), **owner-only** (`FEISHU_GROUP_POLICY=allowlist` — group replies require @mention (`FEISHU_REQUIRE_MENTION` default true) and are limited to `FEISHU_ALLOWED_USERS`; the latter must be non-empty in `.env` — empty is Hermes's pairing mode, not deny-all). Zotero queries go through the shared read-only zotero-mcp. Paper injection stays with 爱码士. `DAOYUAN_ZOTERO_API_KEY` is unwired, and `hermes-daoyuan` still does not receive `ZOTERO_API_KEY`. After multiplex, daoyuan chat runs in `hermes`, whose process environment includes `ZOTERO_API_KEY` because that service injects the zotero bundle. Multiplex `get_secret` does not hand that process key to a routed daoyuan turn. A shell in the `hermes` container can still see it; that residual is the same class as accepted D3 soft isolation. Uses `zotero-literature-review` for MCP-based literature queries. Memory is **shared** with the other Hermes profiles since 2026-11-11 — `memory.provider: memory_tencentdb` (TDAI Gateway, injected idempotently by the entrypoint) alongside built-in memory (`memory_enabled: true`); this became safe once the bot was restricted to the owner only. Paper injection capability (paper-to-zotero) is intentionally restricted to 爱码士 (coder profile). Since 2026-11-24 it can also **file issues into our own repos** via `gh`/`gc` + the `repo-issue-intake` skill: 39-repo allowlist (GitHub `OuyangWenyu/*`/`iHeadWater/*`, GitCode `dlut-water/*`), duplicate check, credential scan, read-back verification. GitHub auth is `GH_CONFIG_DIR=/opt/gh-config` (Hermes strips `GH_TOKEN`/`GITHUB_TOKEN` from terminal children; a `$HOME/.config/gh` link would leak gh access to the shared `/opt/data` HOME and the other profiles). GitCode auth is `GITCODE_TOKEN`, which is not on that blocklist. Write path: `skills/repo-issue-intake/scripts/file_issue.py`; see [docs/repo-issue-intake.md](docs/repo-issue-intake.md). Resource limits: 4G/2 CPU.

**zhixun bot stack** (`docker-compose.zhixun-bot.yml`, independent `zhixun-bot-net` network, managed separately from the main stack):

10. **zhixun-water-mcp** — **仅本地调试 profile（`local-water-mcp`，默认不启动）**。Custom image (`docker/zhixun-bot/Dockerfile.mcp`) using `python:3.12-slim` + MCP + httpx + pypinyin. SSE MCP server on port 18201. Wraps the upstream Water MCP from zhixun-agent with 3 compatibility layers: `zhixun_core_v2_compat.py` (station name index, v2 response parsing), `related_page_compat.py` (auto-attaches frontend page links to query results), `briefing_compat.py` (hydromodel routing). Build uses BuildKit multi-context to copy `mcp_servers/water/` from `../zhixun-agent`. Resource limits: 1G/1 CPU. 生产路径是远程 MCP（见下一条）。

11. **openclaw-zhixun** — Stock `docker.m.daocloud.io/openclaw/openclaw:2026.9.1` image with custom entrypoint. Port 18791 (loopback only, not exposed). Connected to Feishu via independent bot (`ZHIXUN_BOT_FEISHU_APP_ID/SECRET`), group-open (`groupPolicy: open` + `requireMention: true`) + DM-open. Model: deepseek-flash with independent API key; GLM 兜底 `zhipu/glm-5.3-flash`（国内端点 `open.bigmodel.cn`，与天一同机制；无 key 时渲染器摘除兜底条目）。Only MCP tools allowed (no code execution, browser, or file access). **默认直连远程 water MCP**：`ZHIXUN_BOT_WATER_MCP_URL` + `ZHIXUN_BOT_WATER_MCP_TOKEN`（Bearer，运行时展开到 `headers.authorization`）+ 可选 `ZHIXUN_BOT_WATER_MCP_TRANSPORT`（`sse` 默认 / `streamable-http`）。Uses `render-config.mjs` to inject credentials into `openclaw.json.template` at startup. Resource limits: 2G/1 CPU.

**tianyi bot stack** (`docker-compose.tianyi-bot.yml`, shares `myopenclaw-net` network with main stack, managed separately):

12. **openclaw-tianyi** (天一研发助手) — Stock `docker.m.daocloud.io/openclaw/openclaw:2026.9.1` image with custom entrypoint. Port 18792 (loopback only, not exposed). Connected to Feishu via independent bot (`TIANYI_BOT_FEISHU_APP_ID/SECRET`), group-open (`groupPolicy: open` + `requireMention: true`) + DM-open. Model: deepseek-flash with independent API key. **Coding profile** (terminal + MCP): reads repo activity via shared `repo-scanner-mcp`, creates GitHub/GitCode issues via `gh` and `gc` CLI (installed at startup in entrypoint). No code execution sandbox. Data dir: `~/.openclaw-tianyi`. Requires main stack running (repo-scanner-mcp). Resource limits: 2G/1 CPU.

13. **paper-queue-mcp** (论文清单) — Custom image (`docker/paper-queue-mcp/`) using `python:3.12-slim` + `mcp` (FastMCP, **streamable HTTP** on port 8003). **当前客户端只有道元**（Hermes）：Bearer token 由服务端绑定到固定 actor `Owen`（`PAPER_QUEUE_DAOYUAN_TOKEN` / `_ACTOR_ID=<Owen 的 Discord 雪花>` / `_ACTOR_NAME=Owen`）；虾酱侧已下架。**只记不下**（下载归 mylibrary）。⚠️ **独立容器是刻意的**：队列目录 `~/.myagentdata/paper-queue` **不挂给任何 agent**（够得着的只有它自己和 backup-cron 的窄 rw 热备挂载），2026-09-16 实测虾酱的 `read`/`write` 工具够得着那个目录（`exec` 被 allowlist 挡住，文件工具没有），挂在一起时被提示注入的模型能绕开一切校验直接改库。容器启动先 `--migrate` 升 schema 再服务。旧 HMAC 签名密钥 `PAPER_QUEUE_ACTOR_SECRET` 仍保留在 `.env`（未来多用户身份插件复用），但**默认不注入** server（HMAC 路径休眠，避免重开任意 actor 写入旁路），当前不再由虾酱安装。资源限制 256M/0.5 CPU。

14. **aisecretary** — Custom image from `../aisecretary` (`Dockerfile`). Port 8000. 事务数据库 MCP 服务，7 个 tools，SQLite 持久化于 `~/.myagentdata/aisecretary/transactions.sqlite`（挂载到容器内 `/data`）。Hermes 经 MCP client（`~/.hermes/config.yaml` → `mcp_servers.aisecretary`）调用。Resource limits: 256M/0.5 CPU。

15. **yuque-mcp** — **默认不启动**（`profiles: ["embedded-yuque"]`，见 #102：团队服务器已有实例，默认只做客户端）。Custom image（`../yuque_mcp_server` build context，gitcode.com/dlut-water/yuque_mcp_server，**无 tag、pin commit 6cb21df**，守卫 `tests/test_yuque_mcp_local.py`）。`RUN_MODE=cloud`/Streamable HTTP `/mcp` 端口 18001（上游 383552a 起移除 SSE），**不发布宿主端口**（仅 myopenclaw-net 内可达）。服务端自持只读 `YUQUE_TOKEN`，Bearer key `MCP_API_KEY=${MCP_YUQUE_MCP_API_KEY}`（与客户端单一来源）。`user: root`（镜像默认 uid 10001 写不进 macOS 宿主目录）。数据挂 `~/.myagentdata/yuque-mcp/{change_data,backup}`：change_data 含 `change_summary.db`（**已在 backup-data.sh 的 HOT_DBS_RO 热备清单**）+ `snapshots/` 正文（随 rsync 上云，2026-10-09 拍板）；backup 为 `backup_repo` 工具输出根。容器内调度：06:00 快照 / 07:00 变更报告（`YUQUE_CHANGE_TIMEZONE`，compose 刻意不写 TZ —— python:3.11-slim 无 OS zoneinfo，日志时间戳本就是 UTC）。消费者：Hermes 默认 profile（`yuque-mcp` MCP 注册经 `scripts/bootstrap_hermes.sh`）+ 天一。监控（Uptime Kuma）：HTTP 探针接受 **401**（不带 token = 活着+key 已配置的双重信号）+ Docker 容器。bfc55d7 起 **11 tools**（+4 产出取证：`query_document_changes` / `get_editor_stats` / `list_docs_with_metadata` / `list_group_members`；`get_change_summary` 支持可选 since/until 窗口）；快照保留期显式钉 `YUQUE_CHANGE_RETENTION_DAYS=90`（旧版硬编码 30；cleanup 永远保护每库最近 2 个完整 run）。Resource limits: 1G/1 CPU。

**Backup pipeline**: `backup-all-docker.sh` → calls individual `hermes/scripts/backup.sh`, `openclaw/scripts/backup.sh`, `claude/scripts/backup.sh`, `scripts/backup-data.sh`, and `tdai-memory/scripts/backup.sh` in sequence, tracking per-step failures and exiting non-zero if any fail. Each script does selective rsync to timestamped snapshots under `BACKUP_ROOT`, maintains a `latest/` **directory** (`rsync -a --delete "${DEST}/" "${LATEST}/"` — **不是符号链接**；云盘本来就不同步符号链接，写目录才是对的), and prunes snapshots older than `BACKUP_KEEP_DAYS` — by the **snapshot directory name**, not filesystem mtime (`rsync -a` overwrites the destination dir's mtime with the source's, which made `find -mtime` delete freshly-created snapshots). Retention runs only on the 02:00 cron job; the container-startup initial backup passes `BACKUP_SKIP_PRUNE=1` so a restart never deletes anything. 旧快照删除走 `prune_old_snapshot`（`scripts/lib/backup-prune.sh`，5 个备份脚本共用）而不是裸 `rm -rf`：virtiofs → Google Drive 批量 unlink 之后会短暂仍报 ENOTEMPTY，`set -e` 下每次 prune 失败都会把整轮备份判成 failed —— 2026-10-16~26 openclaw 连续 11 天「备份失败」，其实快照与 `latest/` 每次都完整，只有 7 个过期快照没删掉；重试 5 次（间隔 2s）即可删净。判据：心跳 `failed` 非空先看日志里失败发生在「快照完成」之前还是之后。`~/.openclaw/agents/*/session-sqlite-import-archive`（2.0 迁移的旧会话原件：main 一份 2444 文件 / 286MB，9-14 后不变）**不进每日快照**，改为一次性压缩到 `$BACKUP_ROOT/archive/openclaw-<agent>-session-sqlite-import-archive.tar.gz`（286MB → 62MB，存在即跳过）—— 单份 openclaw 快照从 ~554MB 降到 ~283MB。`latest/` 同步走 `sync_latest_retry`（rsync --delete 删不掉多余目录时只告警、退出码仍为 0，同样重试）；2026-10-04 的一个 GDrive 幽灵目录（`stat` 报 Links 65535、写入 `Resource deadlock`、`rm` 永远 ENOTEMPTY）重试治不了，已 `mv` 到 `/backup/.quarantine/`（云端可从 Google Drive 网页删除，0 字节无害）。 Default schedule is daily 02:00 (`BACKUP_CRON=0 2 * * *`), matching the AgentOps 24h stale-backup threshold. ⚠️ 这句话要成立，镜像里**必须有 `tzdata`** —— compose 声明了 `TZ=Asia/Shanghai`，而 Alpine 不带 zoneinfo，缺了它 musl 静默退回 UTC，`0 2 * * *` 就变成 02:00 UTC（= 10:00 北京）。守卫：`tests/test_ops_defaults.py::TestBackupCronTimezone`。 OpenClaw's SQLite DBs (`memory/main.sqlite` + 虾酱 `memory-tdai/memories.sqlite`) and TDAI's `memories.sqlite` use `sqlite3 .backup` for hot backup (no `cp` fallback — fails loud if sqlite3 missing). 所有活着的 SQLite 统一走**热备清单**、不裸 rsync —— `backup-data.sh`（`HOT_DBS_RW`：paper-queue、tdai-memory/vectors.db、tdai-memory/memories.sqlite（尚未出现，先收编）、repo-scanner —— WAL 库读者要写 `-shm`，各配一条 compose 窄 rw 挂载；`HOT_DBS_RO`：aisecretary、dailyinfo 栈的 freshrss `*/db.sqlite`、yuque-mcp/change_data/change_summary.db、myhealth 的 `myhealth/private/ledger.sqlite` 与 `myhealth/data/inbox.sqlite`）、`hermes/scripts/backup.sh`（cron/executions.db 是 WAL ⇒ `~/.hermes/cron` 一条窄 rw 挂载；cron/notepad.db `-readonly`）、`openclaw/scripts/backup.sh`（agents 会话库 146MB 级 + memory 两库，`-readonly`）。规则一致：**先写 `.tmp`、成功才 `mv`**（`.backup` 会先建目标文件再读源，失败时直接写最终名会在快照里留下 0 字节假库 —— 恢复方读成「是空的」，比缺文件更阴险；2026-09-18~21 的真实事故）+ `-cmd ".timeout 5000"` 拿锁。守卫 `TestBackupHotDbs` / `TestBackupDataHotCopy` / `TestHermesCronDbHotCopy` / `TestOpenclawAgentDbHotCopy`。 Claude Code backup covers `settings.json`, `projects/`, `skills/`, `plans/`, `tasks/` and cc-connect config.

**备份心跳（backup-heartbeat）**: `backup-all-docker.sh` 跑完往 `~/.myagentdata/agentops/backup-heartbeat.json` 写一份心跳（逐服务成功/失败 + `epoch`），宿主的 `scripts/collect_agentops.py` 读它判断新鲜度；读不到才退回扫**快照目录名**（不是 mtime，也不要求 `latest` 是符号链接）。**心跳刻意不放云盘目录** —— 实测云盘对宿主进程的可见性**按进程上下文分裂**：launchd 能 readdir 云盘根目录、却读不了里面的文件（EPERM），交互式 shell 恰好反过来。放云盘的信号总有一类宿主进程读不到，所以心跳落本地，靠 compose 的窄挂载（agentops 心跳、三条 WAL 数据库、hermes/cron 各一条 rw 子目录 —— 父目录全部保持 `ro`）打通。心跳是**尽力而为**：三条失败路径一律 `return 0`，绝不影响备份本身。时间戳用 `epoch` 而非字符串 —— 容器与宿主时区可能不同，字符串会被读的一方按自己的时区解释歪。
⚠️ **2026-09-16 修掉的一处长期误报**：探测曾要求 `latest` 是符号链接（`is_symlink()`），而备份脚本建的是真实目录 ⇒ 5/5 服务全不匹配、恒定返回「无备份」——**58 次运行 58 次误报，一次都没对过**。根因是文档写错了（四处写「`latest/` 软链接」），写检查器的人信了文档。守卫：`tests/test_collect_agentops.py::TestSnapshotScan` / `TestBackupHeartbeat`、`tests/test_ops_defaults.py::TestBackupHeartbeatWiring`。

**dailyinfo（独立 compose 栈 + MCP 消费）**: 调度与 FreshRSS **已迁出本仓**（2026-11-08）。dailyinfo 自己的 `compose.yml`（include `compose.production.yml` + `compose.mcp.yml`）包含 `freshrss`、`scheduler`（supercronic 读 `deploy/crontab.full`，7 个 run + 3 个 Discord push，`Asia/Shanghai`）、`collector`（手工排障）和 `dailyinfo-mcp`（只读）。数据根仍是 `~/.myagentdata/dailyinfo`（沿用历史 `users/owen/db.sqlite`，不是拷贝），`backup-data.sh` 继续覆盖（`HOT_DBS_RO` 的 freshrss 通配仍有效）。本仓只做 MCP 客户端注册：**道元**（`~/.hermes/profiles/daoyuan/config.yaml`，`scripts/ensure_hermes_dailyinfo.py`）与**虾酱**（`~/.openclaw/openclaw.json`，`scripts/ensure_openclaw_dailyinfo.py`），由 `start.sh` 幂等写入；`.env` 的 `DAILYINFO_MCP_URL` / `DAILYINFO_MCP_KEY` 非空才启用。另有 daoyuan profile 的 `dailyinfo-digest` **no-agent cron**（每日北京 07:30 = UTC `30 23 * * *`）把当日有内容的 canonical briefing 全文镜像到道元飞书私聊（`funding` / `conference` 没有 Discord 出口，只走网页与道元；`conference` 只在时间线最新一届有变化时出现，不占位）：脚本 `scripts/dailyinfo_digest.py`（start.sh 覆盖安装到 `~/.hermes/profiles/daoyuan/scripts/`），DM chat id 来自 `.env` 的 `DAOYUAN_FEISHU_DM_CHAT_ID`，`cron.wrap_response: false` 由 `scripts/ensure_hermes_cron_config.py` 幂等保证；不经过 LLM，stdout 即投递内容。全套说明见 [docs/dailyinfo.md](docs/dailyinfo.md) 与 dailyinfo 仓的 `docs/migration-selfhosted-scheduler-20261107.md`。

**Monitoring**: Dual-layer via Uptime Kuma (service-level, Docker container) + Healthchecks.io (host-level, cloud dead man's switch). AgentOps auto-collects health signals (container restart, backup freshness, disk usage, gateway errors) daily at 07:45 for morning-triage. See `docs/monitoring.md` and `docs/agentops.md` for full architecture and setup instructions. Healthchecks.io heartbeat via host launchd every 60s.

**Uptime Kuma DB 热备与完整性（2026-12-02）**: `kuma.db` 是 WAL SQLite，2026-11-08（并发写坏 b-tree）与 2026-12-02（page 1 被清零 → `SQLITE_NOTADB`）两次损坏；此前不在备份管线内。现在：`uptime-kuma/scripts/backup.sh` 每日热备（**先 `docker stop uptime-kuma` → `sqlite3 .backup` → `docker start`**：跨容器并发读 WAL 实测会得到坏 b-tree；快照 `PRAGMA quick_check` 验收，非 ok 即删并 fail loud；默认保留 7 天），由 `backup-all-docker.sh` 调用（`UPTIME_KUMA_STOP_CONTAINER=1`），`backup-cron` 挂 `~/.uptime-kuma` rw + `./uptime-kuma/scripts` ro + `docker.sock`（镜像装 `docker-cli`）；`restore.sh uptime-kuma latest` 自动停/起容器恢复。`setup-uptime-kuma.sh` 写库前 `quick_check` 硬闸；`collect_agentops.py` 每日巡检并把非 ok 写入 morning-triage 信号；compose 给 Kuma `stop_grace_period: 30s`。2026-12-02 恢复：当前库 page 1 清零但 page 2+ 有数据，用 11-08 的完整 page 1 重建 sqlite_master 后 `.recover` → `quick_check=ok`，保留 24 监控 / 81.5 万心跳（原始坏库在 `~/.uptime-kuma/recovery-20261202/`）。

**Kanban（多 profile 协作）**: Hermes 自带的任务看板，**不是独立服务** —— 就是 `~/.hermes/kanban.db` 一个 SQLite，四个 profile 共用一块板。飞书里 `/kanban create <标题> --assignee coder --body "…"` 建卡（自动把该会话订阅到完成通知）、`/kanban list/show/runs/block/unblock` 管卡；网页 `http://localhost:9119/kanban`（`hermes-dashboard` 容器，`admin` + `dashboard.basic_auth` 密码）；CLI `hermes kanban …`。
**角色归角色，机制归机制**：`default`（爱玛士）是**总管**——拆活、建卡、指派、卡住时定夺、验收；派发执行器（"工头"，60s 扫板 → 抢占 → spawn worker）**不做判断**，只是把 ready 的卡变成进程。两者受的约束不同：worker 是 dispatcher 的 `subprocess`，在 dispatcher 所在容器里跑。
工头是 `hermes` 根网关。`hermes-coder`、`hermes-daoyuan`、`hermes-finance` 都设 `HERMES_KANBAN_DISPATCH_IN_GATEWAY=0`，避免抢同一把全局派发锁。`hermes-coder` 不再跑 `kanban daemon`，只 `sleep infinity` 待命。看板 worker 跑在 `hermes` 容器里，与聊天回合同一套 `profile-gate.sh` 软隔离；profile 密钥仍来自各 profile。爱玛士建完卡，最长 60s 后由根网关里的循环接手。
⚠️ 当前**只有 `coder` 适合当 assignee**（工人继承 `hermes` 容器；profile 密钥仍来自各 profile）。**2026-11-12 业主决定：暂时保持单工人、不扩** —— 这不是待修缺陷，别主动去「支持多工人」；触发条件与三条扩法见 docs/kanban.md。`hermes` 根网关停机时无自动派发，兜底在 `hermes` 容器里跑 `hermes kanban dispatch`。**不要**在兄弟容器里再起一个网关去补 profile 连接。守卫：`tests/test_hermes_kanban_wiring.py`（断言恰好一个容器开着派发，且是 `hermes` 根网关）。详见 [docs/kanban.md](docs/kanban.md)；容器/profile/`.env` 三层关系见 [docs/hermes-topology.md](docs/hermes-topology.md)。

**四份 `.env` 别混**：仓库根 `.env` 只给 `docker compose` 插值（变成容器 env）；`~/.hermes/.env` 与 `~/.hermes/profiles/<p>/.env` 是 **Hermes 按 `HERMES_HOME` 加载的身份级 env**，且 `override=True` —— **同名键会盖掉 compose 注入的值，改 compose 可能静默不生效**。这也是"钥匙挂身份还是挂容器"的分水岭：官方多工人模型靠的就是各 profile 的 `.env`（worker 在哪跑都读得到自己的钥匙）；本机只有 default 有 `.env`，所以 worker 能力被钉在容器上。守卫：`tests/test_hermes_kanban_wiring.py::TestDocs`。

## Key Design Decisions

- **扫码新增 Hermes（hermes-bind）**: 飞书扫码创建的助手不进四个 profile，也不写进主栈 `docker-compose.yml` 或 `agents/hermes/order`。**一个 owner 一个池容器**：数据在 `~/.hermes-agents/<owner>/`（挂到容器 `/opt/data`），每个助手是 `profiles/<8hex>/` 下的一个 profile，compose 文件 `~/.hermes-agents/<owner>/compose.yml`，项目/容器名 `hermes-pool-<owner>`，里面跑一个 multiplex 根网关（`command: gateway run --replace`）服务该池全部 profile。入口是 `node scripts/feishu_register_app.mjs`（依赖先 `npm ci --prefix services/agent-bind`；宿主需 Node ≥18 与 `uv`，缺 `DEEPSEEK_API_KEY` 时直接拒绝创建）。profile 的 `config.yaml` **不写 `gateway.standalone`**（写了就退回「一个 profile 一个网关」，会和根网关抢同一个飞书 app_id，即 #96）；飞书凭据只落 `profiles/<id>/.env`，容器级 `.env` 不带 FEISHU_*；记忆是内置 `MEMORY.md` / `USER.md`（`provider: builtin`，每个助手一份、按需生成，不接 TDAI 共享记忆）；模型钥匙只取仓库根 `.env` 的 `DEEPSEEK_API_KEY` 与 `GLM_API_KEY`。`up -d` 后脚本轮询容器日志最长 90 秒，看到 `connected to wss://` 才报成功；超时把该 profile 的 `gateway_state.json` 记成 `desired_state=stopped` + `status=failed` + `failure_reason`（只影响这一个助手，重新扫码换 id 重试）。不要用 `scripts/start.sh` 拉这些容器，也不要在 worktree 里裸跑 `docker compose up`（项目名会跟着目录走）。宿主禁止跑会写入 OpenClaw 配置的 openclaw 命令，这条不变。操作说明见 [docs/hermes-bind.md](docs/hermes-bind.md)。

- **论文清单（paper-queue）— 只记不下；当前由道元（Hermes）通过 Bearer token 固定归属 Owen**: 道元收到论文请求只把「谁要哪篇」记进共享 SQLite（`~/.myagentdata/paper-queue/queue.sqlite`，宿主与容器同一文件），**不下载、不入库**；是否已消费靠人判断，清单**不追踪状态**。契约在 `docker/paper-queue-mcp/schema.sql`（单表 + DB CHECK 兜底），消费方 mylibrary 直接读同一个库。**历史 DB 原样保留**（同一 `queue.sqlite`，旧行 `requester` 不改写）。道元 profile 另有 `paper-queue-sync` **no-agent cron**（每日 07:20 北京）：按标题在 Zotero 里对账，已入库的条目自动 `paper_queue_cancel` **撤销**（撤销≠删除，可重新入队；标题查询是 Zotero quick search 的**子串**匹配、对标点原样敏感（U+2010 连字符/en dash/弯引号差异会让整串 0 结果），所以整串落空后退化为「标点无关的连续词串」再查 —— 检索放宽、判定不放宽；命中条件是归一化后相等 / 前缀覆盖 ≥90% / **DOI 逐字相等**（含 arXiv 推出的 `10.48550/arXiv.<id>`，救标题缩写，如 PU vs Positive-Unlabeled）；DOI 不作为检索词；清单/搜索失败即 fail-closed、不撤销任何条目，单个附件的父条目解析失败只跳过该候选）。
  **当前身份路径（道元）**：`mcp_servers.paper-queue` 带 `Authorization: Bearer ${PAPER_QUEUE_DAOYUAN_TOKEN}`（`scripts/ensure_hermes_paper_queue.py` 写占位符）；服务端把 token 绑定到 `PAPER_QUEUE_DAOYUAN_ACTOR_ID=<指定用户的 Discord 雪花，只放 .env>` / `指定用户`，**忽略客户端传入的 `actor_*`/`actor_sig`**；`session_ref="hermes:daoyuan"`，`channel_ref`/`message_ref`/`attribution_source` 为 NULL。道元 Feishu 收紧为**仅指定用户可用**（`FEISHU_GROUP_POLICY=allowlist` + `FEISHU_ALLOWED_USERS`；后者必须在 `.env` 非空，留空是 pairing 模式而非 deny-all）。群聊仅响应名单内用户的 @（`require_mention` 默认 true，其他成员消息被拒），因此固定归属不会串台。skill 只有一份 `skills/paper-queue/SKILL.md`（compose 只读挂载 + `start.sh` symlink 进 `~/.hermes/profiles/daoyuan/skills/`）。
  **虾酱侧已下架**：`start.sh` 不再安装 MCP/插件/skill，并用 `scripts/remove_openclaw_paper_queue.py` 清理 live 残留（`mcp.servers.paper-queue` / `plugins.entries.paper-queue-actor` / `plugins.allow` / skill 副本）；`openclaw/plugins/paper-queue-actor/` 与 `scripts/ensure_openclaw_paper_queue.py` **保留**，作为未来道元多用户身份插件的参考实现。`PAPER_QUEUE_ACTOR_SECRET` 继续保留在 `.env`，但**默认不注入** server（compose 里注释掉）——注入即等于重新打开一条「持密钥者可写任意 actor」的旁路；旧 HMAC 代码与测试保留，未来多用户时取消注释即可。
  **以下为保留的 OpenClaw HMAC 参考实现（当前不安装）**：身份注入是设计关键，也是踩坑最多的一处：`before_tool_call` 的 ctx **没有任何身份字段**（实测全集只有 `abortSignal/agentId/channelId/runId/sessionId/sessionKey/toolCallId/toolName/trace`），文档里写的 `ctx.requester` 在这个版本**不填充**；身份只出现在 `message_received`（`ctx.senderId` + `event.metadata.{senderId,senderName,messageId,guildId,channelName}`）。所以插件分三步：`message_received` 采集 → `before_agent_run` 按 `runId` 绑定（其 runId 与 `before_tool_call` **实测同值**）→ `before_tool_call` 注入 `actor_*`。四个坑：① 必须绑 `before_agent_run` 而非 `before_prompt_build`（后者 `messages` 里还没有本轮入站块，实测 22 vs 23 条）；② 抓 `message_id` 的正则要宽松（`JSON.stringify` 会把内层引号转义成 `\"`）；③ MCP 工具名是 `<server>__<tool>` 命名空间，且命名冲突时 OpenClaw 会加 `-N` 后缀 —— 用正则（`openclaw/plugins/paper-queue-actor/index.ts` 的 `TOOL_PATTERN`）匹配，裸后缀会静默失配；④ **`before_tool_call` 是 fail-closed** —— 处理器抛异常会**阻塞工具调用**，必须全包 try/catch 并 `return undefined`。取不到身份时注入空 `actor_id`，由 MCP server 侧拒绝写入（**绝不用模型填的名字兜底**）。
  **只有用户消息触发的回合才绑定身份**：cron / heartbeat / 命令行注入的回合没有入站消息，插件不绑定 → 写入被拒（`attribution_source` 因此只有 `single` / `batched` 两档，见 schema v3）。早先会退回"该会话最近发言者"，那等于把请求记到错误的人头上。
  **两处需要跨文件对齐的常量**（都有守卫钉住）：签名材料（`ACTOR_SIGNED_FIELDS` + 内容 payload）与删库哨兵后缀（`SENTINEL_SUFFIX` / 检查器里的同名常量）—— 不一致的表现分别是"每次写入都被拒"和"删库检测静默失效"。
  **服务跑在独立容器里**（`docker/paper-queue-mcp`，streamable HTTP），队列目录只挂给它。这是**实测驱动**的决定：2026-09-16 让虾酱现场试过 —— `exec` 被 allowlist 挡住（`ls`/`find` 全部被拒），但 **`read`/`write` 工具够得着 `/home/node/.myagentdata/paper-queue/`**（会话记录里有 `read` 该路径的 toolResult 为证），也就是说被提示注入的模型可以绕开签名直接改库。搬出来之后网关里**根本没有那个路径**（实测 `ls` 返回 No such file or directory）。签名密钥的唯一来源是 `.env` 的 `PAPER_QUEUE_ACTOR_SECRET`（`start.sh` 生成，compose 注入 sidecar、同一份写进插件 config）—— 不在两处各自生成，那样不一致的表现是"每次写入都被拒"。
  **两处需要跨文件对齐的常量**（都有守卫钉住）：签名材料（`ACTOR_SIGNED_FIELDS` + 内容 payload）与删库哨兵后缀（`SENTINEL_SUFFIX` / 检查器里的同名常量）—— 不一致的表现分别是"每次写入都被拒"和"删库检测静默失效"。
  另外两条：`command-dispatch: tool`（零模型直派）**调不到 MCP 工具**（`Tool not available`，MCP 工具不在直派工具面内），故斜杠命令走「路由给模型」；skill 注册成原生命令后 **Discord 客户端有缓存**，`Cmd+R` 才看得到。
  **已知残余风险**：归属是 **run 粒度**，同一回合内后到的消息会继承先到者的绑定，多人接连发言会串台 —— 插件打 `attribution_ambiguous=1`，检查器单独计数，**不静默**。
  守卫：`tests/test_paper_queue_{contract,mcp,plugin,checker}.py`、`tests/test_ensure_openclaw_paper_queue.py`、`tests/test_ensure_hermes_paper_queue.py`、`tests/test_hermes_paper_queue_wiring.py`、`tests/test_remove_openclaw_paper_queue.py`、`tests/test_ops_defaults.py::TestPaperQueueWiring`。

- **⚠️ OpenClaw 启动迁移期间不要重启网关**: 2026-09-16 实测踩过 —— OpenClaw 2026.9.1 会在这个 state 目录上跑一次启动迁移，期间重启会**把它打断、下次从头再来**，表现是网关**看起来卡死**：不绑端口（容器内 `/proc/net/tcp` 里没有 18789）、不报错、`docker logs` 只有几行（`✅ Host path check done` + 一条 `[sqlite/transaction] SQLite transaction lock wait failed`），**只有前台手工跑才会看到真正原因**（`OpenClaw startup migrations are already running for this state directory ... held by pid 1`）。**静置几分钟会自行恢复**，越急着重启越恢复不了。所以 `start.sh` 在配置变更后重启网关前，先用 `docker inspect --format '{{.State.StartedAt}}'` 判断容器是否已在本次 `up -d` 中重建 —— 重建过就跳过重启（新容器启动时已读到新配置），避免多此一举的那一次。

- **模型源注册表（modelctl）— 换源只改一个文件**: `config/models.toml` 是模型配置的唯一事实来源（provider / model / role / binding，**不含密钥与租户端点**：密钥只写 `key_env` 变量名，业务空间端点走 `.env` 的 `ALIYUN_MAAS_BASE_URL`，注册表里只留 `${ALIYUN_MAAS_BASE_URL}/compatible-mode/v1` 这种路径形状，缺变量则 apply 拒绝）；`scripts/modelctl.py` 是唯一写者：`status`（期望值 vs live）、`apply`（幂等渲染到 4 个 Hermes profile、Claude Code 的 settings.json + cc-connect config.toml、虾酱 openclaw.json、两个 bot 的 env、仓库 `.env` 的托管块）、`probe`（真打请求验证 key/端点/模型 id）、`check`（守卫）。缺密钥时 `apply` 拒绝执行；每份文件写前备份到 `~/.cache/modelctl/<时间戳>/`（mode 600）。主源 = 阿里云百炼业务空间端点（provider `alibaba-cn`，模型 `deepseek-v4.1-flash-1214`），备用源 = DeepSeek 官方 `deepseek-flash`（跨厂商 fallback，所以 `DEEPSEEK_API_KEY` 不能删）。⚠️ 三处联动别再写死：① Claude Code 的钥匙由 entrypoint 按 `CLAUDE_MODEL_KEY_ENV` 间接取（不是硬编码 `DEEPSEEK_*`，否则换源后是「拿 A 家钥匙打 B 家端点」的 401）；② entrypoint 的 `shouldSetModel` 正则必须保留连字符边界，否则 `deepseek-v4.1-flash-1214` 会被误判成旧 id、每次启动改写成 `deepseek-flash[1M]`；③ bot 模板里的 `contextWindow`/`maxTokens` 是数字字段，能力元数据只能渲染后覆写（`*_MODEL_CONTEXT_WINDOW` / `*_MODEL_MAX_TOKENS`），写成 JSON 占位符会连模板都解析不了。语音（ds_voice）仍放 `[pinned]`（协议不同，切不了）；TDAI 记忆是**普通 binding**（走 `roles.official` 这条"官方直连"车道，顺带当备用通道探针；改成 `role = "primary"` 即可随主源切）；扫码新增 agent 暂不参与，理由写在注册表 `[pinned]`。判断标准：能被渲染 + 被 `check` 校验的就当 binding，只有结构上切不了的才进 `[pinned]`。详见 [docs/model-sources.md](docs/model-sources.md)；守卫 `tests/test_model_registry.py`。
- **Secret isolation**: Hermes holds its own keys; Claude Code holds its own keys; OpenClaw holds none of the personal key domains — the single exception is `XIAOMI_API_KEY`. All keys are configured in `.env`. Hermes keys blocked by its env blacklist (DEEPSEEK, OPENROUTER, OPENAI) are passed into the container via docker-compose, then materialized into `/opt/data/secrets/` files by the entrypoint wrapper (before Hermes starts), so opencode.json can reference them via `{file:}`. Keys not on the blacklist (GH_TOKEN→GITHUB_TOKEN, OPENCODE_API_KEY, LARK_CLI_APP_ID/SECRET, LARK_CLI_IDM_APP_ID/SECRET) pass through `.env` + `env_passthrough`. Claude Code keys (DEEPSEEK_API_KEY, ANTHROPIC_API_KEY, ANTHROPIC_BASE_URL, GITHUB_TOKEN, CC_CONNECT_FEISHU_APP_ID/SECRET) are passed directly to the claude-code container. `ANTHROPIC_API_KEY` 由 entrypoint 按 `CLAUDE_MODEL_KEY_ENV`（modelctl 写进 `.env` 托管块，缺省 `DEEPSEEK_API_KEY`）间接取； `ANTHROPIC_BASE_URL` defaults to DeepSeek's Anthropic-compatible endpoint (`https://api.deepseek.com/anthropic`). `XIAOMI_API_KEY` (小米 MiMo) 唯一的消费方是 openclaw-gateway 的 **虾酱 TTS 语音回复**（`mimo-v2.5-tts`，见 `openclaw/config/openclaw.json.example` 的**顶层 `tts` 段** —— 2.0 起已从 `messages.tts` 迁出）—— 三个 agent 的主模型已切至 `deepseek-flash`，hermes / hermes-coder 上的该注入目前无消费方（保留以防回滚）。

- **Tool config persistence**: Host-side config persistence via volume mounts + symlinks: gh (`~/.config/gh` → `/opt/gh-config`, symlinked in both Hermes and claude-code), opencode (`~/.config/opencode` → `/opt/opencode-config`, via `OPENCODE_CONFIG_DIR`), Claude Code (`~/.claude` → `/opt/claude-config`, symlinked), cc-connect (`~/.cc-connect` → `/opt/cc-config`, symlinked), lark-cli (`~/.lark-cli` → `/opt/lark-config`, symlinked), dws 钉钉 CLI（`~/.dws-cli` → `/opt/dws-config`，靠 `DWS_CONFIG_DIR` 指向，**只挂给默认 profile**；二进制全 profile 有、token 只有爱玛士有，见 [docs/dingtalk-cli.md](docs/dingtalk-cli.md)）, himalaya (`~/.hermes/.config/himalaya/` on `/opt/data` volume, auto-generated by entrypoint wrapper from `EMAIL_*` vars in `~/.hermes/.env`, symlinked to `/root/.config/himalaya` and `/opt/data/home/.config/himalaya`), ortie (`~/.hermes/.config/ortie/` on `/opt/data` volume, Outlook OAuth tokens + config from `EMAIL_OUTLOOK_*`, same symlink pattern), cardamum (`~/.hermes/.contacts/` on `/opt/data` volume, auto-generated by entrypoint wrapper with vdir backend, symlinked for root access). First-run initialization in `start.sh` seeds config from `.example` templates. cc-connect config uses `${VAR_NAME}` for env var substitution, filled at runtime by cc-connect itself. lark-cli profiles are auto-initialized by `entrypoint-wrapper.sh` from `LARK_CLI_APP_ID/SECRET` and `LARK_CLI_IDM_APP_ID/SECRET` env vars; OAuth authorization (`lark-cli auth login`) must be done manually after first deploy.

- **Two config files**: `.env` (ports, cron, non-sensitive keys) and `.cloud.conf` (cloud drive paths, machine-specific). Both are gitignored; `.example` templates are committed.

- **Cloud-agnostic backups**: `BACKUP_ROOT` is resolved at runtime from `.cloud.conf` (Google Drive / OneDrive / custom). The host-side scripts (`backup-all.sh`, `restore.sh`) read `.cloud.conf`; the container-side script (`backup-all-docker.sh`) just uses `BACKUP_ROOT=/backup` from the volume mount. **`BACKUP_ROOT` is a HOST env var exported by `start.sh`** — `docker-compose.yml` falls back to `${BACKUP_ROOT:-/tmp/myopenclaw-backups}` when it's absent, and macOS purges `/tmp` after 3 days, so a plain `docker compose up -d backup-cron` silently writes backups somewhere they get deleted. Guard: `start.sh` writes a `.myopenclaw-backup-root-v2` sentinel into the backup root (legacy name `.myopenclaw-backup-root` is still accepted — the old file went ghost-inode on Google Drive 2026-11-30: stat OK, read I/O error, write `Resource deadlock`, `rm` never succeeds, so the name was versioned away), and `docker/backup-cron/check-cloud-root.sh` makes the container **refuse to start** without a READABLE sentinel — a sentinel that exists but can't be read is treated as the ghost and refused with a fix hint (checks "was this configured", not "is this cloud" — local dirs are equally valid).

- **Container paths differ from host paths**: Inside backup-cron, hermes data is at `/root/.hermes` (HOME=/root), openclaw at `/root/.openclaw`, claude at `/root/.claude`, cc-connect at `/root/.cc-connect`. Inside hermes container, home is `/opt/data`. Inside claude-code container, home is `/home/node`. The entrypoint wrappers create symlinks so tools find their config at expected paths.

- **Hermes email**: Email is intentionally NOT used as a Hermes messaging platform (risk of auto-replying to anyone who sends an email). Instead, [himalaya](https://github.com/pimalaya/himalaya) v1.2.0 is installed as a CLI email tool — Hermes can list/read/search/send emails only when explicitly instructed. **授权范围：邮箱能力（全部账户）仅默认 profile 爱玛士可用**。聊天和看板 worker 都在 `hermes` 根网关容器里，门禁是 `profile-gate.sh` 按 `HERMES_HOME` 拒绝非默认身份（exit 126）。兄弟容器不服务聊天，但仍用拒绝桩和 `email-config-none`/`email-tokens-none` 空卷遮蔽邮箱路径，且不注入 `EMAIL_*`（见 `docs/email.md`）。 himalaya config at `~/.hermes/.config/himalaya/config.toml` is auto-generated by entrypoint wrapper on first run (parses `EMAIL_*` vars from `~/.hermes/.env`, works whether commented out or not). Config persists on `/opt/data` volume; symlinked to `/root/.config/himalaya` and the terminal HOME. QQ mail: IMAP port 993 (TLS), SMTP port 587 (STARTTLS — not 465). Server IP `58.254.165.67` must be in Astrill whitelist. The `~/.hermes/.env` EMAIL_* vars are kept commented out to prevent Hermes from using email as a messaging platform. **Multi-account**: Supports multiple email accounts via `[accounts.xxx]` TOML sections. Entrypoint auto-generates a second password account from `EMAIL2_*` vars. **Outlook / Microsoft 365**: Microsoft retired basic auth, so Outlook uses [ortie](https://github.com/pimalaya/ortie) v2.2.0 as an OAuth broker (device grant by default, Thunderbird public client, IMAP/SMTP + XOAUTH2 — not Microsoft Graph). Non-secret `EMAIL_OUTLOOK_*` vars live in the repo-root `.env` (injected via docker-compose into all four hermes services; see `.env.example`), unlike QQ/DLUT passwords which stay in `~/.hermes/.env`. The wrapper loads EMAIL_* as shell-local vars with compose-env precedence (never exported into the Hermes process env) and calls `configure-outlook.sh` in a degraded mode — a config error warns and skips, it must not crash the container. tokens live at `~/.hermes/.config/ortie/tokens/` and are covered by hermes backup. First-time auth is interactive: `docker compose exec -u hermes -it hermes ortie auth get -a outlook`. Switch with `-a <account>` flag on himalaya commands; default (no `-a`) uses the `[accounts.default]` entry.

- **Contacts (cardamum)**: [cardamum](https://github.com/pimalaya/cardamum) v0.2.0 is built from source (Rust multi-stage Docker build, latest rev `771879c`) as the only binary release (v0.1.0) uses the old `$EDITOR`-based `cards create` flow. Uses **vdir** backend — contacts stored as `.vcf` files in `~/.hermes/.contacts/` (persists on `/opt/data` volume, backed up by backup-cron). Config at `~/.hermes/home/.config/cardamum/config.toml` auto-generated by entrypoint wrapper; symlinked to `/root/.config/cardamum/` for root access. Addressbook is auto-created on first run; its UUID is persisted as `addressbook.default` so `cardamum card list` works without `-k`. Key commands: `cardamum card list` (list contacts, uses default addressbook), `cardamum card read <id>` (read details), `echo '...' | cardamum card create -` (add via stdin — v0.2.0 accepts vCard content directly, no `$EDITOR` needed). QQ mail and DLUT (Coremail) do not support CardDAV, so the vdir local backend is used instead. Contacts are included in cloud backups via `hermes/scripts/backup.sh`.

- **Google Drive (rclone)**: rclone v1.69.2 is installed in the hermes image for direct Google Drive API uploads. OAuth token stored in `~/.hermes/rclone/rclone.conf` (chmod 600, not in git). Remote `gdrive:` is scoped to a target folder via `root_folder_id`. Hermes uses `rclone copy <pdf> gdrive:` to upload papers. Full setup guide: `docs/google-drive-rclone.md`.

- **OneDrive（仅爱玛士只读接入，2026-10-30）**: 个人 MSA（outlook.com）走不了 M365 插件（application 模式要 Entra 租户；且插件 pin `requires_hermes >=0.21.3`，本机 v0.21.2 低于下限）。改走 rclone，但**四个 hermes profile 共享 `/opt/data`**，所以 token 刻意**不写**共享 `~/.hermes/rclone/rclone.conf`：宿主机 `~/.hermes-onedrive/rclone.conf`（gdrive + onedrive，600 权限，含单独一份 gdrive token）只挂给 `hermes`（默认/爱玛士）容器为 `/opt/onedrive`，该服务 `RCLONE_CONFIG=/opt/onedrive/rclone.conf`。coder/道元/finance 的聊天现在也跑在 `hermes` 容器里，所以正常 CLI 由 `profile-gate.sh` 拒绝显式 OneDrive 访问，并把 `gdrive:` 赶到共享配置；兄弟容器仍不挂 `/opt/onedrive`（守卫 `tests/test_onedrive_isolation.py`）。同一 UID 下直接读挂载文件属于已接受的软隔离残留。代价 = gdrive token 有两份、各自刷新（Google refresh token 不轮换，不会互相失效；换 gdrive 授权时两处都要改）。`drive_id` 必须钉主 OneDrive 的 ID（见私有配置；`/me/drives` 第一项是无效盘，默认选择会报 `ObjectHandle is Invalid`）。曾试过 env-remote（`RCLONE_CONFIG_ONEDRIVE_*`），rclone 刷新时会把空 `[onedrive]` 段写回共享配置、且产生 `onedrive_drive:` 假 remote —— 已废弃。**只读是使用约定**：个人 MSA 即使授权 URL 只请求 `Files.Read Files.Read.All offline_access`，发下的 token 仍可写（2026-10-30 实测 mkdir 成功，删不存在文件返回 404 而非 403），权限级只读需自建 Entra 应用（未做）；因此所有调用加 `--read-only`，且**禁止** `sync`/整盘 `copy`，只按需 `lsf`/`lsjson`/`cat`/单文件 `copy`（`/opt/data` 仅剩 ~48GB，整盘会撑爆）。

- **Hermes coder Discord + Feishu + Zotero**: 爱码士的 Discord 与飞书由 `hermes` 根网关按 coder profile 服务；`hermes-coder` 容器只 `sleep infinity`。Discord 使用 `DISCORD_BOT_TOKEN` env var. Access restricted to a single user via `DISCORD_ALLOWED_USERS`. This is a separate Discord Bot from OpenClaw's 虾酱. Since 2026-10-13 it also has its **own** Feishu app (`CODER_FEISHU_APP_ID/SECRET` = the existing「爱码士应用」, same credentials as `LARK_CLI_IDM_*`) — it must **never** map the default app (`FEISHU_APP_ID`): the accidental sharing thereof caused the 2026-10-12 "second 爱玛士" DM-flapping incident; guard `tests/test_coder_feishu_app.py`. Has full Zotero write access — paper-to-zotero pipeline downloads PDFs, uploads to Google Drive, and creates Zotero entries with linked_file attachments. Zotero query is via the shared zotero-mcp service (port 8002).

- **Zotero access model — write vs read-only**: 爱码士 (coder) has full write access via `ZOTERO_API_KEY` for paper injection. 道元 (daoyuan) queries the library through the shared read-only zotero-mcp. `DAOYUAN_ZOTERO_API_KEY` is unwired. `hermes-daoyuan` still does not receive `ZOTERO_API_KEY`, and the daoyuan profile `.env` has neither key. After multiplex, daoyuan chat runs in `hermes`, and that container process has `ZOTERO_API_KEY` because the hermes service injects the zotero bundle. Under multiplex, `ZOTERO_API_KEY` is profile-scoped: `get_secret` on a miss for a routed profile returns the default and does not fall back to process `os.environ`. A shell in the `hermes` container can still read the process key. That residual is the same class as accepted D3 soft isolation, not a container-key absence proof.

- **zhixun bot — fully isolated stack, remote water MCP**: 默认部署只启动 `openclaw-zhixun`，直连团队服务器上的远程 water MCP（`ZHIXUN_BOT_WATER_MCP_URL` + `Bearer ${ZHIXUN_BOT_WATER_MCP_TOKEN}`，运行时展开，渲染产物不落真实 key；可选 `ZHIXUN_BOT_WATER_MCP_TRANSPORT=sse|streamable-http`）。远程服务背后是新版 zhixun-core，**不能改用本机容器代替**。本机 `zhixun-water-mcp` 降级为 `local-water-mcp` profile（`--with-local-mcp`）调试回退；本地兼容层（站名索引 / `related_page.url` / hydromodel 路由）在远程是否生效需用 `mcp probe` + 真实查询验证。守卫：`tests/test-zhixun-bot.sh`（渲染产物含 `${...}` 字面量、不含真实 token；缺 token 渲染失败；本地 MCP 有 profile、bot 无 depends_on）、`tests/test-bot-rendered-config.sh`（渲染产物过目标版本 config validate）。Full docs: `docs/zhixun-feishu-bot.md`.

- **tianyi bot (天一) — shared-network stack**: The tianyi feishu bot runs as a separate Compose stack but shares `myopenclaw-net` with the main stack (unlike zhixun's fully isolated network). This allows it to reuse the existing `repo-scanner-mcp` for read operations (daily reports, commits, authors). For write operations, the entrypoint installs `gh` CLI (APT) and `gitcode-cli` (npm) at startup — the same pattern used by the Hermes Dockerfile. The agent uses `profile: "coding"` (terminal + MCP) rather than `bundle-mcp`, so it can run CLI commands directly. Startup dependency: main stack must be running first (`scripts/start.sh` before `scripts/start-tianyi-bot.sh`). Data dir: `~/.openclaw-tianyi`.

- **飞书命令审批流（2026-10-14 排查+定案，天一/虾酱同症）**: 现象=审批批不动（回合窗 ~10s=yieldMs 默认 10000，人类来不及；事后批复报 "unknown or expired approval id"——authority 随回合作废，"late approval cannot restart it" 是文档明示行为）。**关键实证：飞书在 2026.9.1 不是原生态审批渠道**——`channels.feishu.execApprovals` 被真校验器拒绝；上游史上**六个飞书审批卡 PR 全部关闭未合并**，canonical 跟踪曾 = openclaw/openclaw **#104521** —— ⚠️ **2026-10-15 复查：该 issue 已于 10-03 被 stale bot 关闭（关闭原因=无活动，非已交付；bot 留言"需要就开新 issue"）**。现改盯两个仍 OPEN 的落点：**#139396**（feishu 卡片操作跨 Gateway 重启持久化，10-04 更新）与 **#79824**（卡 V2 schema 拒 deprecated `action` 容器——审批卡报 230099 的根因 issue，10-05 更新）。同日复查：最新 release v2026.10.3（10-13）与 2026.10.5-beta 均无 feishu 审批提及；feishu 模块 10-08~10-13 合并活跃但均为重构/杂项（mention 解析、code fence、测试清理）——**仍无原生审批卡交付迹象，维持 `exec.mode: auto` 定案**。**定案 = `tools.exec.mode: "auto"`**（tianyi 模板，2026-10-14）：白名单直通；未命中先过自动审查员（低风险放行/有风险拒绝）——回合秒级完成，无需任何人工审批界面。实测一类回合跑三类命令（白名单/非白名单/含 inline-eval）共 **12.9s、0 失败**。⚠️ **不要加 `approvals.exec` 转发**（当天错误尝试，已回退）：它制造"审批路由"→ 等待人类 → 阻塞每会话队列 → 撞 300s 上限驱逐（实测 229-312s 卡死、后续消息被吞 `#70133`）；上游 #108935（7 月已合并）的语义是"**无路由时 askFallback 秒级内联生效**"，转发恰好把这个快速路径绕开。**何时能点按钮**：等 #104521 落地 → 按升级流程升版本 → 开飞书原生审批。守卫 `tests/test_server_monitoring_mcp.py::TestExecApprovalsApprover`（负向：approvals 段与 channels.feishu.execApprovals 都不得出现；正向：exec.mode == "auto"）；`tests/test_ops_defaults.py` 按模板分别钉（主模板/虾酱保持 ask，tianyi 钉 auto 且注明"刻意"）。**过渡白名单（2026-10-14 已配，存于状态库、不在仓库里——state 丢失后按此重配）**：
```bash
docker compose --env-file .env.tianyi-bot -f docker-compose.tianyi-bot.yml exec -T --user node openclaw-tianyi \
  sh -c 'node /app/openclaw.mjs approvals allowlist add --agent tianyi-dev "gh" \
      && node /app/openclaw.mjs approvals allowlist add --agent tianyi-dev "gc"'
# ⚠️ 必须用**基名**（gh/gc，无斜杠）：带 "/" 的模式按 **realpath** 比对，而 npm 装的
# gc 是符号链接（/usr/local/bin/gc → /usr/local/lib/node_modules/gitcode-cli/bin/gc.js），
# 全路径模式会**静默失配**（2026-10-14 实测：加了路径模式仍被要求审批，基名即刻生效）。
# remove 别忘 --agent（默认 "*" 对不上 tianyi-dev 的条目、静默无效）。
docker compose --env-file .env.tianyi-bot -f docker-compose.tianyi-bot.yml exec -T --user node openclaw-tianyi node /app/openclaw.mjs approvals get --gateway
```
gh/gc = 天一的本职工具（AGENTS.md 建 issue 用），逐条审批等于把本职废掉；其余命令仍走审批（ask=on-miss）。虾酱（主网关）同症，其频道白名单待镜像。**已知残余风险**：这两个二进制现在无审批可执行，注入面依赖 token 权限范围——建议复核 `TIANYI_BOT_GITHUB_TOKEN` 的实际 scope（越只读越好）。

- **团队能力与成员接入（2026-10-14 定，MVP-2 瘦身版）**: **服务器侧口径 = 两层（2026-10-15 二次定案，守卫 `tests/test_member_docs.py::TestTeamSidePositioning`）**：能力层「团队服务」= **四项**——语雀 MCP / git-contribution-stats / 服务监控 / **水文 MCP（zhixun-agent）**（⚠️ zhixun-agent **本身就是团队服务**，不是『知汛的构建依赖』；前三项 = **成员直连三项**（member-check / ACCESS 范围），水文走知汛 bot、不进成员直连清单）；接入层「公共 bot」= **天一、知汛**（均 OpenClaw 栈）。禁用裸写「三项团队服务」（漏水文 MCP）；凡枚举服务器侧组成的句子必须天一、知汛并列。前三项以**独立仓库 + 团队服务器部署**为正典（统一 Bearer；本仓库不承载其部署）；**水文 MCP 例外**：由本仓库 zhixun 栈构建（`docker/zhixun-bot/Dockerfile.mcp`）；**服务器侧部署公共 bot——先只部署天一**；术语定案：**这类公共 bot 就叫「天一」**；⚠️ **知汛（水文 bot，OpenClaw 栈）同属团队侧、随后亦随迁服务器**（2026-10-15 Owen 更正：知汛不是"与此迁移无关"；服务器侧分步部署清单待补，现有文档以本机栈为主、含「服务器准备」章节）。成员 = BYO agent（WorkBuddy / 千问办公 / 豆包工作 / DeepSeek Harness / Claude Code / Codex）远程接 MCP，**不拉本仓库**；**成员接入指南在天一知识库**：`openclaw-tianyi/workspace/ACCESS.md`（ro 挂载 + entrypoint 启动全量拷贝 → 重启即生效，零代码；不含任何凭据，token 只写"向管理员获取"），成员在飞书问天一即可获指引。**member 自部署 agent 栈刻意不做**（与天一重复，是第三份同构栈；当前无真实需求）——触发点：出现真实自部署需求时，连同「天一/知汛收敛为一份通用 agent 模板」（meta 能力第一版）一次做对。天一 repo-scanner 端点已参数化（`TIANYI_BOT_REPO_SCANNER_MCP_URL`，**默认值=主栈同网地址，行为与参数化前一致**；空串也回落默认）+ 接线守卫（渲染器/entrypoint 引用的每个 `TIANYI_BOT_*` 必须在 tianyi compose 转发，否则覆盖静默失效——`tests/test-bot-rendered-config.sh` 静态段）。天一另有 **GLM 兜底模型**（`agents.defaults.model.fallbacks = ["zhipu/glm-5.3-flash"]`，key 可选 `TIANYI_BOT_GLM_API_KEY`，无 key 摘除兜底条目；与虾酱 kimi-k2.6 兜底同机制。2026-10-15 故障注入实测：容器 hosts 黑洞 api.deepseek.com → 回合 10s 内自动切 zhipu 成功；⚠️ 容器内 /etc/hosts 是绑定挂载，`sed -i` 会 Device or resource busy——用 `grep -v ... > /tmp/h && cat /tmp/h > /etc/hosts` 原地写。⚠️ validator 不校验悬空 fallbacks（不存在的模型/provider 移除后照样 valid）——摘除正确性靠 tests/test-bot-rendered-config.sh 的 grep 断言 + test_ops_defaults.py::TestTianyiGlmFallback 的两份拷贝守卫。glm-5.3-flash 元数据：contextWindow 128000 为保守值【实测 144,016 tokens 输入被接受】，maxTokens 8192 经故障注入回合实证）。文档结构按「三读者三位置」重整（成员→天一 / 部署者→本仓库 / 维护者→CLAUDE.md）；服务器侧 vs 个人栈分界首页可见（README 路由表 + `docs/server-deploy.md`；docs nav 无孤儿页有守卫 `tests/test_member_docs.py`，含 `mkdocs build --strict`）。

- **server-monitoring MCP（Hermes + 天一接入）**: 团队只读监控服务（**两个入口**：校园域名 `https://<MCP_DOMAIN>:8765/mcp`（2026-10-30 起推荐；BunkerWeb 终结 TLS、公网 TrustAsia 证书、系统信任库直验、无需 UniVPN/内网 CA）与内网直连 `https://<MCP_HOST>:8765/mcp`（需 UniVPN、内网自签 CA）；Streamable HTTP + Bearer，12 个只读工具：9 运行 + 3 交付/CI —— `list_projects` / `get_project_overview` / `get_project_build`，2026-10-13 服务端发布 Jenkins 证据链后纳入客户端策略；2026-11-05 实测服务端已增至 13 个，含 `get_health_events`）通过两套客户端接入：**Hermes 默认 profile 爱玛士 / coder profile 爱码士**（`scripts/ensure_hermes_server_monitoring.py` 幂等写入各自 `config.yaml`，配置只写 `${SERVER_MONITORING_MCP_URL}` / `${SERVER_MONITORING_MCP_TOKEN}` 占位符，真实值来自根 `.env` 并由 compose 注入 `hermes` / `hermes-coder`）与**天一**（`docker/tianyi-bot` 渲染模板，token 只进 gitignored `.env.tianyi-bot`）。共同采用**可选 MCP 模式**：**URL 非空 = 开关**（留空则移除条目；天一关闭态零日志噪音 —— node 对空 `NODE_EXTRA_CA_CERTS` 静默，实测）。天一的模板 header 写 `"Bearer ${MCP_SERVER_MONITORING_TOKEN}"` 由 OpenClaw **运行时**展开（渲染产物里没有 token，有守卫断言）；**CA 公钥随仓库提交**（`docker/tianyi-bot/ca/server-monitoring-ca.pem`，私钥绝不入库），compose 用 `${TIANYI_BOT_SERVER_MONITORING_MCP_URL:+路径}` 门控信任；Node 的 `NODE_EXTRA_CA_CERTS` 是**追加**语义，域名入口下加载内网 CA 无副作用。三道 fail-loud：渲染器抛错（URL 非空 token 空）/ entrypoint 拒启（CA 缺失 —— node 对缺失 CA 文件也静默，这层是唯一防线）/ start 脚本预检。**唯一未知数**：streamable-http + 自定义 header 是本仓首次组合（yuque=sse+header、repo-scanner=streamable-http 无 header），最终判据 `mcp probe server-monitoring`；退路是 Authorization shim 容器（未建）。**域名入口还有服务端依赖**：`MCP_ALLOWED_HOSTS` 必须包含 `<MCP_DOMAIN>:8765`（服务端 issue #5；Host 是 forbidden header，客户端无法绕过）。token 全客户端共用（轮换联系维护者）；CA 私钥已移除 ⇒ 内网直连续期 = CA rollover。检查器 `scripts/check_server_monitoring_mcp.py`（PEP 723 pin `mcp==2.2.0`；TLS **双模式**——系统信任库能验通 = 公网证书，否则叠加仓库 CA = 内网自签，两者都不通才红；401 反证 + 12 工具断言：9 运行 + 3 交付缺一即红、额外工具仅提示；token 只回显长度；纯函数有单测 `tests/test_check_server_monitoring_mcp.py`）。**总结获取器** `scripts/server_monitoring_summary.py`（一次收集 = 5 次固定调用 + 每服务器/每项目各 1 次（当前注册表 2 服务器 + 11 项目 = 18 次）：服务器状态+告警（含盘高水位/负载） / Prometheus / GFS（含 stage 失败、cycle 年龄、UNKNOWN 原因） / 失败证据 / 各项目 overview；**模板直出、不经过 LLM**（服务端原则：事实由程序确定）；`--json` 供下游消费；单工具失败记"取数缺口"不中止、全失败明确报"无法获取"绝不假摘要；退出码 0/1/2 同检查器；纯函数 fixture 单测 `tests/test_server_monitoring_summary.py`，TOOLS_USED ⊆ 检查器 REQUIRED_TOOLS 有守卫）。**消费分工（2026-11-05 定）**：**爱玛士（Hermes 默认 profile）** 按需查询 + 每日 08:30 服务器日报 → 飞书私聊；**爱码士（Hermes coder profile）** 按需查询 + 每日 08:30 服务器日报 → **预报系统群**（用它自己的飞书应用，需在群内）；**天一（OpenClaw）保留按需查询，每日推送默认关闭**（`.env.tianyi-bot` 的 `TIANYI_BOT_MONITORING_DIGEST_CRON=off`，entrypoint 启动时回收私聊/群聊两条 automation；代码保留，需要时可重开）。道元 / finance 不接入。**Hermes 日报**由 `skills/server-monitoring-digest/SKILL.md` + `start.sh` 幂等注册的两条 cron（`30 0 * * *` UTC = 08:30 北京）承担：爱玛士投 `DELIVER`（`LARK_USER_OPEN_ID` / `FEISHU_HOME_CHANNEL`），爱码士投 `MONITORING_DIGEST_GROUP_CHAT_ID`（`oc_`）；两条 job 各跑独立 agent 回合、各有 `delivery_outcome`。skill 强制 `get_project_runtime_status(view="summary")`（`forecast-system` 的 `get_project_overview` 单条 ~119KB，禁止调用）、只读 MCP、不写文件，避免大 payload 触发文件写入告警污染日报。**天一旧推送**的私聊 `TIANYI_BOT_OWNER_OPEN_ID`（应用维度 open_id，填错 `99992361 cross app`）与群聊 `TIANYI_BOT_MONITORING_DIGEST_CHAT_ID` 仍保留在代码/模板里。本脚本定位 = 验收证据 / 入口可达时的随手查 / 部署参考。全文 `docs/server-monitoring-mcp.md`。

- **mylibrary (hydrolitagent) — build-time install, local-first**: Paper pipeline code (paper_to_zotero, zot_link_gdrive, run_paper_pipeline.sh) lives in `~/code/mylibrary` and is installed into the hermes image at build time. `start.sh` rsyncs the local source into the Docker build context before `docker compose build`; the Dockerfile installs via `uv pip install` (with `--no-deps` to avoid mcp 2.0 conflicts with the Hermes agent). When local source is unavailable (CI / remote), falls back to `git clone --depth 1`. Skills from the same source are copied to `/opt/mylibrary-skills/` and registered via `external_dirs` in Hermes config. See `docs/zotero-cli-cc.md` for legacy zotero-cli-cc docs.

- **Agent Memory (TDAI) — bidirectional cross-agent sharing**: 5 personal agents (爱玛士 / 爱码士 / 道元 / finance + CC飞总) share long-term memory (L0→L3) via the tdai-memory Gateway. **Two physically-isolated systems** (separate SQLite files, not permission-based): personal (`~/.myagentdata/tdai-memory/`, 5 agents) and 虾酱 (`~/.openclaw/memory-tdai/`, multi-user OpenClaw plugin, local mode). 道元 was excluded until 2026-11-11 because it served public users; once Feishu access was narrowed to owner-only its conversations joined the shared memory. Three integration paths, each with a critical gotcha learned during integration:
  - **Hermes adapter** (default/爱玛士、coder/爱码士、daoyuan/道元、finance): The npm package is baked into the image (`docker/hermes/Dockerfile`) and ships a Python `MemoryProvider` at `hermes-plugin/memory/memory_tencentdb/`. `entrypoint-wrapper.sh` deploys it via `cp -r` (NOT symlink — Hermes's plugin scanner doesn't follow symlinks), and injects `provider: memory_tencentdb` (NOT `_v2`) into the `memory:` section only. ⚠️ The injection handles both `provider: ''` (Hermes default configs) and configs with **no provider key at all** (道元's minimal `start.sh` template), inserting at the top of the `memory:` section — before 2026-11-11 the latter shape fell through to the else branch and silently left 道元 off the shared memory (guard `tests/test_hermes_memory_wiring.py`). The provider reads the Gateway address from env `MEMORY_TENCENTDB_GATEWAY_HOST`/`_PORT` (NOT config.yaml `gateway_url`). Writes happen automatically via provider lifecycle hooks (`sync_turn`/`on_session_end`).
  - **CC飞总 read** (claude-code): MCP server `docker/tdai-memory/mcp-server/server.py` (stdio, 4 read tools: `memory_search`/`conversation_search`/`read_scenario`/`read_core`), registered in `settings.json` mcpServers by `entrypoint.sh`.
  - **CC飞总 write** (claude-code): `docker/claude-code/capture-to-gateway.py` Stop hook, registered in `settings.json` hooks.Stop. Every turn end, it reads the transcript's last user+assistant turn (merges contiguous assistant records, extracts only `text` blocks, skips slash-commands/caveats/tool output), POSTs to Gateway `/capture` with `session_id=personal_ccfeizong`. **Never blocks CC飞总** (exit 0 on any error) but writes a heartbeat/failure log to `~/.myagentdata/tdai-memory/capture-hook.log` (RotatingFileHandler, 1MB×2 — bounded, unlike the 762MB incident) so a broken pipeline is diagnosable. TDAI pipeline handles L1 value-filtering/dedup/layering, so raw verbosity in gets distilled to key facts.
  - **Restart auto-recovery**: `docker compose up -d` / `./scripts/start.sh` recovers all memory wiring with zero manual steps — hermes entrypoint re-installs the plugin + re-injects config; claude-code entrypoint re-registers the Stop hook. Verified by force-recreate. LLM key reuses `DEEPSEEK_API_KEY` (4th independent key domain per isolation philosophy). Bearer auth off (Docker internal network). Full design in `.claude/prds/agent-memory.prd.md`.

- **Daily R&D Report (repo-scanner MCP + Hermes skill)**: git-contribution-stats collects 40 repos daily (GitHub + GitCode；清单的准源是它的 `configs/repos.toml`，改了只影响宿主采集端，MCP 不读该文件) into SQLite (`~/.myagentdata/repo-scanner/repos.sqlite`). A streamable HTTP MCP server (`repo-scanner-mcp`, port 8001) exposes `get_daily_report` / `query_commits` / `query_authors`. Hermes `daily-dev-report` skill calls MCP → DeepSeek LLM polish → Feishu private chat push. Cron: 容器内 07:45 daily sync（宿主 launchd 已于 2026-11-03 退役）→ 07:55 Hermes cron push. MCP config: `~/.hermes/config.yaml` (`mcp_servers.repo-scanner` + `platform_toolsets.cli`). Skill at `skills/daily-dev-report/SKILL.md`. Full design in `.claude/prds/daily-dev-report.prd.md`.

- **Issue/PR 分配变动 → 飞书群（issue-watcher + issue-notifier，2026-10-29 落地）**: 按能力分解成两仓——`git-contribution-stats` 负责**数据/事件**（单库 schema v2：`repositories`/`users`/`work_items`/`pull_request_details`/`item_assignees`/`item_reviewers`/`issue_events`/`repo_watch_state`；旧 `issues`/`pull_requests` 改为视图，日报 SQL 不变，迁移有 golden test；watcher 600s 轮询 GitHub/GitCode，按人拆 assigned/unassigned，状态迁移 open/close/reopen/merge；首次只建 baseline；`event_key` 唯一幂等）；`myopenclaw` 只负责**渠道**（`issue-notifier` 60s 游标轮询 MCP `get_issue_events` → 人员映射 → 飞书卡片 → 预报系统群，经 hermes-coder 应用；本地 state.sqlite 存游标/sent/outbox，首次跳到 `latest_event_id`，MCP 30s 超时）。**关键实现坑**：watcher 与 MCP 合并进 `repo-scanner-mcp` 容器后，同进程内 `mode=ro` 读 WAL 会偶发 `disk I/O error`；最终改为 watcher 每次 poll 后 `sqlite3.backup` 出 `repos.readonly.sqlite` 不可变快照，MCP 读快照（派生读副本，备份脚本已排除）。**单写者（2026-11-03 定案）**：容器内 daily sync 是唯一写者；宿主 launchd 采集任务已退役 —— 此前它与容器每日 07:45 同时写同一 SQLite，跨 virtiofs 双写会损坏库（`database disk image is malformed`，先后在 10-31、11-01 复现；修复 = 隔离坏库 + 用 `repos.readonly.sqlite` 健康快照重建）。`REPO_SCANNER_WATCH_OWNS_ISSUES=1` 仍由服务强制设置，保证 daily sync 只采 commits/branches。容器在跑时**不要**在宿主手动跑 `collect.py` 写库。人员映射来自 `author_names` 名册（排除离职/机器人），真实 `config.toml` 只在宿主 `~/.myagentdata/issue-notifier/`，公开仓库只放占位 example。私有 org 仓库的 Issues 读需要 classic PAT（fine-grained `GH_TOKEN` 对部分私有 org 仓库返回 404）；compose 只注入 `ISSUE_WATCHER_GITHUB_TOKEN`，不再转发主 `GH_TOKEN`（最小权限）。**安全/可靠性加固**：MCP 宿主端口只绑 `127.0.0.1`；MCP 使用 per-user Bearer（`GIT_STATS_API_KEYS`；Hermes/天一/notifier 各一把，`start.sh` 幂等生成并在轮换时删除旧 key/同步天一；`/health` 放行探针）；Feishu/MCP 错误文本落日志/status 前脱敏（access_token/Bearer/hook/oc_/ou_）；卡片标题用 plain_text、链接只允许 github/gitcode；发送失败重试 24 小时后进 `dead` 表，healthcheck 同时看 poll 新鲜度与 `send_failed`；watcher 写 `watcher-status.json` 供容器健康检查。守卫：stats `tests/test_issue_watcher.py`（schema/迁移 golden/diff/原子回滚/快照/MCP）、`tests/test_collector.py`（单写者跳过 issues）；myopenclaw `tests/test_issue_notifier.py` + `tests/test_issue_notifier_wiring.py`。Issue：#86（myopenclaw）、git-contribution-stats #10。

- **语雀 MCP（2026-11-16 起默认外部接入，#102；自建降级为 opt-in）**: 团队服务器已部署语雀 MCP 并升级到 **Streamable HTTP**（`/mcp`，`/sse` 已移除）。本仓默认只做客户端：`.env` 的 `YUQUE_MCP_URL` 指向团队端点（`https://<MCP_DOMAIN>:18001/mcp` 或内网 `http://<MCP_HOST>:18001/mcp`），`docker-compose.yml` 的 `yuque-mcp` 服务加了 `profiles: ["embedded-yuque"]`，默认**不启动**。自建模式保留给"需要独立数据/离线"的场景：`docker compose --profile embedded-yuque up -d yuque-mcp`，此时才需要 `YUQUE_TOKEN` / `YUQUE_CHANGE_*`。以下为 2026-10（#79）本机化的历史设计，仅自建模式适用 —— 服务端从依赖 UniVPN 的校内 `<CAMPUS_HOST>:18001`（继续给团队成员用，两边并行、互不影响）切到本机 compose 服务 `yuque-mcp`（独立镜像 `myopenclaw/yuque-mcp:latest`，从兄弟仓 `../yuque_mcp_server` 构建，`RUN_MODE=cloud`/SSE、**不发布宿主端口**）。上游**无 tag** ⇒ 按 commit pin `543f6fe`，守卫 `tests/test_yuque_mcp_local.py` 钉兄弟仓 HEAD（漂移必须显式 review + 改 pin + 重建）。要点：① 客户端与服务端 key **单一来源** —— compose 把 `.env` 的 `MCP_YUQUE_MCP_API_KEY` 同时喂给服务端（`MCP_API_KEY`）与 4 个 hermes 容器；天一是第二份拷贝（`.env.tianyi-bot` 的 `TIANYI_BOT_MCP_YUQUE_MCP_API_KEY`），守卫 `TestLiveEnvSwitched` 卡同值。② `MCP_API_KEY` 为空 = **无认证直通**（上游行为，net 上任意容器可读团队文档）——三道防线：`start.sh` 缺键警告、Uptime Kuma 探针**只接受 401**（探得 2xx 即报警）、天一第二份拷贝同值守卫。③ `user: root`（镜像默认 uid 10001 写不进 macOS 宿主目录；Linux 侧会生 root-owned 文件）。④ 快照 06:00 / 报告 07:00（容器内调度，`YUQUE_CHANGE_TIMEZONE`；compose 刻意不写 `TZ` —— python:3.11-slim 无 OS zoneinfo，日志时间戳本就是 UTC）；启动 catch-up 当天即建基线（`get_change_summary` → `initialized`），**次日** 08:10 才有首条真日报。⑤ `change_summary.db` 在 `backup-data.sh` 的 `HOT_DBS_RO` 热备清单；`snapshots/` 正文与 `backup/` 随 rsync 上云（2026-10-09 拍板接受：团队文档正文进个人云盘；要停就加 `--exclude="yuque-mcp/"` 一行 —— 只挡未来快照，云上既有快照等留存到期）。⑥ 消费侧：Hermes 默认 profile（注册源 = 仓库根 `.env`，经 `scripts/bootstrap_hermes.sh --no-skill`；改 env 后必须 `up -d` 重建而非 restart）+ 天一。⑦ 日报 skill 的 **live 副本在 `~/.hermes/skills/productivity/yuque-daily-digest/`**（v1.2.0，含直连脚本 `scripts/daily_digest.py`，HOST 已指逻辑地址 `yuque-mcp`）；仓库 `skills/yuque-daily-digest` 不参与加载——skill 接线现状见 `docs/hermes-skills.md`；重复 cron job `a57179ec54b5` 已于 2026-10-10 删除。全文 `docs/yuque-mcp-hermes.md`。

- **Hermes web_search**: Hermes image installs the `ddgs` package (DuckDuckGo, no API key). `start.sh` calls `scripts/ensure_hermes_web_search.py`, which idempotently writes `web.search_backend: ddgs` into `~/.hermes/config.yaml` without overwriting an operator-chosen backend (`brave_free`). The helper uses surgical text edits (preserves comments and key order) and does not require host PyYAML. Four profiles share the image; the setting lands in the default profile's `config.yaml` (profile isolation model: see the qwennote entry below). See `docs/hermes-channels.md`.

- **千问办公 AI听记 MCP（qwennote —— 仅默认 profile 爱玛士）**: 官方 OAuth 2.1（DCR + PKCE）远程 MCP `https://minutes.qwennote.cn/mcp`，16 tools（听记列表/摘要/转写/待办/标签/热词查询 + 5 个写工具）。token 在 `~/.hermes/mcp-tokens/qwennote.*`（600 权限；**不在云备份清单** —— 换机需重授权，有意为之）。⚠️ **不要用 `hermes mcp login`**：无头容器里它的探测并发双流抢同一回调端口，第二条必崩（2026-10-09 实测）—— 绕行工具已入仓：`scripts/bootstrap_hermes_qwennote.py`（幂等注册、显式拒绝 profile 子目录、`--dry-run`/`--disable`）+ `scripts/qwennote_oauth_login.py`（打印链接 → 浏览器授权 → 粘贴回调 URL 换码）。**profile 隔离是核心约束**：只注册默认 profile；验证 per-profile 真实视图必须 `hermes -p <name> mcp list` —— 裸 `hermes mcp list` 读到的永远是默认 profile 的配置，会产生「四端共享注册」错觉（本文档与 `docs/yuque-mcp-hermes.md` 的旧结论即源于此，已更正）。已知无害噪音：`list_minutes_todos` 描述命中 concealment 正则（仅告警不拦截）。守卫 `tests/test_qwennote_integration.py`；全文 `docs/qwennote-mcp-hermes.md`。

- **听记 → 事务库（minutes-to-transactions，2026-12-01）**: 挂在现有「钉钉听记自动整理」cron（`9fc439218c5b`，`*/10 0-14 * * *`）的 `--commit` 之后，**不新增轮询**。`scripts/qwennote_cycle.py` 是 repo 版本化的 wrapper：扫描时原样透传 `qwennote_autoscan.py` 并 drain 失败队列；模型整理完 md 后调 `--commit <uuid> --md <path>`，wrapper 再调 `scripts/minutes_ingest_hook.py` 解析 md（AI 摘要 + 「四、自动整理」）POST 到 aisecretary `/api/minutes/ingest`。**不修改 agent 维护的 `qwennote_autoscan.py`**（两份副本都不动）。**抽取逻辑在 aisecretary**（`server/app/minutes/`）：一场会一次 LLM 调用同时抽取行动项与去重判定；`minutes_ingest` 表按会议 uuid 幂等；`update` 需 confidence ≥0.7 且 update_id 属于未完成事务，否则降级新建并标「待确认重复」；新事务备注带 `【来源】会议 · 日期 · 链接`。**失败不阻塞听记整理**：hook 失败入 `~/.hermes/state/minutes_ingest_retry.json`，下一轮 10 分钟 drain（每轮最多 5 条，单条最多 288 次后丢弃）。**边界**：aisecretary 宿主端口只绑 `127.0.0.1:8000`（容器间走 `aisecretary:8000`）；摘要 8k / 整理稿 16k / 单场最多 50 条 / 去重上下文 300 条；`update` 需 LLM 逐字复制目标标题到 `update_title`（非转述），`status` 仅向前且 `status_evidence` 必须逐字出现在材料中（`done` 需 confidence ≥ 0.8），否则不更新并写 `【状态未变】`。live cron 的 `--script` 与 prompt 各有一处一次性修改（`hermes cron edit`），守卫 `tests/test_minutes_ingest_wiring.py`；全文 `docs/minutes-to-transactions.md`。

- **飞书聊天渲染补丁（镜像级，两处构建时文本手术）**: `docker/hermes/patch-feishu.py` 在构建时对 upstream 源文件打补丁（先全部在内存里成功才落盘；锚点失配**构建即失败** —— base `:latest` 无 pin，不许静默出厂未打补丁的镜像；若上游 merge 卡片 PR 则脚本拒绝双重打补丁并提示删补丁）。① **markdown 回复卡片化**：post 渲染器把 GFM 表格露成生管道符源码、标题降级为普通文字（2026-10-14 实测 dump 服务端存储），卡片（interactive, Card JSON 2.0；`docker/hermes/feishu_markdown_card.py` 原样内联，表格 ≤4/组件、除表头外 ≤5 行数据+分页）能真渲染。转换点在 `send()` 里 `msg_type=="post"`（=markdown 命中）→ `build_markdown_card_payload()`，None（>4 表 / >28KB / 开关 off）回落 post；降级链 **card→post→text**（interactive 任何业务失败重试一次 post，永不丢消息；降级打 `[Feishu] Card payload rejected` warning）。`edit_message`/媒体 caption/审批卡片不经过该分支（结构性免疫；`_build_outbound_payload` 签名未动）。开关 `FEISHU_MARKDOWN_CARD`（compose 透传四服务；默认 on；off=单容器回退旧渲染，`.env` 改后 `up -d`）。② **话题回复锚点（修上游 bug）**：gateway `_thread_metadata_for_target` 只给 Telegram/Slack 填 `metadata.reply_to_message_id`；飞书缺失时适配器 `_send_raw_message` 走裸 thread 分支（`receive_id_type="thread_id"` 是**无效 API 字段** → 99992402 field validation failed），**omt_ 话题里 bot 的回复永远送不出去**（实测对照：无锚点 99992402 / 补锚点 `message.reply(reply_in_thread=True)` 成功，文本与卡片均验证；全链路 E2E：补丁后 gateway metadata → 补丁后 adapter → interactive + thread ✓）。关键背景：upstream 的 `_reply_anchor_for_event` **本就有 feishu 分支**，但只在用户消息自身是"回复某条消息"时才有值 —— 用户直接发的新消息（无 reply 锚点、event.reply_to_message_id 为空）落到裸 thread 路径必挂；A5 用 `source.message_id` 兜底填 `metadata.reply_to_message_id` 正好封死这个洞。**残余边界**：投递义务（delivery_obligations）的话题重试路径（`run_startup` 的 sweep 重放）从台账行重建 metadata、不带锚点 —— pre-fix 遗留的 failed 行不可恢复（已终态），且每个网关重启会对 failed 行各重放一次（失败日志 "Card payload rejected" + 99992402，噪音级）；要修需从 session origin 反查锚点，暂记为已知边界。**LaTeX/公式（公式→图片已落地，2026-10-14）**：飞书 IM 消息（post 与卡片同）不渲染公式，唯一真渲染路径 = 公式→图片。实现：`send()` 卡片分支的 `_card_payload_for()` 调内联模块流水线 —— pandoc 规则解析（跳过代码块/行内代码、闭 `$` 后接数字拒判货币）→ **子进程批量渲染**（`/opt/hermes/scripts/render-formula.py`，matplotlib mathtext + Computer Modern 字体；**网关进程不加载 matplotlib**，MPLCONFIGDIR 落数据卷持久化字体缓存）→ 上传（复用适配器 image API）→ 卡片 body：[markdown 段（**行内公式默认转 Unicode 文本**（pylatexenc：`\eta` → `η`、`\langle` → `⟨`，转换失败回退源码）—— 行内图是 600px 画布，塞不进聊天行，每个符号整行换行，2026-11-10 实测后收回）、块级独立 `img` 组件（`size` 控显示尺寸）]。**块级尺寸为用户实测拍板**：参考渲染 622px → 显示 320px 宽等比（比例保持故 crop_center 不裁剪，上限 1000px）。行内图仅在 `FEISHU_LATEX_INLINE_IMAGE=1` 时启用，走 **600px 固定画布居中渲染**（2× dpi；客户端把窄行内图放大显示，画布≈归一化显示宽才 1:1 清晰）。公式 sha256→image_key 缓存（内存 + 磁盘 `/opt/data/.cache/feishu-latex.json`，渲染参数版本号在 key 里；image_key 官方资源跨重启有效）。**渲染前 LaTeX 归一化**（mathtext 只支持子集：`\lvert/\rvert`→`|`、`\tfrac`→`\frac`、`\boxed{X}`→`X`、`\big/\Big`→删、`\implies`→`\Longrightarrow`、`\le/\ge`→`\leq/\geq`、`\operatorname*`、`\color`、`\&` 等；归一化后的串才是缓存键与渲染入参）；**CJK 公式切 mathtext custom fontset**（WenQuanYi Zen Hei，符号回落 CM；镜像构建期显式安装 `fonts-wqy-zenhei` 并断言可见）——字体缺失或 matplotlib 缺字形（占位方块）一律按渲染失败处理；**每处失败都打 WARNING 并回退可读文本**：逐 span 失败链 = 图片 → Unicode 文本（表格内 `|` 转义成 `\|`）→ 源码，渲染失败/上传失败（含空 key）/转换失败/卡片承载不了（>4 表或 >28KB 回落 post）全部留痕；表格单元格内的公式（含块级）一律转文本，避免独立 img 劈开表格行。**文本回退保真（2026-12-01）**：文本路径（行内/表格内/渲染失败回退）先过 `latex_for_text` —— normalize + 文本专用结构改写（`\frac` 参数含运算符加括号、`\binom{A}{B}`→`C(A,B)`、`\sqrt[N]{X}`→`(X)^(1/N)`、cases/aligned 保行结构 `{行1; 行2}`、`\text{&}`→`\&`、`\lvert/\rvert`→`\vert` 保紧凑竖线）—— 再过 pylatexenc；此前 `$\dfrac{1}{2}$` 静默显示成 `12`、`\binom` 成 `nk`（pylatexenc 对未知命令拼参数不报错）。结构改写**只走文本路径**，绝不进渲染（mathtext 原生支持这些，进渲染会弄坏图，有断言）；公式缓存写盘失败打 WARNING（此前静默 = 缓存永不持久化与正常 miss 无法区分）。缓存键含渲染参数版本（v3）——旧条目成孤儿、公式重渲染一次；开关 `FEISHU_LATEX_IMAGE`（默认 on）/ `FEISHU_LATEX_INLINE_IMAGE`（行内图，默认 off；均 compose 透传四服务）。A6 锚点扩展 `_MARKDOWN_HINT_RE` 认 `$..$`（纯公式消息进卡片管道；精确规则不误判货币）。真机 E2E：`hermes send` 公式消息 → interactive 卡片 + 3 个 image_key 可从 API 下载回真 PNG（77×40 / 622×196 / 622×142）✓。守卫：`bash tests/test-feishu-card-patch.sh`（43 项：静态 + 假 client 行为 + 话题 metadata + 公式归一化/真实渲染/CJK/缺字形/表格转义/文本保真/失败告警；`HERMES_IMAGE=<tag>` 可在部署前验新镜像）+ `tests/test_feishu_markdown_card.py`（35 项）+ `tests/test_feishu_latex.py`（138 项）。回滚：环境开关（最快）→ `docker tag myopenclaw/hermes:pre-card myopenclaw/hermes:latest`（原始镜像）或 `cards-only`（仅卡片版）→ `up -d`。另注：**容器重建会丢 lark-cli 的 user OAuth token**（存容器内 keychain 不在挂载卷上，重建后 `lark-cli auth status` 显示 user identity missing、回退 bot 身份读不了私聊）——需重跑 `lark-cli auth login`。

- **网关隔离的启动时序（2026-11-12 真机事故，multiplex 之前）**: 以下是旧拓扑的事故记录。当前私人栈只允许 `hermes` 里的一个根网关；s6 槽位在 `/run/hermes-service/gateway-*`，排查见 `docs/hermes-topology.md`。当时的情况是：基础镜像的 s6 会在**每个**容器里为四个 profile 都建 `gateway-<profile>` 服务，靠 `entrypoint-wrapper.sh` 的后台清扫把非本 profile 的 kill+disable。清扫只等「服务树出现」90s，而 2026-11-12 那次重建时 stage2 的 `chown -R /opt/data/home` 在 virtiofs 上跑了 **10 分钟** —— 清扫扫了个空、却照样打印「✅ gateway 隔离完成」，随后 s6 把四个网关全起在每个容器里。后果：爱码士/道元的**自家**网关被本容器里的游荡先抢了 `FEISHU_APP_ID`（容器 env 决定，游荡用本容器凭据冒充别的 profile），启动即 `exit 78`（`Another local Hermes gateway is already using this Feishu app_id`），而爱玛士/贝小爷各有 **4 份**飞书长连接在抢。修法：等窗口 90s → **900s**；等不到就**大声告警**而不是假报完成；清扫末尾再对本 profile 做一次 `s6-svc -u` 兜底。守卫 `tests/test_entrypoint_gateway_isolation.py`（含「服务树没出现不许报完成」与「own 崩了要拉起」两条）。**现场处置口诀**：`s6-svstat /run/service/gateway-*` 看谁在跑 → 非本 profile 的 `s6-svc -dk` → 自家的 `s6-svc -u`。（重建前先备份 lark-cli user token：`docker compose cp <svc>:/root/.local/share/lark-cli`，重建后拷回 `chown root:root` + `chmod 700`。）

- **兜底模型（fallback）必须真能接管 + 长截图的尺寸上限（2026-11-12）**: 主模型统一 `deepseek-flash`，兜底 `zai/glm-5.3-flash`（国内端点 `open.bigmodel.cn`，必须配 `agent.reasoning_overrides: {glm-5.3-flash: low}` —— 该模型强制思考，全局 thinking=off 会被智谱 400）。**四个 profile（含 finance）都要有兜底，且容器里必须有 zai 的钥匙**：compose 给四个 hermes 容器注入 `GLM_API_KEY=${GLM_API_KEY:-}`（Hermes 认 `GLM_API_KEY`/`ZAI_API_KEY`/`Z_AI_API_KEY`）。查贝小爷那次的真实状态：finance 一个兜底都没配（`fallback_providers: []`），另外三个配了**却没有钥匙**（报错 `No usable credentials found for provider 'zai'`）—— 两层都是空转。现在 `scripts/ensure_hermes_model.py` 每次 `start.sh` 幂等补齐 `fallback_providers`/`fallback_model`/`agent.reasoning_overrides`（只补缺失或 canonical 值，操作者手选的别的兜底/档位原样保留）；守卫 `tests/test_hermes_fallback_glm.py`（live 四份，2026-11-12 起把 finance 纳入）+ `tests/test_model_ids.py::TestFallbackModel` / `TestReasoningOverride`。同一条链上还有个**图片尺寸**坑：DeepSeek 对超长截图（实测 1220×24948 安卓长截图）回 `400 ... You have uploaded an unsupported image. Please make sure your image is valid and has one of the following formats: ...`，措辞里没有任何尺寸词汇 ⇒ 上游 `error_classifier` 判成**不可重试**的 `format_error`，用户只看到「⚠️ The model provider failed after retries」。实测同一张图缩到最长边 8000px（391×8000）即通过，所以构建期补丁 `docker/hermes/patch-image-limit.py` 把该措辞加进 `_IMAGE_TOO_LARGE_PATTERNS`，让上游**本来就有的**「缩图重试一次」恢复链生效（`turn_recovery` 缺省阈值也是 8000）。补丁是锚点手术，失配即构建失败。守卫 `tests/test_hermes_image_limit_patch.py`。

- **DeepSeek V4.1 Flash（`deepseek-flash`）与 Hermes 底座版本的强耦合**: 三个 agent（爱玛士/爱码士/虾酱）主模型统一为 `deepseek-flash`（2026-09-10 发布的 V4.1 Flash，原生多模态、1M 上下文；旧的 V4 系列三支 id 均已下线，完整名单见 `tests/test_model_ids.py`）。⚠️ **旧底座（Hermes ≤ v0.18.2 / build 2026.7.7.2 / 镜像层 2026-07-20）会把这个 id 改写掉**：`hermes_cli/model_normalize.py` 有一张形状白名单（`^deepseek-v\d+…`）作为唯一的 DeepSeek 直通条件，canonical 的 `deepseek-flash` 没有版本段，落入兜底分支被代填；因它是 config 里的 default model，改写告警还被 `_model_is_default` 抑制。上游在源码注释里记为 **#107206**（现底座 v0.21.2 / 2026-09-11 起改为 `_DEEPSEEK_RETIRED_ALIASES` 退役别名折叠表，其余原样透传）。**注意**：被代填后实际服务哪个模型由**服务端别名表**决定（今天实测两个别名都落到 Flash 系），所以症状不是"必然降级"，而是"配置里写的 id 不保证原样到达线上"。**判据：`bash tests/test-hermes-normalize.sh` 必须绿**（底座回退到旧层会立刻变红）。迁移既有 profile 的配置由 `scripts/ensure_hermes_model.py` 幂等完成 —— 文本手术改写、只改已知历史取值（`mimo-v2.5`(-pro) 与非 canonical 的 `deepseek-v*`），不覆盖操作者手选的其他模型，与 `ensure_hermes_web_search.py` 同一套路。同类守卫：`tests/test_model_ids.py`、`tests/test-cc-model-migration.sh`。

- **Hermes profile 隔离（v0.23 multiplex）**: 私人四助手只由 `hermes` 容器里的一个根网关服务。`HERMES_MULTIPLEX_OWNER=1` 时，entrypoint 不再按旧规则清扫并只留下本容器自己的 profile 网关。`hermes-coder`、`hermes-daoyuan`、`hermes-finance` 用 `HERMES_SKIP_INIT=1` 跳过 `/init`，进程是 `sleep infinity`。身份仍按 profile 分开；邮箱、OneDrive、钉钉的正常 CLI 由 `profile-gate.sh` 按 `HERMES_HOME` 判定。`hermes` 里可能仍看得到 down 状态的 `gateway-coder` / `gateway-daoyuan` / `gateway-finance` 槽，判断依据是进程和 `gateway_state.json`。不要在兄弟容器里再起 `gateway run`。`s6-svstat` 不在默认 PATH 里，用 `/command/s6-svstat`。旧的「每个容器清扫多余 gateway」和跨容器 `s6-log: unable to lock` 说明描述的是 multiplex 之前的拓扑。

- **Hermes image rebuild**: ✅ Fixed 2026-07-20 — cardamum pin updated to `771879c` (2026-07-18). OSError patch removed (fixed upstream in v0.18.2). Entrypoint now hands off to s6-overlay `/init` instead of deprecated `entrypoint.sh`. Image rebuilds clean with `docker compose build hermes`.

- **tirith 预执行安全扫描器 —— 宿主与容器共用同一个二进制文件**: Hermes 把 tirith 装在 `$HERMES_HOME/bin/tirith`，而 `~/.hermes` **既是宿主目录、又是容器挂载的 `/opt/data`** —— 两个平台写的是同一个文件，谁后写谁赢。宿主侧一旦写入 macOS 二进制（apple-darwin），容器内每次 spawn 都失败；`tools/tirith_security.py` 在 3 次失败后打开熔断器，**该进程余下时间直接 `return allow`** —— 即 `security.tirith_enabled: true` 表面为真、实际全放行，日志里只留一条易被忽略的 spawn 失败。这是**工具静默降级**的典型：配置看起来是对的，防护却不存在。判据 `bash tests/test-tirith-binary.sh` —— 它不只验「文件在」，还验「是 Linux ELF（非错平台二进制）」与「恶意样例真的被拦（非 fail-open 放行）」。巡警：`scripts/collect_agentops.py` 的 tirith 信号（见 `docs/agentops.md`）。**回滚**：宿主上 `mv ~/.hermes/bin/tirith.macos-arm64.bak ~/.hermes/bin/tirith` 即恢复原状。

- **Claude Code / cc-connect 版本 pin 与升级（2026-11-07 落地）**: `docker/claude-code/Dockerfile` 里四个 npm 包（`@anthropic-ai/claude-code` / `cc-connect` / `@stupidloud/codegraph` / `gitcode-cli`）**全部精确 pin**。不 pin 的代价实测过两次：镜像内容随构建时间漂移（2026-09-14 的镜像到 11 月仍停在 claude-code **2.1.270**，落后 49 个 patch / 8 周），而重建又会静默跳到当时最新版，行为变化无从归因。守卫 `tests/test-cc-version-pin.sh`：Dockerfile pin ↔ 容器实跑版本（`claude --version` / `cc-connect --version`），裸装 / `@latest` 直接红。**升级流程**：① `docker tag myopenclaw/claude-code:latest myopenclaw/claude-code:pre-cc-<ver>`（回滚用）→ ② 改 pin → ③ `docker compose build claude-code && docker compose up -d claude-code`（必须 recreate，`restart` 不生效）→ ④ **真机验证**：飞书回合正常、`~/.myagentdata/tdai-memory/capture-hook.log` 有新增成功记录、`~/.claude/settings.json` 的模型（`deepseek-flash[1M]`）/ 11 个 plugin / 4 个 MCP / Stop hook 未被改写、会话内 codegraph/zotero/tdai 可用 → ⑤ 跑守卫与回归。**Stop hook 失败是静默的**（`capture-to-gateway.py` 任何错误都 exit 0），只看容器 alive 不算验证。**注意一个排查陷阱**：无头 `claude -p` 模式下 Stop 触发时 transcript 里尚未写入最后的 assistant 消息，capture 会静默跳过——2.1.270 与 2.1.311 行为完全相同（非升级回归），真实的 cc-connect 常驻会话不受影响（2026-11-07 升级后实测「早上好」回合 7.36s 完成、capture 日志正常新增）。验证 Stop hook 必须走 cc-connect 的真实回合，不能只用 `claude -p` 冒烟。**cc-connect 的兼容面**：1.5.0 启动 Claude 时传 `--output-format/input-format stream-json`、`--permission-prompt-tool stdio`、`--permission-mode <mode>`、`--resume`、`--allowedTools/--disallowedTools`、`--plugin-dir`、`--system-prompt`、`--append-system-prompt-file`、`--replay-user-messages`（`v1.5.0` 标签源码，见 `agent/claudecode/session.go`）—— 升级 CLI 前应先用一次性容器 `npm install --prefix /tmp/probe` 跑 `--help` 核对这些 flag 仍在。**回滚**：改回 pin 或 `docker tag ...:pre-cc-<ver> ...:latest` 后 `up -d`。

## Network & DNS

When the system DNS (e.g., overseas DNS servers) cannot resolve Chinese domains, services fail with `ENOTFOUND` / `NameResolutionError`. The fix is per-domain DNS routing via macOS `/etc/resolver/`.

**DNS resolution chain**: Container app → Docker DNS (127.0.0.11) → Host DNS → `/etc/resolver/<domain>` → 自动探测到的可用 DNS（`scripts/setup-dns.sh` 按 现有配置 → 223.5.5.5 → 119.29.29.29 → 180.76.76.76 → 默认网关 的顺序探测，**不要写死** —— 223.5.5.5 在校园网/部分运营商被拦 53 端口）。Docker containers benefit automatically; no `extra_hosts` hardcoding needed in `docker-compose.yml`.

**Critical CNAME chain issue**: `api.dingtalk.com` resolves through a CNAME chain that passes through `gds.alibabadns.com` (Alibaba Cloud GSLB internal domain). This domain is outside `dingtalk.com`, so it needs its own `/etc/resolver/alibabadns.com` entry. Without it, `api.dingtalk.com` resolution fails even when `dingtalk.com` resolver is correct.

**Resolver domains** (all → 同一个自动探测到的可用 DNS): Service domains: `bigmodel.cn`, `deepseek.com`, `dingtalk.com`, `feishu.cn`, `gitcode.com`, `moonshot.cn`, `open.bigmodel.cn`, `qq.com` (QQ mail), `xiaomimimo.com` (Xiaomi MiMo API), `xiaomi.com` (Xiaomi MiMo CNAME chain), `workbuddy.cn` (WorkBuddy portal), `zhipu.ai`. CDN/GSLB external domains (required for CNAME chain resolution): `alibabadns.com` (DingTalk), `eo.dnse1.com` (DeepSeek/Volcengine CDN), `eo.dnse5.com` (WorkBuddy/Tencent EdgeOne CDN — a separate chain from dnse1), `bytedns1.com` (Feishu/ByteDance CDN), `aliyunddos1022.com` (Moonshot/Alibaba DDoS), `yundunwaf3.com` (Zhipu/Alibaba WAF), `cdngslb.com` (CDN GSLB), `gtm-a4b8.com` (Zhipu GTM), `queniuyk.com` (Feishu `open.feishu.cn` CNAME terminal, Kingsoft CDN), `queniuck.com` (Feishu `msg-frontier.feishu.cn` CNAME terminal), `queniurc.com` (Feishu `accounts`/`www.feishu.cn` CNAME terminal), `queniuiq.com` (Feishu `help`/`passport`/`okr.feishu.cn` CNAME terminal), `kunluncan.com` (Feishu file-CDN `all.feishu.cn` terminal, covers `*.feishu.cn` file links), `cdnbuild.net` (Feishu file-CDN alternate chain `all.feishu.cn.c.dsa.cdnbuild.net`).

**`/etc/hosts` backup entries**: `open.bigmodel.cn`, `mcp.dingtalk.com`, `wss-open-connection.dingtalk.com`, `imap.qq.com`, `smtp.qq.com`, `api.xiaomimimo.com`, `workbuddy.cn`, `www.workbuddy.cn`. These provide a safety net but IPs go stale (CDN rotation). Run `./scripts/setup-dns.sh` to refresh. **它们优先级高于 DNS，死 IP 会遮蔽正常解析**（2026-09-10：hosts 里旧 `open.feishu.cn` IP 导致飞书推送全挂）—— 排查用 `dscacheutil -q host -a name <域名>` 对比 `dig @<DNS> <域名>`，且**不要往里加 CDN 域名**。 Use python3 (not sed) to edit `openclaw.json` — sed with token special characters can corrupt the file.

**Setup script**: `./scripts/setup-dns.sh` — creates/updates `/etc/resolver/` entries and `/etc/hosts` backup IPs, then validates resolution. See `docs/dns-setup.md` for full documentation.

## File Layout Conventions

- `docker/<service>/Dockerfile` — custom images (hermes, claude-code, backup-cron)
- `docker/paper-queue-mcp/` — 论文清单的 MCP 服务（FastMCP + streamable HTTP）+ 契约 `schema.sql`。**独立容器**是刻意的，见 Key Design Decisions
- `docker/member-check/` — 成员接入自检检查器（MCP 握手 + token 校验，token 不回显；`scripts/member-check.sh` 薄包装 + `.env.member` 配置（gitignored））
- `docker/zhixun-bot/` — zhixun bot 远程 MCP 配置模板/渲染器 + 本地调试 MCP Dockerfile/compat layers
- `docker/tianyi-bot/` — tianyi bot entrypoint + config template + render script + 内网 CA（`ca/`，公钥材料随仓库提交）
- `skills/paper-queue/` — 论文清单 skill（**唯一一份**，道元通过 compose 只读挂载 + `start.sh` symlink 使用；旧的 `openclaw/skills/paper-queue/` 已删除）
- `openclaw/plugins/paper-queue-actor/` — 旧的 OpenClaw 身份注入插件，**保留作参考**（当前不安装；未来道元多用户身份插件按同一签名协议移植）
- `openclaw-zhixun/workspace/` — zhixun bot agent policy files (AGENTS.md, SOUL.md)
- `openclaw-tianyi/workspace/` — tianyi bot agent policy files (AGENTS.md, SOUL.md)
- `hermes/scripts/`, `openclaw/scripts/`, `claude/scripts/` — per-service backup scripts, mounted read-only into backup-cron
- `scripts/` — top-level orchestration scripts (start, stop, restore, cloud setup, launchd, start-zhixun-bot, start-tianyi-bot, rehearse-openclaw-migration, ensure_hermes_model, ensure_hermes_web_search, check_server_monitoring_mcp)
- `scripts/launchd/` — macOS launchd plist 模板 + install 脚本（agentops, healthchecks；dailyinfo 已迁到自己的 compose 栈）
- `skills/` — 执行层 skill 的**版本源/参考**（morning-triage-v2 等 Hermes cron skill）。⚠️ Hermes 实际加载/执行的是 `~/.hermes/skills` **原生副本**（agent 自维护；仓库挂载的 `/opt/hermes-skills` 未注册 `skills.external_dirs`，不参与发现）——「改仓库版 ≠ 改线上行为」；两份副本关系、同名 symlink 撞车史与治理选项见 `docs/hermes-skills.md`
- `tests/` — 守卫测试。Python 侧（`test_*.py`，**统一用下划线** —— pytest 默认只收 `test_*.py`/`*_test.py`，用连字符会静默不被收集）与 bash 侧（`test-*.sh`）分开跑：`uv run --group dev pytest tests/ -q`（当前 **1481 项**，全绿）与 `for t in tests/test-*.sh; do bash "$t" || echo "FAIL $t"; done`。**没有 CI 在跑它们**（`.github/workflows/docs.yml` 只构建文档），全靠手动 —— 改过模板 / pin / 模型名后务必自己跑一遍。另有 `scripts/tests/test-start-sh-optional-greps.sh` 守卫 start.sh 的缺键容错
- `.secrets/` — encrypted via git-crypt (hermes.env.example, openclaw.env.example)
- All scripts use `set -euo pipefail` and Chinese-language output/emojis
