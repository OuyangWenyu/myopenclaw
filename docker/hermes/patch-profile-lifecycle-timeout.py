#!/usr/bin/env python3
"""[myopenclaw] Give model-switch profile reloads room to finish MCP discovery.

Hermes ``_profile_lifecycle_verb`` waits only 5 seconds for ``serve-profile``
and otherwise returns ``{"pending": true}`` while the serve keeps running.
A multiplexed profile with several MCP servers can spend ~5.2 seconds in
``discover_mcp_tools`` alone, so the control response timed out every time and
``set_assistant_model.py`` rolled the model switch back (issue #120).

Raise the gateway wait to 30 seconds.  The two control-socket client timeouts
must outlast that wait (35 seconds), and set_assistant_model.py's docker-exec
budget is raised separately to 75 seconds.  The anchors must match exactly
once; a mismatch exits non-zero so the image build fails loudly.  The script is
idempotent.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

DEFAULT_ROOT = Path("/opt/hermes")
SERVER_FILE = "gateway/run_profile_reconcile.py"
CLIENT_FILE = "gateway/control_socket.py"

SERVER_OLD = "            return future.result(timeout=5.0)\n"
SERVER_NEW = (
    "            # [myopenclaw] give profile MCP discovery time before serve-profile returns\n"
    "            return future.result(timeout=30.0)\n"
)

CLIENT_UNSERVE_OLD = (
    '    return query_gateway_control(home, "unserve-profile", '
    'params={"name": name}, timeout=8.0)\n'
)
CLIENT_UNSERVE_NEW = (
    "    # [myopenclaw] outlast the 30s lifecycle handler wait\n"
    '    return query_gateway_control(home, "unserve-profile", '
    'params={"name": name}, timeout=35.0)\n'
)

CLIENT_SERVE_OLD = (
    '    return query_gateway_control(home, "serve-profile", '
    'params={"name": name}, timeout=8.0)\n'
)
CLIENT_SERVE_NEW = (
    "    # [myopenclaw] outlast the 30s lifecycle handler wait\n"
    '    return query_gateway_control(home, "serve-profile", '
    'params={"name": name}, timeout=35.0)\n'
)

REPLACEMENTS: dict[str, tuple[tuple[str, str], ...]] = {
    SERVER_FILE: ((SERVER_OLD, SERVER_NEW),),
    CLIENT_FILE: (
        (CLIENT_UNSERVE_OLD, CLIENT_UNSERVE_NEW),
        (CLIENT_SERVE_OLD, CLIENT_SERVE_NEW),
    ),
}


class PatchAnchorError(ValueError):
    """An upstream anchor was missing or ambiguous."""


def apply_text(text: str, replacements: tuple[tuple[str, str], ...]) -> tuple[str, str]:
    """Return ``(new_text, status)``; status is ``written``, ``already`` or raises."""
    changed = False
    for old, new in replacements:
        if new in text:
            continue
        count = text.count(old)
        if count != 1:
            raise PatchAnchorError(f"anchor count={count}: {old.strip()!r}")
        text = text.replace(old, new, 1)
        changed = True
    return text, "written" if changed else "already"


def apply_file(path: Path, replacements: tuple[tuple[str, str], ...]) -> str:
    text = path.read_text(encoding="utf-8")
    new_text, status = apply_text(text, replacements)
    if status == "written":
        compile(new_text, str(path), "exec")
        tmp = path.with_name(path.name + ".myopenclaw-tmp")
        tmp.write_text(new_text, encoding="utf-8")
        os.replace(tmp, path)
        shutil.rmtree(path.parent / "__pycache__", ignore_errors=True)
    return status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    args = parser.parse_args(argv)

    for rel, replacements in REPLACEMENTS.items():
        path = args.root / rel
        if not path.is_file():
            print(f"patch-profile-lifecycle-timeout: missing {path}", file=sys.stderr)
            return 2
        try:
            status = apply_file(path, replacements)
        except PatchAnchorError as exc:
            print(f"patch-profile-lifecycle-timeout: {path}: {exc}", file=sys.stderr)
            return 1
        print(f"{status}: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
