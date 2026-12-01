# 听记 → 事务库（minutes-to-transactions）

钉钉/千问 AI 听记整理完成后，自动把会上交代的行动项抽取成 aisecretary 事务。挂在现有 10 分钟听记轮询的 `--commit` 之后，不新增调度。

## 链路

```
Hermes cron「钉钉听记自动整理」(*/10 0-14 * * * UTC)
  └─ qwennote_cycle.py（cron --script）
       ├─ 扫描：原样运行 qwennote_autoscan.py，透传 stdout/stderr
       ├─ 每轮 drain 事务入库失败队列（stderr）
       └─ 模型整理 md 后：
            qwennote_cycle.py --commit <uuid> --md "<md路径>"
              ├─ qwennote_autoscan.py --commit（记账）
              └─ minutes_ingest_hook.py → aisecretary /api/minutes/ingest
                   └─ LLM 抽取 + 去重 + 写事务（按 uuid 幂等）
```

职责：
- **myopenclaw**：`scripts/qwennote_cycle.py`（wrapper/重试）、`scripts/minutes_ingest_hook.py`（md 解析 + HTTP）。
- **aisecretary**：`server/app/minutes/`（契约、LLM 抽取、去重、入库、幂等表 `minutes_ingest`）。

## Live cron 需要改两处（一次性）

job id：`9fc439218c5b`（钉钉听记自动整理）。

1. `--script` 从 `qwennote_autoscan.py` 改为 `qwennote_cycle.py`；
2. prompt 第 2.d 行的 commit 命令改为：

```text
python3 /opt/data/scripts/qwennote_cycle.py --commit <该条 uuid> --md "<该条 md 路径>" 标记已处理并同步事务库。
```

并在第 3 段末尾补：

```text
若 commit 输出里 ingested.created / ingested.updated 非空，在最终回复末尾加一行「已入事务库：新增 N / 更新 M」。
若 ingested.errors > 0，也加一行「事务入库失败 N 条」。
```

命令（在运行中的容器内执行）：

```bash
docker exec -T hermes /opt/hermes/.venv/bin/hermes cron edit 9fc439218c5b \
  --script qwennote_cycle.py
# prompt 用完整文本（从现有 prompt 做上述两处替换）：
docker exec -T hermes /opt/hermes/.venv/bin/hermes cron edit 9fc439218c5b \
  --prompt "$(cat /tmp/qwennote_prompt.txt)"
```

守卫 `tests/test_minutes_ingest_wiring.py` 会读 `~/.hermes/cron/jobs.json` 检查这两处；漂移即红。

## 配置

| 变量 | 位置 | 默认 | 说明 |
|---|---|---|---|
| `MINUTES_INGEST_ENABLED` | 根 `.env` | `1` | 0/false/no 关闭 hook（commit 仍正常） |
| `MINUTES_INGEST_URL` | 根 `.env` | `http://aisecretary:8000` | aisecretary REST |
| `MINUTES_DEFAULT_OWNER` | 根 `.env` | 空 | 新事务默认负责人（compose 同时注入 aisecretary） |
| `MINUTES_LLM_MODEL` | 根 `.env` | `deepseek-flash` | 抽取模型 |
| `MINUTES_LLM_BASE_URL` | aisecretary | `https://api.deepseek.com` | LLM 端点 |
| `MINUTES_LLM_API_KEY` | aisecretary | `${DEEPSEEK_API_KEY}` | 密钥（compose 注入） |
| `MINUTES_LLM_TIMEOUT` | aisecretary | `90` | 单次 LLM 超时 |
| `MINUTES_SUMMARY_MAX_CHARS` | aisecretary | `8000` | 摘要截断上限 |
| `MINUTES_DIGEST_MAX_CHARS` | aisecretary | `16000` | 「自动整理」截断上限 |
| `MINUTES_MAX_ITEMS` | aisecretary | `50` | 单场最多抽取/返回条数 |
| `MINUTES_LLM_MAX_OPEN_TRANSACTIONS` | aisecretary | `300` | 去重上下文上限 |
| `MINUTES_CLAIM_STALE_SECONDS` | aisecretary | `600` | `in_progress` claim 过期时间 |

`scripts/start.sh` 每次启动会把 `qwennote_cycle.py` 与 `minutes_ingest_hook.py` 覆盖安装到 `~/.hermes/scripts/`（cron `--script` 只认该目录）。

## 手动运行

```bash
# 单场 dry-run（只打印将发送的材料）
docker exec -T hermes /opt/hermes/.venv/bin/python3 /opt/data/scripts/minutes_ingest_hook.py \
  --uuid <uuid> --md "/opt/data/会议纪要/<file>.md" --dry-run

# 单场真跑
docker exec -T hermes /opt/hermes/.venv/bin/python3 /opt/data/scripts/minutes_ingest_hook.py \
  --uuid <uuid> --md "/opt/data/会议纪要/<file>.md"

# 查看重试队列
docker exec -T hermes sh -lc 'cat /opt/data/state/minutes_ingest_retry.json'
```

## 行为约定

- **幂等/并发**：处理前先写 `minutes_ingest` 的 `in_progress` claim；`ok` 粘性（非 `--force` 重跑失败不会覆盖回 error；`--force` 会显式重跑）；抽取失败会把 claim 释放为 `error`，重试立即可用；`in_progress` 超过 `MINUTES_CLAIM_STALE_SECONDS` 可被重新抢占。已成功场次再次触发返回 `skipped`（`reason=already_ok`），`--force` 可强制重跑；另一轮正在处理时返回 `skipped`（`reason=in_progress`），hook 退出 1 保留重试队列。
- **去重/更新**：LLM 同时看当前未完成事务；同一件事输出 `action=update` + `update_id`，并必须把目标事务标题**逐字复制**到 `update_title`。只有 confidence ≥ 0.7、id 合法、且 `update_title` 归一化后与库内标题相等才更新原事务；否则降级新建并在备注写 `【待确认重复】<id>`。`item.title` 可以是转述。
- **状态更新**：会议明确表达「开始/推进/等待反馈/完成」时可更新 `status`；仅允许向前（`new→in_progress→waiting_feedback→done`，额外允许 `waiting_feedback→in_progress`），`done` 要求 confidence ≥ 0.8；`status_evidence` 必须逐字出现在会议摘要/整理稿中，否则状态不变并在备注写 `【状态未变】`。变更留 `【状态】<old> → <new>（<evidence>）`。create 永远 `new`。
- **owner**：新建事务一律用 `MINUTES_DEFAULT_OWNER`；LLM 返回的 owner 不被采用（执行人写进 notes/next_action）。
- **来源**：新事务备注带 `【来源】会议标题 · YYYY-MM-DD · 分享链接`；更新追加 `【会议更新】...`；标题中的换行会被压成空格。
- **输入边界**：摘要 8k / 整理稿 16k / 单场最多 50 条 / 去重上下文 300 条，防止超长注入与费用放大。
- **网络边界**：aisecretary 的宿主端口只绑 `127.0.0.1:8000`；容器之间仍走 `aisecretary:8000`，不对局域网暴露无认证的付费 LLM 入口。
- **失败不阻塞听记**：hook 失败时 commit 仍成功，条目进 `~/.hermes/state/minutes_ingest_retry.json`，下一轮 10 分钟轮询 drain（每轮最多 5 条，单条最多 288 次后丢弃）。
- **相对日期**：由 LLM 按会议日期解析为绝对日期；解析不了则留空，备注保留原话。
- **不做**：全文转写入库、自动推断 project、自动把 owner 分配给同事、历史回填。

## 排障

| 现象 | 检查 |
|---|---|
| 飞书消息没有「已入事务库」行 | commit 输出是否含 `ingested`；`MINUTES_INGEST_ENABLED` 是否为 0 |
| aisecretary 返回 401/500 | `curl localhost:8000/health`；容器日志 `docker logs aisecretary` |
| LLM 抽取失败 | `DEEPSEEK_API_KEY` 是否注入 aisecretary；模型 id 是否有效 |
| 事务重复 | 查 `minutes_ingest` 该 uuid 状态；确认 `ingest` 是否走了 `skipped` |
| 重试队列不消化 | wrapper 是否随 cron 运行（`cron list` 的 script 字段） |

## 回滚

1. cron：`hermes cron edit 9fc439218c5b --script qwennote_autoscan.py`，并恢复 prompt 的 commit 命令；
2. 关闭 hook：根 `.env` 设 `MINUTES_INGEST_ENABLED=0`；
3. aisecretary 镜像回滚到 `pre-minutes` 标签；
4. 误建事务按 id 删除（先与用户确认）。