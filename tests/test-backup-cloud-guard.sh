#!/usr/bin/env bash
# Test: backup-cron 的备份根目录守卫
#
# 背景：docker-compose.yml 写的是
#     - ${BACKUP_ROOT:-/tmp/myopenclaw-backups}:/backup:rw
# `BACKUP_ROOT` 是**宿主机环境变量**，由 scripts/start.sh 解析 .cloud.conf 后
# export。不带它直接跑 `docker compose up -d backup-cron`，compose 会静默回退到
# /tmp/myopenclaw-backups —— 而 macOS 每天清理 /tmp 里 3 天未访问的文件。
#
# 致命之处在于**完全静默**：容器内部永远只看到 /backup，BACKUP_ROOT 永远非空，
# crontab 照常触发、退出码 0、日志「✅ 全部备份完成」、容器 healthy ——
# 数据却写进了一个会被系统清掉的目录。2026-09-13 实测踩中并丢了 17 个快照。
#
# 守卫机制：start.sh 在配置备份根目录时写入哨兵文件
# `.myopenclaw-backup-root-v2`（旧名 `.myopenclaw-backup-root` 仍兼容），
# entrypoint 启动时校验。哨兵校验的是「这个目录经过配置」，与是否云盘无关
# —— 本地目录同样合法。
#
# 用法: bash tests/test-backup-cloud-guard.sh
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CHECK="${REPO_ROOT}/docker/backup-cron/check-cloud-root.sh"
ENTRYPOINT="${REPO_ROOT}/docker/backup-cron/entrypoint.sh"
START_SH="${REPO_ROOT}/scripts/start.sh"
BACKUP_ROOT_DOCKER="${REPO_ROOT}/scripts/backup-all-docker.sh"
DOCKERFILE="${REPO_ROOT}/docker/backup-cron/Dockerfile"
COMPOSE="${REPO_ROOT}/docker-compose.yml"
SENTINEL_NAME=".myopenclaw-backup-root-v2"
LEGACY_SENTINEL_NAME=".myopenclaw-backup-root"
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

echo "=== Test: backup-cron 备份根目录守卫 ==="
echo "脚本: ${CHECK}"
echo

# ══ 场景 1：未经配置的目录必须被拒绝 ═════════════════════════════════
echo "── 场景 1: 无哨兵 → 拒绝启动且给出可诊断信息 ──"

check "校验脚本存在" "[[ -f '${CHECK}' ]]"
if [[ ! -f "${CHECK}" ]]; then
    echo
    echo "=== FAIL: 校验脚本尚未实现，后续断言无法执行 ==="
    exit 1
fi

UNCONFIGURED="$(mktemp -d)"
OUT="$(bash "${CHECK}" "${UNCONFIGURED}" 2>&1)"
RC=$?
check "退出码非 0（绝不能继续备份）" "[[ ${RC} -ne 0 ]]"
check "报错指明是哪个目录" "grep -q '${UNCONFIGURED}' <<< '${OUT}'"
check "报错点明 /tmp 回退这一危险默认值" "grep -q '/tmp' <<< '${OUT}'"
check "报错给出正确启动方式 start.sh" "grep -q 'start.sh' <<< '${OUT}'"
check "报错提到 .cloud.conf（配置入口）" "grep -q 'cloud.conf' <<< '${OUT}'"
check "报错说明了为什么危险（会被系统清理/不会同步）" \
      "grep -qE '清理|同步|丢失' <<< '${OUT}'"
rm -rf "${UNCONFIGURED}"
echo

# ══ 场景 2：经配置的目录必须放行 ═════════════════════════════════════
echo "── 场景 2: 有哨兵 → 放行（本地目录同样合法）──"

CONFIGURED="$(mktemp -d)"
printf '/some/host/backup/path\n' > "${CONFIGURED}/${SENTINEL_NAME}"
OUT="$(bash "${CHECK}" "${CONFIGURED}" 2>&1)"
RC=$?
check "退出码为 0" "[[ ${RC} -eq 0 ]]"
check "打印出记录的宿主机路径（便于确认备份落点）" \
      "grep -q '/some/host/backup/path' <<< '${OUT}'"
rm -rf "${CONFIGURED}"
echo

# ══ 场景 2b：只有旧版标记名 → 仍放行（向后兼容）══════════════════════
# 2026-11-30 起写入 -v2；还没重跑 start.sh 的机器只有旧名，不能因此拒绝启动。
echo "── 场景 2b: 只有旧版哨兵 → 向后兼容放行 ──"

LEGACY="$(mktemp -d)"
printf '/legacy/host/path\n' > "${LEGACY}/${LEGACY_SENTINEL_NAME}"
OUT="$(bash "${CHECK}" "${LEGACY}" 2>&1)"
RC=$?
check "旧名哨兵退出码为 0" "[[ ${RC} -eq 0 ]]"
check "旧名哨兵也能打印落点" "grep -q '/legacy/host/path' <<< '${OUT}'"
rm -rf "${LEGACY}"
echo

# ══ 场景 2c：哨兵是幽灵 inode（存在但读不出）→ 拒绝并给修复指引 ══════
# Google Drive 上实测过：stat 有大小、读内容是 I/O error、写 Resource deadlock。
# 这种情况必须拒绝启动并说清怎么修，而不是让 head 的原始错误混在日志里。
echo "── 场景 2c: 哨兵读不出来 → 拒绝 + 可执行修复提示 ──"

GHOST="$(mktemp -d)"
GHOST_FILE="${GHOST}/${SENTINEL_NAME}"
printf '/ghost/path\n' > "${GHOST_FILE}"
chmod 000 "${GHOST_FILE}"
OUT="$(bash "${CHECK}" "${GHOST}" 2>&1)"
RC=$?
chmod 644 "${GHOST_FILE}" 2>/dev/null || true
check "幽灵哨兵退出码非 0（不静默放行）" "[[ ${RC} -ne 0 ]]"
check "明确说「存在但读不出来」" "grep -qE '读不出来|I/O error' <<< '${OUT}'"
check "给出 start.sh 作为修复方式" "grep -q 'start.sh' <<< '${OUT}'"
check "提到新版标记名 -v2" "grep -q 'myopenclaw-backup-root-v2' <<< '${OUT}'"
rm -rf "${GHOST}"
echo

# ══ 场景 3：接线断言（权威判据，防止守卫被摘掉）═════════════════════
echo "── 场景 3: start.sh 写入哨兵 / entrypoint 调用守卫 ──"

check "start.sh 解析 BACKUP_ROOT 后写入哨兵文件" \
      "grep -q '${SENTINEL_NAME}' '${START_SH}'"
check "start.sh 仍尽力写旧名（兼容旧版守卫）" \
      "grep -q '${LEGACY_SENTINEL_NAME}' '${START_SH}'"
check "守卫同时认识新旧两个名字（否则旧机器启动不了）" \
      "grep -q '${SENTINEL_NAME}' '${CHECK}' && grep -q '${LEGACY_SENTINEL_NAME}' '${CHECK}'"
check "entrypoint 在跑备份前调用守卫" \
      "grep -q 'check-cloud-root.sh' '${ENTRYPOINT}'"
check "守卫调用发生在初始备份之前" \
      "[[ \$(grep -n 'check-cloud-root.sh' '${ENTRYPOINT}' | head -1 | cut -d: -f1) -lt \$(grep -n 'backup-all-docker.sh' '${ENTRYPOINT}' | head -1 | cut -d: -f1) ]]"
echo

# ══ 场景 3b：文档不得漂移回旧名（2026-11-30 review：改名只改了代码）════
echo "── 场景 3b: 文档与代码同步（防哨兵改名漂移）──"

for doc in "docs/backup.md" "docs/linux-server-setup.md" "CLAUDE.md"; do
    check "${doc} 写明当前哨兵名 -v2" \
          "grep -q '${SENTINEL_NAME}' '${REPO_ROOT}/${doc}'"
done
check "docs/backup.md 说明旧名向后兼容" \
      "grep -q '仍被接受\|仍然兼容\|仍兼容' '${REPO_ROOT}/docs/backup.md'"
echo

# ══ 场景 3c：守卫脚本的两份来源必须都在线（挂载 + 镜像烤入）══════════
# 运行时用 compose 的 ro 挂载（改脚本不必重建镜像）；镜像里的 COPY 兜底
# 「不经 compose 裸 docker run」且重建时自动同步。删掉任何一边，这里变红。
echo "── 场景 3c: 守卫脚本挂载与镜像来源接线 ──"

check "compose 把仓库里的守卫脚本 ro 挂载进容器（改脚本免重建）" \
      "grep -q 'check-cloud-root.sh:/usr/local/bin/check-cloud-root.sh:ro' '${COMPOSE}'"
check "Dockerfile 仍 COPY 守卫脚本（裸 docker run 也带守卫；重建即同步）" \
      "grep -q 'COPY check-cloud-root.sh' '${DOCKERFILE}'"
echo

# ══ 场景 4：容器重启不得触发 prune ═══════════════════════════════════
echo "── 场景 4: 初始备份跳过 prune（重启不产生删除副作用）──"

check "entrypoint 初始备份传入 BACKUP_SKIP_PRUNE=1" \
      "grep -q 'BACKUP_SKIP_PRUNE=1' '${ENTRYPOINT}'"
for f in hermes/scripts/backup.sh openclaw/scripts/backup.sh claude/scripts/backup.sh \
         scripts/backup-data.sh tdai-memory/scripts/backup.sh; do
    check "${f} 遵守 BACKUP_SKIP_PRUNE" \
          "grep -q 'BACKUP_SKIP_PRUNE' '${REPO_ROOT}/${f}'"
done
echo

if [[ ${FAIL} -eq 0 ]]; then
    echo "=== Results: ${PASS} passed, ${FAIL} failed ==="
    echo "=== PASS: 备份根目录守卫生效 ==="
    exit 0
else
    echo "=== Results: ${PASS} passed, ${FAIL} failed ==="
    echo "=== FAIL: 守卫缺失或未接线 ==="
    exit 1
fi
