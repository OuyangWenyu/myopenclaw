# roadmap: 启动「逐步转向社区版」——请义猛盘点现状并给出迁移计划

@zym0123 这份计划想请你主笔。

## 背景与动机

**主线目标：把 myopenclaw 从「一个人重度定制的私人栈」演进为可被更多人使用的社区版。**

- 现在的 myopenclaw 是一份私人定制很重的单用户栈：四个私人 profile 各自绑在一个专属容器上（`hermes` / `hermes-coder` / `hermes-finance` / `hermes-daoyuan`），靠容器级挂载 / 环境变量做隔离；能力（邮件、钉钉、OneDrive、语音、kanban、paper-queue 等）大多和 agent 容器耦合，不便于开放给更多用户。
- 社区版的方向是池化 + 服务化：一个 owner 一个容器、一个根网关 multiplex 服务池内多个 profile，能力做成独立服务 / 连接器，配上多用户身份与授权，能自助扫码新增助手、让团队成员也能用上。你在 #107 / #110 / #114 已经往这个方向做了不少，但具体做到哪一步我不太清楚。
- **12-17 重启后的撞车只是一个现象**：四个私人容器在 Hermes v0.23 默认的 multiplex（单网关多 profile）行为下重复网关抢 profile 锁、崩溃循环，临时止血后四个 profile 暂时跑在 `hermes` 容器的单一网关上。它说明旧的「四个私人容器 = 一 profile 一 gateway」拓扑已经和 v0.23 默认行为 + 池化方向脱节——也正说明到了该认真规划阶段推进顺序的时候：先盘清现状和差距，再定先迁什么、后迁什么、过渡期怎么保证可用。

## 我这边目前的整体思路（初步，供讨论，具体以你的计划为准）

**1. 分三步走，不一步到位**

- **第一步（现在～近期）**：我个人四个私人订制容器先稳住，四个 profile 保持独立可用（不一定 4 个 gateway，也可以是 1 个 gateway 多 profile，但 profile 之间保持隔离）。这一步不阻塞社区版规划。
- **第二步（中期，按能力分批迁移）**：把私人订制的各项能力逐个服务化 / 连接器化，迁到新的池化架构（新的 agent 先跑在 `hermes-pool-local` 这一套里）。一批批验证，成熟一批切一批，旧容器先留着做对照和回退。
- **第三步（收尾）**：能力全部迁到新的 agents 后，彻底切换到社区版，旧四容器退役。

**2. 能力分两类处理：连接器 / 服务**

- **有现成第三方服务的**（已有 MCP 或 API 的，如语雀、Zotero、Qwennote…）：直接接进来，不重复造轮子。
- **没有现成服务的**（邮件、钉钉、OneDrive / rclone、语音、kanban、paper-queue…）：先做成独立的「第三方服务」（容器 + 数据目录 + 自己的接口 / 凭据），再收进统一的连接目录 / 授权层。
- **统一到连接器下面的不是业务，而是三件事**：连接目录（有哪些服务、连了哪个账号、状态如何）+ 凭据托管（OAuth / token 谁持有、怎么刷新 / 吊销）+ agent 访问授权（哪个 profile / 用户能用哪些 app、哪些 tool）。连接器层尽量薄，不做业务。
- **留在 profile 层的**：人设（SOUL.md）、提示词、技能、cron、记忆——属于「个性化服务」，不当作连接器。

**3. 多用户是真正的难点，单用户遗留要先收口**

- 核心是多用户身份 / 授权 / 凭据托管 / 数据归属。
- 现在有单用户假设的遗留要处理：`paper-queue` 的 token 固定绑定 actor Owen、语雀 MCP 服务端持共享只读 token、key 被复制进各个 profile `.env` 等。
- 「一个 owner 一个容器」是隔离边界：不同真人不要塞进同一个 pool 容器。
- 与 `dlut-water/IdP`（sluice）的关系待定，你之前接手了用户体系这条线，可以一并说下打算。

**4. 迁移顺序原则**

- 先只读、低风险、共享的能力 → 再写能力和自建服务 → 最后处理敏感的个人凭据（邮箱、OneDrive、钉钉个人 token、语音）。
- 新功能不再投到旧四容器。

## 连接器这块：重点参考 OpenMausBot 的做法

我调研了一个社区参考：**[OpenMausBot](https://github.com/milind-soni/OpenMausBot)**（`milind-soni/OpenMausBot`，前身 OpenGrokBot，约 3.2 万 star，Apache-2.0，自称「开源版 Grok Bot」）。它的连接器设计我觉得是我们做社区版最值得直接借鉴的东西，整理如下（细节来自它的 [README](https://raw.githubusercontent.com/milind-soni/OpenMausBot/main/README.md)、[docs/composio.md](https://raw.githubusercontent.com/milind-soni/OpenMausBot/main/docs/composio.md) 和 [docs/custom-mcp-servers.md](https://raw.githubusercontent.com/milind-soni/OpenMausBot/main/docs/custom-mcp-servers.md)）：

**1. 连接来源不止一种，但共用一套连接目录 + 授权**

| 来源 | 做法 | 例子 |
|---|---|---|
| 第三方托管连接器 | 一个 Composio key + 一个可复用 Session；**provider token 和 OAuth 生命周期由 Composio 持有**，OpenMausBot 只存 Session/user 标识 | Gmail、Slack、GitHub、Notion、Linear… 几百个 app |
| 自定义 MCP server | 贴 URL（Streamable HTTP / SSE）或 stdio 命令直接接入；自带 OAuth（PKCE）或 header/env 凭据 | 用户自己信任的 MCP 服务 |
| 官方托管 MCP 卡片 | 一个 app 一张卡片，直连官方托管 MCP 端点，浏览器登录或贴 key，不经过 Composio | Whop、Agentcard、AgentMail、Vapi、Telnyx… |

其中 **Composio** 是一个第三方 SaaS「给 AI agent 用的应用连接平台」：把上千个 SaaS 的 API 打包成带 schema 的 tool，替 agent 托管 OAuth / token 刷新 / 按 `userID` 隔离的多个账号，自身也能以 MCP 形式暴露（Composio Connect）；商业服务按调用 / 事件计费。

**2. 连接器层只做连接生命周期，不管业务**

- 归一化清单 API：`GET /api/connectors/connected` 返回 `services.<app>.{connected, pending, status, accounts:[{id, alias, status}]}`，**只暴露账号 id / 别名 / 状态，永不返回 key / token**。
- 多账号：一个 app 可以连多个带 label 的账号，多账号时强制显式选择，新授权不会悄悄覆盖旧账号。
- 凭据：托管模式下本地不存 provider token；自定义 MCP 的 header/env 写一次之后只读；OAuth token 放加密文件 / 0600 文件，不进 `config.json`、不进 API 响应、不进备份；token 只放 header 不放 URL、不进 argv。

**3. 「连上了什么」和「谁能用」是两层（多用户的关键）**

- 连接器负责「连了哪些账号」，另一层按 **agent / bot** 授权：
  - 每个 bot 可限定到特定 app、特定账号；
  - 每个 app 的 tool 授权三档：**All tools / 精确工具列表 / No tools**（在真实工具名上执行，包括批量 meta-tool；模型看到的工具列表也按授权过滤）；
  - 读写级别 + 「发送前是否询问」审批卡；发信 / 写文件 / 删除这类操作单独管。
- 自定义 MCP server 同样按 bot 选「全部启用的 server」或子集。
- **团队 / 多用户**：同一把 Composio key 下每个成员是独立 Composio user，各连各的账号，成员离开移除其连接；admin 加的 server 可全员用或选 Only for me；组织可维护允许的 MCP 白名单；共享包永远不带凭据、导入后连接默认关闭。

**4. 工具多了怎么呈现**

- 超过约 40 个工具或 ~10 万字符描述的大 server，对 API 模型暴露成 3 个元工具：`mcp_search_tools` / `mcp_describe_tool` / `mcp_call_tool`，而不是每轮塞几百个工具（API 模型每轮上限 128 个工具）。
- 每个工具按它自己的 schema 校验参数（名字、类型），错误直接回给模型。

**5. 事件驱动**

- app events（新邮件、Slack 消息…）经连接器 broker 触发并排队，OpenMausBot 长轮询后转成 routine；定时 routine 与 webhook 走同一套 queue / executor。

**对我们意味着什么（建议写进计划）**：

- 值得自研的不是那 500 个 adapter，而是**薄薄三层**：统一连接目录 / 凭据托管 / per-profile（per-user）授权；这些已经足够撑起多用户。
- 连接后端可以多种并存：我们已有的 MCP 服务（aisecretary、paper-queue、repo-scanner、zotero、语雀…）天然属于「自定义 / 自建 MCP」这一类；对外通用 SaaS 可考虑接一个 Composio 类聚合平台，**内部敏感数据（语雀、论文、事务、邮箱、OneDrive）继续走自建服务、不经过第三方聚合**。
- 要请义猛一起定的问题：要不要直接引入 Composio 这类 SaaS，还是自己做一个 connector provider 抽象（Composio 只是其中一个后端）；per-profile 的 tool 授权怎么落到 Hermes 的 MCP 注册；多用户身份怎么和 sluice / IdP 对接；是否要 app events。
- **先调研、再定方案、最后拍板**：上面这些只是我初步看到的参考，不急着现在就选型。请你再对相关技术多做调研——了解别人是怎么做的（OpenMausBot 的连接器、Composio、OpenConnector、MCP 生态、OAuth 代理 / 连接器网关、其他开源社区版方案等），比较各方案的架构、凭据托管、多用户授权、部署方式和成本；然后结合我们 myopenclaw 的现状把**我们自己的技术方案先写清楚**，方案明确之后再一起拍板。

## 请义猛回复（issue 评论或 docs PR 均可）

1. **现状盘点**：社区版 / 池化已经做到哪一步？哪些已合并、哪些真机验证过、哪些只是设计 / 未验证 / 未开始；下一步卡在什么地方。
2. **社区版目标形态**：面向谁（团队内部 / 外部用户）、账号与部署形态、与现在私人栈的边界；哪些是社区版要带的、哪些是私人定制要剥离的。
3. **分阶段迁移计划草案**：对你上面三步的细化 / 修正——阶段划分、里程碑、每阶段验收标准、时间估计、依赖、风险和回滚方案。
4. **能力迁移清单与顺序**：四个私人 agent 的能力逐项归类，每项给建议的目标形态和先后顺序（已有独立服务 / MCP 的、需要做成连接器 / 独立服务的、应留在 profile 层的）。
5. **连接器技术调研**：请重点多做相关技术调研——了解别人是怎么做的（OpenMausBot、Composio、OpenConnector、MCP 生态、OAuth 代理 / 连接器网关等），比较各方案的架构、凭据托管、多用户授权、部署和成本；结合我们现状把技术方案讲清楚，**我们自己明确技术方案之后再拍板**。
6. **多用户与身份**：连接器的身份、授权、凭据托管、数据隔离怎么做；与 `dlut-water/IdP`（sluice）的关系；单用户遗留怎么收口。
7. **过渡策略**：能力迁完之前四个私人 profile 怎么保持可用（目前是临时打的 multiplex 补丁），社区版计划和过渡期如何兼容。
8. **需要一起讨论决定**：范围 / 优先级 / 时间 / 可接受的风险（比如能否接受过渡期容器级隔离的临时牺牲）。

## 不在本 issue 范围

- 四个私人容器由我这边单独处理，不阻塞本计划。

## 参考

- PR #107 feat: 助手服务池化（一用户一容器 / profile 为单位）
- PR #110、#114（池容器修复、旧布局迁移）
- `docs/member-check.md`；现有 MCP 服务目录
- 连接器设计参考：OpenMausBot（`milind-soni/OpenMausBot`）—— [docs/composio.md](https://raw.githubusercontent.com/milind-soni/OpenMausBot/main/docs/composio.md)、[docs/custom-mcp-servers.md](https://raw.githubusercontent.com/milind-soni/OpenMausBot/main/docs/custom-mcp-servers.md)
- 事务 `1ca7d89a`「张义猛 Agent 线：myopenclaw 做社区版」
