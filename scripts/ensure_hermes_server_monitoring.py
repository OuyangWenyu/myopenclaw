#!/usr/bin/env python3
"""Register the team server-monitoring MCP on a Hermes profile.

Thin entry point over ``ensure_hermes_mcp``. Profiles are isolated, so the
default profile and the coder profile are each passed to this script once.
An empty URL or token removes the managed entry.

Under the v0.23 multiplex gateway, routed profiles (coder / daoyuan / finance)
resolve ``${VAR}`` placeholders from their own ``.env`` only; the container env
is merged into the default profile's launch scope, not theirs. So after
reading/writing the managed ``mcp_servers`` entry in ``config.yaml``, this
script also syncs ``SERVER_MONITORING_MCP_URL`` and
``SERVER_MONITORING_MCP_TOKEN`` into the ``.env`` next to that config
(default -> ``~/.hermes/.env``; coder -> ``~/.hermes/profiles/coder/.env``).
The repository-root ``.env`` stays the single source of truth. Disabling
removes both keys from the sibling ``.env``.

Usage:
    python3 scripts/ensure_hermes_server_monitoring.py ~/.hermes/config.yaml
    python3 scripts/ensure_hermes_server_monitoring.py <config> --dry-run
    python3 scripts/ensure_hermes_server_monitoring.py <config> --disable

Exit codes: 0 = written/unchanged/removed, 1 = conflict/invalid/env-sync-failed,
2 = usage.
"""

from __future__ import annotations

import importlib.util
import os
import re
import stat
import sys
from collections.abc import Mapping
from pathlib import Path


def _load_core():
    """Load the shared implementation by path so callers need no sys.path edit."""
    name = "ensure_hermes_mcp"
    module = sys.modules.get(name)
    if module is not None and hasattr(module, "McpTarget"):
        return module
    path = Path(__file__).resolve().parent / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_core = _load_core()

ENV_KEYS = ("SERVER_MONITORING_MCP_URL", "SERVER_MONITORING_MCP_TOKEN")

TARGET = _core.McpTarget(
    server_name="server-monitoring",
    managed_by="server-monitoring",
    url_env=ENV_KEYS[0],
    token_env=ENV_KEYS[1],
    description="幂等注册 Hermes profile 的 server-monitoring MCP（不打印 token/真实域名）",
)

_BARE_ENV_RE = re.compile(r"^[A-Za-z0-9_./:+@=-]+$")
_EXPORT_PREFIX_RE = re.compile(r"^export\s+")


def ensure_server_monitoring(text: str, *, enabled: bool) -> tuple[str, str]:
    """Return ``(new_text, status)`` for the server-monitoring entry."""
    return _core.ensure(text, TARGET, enabled=enabled)


def format_env_value(value: str) -> str:
    """Format one dotenv value; rejects newlines and NUL.

    Bare values (URLs, opaque tokens) stay unquoted; anything else is
    double-quoted with backslashes and quotes escaped. Mirrors the external-MCP
    writer's dotenv format.
    """
    if any(char in value for char in ("\n", "\r", "\x00")):
        raise ValueError("env value contains forbidden characters")
    if _BARE_ENV_RE.fullmatch(value):
        return value
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def update_env_text(text: str, updates: Mapping[str, str | None]) -> str:
    """Replace, append, or remove managed keys in dotenv text.

    ``updates`` maps key -> value (replace/append) or key -> None (remove).
    Comment lines and lines for other keys are preserved verbatim. Lines with
    a leading ``export`` prefix or indentation still match their key. Duplicate
    lines for a managed key collapse to one (or disappear on removal).
    """
    if not updates:
        return text
    out: list[str] = []
    seen: set[str] = set()
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        stripped = body.strip()
        name: str | None = None
        if stripped and not stripped.startswith("#"):
            key, sep, _ = _EXPORT_PREFIX_RE.sub("", stripped, count=1).partition("=")
            if sep:
                name = key.strip()
        if name in updates:
            if name not in seen:
                value = updates[name]
                if value is not None:
                    out.append(f"{name}={format_env_value(value)}\n")
                seen.add(name)
            continue
        out.append(line)
    new_text = "".join(out)
    for key, value in updates.items():
        if value is None or key in seen:
            continue
        if new_text and not new_text.endswith("\n"):
            new_text += "\n"
        new_text += f"{key}={format_env_value(value)}\n"
    return new_text


def _write_env_atomic(path: Path, text: str, *, mode: int) -> None:
    """Write dotenv text atomically, creating the temp file with ``mode``."""
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def sync_profile_env(
    config_path: Path,
    *,
    url: str,
    token: str,
    enabled: bool,
    dry_run: bool = False,
) -> str:
    """Sync the server-monitoring keys into the profile-local ``.env``.

    The target is ``config_path.parent / ".env"`` so the default profile and
    the coder profile each get their own copy. The repository-root ``.env``
    remains the source of truth.

    Returns one of ``env-unchanged``, ``env-written``, ``env-removed``,
    ``env-would-write``, or ``env-would-remove``. Existing files keep their
    mode; a newly created file is 0600. Raises ``OSError`` / ``ValueError`` on
    read/write/format failure.
    """
    config_path = Path(config_path)
    env_path = config_path.parent / ".env"
    if enabled:
        updates: dict[str, str | None] = {
            ENV_KEYS[0]: url,
            ENV_KEYS[1]: token,
        }
    else:
        updates = {key: None for key in ENV_KEYS}

    try:
        original = env_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        original = ""
    new_text = update_env_text(original, updates)
    if new_text == original:
        return "env-unchanged"
    if dry_run:
        return "env-would-write" if enabled else "env-would-remove"
    try:
        mode = stat.S_IMODE(env_path.stat().st_mode)
    except OSError:
        mode = 0o600
    _write_env_atomic(env_path, new_text, mode=mode)
    return "env-written" if enabled else "env-removed"


def main(argv: list[str] | None = None) -> int:
    """CLI entry. See the module docstring for exit codes."""
    args_list = list(sys.argv[1:] if argv is None else argv)
    rc = _core.run(TARGET, args_list)
    if rc != 0:
        return rc

    args = _core.build_parser(TARGET).parse_args(args_list)
    config_path = Path(args.config).expanduser()
    env_file = _core._parse_env_file(Path(args.env_file).expanduser())
    url = _core._resolve(args.url, TARGET.url_env, env_file)
    token = _core._resolve(args.token, TARGET.token_env, env_file)
    enabled = (not args.disable) and bool(url) and bool(token)
    try:
        env_status = sync_profile_env(
            config_path,
            url=url,
            token=token,
            enabled=enabled,
            dry_run=args.dry_run,
        )
    except (OSError, ValueError):
        print("env-sync-failed", file=sys.stderr)
        return 1
    print(env_status)
    return 0


if __name__ == "__main__":
    sys.exit(main())
