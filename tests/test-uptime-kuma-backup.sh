#!/usr/bin/env bash
# Test: Uptime Kuma 数据库热备与接线
#
# 背景：kuma.db 是 WAL 库，2026-11-08 / 2026-12-02 两次损坏；此前备份管线
# 完全不覆盖 ~/.uptime-kuma。此测试钉住：
#   1. 热备脚本能从活库生成可打开的快照（sqlite3 .backup + quick_check）
#   2. 坏源文件必须 fail loud，不能在快照里留下 0 字节/假库
#   3. backup-all / compose / restore / setup 的接线不漂移
#
# 用法: bash tests/test-uptime-kuma-backup.sh
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BACKUP_SH="${REPO_ROOT}/uptime-kuma/scripts/backup.sh"
COMPOSE="${REPO_ROOT}/docker-compose.yml"
BACKUP_ALL="${REPO_ROOT}/scripts/backup-all-docker.sh"
RESTORE="${REPO_ROOT}/scripts/restore.sh"
SETUP="${REPO_ROOT}/scripts/setup-uptime-kuma.sh"

PASS=0
FAIL=0

check() {
    local desc="$1"
    if eval "$2"; then
        echo "  ✓ $desc"
        PASS=$((PASS + 1))
    else
        echo "  ✗ FAIL: $desc"
        FAIL=$((FAIL + 1))
    fi
}

echo "=== Test: Uptime Kuma 数据库热备 ==="
echo

# ── 静态接线 ────────────────────────────────────────────────
echo "── 接线 ──"
check "热备脚本存在" "[[ -f '${BACKUP_SH}' ]]"
check "compose 挂载 kuma 数据 rw" "grep -Fq '.uptime-kuma:/uptime-kuma:rw' '${COMPOSE}'"
check "compose 挂载热备脚本 ro" "grep -q './uptime-kuma/scripts:/uptime-kuma-scripts:ro' '${COMPOSE}'"
check "compose 给 uptime-kuma 留停机时间" "grep -q 'stop_grace_period: 30s' '${COMPOSE}'"
check "backup-all-docker 调用 kuma 热备" "grep -q 'run_step \"uptime-kuma\"' '${BACKUP_ALL}'"
check "backup-all 备份时停/起 Kuma" "grep -q 'UPTIME_KUMA_STOP_CONTAINER=1' '${BACKUP_ALL}'"
check "热备脚本支持停 Kuma" "grep -q 'UPTIME_KUMA_STOP_CONTAINER' '${BACKUP_SH}'"
check "compose 给 backup-cron 挂 docker.sock" "grep -q '/var/run/docker.sock:/var/run/docker.sock:ro' '${COMPOSE}'"
check "restore 支持 uptime-kuma" "grep -q 'uptime-kuma' '${RESTORE}'"
check "setup 写库前有 quick_check" "grep -q 'PRAGMA quick_check' '${SETUP}'"

if [[ ! -f "${BACKUP_SH}" ]]; then
    echo
    echo "=== FAIL: 热备脚本不存在，跳过功能测试 ==="
    exit 1
fi

# ── 功能：正常库 → 快照可打开且数据保留 ─────────────────────
echo
echo "── 功能: 正常库 ──"
TMP="$(mktemp -d)"
trap 'rm -rf "${TMP}"' EXIT
mkdir -p "${TMP}/src"

sqlite3 "${TMP}/src/kuma.db" "CREATE TABLE t(x); INSERT INTO t VALUES (42);"

BACKUP_ROOT="${TMP}/backup" UPTIME_KUMA_DATA="${TMP}/src" \
    bash "${BACKUP_SH}" test-2026-01-01_000000 >"${TMP}/backup.log" 2>&1
RC=$?
check "热备退出码 0" "[[ ${RC} -eq 0 ]]"

SNAP="${TMP}/backup/uptime-kuma/test-2026-01-01_000000/kuma.db"
check "快照文件存在" "[[ -f '${SNAP}' ]]"
check "快照 quick_check = ok" "[[ \"\$(sqlite3 '${SNAP}' 'PRAGMA quick_check;' 2>/dev/null)\" == 'ok' ]]"
check "快照数据保留" "[[ \"\$(sqlite3 '${SNAP}' 'SELECT x FROM t;' 2>/dev/null)\" == '42' ]]"
check "latest/ 已更新" "[[ -f '${TMP}/backup/uptime-kuma/latest/kuma.db' ]]"

# ── 功能：备份时停/起 Kuma（用 fake docker 记录调用）──────────
echo
echo "── 功能: 备份时停/起 Kuma ──"
FAKEBIN="${TMP}/bin"
mkdir -p "${FAKEBIN}"
cat > "${FAKEBIN}/docker" <<'FAKE_EOF'
#!/usr/bin/env bash
echo "$*" >> "${FAKE_DOCKER_LOG}"
if [[ "$1" == "inspect" ]]; then
    echo "true"
fi
exit 0
FAKE_EOF
chmod +x "${FAKEBIN}/docker"
rm -f "${TMP}/src/kuma.db"
sqlite3 "${TMP}/src/kuma.db" "CREATE TABLE t(x); INSERT INTO t VALUES (9);"

PATH="${FAKEBIN}:${PATH}" FAKE_DOCKER_LOG="${TMP}/docker.log" \
    UPTIME_KUMA_STOP_CONTAINER=1 BACKUP_ROOT="${TMP}/backup" UPTIME_KUMA_DATA="${TMP}/src" \
    bash "${BACKUP_SH}" test-2026-01-04_000000 >/dev/null 2>&1
check "备份前 stop uptime-kuma" "grep -q 'stop uptime-kuma' '${TMP}/docker.log'"
check "备份后 start uptime-kuma" "grep -q 'start uptime-kuma' '${TMP}/docker.log'"
check "停/起模式快照有效" "[[ \"\$(sqlite3 '${TMP}/backup/uptime-kuma/test-2026-01-04_000000/kuma.db' 'PRAGMA quick_check;' 2>/dev/null)\" == 'ok' ]]"

# ── 功能：坏库必须 fail loud，且不留假快照 ──────────────────
echo
echo "── 功能: 坏库 fail loud ──"
echo "not a database" > "${TMP}/src/kuma.db"
if BACKUP_ROOT="${TMP}/backup" UPTIME_KUMA_DATA="${TMP}/src" \
    bash "${BACKUP_SH}" test-2026-01-02_000000 >/dev/null 2>&1; then
    RC=0
else
    RC=$?
fi
check "坏库返回非 0" "[[ ${RC} -ne 0 ]]"
check "坏库不产生 kuma.db 快照" "[[ ! -f '${TMP}/backup/uptime-kuma/test-2026-01-02_000000/kuma.db' ]]"

# ── 功能：过期快照按目录名清理 ──────────────────────────────
echo
echo "── 功能: 保留策略 ──"
mkdir -p "${TMP}/backup/uptime-kuma/2020-01-01_000000"
touch "${TMP}/backup/uptime-kuma/2020-01-01_000000/kuma.db"
rm -f "${TMP}/src/kuma.db"
sqlite3 "${TMP}/src/kuma.db" "CREATE TABLE t(x); INSERT INTO t VALUES (7);"
UPTIME_KUMA_BACKUP_KEEP_DAYS=7 BACKUP_ROOT="${TMP}/backup" UPTIME_KUMA_DATA="${TMP}/src" \
    bash "${BACKUP_SH}" test-2026-01-03_000000 >/dev/null 2>&1
check "过期快照已清理" "[[ ! -d '${TMP}/backup/uptime-kuma/2020-01-01_000000' ]]"
check "新快照仍在" "[[ -f '${TMP}/backup/uptime-kuma/test-2026-01-03_000000/kuma.db' ]]"

echo
echo "结果: ${PASS} 通过, ${FAIL} 失败"
if [[ ${FAIL} -gt 0 ]]; then
    exit 1
fi
echo "✅ 全部通过"