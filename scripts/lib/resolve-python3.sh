#!/usr/bin/env bash
# =============================================================
# scripts/lib/resolve-python3.sh
# 给 launchd 安装脚本挑一个「不会自己消失、且足够新」的 python3。
#
# 教训（2026-11-15 → 11-26）：install-collect-agentops.sh 当初用 `which python3`
# 取解释器，当时 PATH 里 anaconda 排第一，于是 `/opt/anaconda3/bin/python3` 被
# 烤进了 plist。同一天下午 anaconda 被整体卸载，任务从次日起每天 07:45 变成
# `exit 127`（日志里只有一行 `No such file or directory`），AgentOps 采集静默
# 停了 11 天。发现它的方式是早上那份报告里「inbox 十天没更新」——而不是任何一条
# 显式报错。所以这里不再信 `which python3`。
#
# 两个硬约束：
#   ① 排除 conda 系路径：它们是整体可卸的，装进 plist 就是一颗定时炸弹；
#   ② 必须 >= 3.10：collect_agentops.py / check_dailyinfo_push.py 用了
#      `dict | None` 这类注解，macOS 自带的 3.9 会直接 TypeError。
#
# 顺序：PATH 里的（先排除 conda）→ Homebrew → /usr/local → 系统自带。
# 用法：
#   source "${REPO_ROOT}/scripts/lib/resolve-python3.sh"
#   if ! PYTHON3="$(resolve_python3)"; then exit 1; fi
# =============================================================

_python_ok() {
    "$1" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, int(sys.argv[1])) else 1)' "${2:-10}" 2>/dev/null
}

_python_is_conda() {
    case "$1" in
        */anaconda3/*|*/miniconda3/*|*/miniforge3/*|*/micromamba/*) return 0 ;;
        *) return 1 ;;
    esac
}

resolve_python3() {
    local candidate minimum="${1:-10}"
    local -a candidates=()
    while IFS= read -r candidate; do
        candidates+=("$candidate")
    done < <(type -aP python3 2>/dev/null || true)
    for candidate in "${candidates[@]:-}" \
                     /opt/homebrew/bin/python3 \
                     /usr/local/bin/python3 \
                     /usr/bin/python3; do
        [[ -n "${candidate}" && -x "${candidate}" ]] || continue
        _python_is_conda "${candidate}" && continue
        _python_ok "${candidate}" "$minimum" || continue
        printf '%s\n' "${candidate}"
        return 0
    done
    echo "❌ 找不到 Python >= 3.${minimum}（已排除 conda 路径）；装一个 Homebrew python 后重试" >&2
    return 1
}
