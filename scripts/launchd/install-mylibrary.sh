#!/usr/bin/env bash
# Optional user LaunchAgent. No credentials or current shell env in the plist.
set -euo pipefail
umask 077
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/resolve-python3.sh
source "${here}/../lib/resolve-python3.sh"
label=ai.myopenclaw.mylibrary
agent="${HOME}/Library/LaunchAgents/${label}.plist"
domain="gui/$(id -u)"
if [[ "${1:-}" == "--remove" ]]; then
  launchctl bootout "${domain}/${label}" 2>/dev/null || true
  if [[ -f "$agent" ]]; then
    mv "$agent" "${agent}.disabled"
  fi
  exit 0
fi
python="$(resolve_python3 12)"
render_plist() {
  "$python" - "$label" "${here%/launchd}/mylibrary.py" <<'PY'
import plistlib
import sys
if sys.version_info < (3, 12):
    sys.exit("MyLibrary requires Python >= 3.12")
spec = {
    "Label": sys.argv[1],
    "ProgramArguments": [sys.executable, "-I", "-S", sys.argv[2], "resume"],
    "RunAtLoad": True,
    "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"},
}
sys.stdout.buffer.write(plistlib.dumps(spec))
PY
}
if [[ "${1:-}" == "--print" ]]; then
  render_plist
  exit 0
fi
[[ -z "${1:-}" && "$(uname -s)" == Darwin ]] || exit 2
mkdir -p "$(dirname "$agent")"
render_plist > "${agent}.tmp"
plutil -lint "${agent}.tmp"
launchctl bootout "${domain}/${label}" 2>/dev/null || true
mv "${agent}.tmp" "$agent"
launchctl bootstrap "$domain" "$agent"
