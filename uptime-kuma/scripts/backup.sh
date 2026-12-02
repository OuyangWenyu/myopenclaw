#!/usr/bin/env bash
# =============================================================
# uptime-kuma/scripts/backup.sh — 热备 Uptime Kuma 的 kuma.db
# 由 scripts/backup-all-docker.sh 调用，也可单独运行
# 用法: ./uptime-kuma/scripts/backup.sh [TIMESTAMP]
# 环境变量:
#   BACKUP_ROOT                  备份目标根目录（必须）
#   UPTIME_KUMA_DATA             源目录（默认 ~/.uptime-kuma；容器内 /uptime-kuma）
#   UPTIME_KUMA_BACKUP_KEEP_DAYS Kuma 快照保留天数（默认 7；Kuma 库约 120MB/天）
# =============================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TIMESTAMP="${1:-$(date +%Y-%m-%d_%H%M%S)}"
UPTIME_KUMA_DATA="${UPTIME_KUMA_DATA:-${HOME}/.uptime-kuma}"
BACKUP_KEEP_DAYS="${UPTIME_KUMA_BACKUP_KEEP_DAYS:-7}"

for _prune_lib in "${SCRIPT_DIR}/lib/backup-prune.sh" \
                  "${SCRIPT_DIR}/../lib/backup-prune.sh" \
                  "${SCRIPT_DIR}/../../scripts/lib/backup-prune.sh"; do
  if [[ -f "${_prune_lib}" ]]; then
    # shellcheck source=../../scripts/lib/backup-prune.sh
    . "${_prune_lib}"
    break
  fi
done
if ! declare -f prune_old_snapshot >/dev/null; then
  echo "❌ 找不到 scripts/lib/backup-prune.sh，无法安全清理旧快照" >&2
  exit 1
fi
PRUNE_FAILED=0

if [[ -z "${BACKUP_ROOT:-}" ]]; then
  echo "❌ BACKUP_ROOT 未设置，请通过 scripts/backup-all-docker.sh 调用，或手动 export BACKUP_ROOT=/path/to/backup"
  exit 1
fi

if ! command -v sqlite3 &>/dev/null; then
  echo "❌ sqlite3 未安装，无法安全热备 kuma.db（不 cp 兜底）" >&2
  exit 1
fi

SRC="${UPTIME_KUMA_DATA}/kuma.db"
if [[ ! -f "${SRC}" ]]; then
  echo "   ⚠️  ${SRC} 不存在，跳过 Uptime Kuma 备份"
  exit 0
fi

# 跨容器并发读同一个 WAL 库会拿到不一致的 b-tree（2026-12-02 实测：主机
# integrity_check=ok，backup-cron 里 .backup 出的副本 quick_check 报 page 错误）。
# 备份期间让 Kuma 停机，保证只有一个写者；失败/成功都由 trap 拉起。
START_KUMA=0
if [[ "${UPTIME_KUMA_STOP_CONTAINER:-0}" == "1" ]]; then
  if ! command -v docker >/dev/null 2>&1; then
    echo "❌ UPTIME_KUMA_STOP_CONTAINER=1 但 docker CLI 不可用" >&2
    exit 1
  fi
  if [[ "$(docker inspect -f '{{.State.Running}}' uptime-kuma 2>/dev/null || true)" == "true" ]]; then
    echo "   ⏸  停止 uptime-kuma（跨容器读 WAL 会得到不一致快照）..."
    if ! docker stop uptime-kuma >/dev/null 2>&1; then
      echo "❌ 无法停止 uptime-kuma" >&2
      exit 1
    fi
    START_KUMA=1
    trap 'if [[ "${START_KUMA}" == "1" ]]; then docker start uptime-kuma >/dev/null 2>&1 || true; fi' EXIT
  fi
fi

DEST="${BACKUP_ROOT}/uptime-kuma/${TIMESTAMP}"
LATEST="${BACKUP_ROOT}/uptime-kuma/latest"
mkdir -p "${DEST}"

echo "   📂 备份目标: ${DEST}"

# 先写本地临时文件：SQLite 直接写云盘/virtiofs 目录更容易受文件共享层影响。
# .backup 会先建目标再读源，失败时不能把 0 字节假库留在快照里。
TMP="${TMPDIR:-/tmp}/kuma.db.tmp.$$"
if ! sqlite3 -cmd ".timeout 5000" "${SRC}" ".backup '${TMP}'"; then
  echo "   ❌ sqlite3 .backup 失败: ${SRC}" >&2
  rm -f "${TMP}"
  exit 1
fi
mv -f "${TMP}" "${DEST}/kuma.db"

CHECK="$(sqlite3 -cmd ".timeout 5000" "${DEST}/kuma.db" "PRAGMA quick_check;" 2>&1 || true)"
if [[ "${CHECK}" != "ok" ]]; then
  echo "   ❌ 快照完整性检查失败，删除本次快照: ${CHECK}" >&2
  rm -f "${DEST}/kuma.db"
  exit 1
fi
echo "   ✅ 快照完成: ${DEST}/kuma.db"

if [[ "${START_KUMA}" == "1" ]]; then
  if docker start uptime-kuma >/dev/null 2>&1; then
    echo "   ▶  uptime-kuma 已重新启动"
    START_KUMA=0
  else
    echo "   ⚠️  uptime-kuma 启动失败（退出时会再试一次）" >&2
  fi
fi

sync_latest_retry "${DEST}" "${LATEST}"

if [[ "${BACKUP_SKIP_PRUNE:-0}" == "1" ]]; then
  echo "   ⏭  跳过 Uptime Kuma 旧快照清理（初始备份不执行保留策略）"
else
  _cut=$(( $(date +%s) - BACKUP_KEEP_DAYS * 86400 ))
  CUTOFF="$(date -d "@${_cut}" +%Y-%m-%d 2>/dev/null || true)"
  if [[ -z "${CUTOFF}" ]]; then
    CUTOFF="$(date -r "${_cut}" +%Y-%m-%d 2>/dev/null || true)"
  fi
  if [[ -z "${CUTOFF}" ]]; then
    echo "   ⚠️  无法计算保留截止日期，跳过 Uptime Kuma 旧快照清理" >&2
  else
    for d in "${BACKUP_ROOT}/uptime-kuma"/*/; do
      [[ -d "${d}" ]] || continue
      name="$(basename "${d}")"
      case "${name}" in
        latest | "${TIMESTAMP}") continue ;;
        [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]_*) ;;
        *) continue ;;
      esac
      if [[ "${name%%_*}" < "${CUTOFF}" ]]; then
        echo "   🗑  删除旧快照: ${d%/}"
        prune_old_snapshot "${d}" || PRUNE_FAILED=1
      fi
    done
  fi
  if [[ "${PRUNE_FAILED}" -eq 1 ]]; then
    echo "   ⚠️  有旧快照未能删除：本次新快照与 latest/ 均完整，仅保留策略未生效" >&2
    exit 1
  fi
fi