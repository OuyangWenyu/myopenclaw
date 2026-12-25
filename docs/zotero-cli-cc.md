# Zotero 文献系统

Zotero 文献能力由 [mylibrary](https://github.com/OuyangWenyu/mylibrary) 提供，本项目通过 `zotero-mcp` Docker 服务消费。

> 文件名 `zotero-cli-cc` 是历史遗留：旧的 zotero-cli-cc 方案已退役（镜像里既无 `zot` 二进制、也无 `zotero_cli_cc` 模块）。paper pipeline 与 `zotero-mcp` 的源码现已归 `~/code/mylibrary`（`hydrolitagent`），在镜像构建期安装。本文档描述的是**当前**系统。

## Zotero MCP 服务

| 属性 | 值 |
|------|-----|
| 服务名 | `zotero-mcp` |
| 端口 | 8002 |
| Transport | streamable HTTP（`POST /mcp`；`/sse` 返回 404） |
| 端点 | `http://zotero-mcp:8002/mcp` |
| 代码来源 | mylibrary（build-time rsync，本地优先 + git fallback） |

### 12 个 MCP Tools

**Web API**（api.zotero.org，需要 Zotero API key）：

| Tool | 用途 |
|------|------|
| `zotero_search` | 关键词搜索文献库 |
| `zotero_fulltext_search` | 全字段搜索（含 PDF 全文） |
| `zotero_search_by_tag` | 按标签搜索 |
| `zotero_get_item` | 获取单篇文献详情 |
| `zotero_get_recent` | 获取最近添加的文献 |
| `zotero_get_collection_items` | 获取合集下的文献 |
| `zotero_get_collections` | 列出所有合集 |
| `zotero_get_tags` | 列出所有标签 |
| `zotero_get_attachments` | 获取文献附件列表 |
| `zotero_get_annotations` | 获取 PDF 批注（高亮、备注） |

**Local API**（host.docker.internal:23119，需要 Zotero Desktop 运行）：

| Tool | 用途 |
|------|------|
| `zotero_get_fulltext` | 获取索引全文内容 |
| `zotero_get_file_info` | 获取附件文件元数据 |

### 前置条件

1. **Zotero Desktop** 需运行并开启本地 API：Preferences → Advanced → Allow other applications to communicate with Zotero
2. **Zotero Web API key**：在 [zotero.org/settings/keys](https://www.zotero.org/settings/keys) 创建，勾选 Allow library access

### 环境变量

```bash
# .env
ZOTERO_API_KEY=xxxxxxxx          # 注入 zotero-mcp / hermes / hermes-coder / hermes-finance；不注入 hermes-daoyuan
ZOTERO_LIBRARY_ID=1234567
ZOTERO_LIBRARY_TYPE=user
```

> 道元不需要单独的 API key —— 见下方「Agent 接入方式」。

## Agent 接入方式

| Agent | 聊天所在容器 | 写入凭据（`ZOTERO_API_KEY`） | 接入方式 |
|-------|------|:---------------------------:|----------|
| 爱码士 (coder) | `hermes` 根网关 | `hermes` 进程有；待命容器 `hermes-coder` 也有 | paper-to-zotero skill；`hermes -p coder mcp list` 当前只有 `server-monitoring` |
| 道元 (daoyuan) | `hermes` 根网关 | profile `.env` 与 `hermes-daoyuan` 都没有；`hermes` 容器进程有 | zotero-mcp |
| Hermes (default) | `hermes` 根网关 | 有 | zotero-mcp |
| finance | `hermes` 根网关 | `hermes` 进程有；待命容器 `hermes-finance` 也有 | 当前 finance MCP 列表为空 |

- **查询路径不区分 agent**：`zotero-mcp` 是共享服务，用它**自己容器里的** `ZOTERO_API_KEY` 访问文献库，且 12 个工具**全部是只读查询**——MCP 上不存在写操作。道元实测 `hermes -p daoyuan mcp test zotero` 连上同一个服务。
- **写入路径仍按产品分工**：论文注入只给爱码士。`daoyuan.yaml` 不挂 zotero 凭据包，所以 `hermes-daoyuan` 与道元 profile `.env` 都没有 `ZOTERO_API_KEY`。`DAOYUAN_ZOTERO_API_KEY` **没有接线**。
- **multiplex 后不能再靠「道元容器没注入 key」当硬隔离**：道元聊天跑在 `hermes` 里，而 `hermes` 服务注入了 zotero 凭据包，根网关进程环境里有 `ZOTERO_API_KEY`。`ZOTERO_API_KEY` 是 profile 作用域密钥，不是全局环境变量。multiplex 下，路由到非启动 profile 的回合若 `get_secret` 未命中，返回默认值，**不会**回落到进程 `os.environ`。同一 UID 下在 `hermes` 容器里开 shell 仍能看到这把进程钥匙。这与已接受的 D3 软隔离是同一类残留，不是容器钥匙缺失证明。
- **爱码士**独享论文注入管线（mylibrary 的 `run-paper-pipeline.sh` → rclone → paper-to-zotero）；原 paper-fetch skill 已停用（上游仓库 404，见 [#95](https://github.com/OuyangWenyu/myopenclaw/issues/95)）
- 道元当前 skill 列表包含 `zotero-literature-review`，查询走 zotero-mcp

## Paper Pipeline（仅爱码士）

完整工作流由 mylibrary 提供，爱码士通过 `run-paper-pipeline.sh` 执行：

1. 下载 PDF（由 mylibrary 流程负责；原 paper-fetch skill 已停用，见 [#95](https://github.com/OuyangWenyu/myopenclaw/issues/95)）
2. rclone 上传到 Google Drive
3. `paper-to-zotero.py` 创建 Zotero 条目（linked_file 附件）

```bash
# DOI 论文注入。聊天与管线都在 hermes 根网关容器里跑；hermes-coder 只 sleep infinity
docker compose exec hermes /opt/hermes/scripts/run-paper-pipeline.sh '<DOI>'
docker compose exec hermes /opt/hermes/scripts/run-paper-pipeline.sh --dry-run '<DOI>'
```

## 验证

```bash
# MCP 连接测试
docker compose exec hermes /opt/hermes/.venv/bin/hermes mcp test zotero
docker compose exec hermes /opt/hermes/.venv/bin/hermes -p daoyuan mcp test zotero

# 健康检查
docker compose exec zotero-mcp python3 -c "print('healthy')"
```

## 参考

- [mylibrary](https://github.com/OuyangWenyu/mylibrary) — Zotero 能力代码源
- [Zotero Web API](https://www.zotero.org/support/dev/web_api/v3/start)
- [pyzotero](https://github.com/urschrei/pyzotero)
