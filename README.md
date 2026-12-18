# myopenclaw

个人操作系统——实用Agents管理。Docker Compose 一键部署，整合 Hermes、Claude Code、OpenClaw 三个 AI Agent 框架，配合长期记忆、飞书/Discord 桥接、晨间四签、论文管线、水文智能问答等能力。数据留在本机，配置用 Git 管理，定期快照备份到云盘。

## 我该从哪开始

| 你是 | 从这里开始 |
|---|---|
| **团队成员**（想用团队能力） | 飞书里直接问 **天一**（零配置；水文问答找 **知汛**）；想接进自己的 agent（WorkBuddy / 千问办公 / 豆包工作 / DeepSeek Harness / Claude Code / Codex）→ [部署到服务器时要看什么](docs/server-deploy.md) |
| **部署服务器**（团队侧） | [部署到服务器时要看什么](docs/server-deploy.md) —— 服务器只部署「**天一 / 知汛两个公共 bot + 团队服务**」，**与 hermes 个人栈无关** |
| **部署个人栈** | [快速开始](#快速开始)（下文） |
| **了解全貌** | [架构](docs/architecture.md) |

> 本仓库有**两条线**：**个人栈**（hermes 全家桶 + 个人服务，本 README 主体）与**服务器侧团队能力**（公共 bot 天一、知汛 + 团队服务：语雀 / 仓库统计 / 服务监控 / 水文 MCP）。成员接入机器自检：`./scripts/member-check.sh`（[说明](docs/member-check.md)）。

## 能力地图

<!-- 🌐 = 团队侧能力（服务器部署那条线）；其余为个人栈 -->

| 能力 | 实现方式 | 依赖仓库 |
|------|----------|----------|
| 多 Agent 协作 | Hermes ×4（爱玛士 / 爱码士 / 道元 / finance）+ Claude Code + OpenClaw ×3（虾酱 / 知汛 / 天一） | — |
| 扫码新增 Hermes | 独立 compose 项目 `hermes-bind`，数据在 `~/.hermes-agents`，不进四个 profile。见 [扫码新增 Hermes](docs/hermes-bind.md) | — |
| 跨 Agent 长期记忆 | TDAI Memory L0→L3 分层管线，4 agent（爱玛士 / 爱码士 / 道元 / finance）+ CC飞总 共享 | — |
| Zotero 文献系统 | zotero-mcp 12 tools（mylibrary 提供）+ paper pipeline（爱码士写入，道元只读） | [mylibrary](https://github.com/OuyangWenyu/mylibrary) |
| 飞书直连 | cc-connect（CC飞总）+ lark-cli（Hermes CLI）+ 道元 bot + zhixun 知汛 bot + tianyi 天一 bot | — |
| Discord 桥接 | Hermes coder（爱码士）+ OpenClaw 虾酱 | — |
| 晨间四签 | Hermes cron skill → TDAI/AgentOps/语雀 MCP 等信号 → 飞书推送 | — |
| AI 情报聚合 | dailyinfo 多源抓取 + AI 摘要 → 7 类 canonical 简报（Discord 仅 5 类；`funding` / `conference` 走 dailyinfo-web 与道元）；道元每日 07:30 镜像当日内容 → 飞书私聊，`conference` 仅时间线最新一届有变化时推送 | [dailyinfo](https://github.com/iHeadWater/dailyinfo) |
| 论文清单 | 道元（飞书）只记不下 → paper-queue MCP（固定归属 Owen）；下载由 mylibrary 离线完成；每日 07:20 自动清理已入库 Zotero 的条目 | [mylibrary](https://github.com/OuyangWenyu/mylibrary) |
| 🌐 研发日报 | repo-scanner MCP 采集 35 仓库 → Hermes skill → 飞书推送；天一 bot 复用同源读能力（团队服务，服务器部署见 [server-deploy](docs/server-deploy.md)） | [git-contribution-stats](https://gitcode.com/dlut-water/git-contribution-stats) |
| 🌐 水文智能问答 | zhixun 知汛助手 — OpenClaw → **远程水文 MCP（Bearer）** → 飞书 bot（**团队公共 bot**；背后的 zhixun-agent 水文 MCP 即**团队服务**；独立栈；本机 MCP 容器仅 `--with-local-mcp` 调试；服务器侧部署清单待补，见 [server-deploy](docs/server-deploy.md)） | [zhixun-agent](https://gitcode.com/dlut-water/zhixun-agent) |
| 论文管线 | mylibrary 的 `run-paper-pipeline.sh`（下载 → Google Drive 上传 → Zotero 入库）；原 paper-fetch skill 已停用（[#95](https://github.com/OuyangWenyu/myopenclaw/issues/95)） | — |
| 事务追踪 | aisecretary MCP 服务 → SQLite 持久化 | [aisecretary](https://github.com/iHeadWater/aisecretary) |
| 邮件 | himalaya CLI 邮件客户端（IMAP/SMTP 多账户；Outlook 走 ortie OAuth；仅爱玛士可用，其余 agent 拒绝访问） | — |
| 联系人 | cardamum CLI 联系人管理（vdir 后端，vCard） | — |
| Google Drive | rclone 直连云端上传论文 PDF | — |
| 🌐 语雀知识库 | 本机 yuque-mcp 服务（个人栈侧实例；Hermes + 天一接入；**团队服务**，团队侧为服务器独立部署） | [yuque_mcp_server](https://gitcode.com/dlut-water/yuque_mcp_server) |
| 🌐 服务器监控 | 爱玛士/爱码士 + 天一按需接入团队 server-monitoring MCP（HTTPS + Bearer；校园域名入口走公网证书，内网直连用自签 CA；13 个只读工具）；爱玛士每日 08:30 私聊、爱码士每日 08:30 预报系统群 | [server-monitoring](https://gitcode.com/dlut-water/server-monitoring) |
| 千问办公 AI听记 | 爱玛士远程 MCP（OAuth，仅默认 profile）：听记列表 / AI 摘要 / 待办 / 转写查询与整理 | — |
| 云端备份 | 定时 rsync + sqlite3 热备 → 云盘（Google Drive / OneDrive） | — |
| 服务监控 | Uptime Kuma 面板 + Healthchecks.io 死士开关 + AgentOps 健康采集 | — |

## 仓库配合

```
dailyinfo/                 ← AI 情报聚合（独立 compose 栈：FreshRSS + scheduler + 只读 MCP；本仓只消费 MCP）
aisecretary/               ← 事务数据库 MCP
git-contribution-stats/    ← 多仓库 Git 贡献统计（repo-scanner-mcp 源码）
yuque_mcp_server/          ← 语雀 MCP 服务端（yuque-mcp 构建依赖）
zhixun-agent/              ← 团队服务：统一水文 MCP（知汛背后的能力；本机作构建上下文）
mylibrary/                 ← Zotero 文献工具（zotero-mcp 源码）
server-monitoring/         ← 团队监控服务（⚠️ 非构建依赖：天一【运行时消费】其只读 MCP）
    │
    │  前六个通过 Docker volume、build context 或 MCP 接入；
    │  server-monitoring 在团队服务器（校园域名入口 / 内网直连），只进 URL + token（内网直连另加 CA）
    ▼
myopenclaw/  (本仓库)     ← Docker 编排 + 执行层 + 兼容层
    │
    ├─ hermes        (4 个 profile: default / coder / daoyuan / finance)
    ├─ claude-code   (CC飞总，飞书直连)
    ├─ openclaw      (虾酱，Discord 网关)
    ├─ openclaw-zhixun (知汛助手，飞书水文 bot，独立栈)
    ├─ openclaw-tianyi (天一，飞书研发 bot，独立栈共享主栈网络；消费 server-monitoring MCP)
    ├─ zotero-mcp    (文献查询 MCP，mylibrary 源码)
    ├─ repo-scanner-mcp (研发日报 MCP)
    ├─ paper-queue-mcp (论文清单 MCP，独立容器)
    ├─ aisecretary   (事务数据库 MCP)
    ├─ yuque-mcp     (语雀知识库 MCP，本机 SSE)
    ├─ tdai-memory   (Agent 长期记忆)
    ├─ backup-cron   (定时备份)
    └─ uptime-kuma   (服务监控)
```

- **两类配合关系**：① **构建/部署依赖**（前六个仓库：源码进 build context、volume mount 或本机 MCP 服务；其中 `zhixun-agent` 是**团队服务**——水文 MCP、知汛背后的能力，服务器侧随知汛栈一起部署）；② **运行时消费**（`server-monitoring`：团队维护的服务端，本仓只做客户端接入——爱玛士/爱码士/天一通过 HTTPS + Bearer 调其只读 MCP（校园域名入口走公网证书，内网直连用自签 CA），13 个只读工具覆盖服务器/GFS/CI 状态；爱玛士每日 08:30 推飞书私聊、爱码士推预报系统群，天一保留按需查询）。**服务端不在本仓管理**，详见 [服务器监控 MCP](docs/server-monitoring-mcp.md)
- **一个容器一个网关**：四个 hermes 容器各跑自己 profile 的网关（`hermes`→default/爱玛士、`hermes-coder`→coder/爱码士、`hermes-finance`→finance/贝小爷、`hermes-daoyuan`→daoyuan/道元），飞书 app 也各用各的。这层隔离不是结构保证 —— 基础镜像会给**每个**容器都建四个网关服务，靠 entrypoint 的后台清扫只留本 profile 的。机制、两类故障现场与处置口诀见 [Hermes 拓扑](docs/hermes-topology.md)
- **扫码新增的助手不在这四个里面**：compose 项目 `hermes-bind`，文件是 `~/.hermes-agents/compose.yml`，不是主栈的第五个服务。见 [扫码新增 Hermes](docs/hermes-bind.md)
- **模型与兜底**：四个 profile 主模型统一 `deepseek-flash`，兜底 `zai/glm-5.3-flash`（国内端点 `open.bigmodel.cn`，由 compose 注入 `GLM_API_KEY`）。超过视觉尺寸上限的长截图会自动缩到最长边 8000px 重试一次，不再整轮失败 —— 细节见 [Hermes 渠道](docs/hermes-channels.md)
- **所有数据落 `~/.myagentdata/`** — 备份管线自动覆盖
- **每个仓库独立克隆** — 放在 `~/code/<repo>`，Docker 通过 volume mount 访问（`server-monitoring` 无需克隆，仅需入口 URL 与 token；内网直连再加 CA）

## 快速开始

```bash
# 1. 克隆本仓库
git clone https://github.com/OuyangWenyu/myopenclaw.git
cd myopenclaw

# 2. 配置环境变量
cp .env.example .env          # 编辑 .env，至少填入 DEEPSEEK_API_KEY
cp .cloud.conf.example .cloud.conf

# 3. （可选）克隆依赖仓库
./scripts/clone-deps.sh       # 克隆 dailyinfo、aisecretary、git-contribution-stats、yuque_mcp_server

# 4. 启动所有服务
./scripts/start.sh
```

首次启动自动完成：配置模板创建、API Key 物化、skill 安装。详见 [快速开始指南](https://ouyangwenyu.github.io/myopenclaw/setup/)。

镜像变更后需重新构建：

```bash
./scripts/start.sh --build
```

如需启动 zhixun 飞书机器人（知汛助手）：

```bash
git clone https://gitcode.com/dlut-water/zhixun-agent.git ../zhixun-agent
cp .env.zhixun-bot.example .env.zhixun-bot  # 编辑填入飞书 App ID/Secret + DeepSeek Key
./scripts/start-zhixun-bot.sh --build
```

如需启动 tianyi 飞书机器人（天一·研发助手，前提：主栈已启动，共享 repo-scanner-mcp）：

```bash
cp .env.tianyi-bot.example .env.tianyi-bot  # 编辑填入飞书 App ID/Secret + 模型 key + GitHub/GitCode token
./scripts/start-tianyi-bot.sh --build
```

## 服务一览

| 服务 | 端口 | Compose 文件 | 说明 |
|------|------|-------------|------|
| hermes | 8642 | 主栈 | Hermes gateway — 爱玛士（默认 profile，飞书 bot） |
| hermes-coder | 8643 | 主栈 | Hermes coder — 爱码士（Discord bot + Zotero 写入 + 论文管线） |
| hermes-finance | 8644 | 主栈 | Hermes finance — 金融 agent（飞书 bot） |
| hermes-daoyuan | 8645 | 主栈 | 道元 — 文献学者 agent（飞书 bot，Zotero 只读；仅指定用户可用：私聊 + 群聊 @；接入 paper-queue MCP） |
| hermes-dashboard | 9119 | 主栈 | Hermes Web 面板（只读） |
| claude-code | 9090 | 主栈 | Claude Code + cc-connect（CC飞总，飞书直连） |
| openclaw-gateway | 18789 | 主栈 | OpenClaw 网关（虾酱 Discord bot） |
| zotero-mcp | 8002 | 主栈 | Zotero 文献 MCP（12 tools，mylibrary 提供） |
| tdai-memory | 8420 | 主栈 | Agent 长期记忆 Gateway（L0→L3） |
| aisecretary | 8000 | 主栈 | 事务数据库 MCP 服务 |
| repo-scanner-mcp | 8001 | 主栈 | 研发日报 MCP 数据服务 |
| yuque-mcp | —（仅容器网络） | 主栈 | 语雀知识库 MCP（本机 SSE，自持只读 token，不发布宿主端口；Hermes/天一接入；日报 skill 的 live 副本为 `~/.hermes/skills` 原生副本，见 [Hermes Skill 机制](docs/hermes-skills.md)） |
| paper-queue-mcp | 8003（loopback） | 主栈 | 论文清单 MCP（独立容器，队列目录只挂给它；道元用 Bearer token 固定归属 Owen） |
| dailyinfo | 8081 / 8768（均 loopback） | 独立栈 | dailyinfo 自己的 compose（FreshRSS + scheduler + 只读 MCP）；不在主栈，本仓只消费 MCP |
| uptime-kuma | 3001 | 主栈 | 服务监控面板 |
| backup-cron | — | 主栈 | 定时快照备份 |
| zhixun-water-mcp | 18201 | zhixun 栈（`--with-local-mcp`） | 本地水文 MCP 调试回退（默认不启动；生产连远程 Bearer 服务） |
| openclaw-zhixun | 18791 | zhixun 栈 | 知汛助手 — OpenClaw 飞书 bot（独立网络 + 数据目录） |
| openclaw-tianyi | 18792 | tianyi 栈 | 天一研发助手 — OpenClaw 飞书 bot（共享主栈网络，复用 repo-scanner-mcp，gh/gc 写 GitHub/GitCode issue；可选接入 server-monitoring 监控 MCP） |

## 目录结构

```
myopenclaw/
├── docker-compose.yml                # 主栈服务编排
├── docker-compose.zhixun-bot.yml     # zhixun 独立栈
├── docker-compose.tianyi-bot.yml     # tianyi 独立栈（共享主栈网络）
├── .env.example                      # 主栈环境变量模板
├── .env.zhixun-bot.example           # zhixun bot 环境变量模板
├── .env.tianyi-bot.example           # tianyi bot 环境变量模板
├── .env.member.example               # 成员接入自检配置模板（member-check 用）
├── .cloud.conf.example               # 云盘路径模板
├── docs/                             # 文档（→ GitHub Pages）
├── docker/                           # 自定义镜像
│   ├── hermes/                       #   Hermes（cardamum + himalaya + ortie + lark-cli + rclone + mylibrary）
│   ├── claude-code/                  #   Claude Code + cc-connect
│   ├── backup-cron/                  #   定时备份
│   ├── tdai-memory/                  #   Agent 长期记忆
│   ├── repo-scanner-mcp/             #   研发日报 MCP
│   ├── zotero-mcp/                   #   Zotero 文献 MCP（mylibrary 源码）
│   ├── zhixun-bot/                   #   zhixun 水文 MCP + 兼容层
│   ├── member-check/                 #   成员接入自检检查器（成员直连三项团队能力 MCP 握手）
│   └── tianyi-bot/                   #   tianyi bot entrypoint + 配置模板 + 渲染脚本 + 内网 CA（ca/）
├── openclaw-zhixun/workspace/        # zhixun bot agent 策略文件（AGENTS.md, SOUL.md）
├── openclaw-tianyi/workspace/        # tianyi bot agent 策略文件（AGENTS.md, SOUL.md, ACCESS.md=成员接入指南）
├── hermes/                           # Hermes 配置模板 + 备份脚本
├── claude/                           # Claude Code / cc-connect 配置模板 + 备份脚本
├── openclaw/                         # OpenClaw 配置模板 + 备份脚本
├── scripts/                          # 运维脚本（启动/停止/备份/恢复/调度/监控/zhixun bot/tianyi bot）
├── skills/                           # 执行层 skill 版本源（live 为 ~/.hermes/skills 原生副本，见 docs/hermes-skills.md）
└── tests/                            # 集成测试
```

## 文档

完整文档 → **[ouyangwenyu.github.io/myopenclaw](https://ouyangwenyu.github.io/myopenclaw)**

- [部署到服务器时要看什么](https://ouyangwenyu.github.io/myopenclaw/server-deploy/) — 服务器侧（天一/知汛两个公共 bot + 团队服务）vs 个人栈（hermes 等）的分界
- [member-check 自检](https://ouyangwenyu.github.io/myopenclaw/member-check/) — 成员直连三项团队能力的连通 + 鉴权自检
- [MCP 凭据统一管理方案（待实施）](docs/mcp-credential-management-plan.md) — 一个权威来源，自动分发各服务认证副本，覆盖开通、撤销、轮换与领用站同步
- [网页注册与服务自动开通（待实施）](docs/user-registration-service-provisioning-plan.md) — 用户 ID 识别、新用户默认开通五服务、旧 key 保留，以及领用站与助手创建衔接
- [助手创建与服务选择（待实施）](docs/assistant-service-selection-plan.md) — 默认基础聊天、按助手选择服务，以及配置验证、移除和实际权限边界
- [用户系统与 myopenclaw 分工（待实施）](docs/user-system-repository-boundaries.md) — 独立仓库、Worker 调用关系、执行能力复用与 MVP 部署边界
- [快速开始](https://ouyangwenyu.github.io/myopenclaw/setup/) — 新机器从零到运行
- [架构](https://ouyangwenyu.github.io/myopenclaw/architecture/) — 服务拓扑、数据目录、安全边界
- [服务](https://ouyangwenyu.github.io/myopenclaw/hermes-channels/) — Hermes / OpenClaw 渠道、邮件、联系人、飞书 CLI
- [集成](https://ouyangwenyu.github.io/myopenclaw/dailyinfo/) — dailyinfo 调度、研发日报、zhixun 飞书机器人
- [运维](https://ouyangwenyu.github.io/myopenclaw/scheduling/) — 调度、备份、监控、AgentOps、DNS
- [Hermes Skill 机制](https://ouyangwenyu.github.io/myopenclaw/hermes-skills/) — live 执行源（原生副本）与仓库版本源的关系、接线现状与治理待决
- [可移植性](https://ouyangwenyu.github.io/myopenclaw/portability/) — 换电脑需要准备什么
- [备份系统](https://ouyangwenyu.github.io/myopenclaw/backup/) — 备份内容、恢复流程
- [语雀知识库接入](https://ouyangwenyu.github.io/myopenclaw/yuque-mcp-hermes/) — Hermes 接入本机语雀 MCP 服务（含每日变更推送 yuque-daily-digest）
- [服务器监控 MCP](https://ouyangwenyu.github.io/myopenclaw/server-monitoring-mcp/) — 天一接入团队 server-monitoring（只读监控：服务器/容器/GFS；两个入口、TLS 信任与回退）

本地预览文档：

```bash
uv sync --group docs
uv run mkdocs serve
```

### 服务健康事件通知（可选）

新增 `server-health-notifier` 消费 server-monitoring 的健康变化事件，以固定模板生成飞书卡片，使用独立游标和重试 outbox。默认不启动，需显式开启 Compose profile；配置、只读验收及发送边界见[服务健康通知](docs/server-health-notifier.md)。已在 81 配置飞书应用并通过测试卡片 API 接收验收，正式事件投递已启用；见[部署验收](docs/deployment-20261102-health-notifier.md)。
