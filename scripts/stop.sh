#!/usr/bin/env bash
# =============================================================
# stop.sh — 停止所有服务
# 用法: ./scripts/stop.sh [--remove-volumes]
# =============================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

cd "${REPO_ROOT}"

compose=(docker compose)
source "${SCRIPT_DIR}/lib/mylibrary-stack.sh"
if mylibrary_stack_requested; then
  if ! mylibrary_stack_open || ! "${_ml_python}" "${SCRIPT_DIR}/mylibrary.py" stop --stack-fd 9; then
    echo "⚠️  MyLibrary 停机未确认。请检查任务和发布状态，勿清除任务卷。" >&2
    exit 1
  fi
  compose+=(-f docker-compose.yml -f docker-compose.mylibrary.yml)
fi

if [[ "${1:-}" == "--remove-volumes" ]]; then
  echo "⚠️  停止并移除容器（volumes 保留在云盘，不受影响）"
  "${compose[@]}" down
else
  echo "🛑 停止服务..."
  "${compose[@]}" stop
fi

exec 9>&-
echo "✅ 服务已停止"
