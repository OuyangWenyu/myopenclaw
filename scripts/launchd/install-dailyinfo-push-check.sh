#!/usr/bin/env bash
# =============================================================
# scripts/launchd/install-dailyinfo-push-check.sh
# 安装 dailyinfo 三路推送自检（每天 7:45 AM，Discord 05:30–07:00 /
# 道元 07:30 / 网页 07:40 全部到期之后）
# =============================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

LAUNCH_DIR="${HOME}/Library/LaunchAgents"
LOGS_DIR="${REPO_ROOT}/logs"
TEMPLATE="${SCRIPT_DIR}/ai.myopenclaw.dailyinfo-push-check.plist.template"
PLIST_FILE="${LAUNCH_DIR}/ai.myopenclaw.dailyinfo-push-check.plist"
PLIST_PATH="/usr/local/bin:/opt/homebrew/bin:${HOME}/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

# 解释器由共享解析器选：排除 conda 路径（会被整体卸载）、要求 >= 3.10。
# 同 install-collect-agentops.sh：不能用 `which python3`。详见
# scripts/lib/resolve-python3.sh。
# shellcheck source=../lib/resolve-python3.sh
source "${REPO_ROOT}/scripts/lib/resolve-python3.sh"
if ! PYTHON3="$(resolve_python3)"; then
    exit 1
fi
echo "🐍 解释器: ${PYTHON3}"

# ── 前置检查 ────────────────────────────────────────────────
if [[ ! -f "${TEMPLATE}" ]]; then
    echo "❌ 模板文件不存在: ${TEMPLATE}" >&2
    exit 1
fi

DATA_ROOT="${DAILYINFO_DATA_ROOT:-${HOME}/.myagentdata/dailyinfo}"
if [[ ! -d "${DATA_ROOT}" ]]; then
    echo "❌ dailyinfo 数据根不存在: ${DATA_ROOT}" >&2
    exit 1
fi

# ── 创建目录 ────────────────────────────────────────────────
mkdir -p "${LAUNCH_DIR}" "${LOGS_DIR}"

# ── 安全转义路径 ────────────────────────────────────────────
sed_escape() {
    local s="$1"
    s="${s//\\/\\\\}"
    s="${s//\&/\\&}"
    s="${s//\//\\/}"
    printf '%s' "${s}"
}

MYOPENCLAW_DIR_ESC="$(sed_escape "${REPO_ROOT}")"
PATH_ESC="$(sed_escape "${PLIST_PATH}")"
PYTHON3_ESC="$(sed_escape "${PYTHON3}")"

# ── 卸载旧任务（如果存在）───────────────────────────────────
if [[ -f "${PLIST_FILE}" ]]; then
    launchctl unload -w "${PLIST_FILE}" >/dev/null 2>&1 || true
    echo "📎 已卸载旧任务"
fi

# ── 渲染模板 → LaunchAgents ─────────────────────────────────
sed \
    -e "s|__MYOPENCLAW_DIR__|${MYOPENCLAW_DIR_ESC}|g" \
    -e "s|__PATH__|${PATH_ESC}|g" \
    -e "s|__PYTHON3__|${PYTHON3_ESC}|g" \
    "${TEMPLATE}" > "${PLIST_FILE}"

chmod 644 "${PLIST_FILE}"

# ── 加载任务 ────────────────────────────────────────────────
launchctl load -w "${PLIST_FILE}"

echo ""
echo "✅ dailyinfo 推送自检定时任务已安装"
echo ""
echo "📋 调度:  每天 7:45 AM（Discord / 道元 / 网页三路都已到期）"
echo "📂 日志:  ${LOGS_DIR}/dailyinfo-push-check.log"
echo "📄 plist: ${PLIST_FILE}"
echo ""
echo "🔍 验证:"
echo "   launchctl list | grep dailyinfo-push-check"
echo "   tail -f ${LOGS_DIR}/dailyinfo-push-check.log"
echo ""
echo "🧪 手动触发:"
echo "   launchctl start ai.myopenclaw.dailyinfo-push-check"
echo ""
echo "ℹ️  状态:  ${LOGS_DIR}/dailyinfo-push-check.json"
