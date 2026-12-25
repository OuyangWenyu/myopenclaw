# Source from start.sh or stop.sh in the repository root. Keep descriptor 9
# open from the Python lifecycle check until the stack's Compose call returns.
# shellcheck source=resolve-python3.sh
source "${SCRIPT_DIR}/lib/resolve-python3.sh"

mylibrary_stack_requested() {
    local state="${HOME}/.local/share/myopenclaw-mylibrary"
    [[ -e "$state/managed.json" || -e "$state/lock" ]] && return 0
    if [[ -n "${MYLIBRARY_MODE:-}" ]]; then
        [[ "$MYLIBRARY_MODE" != off ]]
        return
    fi
    grep -Eq '^[[:space:]]*(export[[:space:]]+)?MYLIBRARY_MODE[[:space:]]*=.*(read|publish|video)' .env 2>/dev/null
}

mylibrary_stack_open() {
    local state="${HOME}/.local/share/myopenclaw-mylibrary"
    _ml_python="$(resolve_python3 12)" || return 1
    (umask 077 && mkdir -p "$state" && : >>"$state/lock") || return 1
    exec 9>>"$state/lock"
}
