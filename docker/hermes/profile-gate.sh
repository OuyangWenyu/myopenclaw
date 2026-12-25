#!/bin/bash
# Profile capability gate for multiplex Hermes.
#
# Resolve the active profile from HERMES_HOME and enforce:
#   - himalaya / ortie / dws: default profile only
#   - rclone: default is unrestricted; other profiles may use gdrive
#     but never OneDrive, and always see the shared rclone.conf
#
# Injectable for host-side tests:
#   HERMES_GATE_ROOT     substitutes /opt/data
#   HERMES_REAL_BIN_DIR  directory of the real binaries
#
# Fail-closed (exit 126) on empty, unknown, or path-traversal HERMES_HOME.

set -u

HERMES_GATE_ROOT="${HERMES_GATE_ROOT:-/opt/data}"
HERMES_REAL_BIN_DIR="${HERMES_REAL_BIN_DIR:-/usr/local/libexec/hermes-real}"

deny() {
    # Print a Chinese unauthorized message and exit 126.
    printf '%s\n' "${1:-未授权：当前 profile 无权使用此工具}" >&2
    exit 126
}

strip_trailing_slashes() {
    # Remove trailing slashes but keep a lone "/".
    local path="$1"
    while [ "$path" != "/" ] && [ "${path%/}" != "$path" ]; do
        path="${path%/}"
    done
    printf '%s' "$path"
}

contains_dotdot() {
    # True when the raw path contains a ".." segment or substring.
    case "$1" in
        *..*) return 0 ;;
        *) return 1 ;;
    esac
}

resolve_profile() {
    # Map HERMES_HOME onto default|coder|daoyuan|finance, or fail closed.
    local home_raw="${HERMES_HOME-}"
    local gate_root
    local home

    if [ -z "$home_raw" ]; then
        deny "未授权：HERMES_HOME 未设置或为空，拒绝执行"
    fi

    # Reject ".." before any normalisation so coder/.. cannot become default.
    if contains_dotdot "$home_raw"; then
        deny "未授权：HERMES_HOME 含路径穿越，拒绝执行"
    fi

    gate_root="$(strip_trailing_slashes "$HERMES_GATE_ROOT")"
    home="$(strip_trailing_slashes "$home_raw")"

    if [ "$home" = "$gate_root" ]; then
        printf '%s' "default"
        return 0
    fi

    case "$home" in
        "$gate_root/profiles/coder")
            printf '%s' "coder"
            ;;
        "$gate_root/profiles/daoyuan")
            printf '%s' "daoyuan"
            ;;
        "$gate_root/profiles/finance")
            printf '%s' "finance"
            ;;
        *)
            deny "未授权：无法识别的 HERMES_HOME，拒绝执行"
            ;;
    esac
}

lower() {
    printf '%s' "$1" | tr '[:upper:]' '[:lower:]'
}

rclone_mentions_onedrive() {
    # True when args request OneDrive, or an env-remote bypass var is set.
    # Inherited RCLONE_CONFIG=/opt/onedrive/rclone.conf is not a deny: the
    # caller then overrides it to the shared gdrive config before exec.
    # Must be called with the original argv so --config /opt/onedrive/...
    # is still visible before caller --config flags are stripped.
    local arg
    local lowered
    local key

    for arg in "$@"; do
        lowered="$(lower "$arg")"
        case "$lowered" in
            *onedrive*|*"/opt/onedrive"*)
                return 0
                ;;
        esac
    done

    # Any RCLONE_CONFIG_ONEDRIVE_* variable is an env-remote bypass attempt.
    for key in ${!RCLONE_CONFIG_ONEDRIVE_*}; do
        return 0
    done

    return 1
}

strip_rclone_config_flags() {
    # Drop every caller --config PATH and --config=PATH from rclone argv.
    # rclone --config overrides RCLONE_CONFIG, and a later --config wins, so
    # forcing the shared config in the environment is not enough unless the
    # caller flags are removed first. Results land in RCLONE_STRIPPED_ARGS.
    # A trailing --config with no path is dropped rather than crashing set -u.
    local arg
    local skip_next=0

    RCLONE_STRIPPED_ARGS=()

    for arg in "$@"; do
        if [ "$skip_next" -eq 1 ]; then
            skip_next=0
            continue
        fi
        case "$arg" in
            --config)
                skip_next=1
                ;;
            --config=*)
                ;;
            *)
                RCLONE_STRIPPED_ARGS+=("$arg")
                ;;
        esac
    done
}

exec_real() {
    local tool="$1"
    shift
    local real="${HERMES_REAL_BIN_DIR}/${tool}"
    if [ ! -x "$real" ]; then
        printf '%s\n' "未授权：找不到真实二进制 ${real}" >&2
        exit 126
    fi
    exec "$real" "$@"
}

if [ "$#" -lt 1 ]; then
    deny "未授权：缺少工具名"
fi

tool="$1"
shift

case "$tool" in
    himalaya|ortie|dws|rclone)
        ;;
    *)
        deny "未授权：未知工具 ${tool}"
        ;;
esac

# resolve_profile runs in a subshell; propagate fail-closed instead of
# continuing with an empty profile name.
if ! profile="$(resolve_profile)"; then
    exit 126
fi

case "$tool" in
    himalaya|ortie|dws)
        if [ "$profile" != "default" ]; then
            deny "未授权：${tool} 仅爱玛士（default）可用，当前 profile 无权使用"
        fi
        exec_real "$tool" "$@"
        ;;
    rclone)
        if [ "$profile" = "default" ]; then
            exec_real rclone "$@"
        fi
        # Deny OneDrive on the original argv before stripping --config.
        if rclone_mentions_onedrive "$@"; then
            deny "未授权：当前 profile 不允许访问 OneDrive"
        fi
        # Remove caller --config flags so they cannot override the shared
        # RCLONE_CONFIG. Default profile already returned above.
        strip_rclone_config_flags "$@"
        # Force the shared gdrive config even if the caller set RCLONE_CONFIG.
        export RCLONE_CONFIG="$(strip_trailing_slashes "$HERMES_GATE_ROOT")/rclone/rclone.conf"
        # bash 3.2 + set -u treats "${empty[@]}" as unbound; guard the empty case.
        if [ "${#RCLONE_STRIPPED_ARGS[@]}" -gt 0 ]; then
            exec_real rclone "${RCLONE_STRIPPED_ARGS[@]}"
        fi
        exec_real rclone
        ;;
esac
