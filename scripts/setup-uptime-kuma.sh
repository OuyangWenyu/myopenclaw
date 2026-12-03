#!/usr/bin/env bash
# =============================================================
# scripts/setup-uptime-kuma.sh
# 幂等注册所有监控项到 Uptime Kuma（直接操作 SQLite）。
#
# 用法:
#   ./scripts/setup-uptime-kuma.sh             # 交互式（首次引导创建账号）
#   ./scripts/setup-uptime-kuma.sh --quiet     # 静默模式（start.sh 调用）
# =============================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
KUMA_DB="${KUMA_DB_PATH:-${HOME}/.uptime-kuma/kuma.db}"
QUIET="${1:-}"

log() {
    [[ "${QUIET}" == "--quiet" ]] && return
    echo "$@"
}

sql_escape() {
    # Escape single quotes for safe embedding in SQL string literals
    sed "s/'/''/g"
}

# ── 等待 Uptime Kuma 就绪 ──────────────────────────────────────
log "⏳ 等待 Uptime Kuma 容器就绪..."

MAX_WAIT=60
WAITED=0
while [[ ${WAITED} -lt ${MAX_WAIT} ]]; do
    if docker compose ps uptime-kuma 2>/dev/null | grep -q 'healthy'; then
        log "   ✅ Uptime Kuma 已就绪"
        break
    fi
    sleep 2
    WAITED=$((WAITED + 2))
done

if [[ ${WAITED} -ge ${MAX_WAIT} ]]; then
    echo "❌ Uptime Kuma 未在 ${MAX_WAIT}s 内就绪，请检查容器状态" >&2
    exit 1
fi

# ── 等待 SQLite 数据库出现 ───────────────────────────────────
if [[ ! -f "${KUMA_DB}" ]]; then
    for _ in $(seq 1 15); do
        if [[ -f "${KUMA_DB}" ]]; then
            break
        fi
        sleep 2
    done
    if [[ ! -f "${KUMA_DB}" ]]; then
        echo "❌ Uptime Kuma 数据库未出现: ${KUMA_DB}" >&2
        echo "   请先在浏览器中访问 http://localhost:3001 完成初始化" >&2
        exit 1
    fi
fi

# ── 写库前完整性硬闸 ──────────────────────────────────────────
# 坏库上继续 INSERT/UPDATE 只会让恢复更难；先 quick_check，失败直接退出。
DB_CHECK="$(sqlite3 -cmd ".timeout 5000" "${KUMA_DB}" "PRAGMA quick_check;" 2>&1 || true)"
if [[ "${DB_CHECK}" != "ok" ]]; then
    echo "❌ Uptime Kuma 数据库完整性检查失败，拒绝写库：" >&2
    printf '%s\n' "${DB_CHECK}" | head -5 >&2
    echo "   恢复：scripts/restore.sh uptime-kuma latest（或按 docs/backup.md 处理）" >&2
    exit 1
fi
log "   🩺 数据库完整性检查: ok"

# ── 检查是否有管理员账号 ──────────────────────────────────────
USER_COUNT=$(sqlite3 "${KUMA_DB}" "SELECT COUNT(*) FROM user;" 2>/dev/null || echo "0")
if [[ "${USER_COUNT}" -eq 0 ]]; then
    echo "" >&2
    echo "⚠️  Uptime Kuma 还没有管理员账号" >&2
    echo "   请在浏览器中访问 http://localhost:3001 创建管理员账号" >&2
    echo "   创建完成后重新运行: ./scripts/setup-uptime-kuma.sh" >&2
    exit 1
fi
USER_ID=$(sqlite3 "${KUMA_DB}" "SELECT id FROM user ORDER BY id LIMIT 1;")

log "   👤 管理员用户 ID: ${USER_ID}"

# ── 写库前必须停掉 Kuma ────────────────────────────────────────
# sqlite3 CLI 与 Kuma 的 better-sqlite3 并发写同一个 WAL 库会损坏 b-tree：
# 2026-11-08 实测 monitor 表出现重复页引用（integrity_check 报
# "2nd reference to page"），Kuma 随后所有 monitor 查询都 SQLITE_CORRUPT。
# 所以顺序固定为：停 → 写 → 起；中途失败由 trap 兜底拉起。
log "   ⏸  停止 Uptime Kuma（避免并发写 SQLite）..."
docker compose stop uptime-kuma >/dev/null 2>&1 || true
trap 'docker compose start uptime-kuma >/dev/null 2>&1 || true' EXIT

# ── 确保 docker_host 条目存在 ─────────────────────────────────
DOCKER_HOST_EXISTS=$(sqlite3 "${KUMA_DB}" "SELECT COUNT(*) FROM docker_host WHERE docker_type='socket' AND docker_daemon='/var/run/docker.sock';")
if [[ "${DOCKER_HOST_EXISTS}" -eq 0 ]]; then
    # user_id 是 NOT NULL —— 漏了它这条 INSERT 在**干净库**上必然失败
    # （`NOT NULL constraint failed: docker_host.user_id`）。线上库因为早有一行
    # 才一直没暴露，新装机器会直接卡在这里。
    sqlite3 "${KUMA_DB}" "INSERT INTO docker_host (docker_type, docker_daemon, name, user_id) VALUES ('socket', '/var/run/docker.sock', 'Docker Socket', ${USER_ID});"
    log "   ✅ 已创建 docker_host 条目"
else
    log "   ✅ docker_host 条目已存在"
fi

DOCKER_HOST_ID=$(sqlite3 "${KUMA_DB}" "SELECT id FROM docker_host WHERE docker_type='socket' LIMIT 1;")

# ── 监控项定义 ────────────────────────────────────────────────
# 格式: "名称|类型|URL|容器名|状态码|auth_user|auth_pass"
# 类型: http, docker
# auth_user/auth_pass: 可选，仅 HTTP 监控需要 basic auth
declare -a MONITORS=(
    # ── HTTP 监控 ──────────────────────────────────────────
    "Hermes Dashboard|http|http://hermes-dashboard:9119||[\"200-299\",\"300-399\"]|admin|admin"
    "OpenClaw Gateway|http|http://openclaw-gateway:18789/healthz||[\"200-299\"]"
    "aisecretary|http|http://aisecretary:8000/health||[\"200-299\"]"
    "TDAI Memory|http|http://tdai-memory:8420/health||[\"200-299\"]"
    # Like yuque: probe /mcp without a token and accept only 401. 200 means the
    # Bearer middleware is not installed (fail-open), which must turn red.
    "Repo Scanner MCP|http|http://repo-scanner-mcp:8001/mcp||[\"401\"]"
    "FreshRSS|http|http://host.docker.internal:8081||[\"200-399\"]"
    # 仅自建模式（--profile embedded-yuque）存在该容器；外部接入（默认，#102）下这
    # 两个监控项应手动指向团队端点或停用。路径 /mcp（上游 383552a 起已移除 /sse）。
    # 不带 token 探 /mcp 得到 401 —— "活着 + key 已配置"的双重信号。只接受 401：
    # key 意外为空时上游是无认证直通（200），接受 2xx 会让这个 fail-open 状态
    # 永远显示绿 —— 恰好瞎掉最该报警的故障模式
    "Yuque MCP|http|http://yuque-mcp:18001/mcp||[\"401\"]"

    # ── Docker 容器监控 ────────────────────────────────────
    "Docker: hermes|docker||hermes|"
    "Docker: hermes-coder|docker||hermes-coder|"
    "Docker: hermes-finance|docker||hermes-finance|"
    "Docker: hermes-daoyuan|docker||hermes-daoyuan|"
    "Docker: hermes-dashboard|docker||hermes-dashboard|"
    "Docker: claude-code|docker||claude-code|"
    "Docker: openclaw-gateway|docker||openclaw-gateway|"
    "Docker: uptime-kuma|docker||uptime-kuma|"
    "Docker: backup-cron|docker||backup-cron|"
    "Docker: aisecretary|docker||aisecretary|"
    "Docker: tdai-memory|docker||tdai-memory|"
    "Docker: repo-scanner-mcp|docker||repo-scanner-mcp|"
    "Docker: issue-notifier|docker||issue-notifier|"
    "Docker: zotero-mcp|docker||zotero-mcp|"
    "Docker: yuque-mcp|docker||yuque-mcp|"
    "Docker: dailyinfo-freshrss|docker||dailyinfo-freshrss|"
    "Docker: dailyinfo-scheduler|docker||dailyinfo-scheduler|"
)

# 旧 myopenclaw 的 freshrss 容器（dailyinfo_freshrss）已迁到 dailyinfo 独立栈。
# Docker 监控不像 HTTP 那样按 URL 收敛，遗留条目会永远红着 —— 显式清掉。
LEGACY_DELETED=0
for legacy in "Docker: dailyinfo_freshrss"; do
    if [[ "$(sqlite3 "${KUMA_DB}" "SELECT COUNT(*) FROM monitor WHERE name='${legacy}';")" -gt 0 ]]; then
        sqlite3 "${KUMA_DB}" "DELETE FROM monitor WHERE name='${legacy}';"
        LEGACY_DELETED=$((LEGACY_DELETED + 1))
        log "   🗑  已删除遗留监控: ${legacy}"
    fi
done

# ── 幂等创建监控项 ────────────────────────────────────────────
ADDED=0
UPDATED=0
SKIPPED=0

for entry in "${MONITORS[@]}"; do
    IFS='|' read -r name mon_type url container status_codes auth_user auth_pass <<< "${entry}"

    # Escape fields for safe embedding into SQL string literals
    esc_name=$(sql_escape <<< "${name}")
    esc_url=$(sql_escape <<< "${url}")
    esc_container=$(sql_escape <<< "${container}")
    esc_auth_user=$(sql_escape <<< "${auth_user:-}")
    esc_auth_pass=$(sql_escape <<< "${auth_pass:-}")
    STATUS_JSON="${status_codes:-[\"200-299\"]}"

    EXISTS=$(sqlite3 "${KUMA_DB}" "SELECT COUNT(*) FROM monitor WHERE name='${esc_name}';")
    if [[ "${EXISTS}" -gt 0 ]]; then
        if [[ "${mon_type}" == "http" ]]; then
            # Converge existing HTTP monitors to the declarative definition.
            # Without this, changing a probe (e.g. /health 2xx -> /mcp 401)
            # silently leaves the old, blind monitor in place.
            CURRENT=$(sqlite3 "${KUMA_DB}" \
                "SELECT url || '|' || accepted_statuscodes_json FROM monitor WHERE name='${esc_name}';")
            DESIRED="${esc_url}|${STATUS_JSON}"
            if [[ "${CURRENT}" != "${DESIRED}" ]]; then
                sqlite3 "${KUMA_DB}" "
                    UPDATE monitor
                    SET url='${esc_url}', accepted_statuscodes_json='${STATUS_JSON}'
                    WHERE name='${esc_name}';
                "
                UPDATED=$((UPDATED + 1))
                log "   🔄 已更新: ${name} (${CURRENT} → ${DESIRED})"
                continue
            fi
        fi
        SKIPPED=$((SKIPPED + 1))
        continue
    fi

    if [[ "${mon_type}" == "docker" ]]; then
        sqlite3 "${KUMA_DB}" "
            INSERT INTO monitor (name, type, docker_host, docker_container, active, user_id, interval)
            VALUES ('${esc_name}', 'docker', ${DOCKER_HOST_ID}, '${esc_container}', 1, ${USER_ID}, 60);
        "
    else
        sqlite3 "${KUMA_DB}" "
            INSERT INTO monitor (name, type, url, active, user_id, interval, accepted_statuscodes_json, basic_auth_user, basic_auth_pass)
            VALUES ('${esc_name}', 'http', '${esc_url}', 1, ${USER_ID}, 60, '${STATUS_JSON}', '${esc_auth_user}', '${esc_auth_pass}');
        "
    fi
    ADDED=$((ADDED + 1))
    log "   ➕ 已注册: ${name}"
done

log ""
log "📊 注册结果: ${ADDED} 新增, ${UPDATED} 更新, ${LEGACY_DELETED} 删除, ${SKIPPED} 已存在（跳过）"

# ── 通知渠道检查 ──────────────────────────────────────────────
NOTIF_COUNT=$(sqlite3 "${KUMA_DB}" "SELECT COUNT(*) FROM notification WHERE active=1;" 2>/dev/null || echo "0")
if [[ "${NOTIF_COUNT}" -eq 0 ]]; then
    log ""
    log "🔔 尚未配置告警通知渠道。建议添加:"
    log "   1. 打开 http://localhost:3001/settings#notifications"
    log "   2. 点击「设置通知」→ 选择 webhook / Feishu / Discord 等"
    log "   3. 填入 webhook URL，并设为默认通知方式"
fi

# ── 写库结束后启动容器 ────────────────────────────────────────
log ""
log "🔄 启动 Uptime Kuma..."
docker compose start uptime-kuma >/dev/null 2>&1
trap - EXIT
log "✅ Uptime Kuma 配置完成"
