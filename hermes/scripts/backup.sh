#!/usr/bin/env bash
# =============================================================
# hermes/scripts/backup.sh — 快照备份 ~/.hermes 关键数据到云盘
# 由 scripts/backup-all.sh 调用，也可单独运行
# 用法: ./hermes/scripts/backup.sh [TIMESTAMP]
# 环境变量:
#   BACKUP_ROOT     备份目标根目录（必须，由 backup-all.sh 传入）
#   BACKUP_KEEP_DAYS  保留天数（默认 30）
# =============================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TIMESTAMP="${1:-$(date +%Y-%m-%d_%H%M%S)}"
HERMES_DATA="${HOME}/.hermes"
BACKUP_KEEP_DAYS="${BACKUP_KEEP_DAYS:-30}"

# 旧快照删除需要重试：云盘（virtiofs → Google Drive）批量 unlink 后会短暂
# 报 ENOTEMPTY，裸 rm -rf 在 set -e 下会把整轮备份判为失败（见 lib 注释）。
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
  echo "❌ BACKUP_ROOT 未设置，请通过 scripts/backup-all.sh 调用，或手动 export BACKUP_ROOT=/path/to/backup"
  exit 1
fi

DEST="${BACKUP_ROOT}/hermes/${TIMESTAMP}"
LATEST="${BACKUP_ROOT}/hermes/latest"

AGENTS_DATA="${HOME}/.hermes-agents"

if [[ ! -d "${HERMES_DATA}" ]]; then
  echo "   ⚠️  ~/.hermes 不存在，跳过个人 hermes 备份"
else

mkdir -p "${DEST}"

echo "   📂 备份目标: ${DEST}"

# ── 选择性 rsync（只备份重要数据）──────────────────────────────
# config.yaml 和 SOUL.md（配置和人格）
for f in config.yaml SOUL.md; do
  if [[ -f "${HERMES_DATA}/${f}" ]]; then
    rsync -a "${HERMES_DATA}/${f}" "${DEST}/"
  fi
done

# memories/（排除 .lock 文件）
if [[ -d "${HERMES_DATA}/memories" ]]; then
  rsync -a --exclude="*.lock" "${HERMES_DATA}/memories/" "${DEST}/memories/"
fi

# skills/（排除 .bundled_manifest，只保留用户安装的技能）
if [[ -d "${HERMES_DATA}/skills" ]]; then
  rsync -a --exclude=".bundled_manifest" "${HERMES_DATA}/skills/" "${DEST}/skills/"
fi

# hooks/, cron/, .contacts/ (cardamum vdir),
# .config/himalaya (mail accounts) and .config/ortie (Outlook OAuth tokens)
for dir in hooks cron .contacts .config/himalaya .config/ortie; do
  if [[ -d "${HERMES_DATA}/${dir}" ]]; then
    # rsync 3.x 只创建目标的最后一级目录，不会补出中间父目录：目标是
    # ${DEST}/.config/himalaya 时必须先建出 .config/，否则报
    # "mkdir ... No such file or directory" 并因 set -e 终止整个备份。
    # （macOS 的 openrsync 会替我们补父目录，所以本地跑不出这个问题。）
    mkdir -p "${DEST}/${dir}"
    # cron 下的活库交给下面的热备（executions.db 是 WAL、notepad.db 回滚模式）；
    # 这两个排除式对其它目录无匹配，无害。
    rsync -a --exclude="executions.db*" --exclude="notepad.db*" \
      "${HERMES_DATA}/${dir}/" "${DEST}/${dir}/"
  fi
done

# ── cron 下的活库：热备，不裸 rsync（理由见 scripts/backup-data.sh）────
# executions.db 是 WAL —— 读者要写 `-shm`，靠 compose 给 ~/.hermes/cron 的窄 rw
# 嵌套挂载；notepad.db 回滚模式，`-readonly` 打开即可。统一先写 .tmp、成功才 mv。
if ! command -v sqlite3 &>/dev/null; then
  echo "   ❌ sqlite3 未安装，无法安全备份 cron 活库（不 cp 兜底）" >&2
  exit 1
fi

hot_copy() {   # hot_copy <rw|readonly> <相对 HERMES_DATA 的路径>
  # ⚠️ 别写成一行自引用（local src="${HERMES_DATA}/${rel}"）—— set -u 下会
  # "rel: unbound variable"（声明与赋值不同步）。拆开写。
  local mode="$1" rel="$2" failed=0 src tmp
  src="${HERMES_DATA}/${rel}"
  tmp="${DEST}/${rel}.tmp"
  [[ -f "${src}" ]] || return 0
  mkdir -p "$(dirname "${tmp}")"
  rm -f "${tmp}"
  if [[ "${mode}" == "readonly" ]]; then
    sqlite3 -readonly -cmd ".timeout 5000" "${src}" ".backup '${tmp}'" || failed=1
  else
    sqlite3 -cmd ".timeout 5000" "${src}" ".backup '${tmp}'" || failed=1
  fi
  if [[ ${failed} -ne 0 ]]; then
    rm -f "${tmp}"
    echo "   ❌ SQLite 热备失败: ${rel}" >&2
    exit 1
  fi
  mv -f "${tmp}" "${DEST}/${rel}"
  echo "   ✅ SQLite 热备完成 (${rel})"
}

hot_copy rw "cron/executions.db"
hot_copy readonly "cron/notepad.db"

echo "   ✅ 快照完成: ${DEST}"

# ── 同步到 latest/（--delete 确保不残留旧文件）─────────────────
# 云盘删除滞后会让 rsync --delete 留下空目录（只告警、退出码 0），交给共享重试。
sync_latest_retry "${DEST}" "${LATEST}"
echo "   ✅ latest/ 已更新"

# ── 清理超过保留天数的旧快照 ────────────────────────────────────
# 按目录名里的时间戳判定，不按文件系统 mtime：`rsync -a` 的 -t 会把快照目录的
# mtime 覆盖成源目录的 mtime，源目录顶层长期不变时新快照会继承陈旧 mtime，
# 被 `find -mtime +KEEP_DAYS` 误判为过期而当场删掉自己。
# BACKUP_SKIP_PRUNE=1 时跳过保留策略：容器启动的初始备份不该有删除副作用
# （2026-09-13 一次 `up -d backup-cron` 触发的初始备份曾当场删掉 17 个快照）。
if [[ "${BACKUP_SKIP_PRUNE:-0}" == "1" ]]; then
  echo "   ⏭  跳过旧快照清理（初始备份不执行保留策略）"
else
  _cut=$(( $(date +%s) - BACKUP_KEEP_DAYS * 86400 ))
  CUTOFF="$(date -d "@${_cut}" +%Y-%m-%d 2>/dev/null || true)"     # GNU / busybox
  if [[ -z "${CUTOFF}" ]]; then
    CUTOFF="$(date -r "${_cut}" +%Y-%m-%d 2>/dev/null || true)"    # macOS / BSD
  fi
  if [[ -z "${CUTOFF}" ]]; then
    echo "   ⚠️  无法计算保留截止日期，跳过本次旧快照清理（不猜、不删）" >&2
  fi
fi

if [[ -n "${CUTOFF:-}" ]]; then
  for d in "${BACKUP_ROOT}/hermes"/*/; do
    [[ -d "${d}" ]] || continue
    name="$(basename "${d}")"
    case "${name}" in
      latest | "${TIMESTAMP}") continue ;;          # 永不删除本次快照
      [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]_*) ;;  # 形如 2026-09-13_020000
      *) continue ;;                                # 非快照目录，不碰
    esac
    if [[ "${name%%_*}" < "${CUTOFF}" ]]; then
      echo "   🗑  删除旧快照: ${d%/}"
      prune_old_snapshot "${d}" || PRUNE_FAILED=1
    fi
  done
fi

if [[ "${PRUNE_FAILED:-0}" -eq 1 ]]; then
  echo "   ⚠️  有旧快照未能删除：本次新快照与 latest/ 均完整，仅保留策略未生效" >&2
  exit 1
fi

echo "   备份完成 (hermes)"

fi

# Scanned Feishu agents live outside ~/.hermes. Their .env holds the app
# secret, so it is excluded from the snapshot. A missing personal home must
# not skip this copy: the early return above used to exit before any later work.
if [[ -d "${AGENTS_DATA}" ]]; then
  agents_dest="${BACKUP_ROOT}/hermes-agents/${TIMESTAMP}"
  agents_latest="${BACKUP_ROOT}/hermes-agents/latest"
  mkdir -p "${agents_dest}"
  echo "   📂 备份目标: ${agents_dest}"
  # Sockets are runtime artifacts (gateway.sock, gateway.loop-tick.*.sock). rsync -a
  # copies them as special files, and the destination is Google Drive via virtiofs,
  # where setting mtime on a socket fails with EINVAL => rsync exit 23 => the whole
  # hermes step is reported as failed even though every real file was copied
  # (2026-11-16 onward: 8 sockets under two scanned agents made the heartbeat red
  # every night). Excluding them keeps both the snapshot and the exit code clean.
  # 2026-12-21: kanban.db-shm/-wal 在 rsync 途中被 SQLite checkpoint 删除 → exit 24；
  # 2026-12-23: Chromium scratch 里的 SingletonSocket（无 .sock 后缀）在云盘上
  # utime 返回 EINVAL → exit 23。两者都是运行期瞬时文件，真实数据都已复制，
  # 不应让整个 hermes 步骤一直判失败。scratch 目录只是 Chromium 临时目录。
  rsync -a --exclude=".env" --exclude="secrets/" --exclude="*.sock" \
    --exclude="local/cache/scratch/" \
    --exclude="kanban.db-shm" --exclude="kanban.db-wal" \
    "${AGENTS_DATA}/" "${agents_dest}/"
  echo "   ✅ 快照完成: ${agents_dest}"
  sync_latest_retry "${agents_dest}" "${agents_latest}"
  echo "   ✅ latest/ 已更新 (hermes-agents)"
  # Same retention rule as the personal snapshot: directory name, not mtime.
  # The entrypoint also writes model keys under secrets/; those are excluded above.
  if [[ "${BACKUP_SKIP_PRUNE:-0}" == "1" ]]; then
    echo "   ⏭  跳过 hermes-agents 旧快照清理（初始备份不执行保留策略）"
  else
    agents_cutoff="${CUTOFF:-}"
    if [[ -z "${agents_cutoff}" ]]; then
      _cut=$(( $(date +%s) - BACKUP_KEEP_DAYS * 86400 ))
      agents_cutoff="$(date -d "@${_cut}" +%Y-%m-%d 2>/dev/null || true)"
      if [[ -z "${agents_cutoff}" ]]; then
        agents_cutoff="$(date -r "${_cut}" +%Y-%m-%d 2>/dev/null || true)"
      fi
    fi
    if [[ -z "${agents_cutoff}" ]]; then
      echo "   ⚠️  无法计算保留截止日期，跳过 hermes-agents 旧快照清理" >&2
    else
      for d in "${BACKUP_ROOT}/hermes-agents"/*/; do
        [[ -d "${d}" ]] || continue
        name="$(basename "${d}")"
        case "${name}" in
          latest | "${TIMESTAMP}") continue ;;
          [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]_*) ;;
          *) continue ;;
        esac
        if [[ "${name%%_*}" < "${agents_cutoff}" ]]; then
          echo "   🗑  删除旧快照: ${d%/}"
          prune_old_snapshot "${d}" || PRUNE_FAILED=1
        fi
      done
      if [[ "${PRUNE_FAILED:-0}" -eq 1 ]]; then
        echo "   ⚠️  有旧快照未能删除：本次新快照与 latest/ 均完整，仅保留策略未生效" >&2
        exit 1
      fi
    fi
  fi
fi
