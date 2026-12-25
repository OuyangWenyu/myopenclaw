#!/usr/bin/env python3
"""Register one Bearer MCP entry in a Hermes profile config.

``ensure_hermes_server_monitoring.py``, ``ensure_hermes_dailyinfo.py``, and
``ensure_hermes_paper_queue.py`` are thin entry points over this module. The
config stores placeholders only; the container expands the URL and token.

A layout this editor cannot rewrite safely is rejected. Writing a second
``mcp_servers:`` key would make the last one win and drop every sibling entry
without an error.

Exit codes of :func:`run`: 0 written/unchanged/removed, 1 conflict or
unsupported, 2 usage.
"""

from __future__ import annotations

import argparse
import os
import re
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = Path.home() / ".hermes" / "config.yaml"

_MCP_HEADER = re.compile(r"^mcp_servers:\s*$")
_MCP_INLINE_EMPTY = re.compile(r"^mcp_servers:\s*(?:\{\}|null|~)\s*$")


@dataclass(frozen=True)
class McpTarget:
    """One managed ``mcp_servers`` entry.

    Attributes:
        server_name: Key under ``mcp_servers``.
        managed_by: Value of the ``managed_by`` marker. An entry without it is
            left untouched and reported as a conflict.
        url_env: Env var the ``url`` placeholder expands from.
        token_env: Env var the bearer placeholder expands from.
        description: Argparse description. Each entry point keeps its own.
        report_missing_token: When true, removing an entry because the URL is
            set and the token is empty appends ``:no-token`` to the status.
            Only paper-queue's caller checks that suffix.
    """

    server_name: str
    managed_by: str
    url_env: str
    token_env: str
    description: str
    report_missing_token: bool = False

    @property
    def block_lines(self) -> list[str]:
        """The managed block, without a trailing newline on each line."""
        return [
            f"  {self.server_name}:",
            f"    url: ${{{self.url_env}}}",
            "    headers:",
            f"      Authorization: Bearer ${{{self.token_env}}}",
            "    connect_timeout: 60",
            "    timeout: 120",
            "    enabled: true",
            f"    managed_by: {self.managed_by}",
        ]


def _load_yaml():
    try:
        import yaml
    except ImportError:
        return None
    return yaml


def _yaml_state(text: str) -> str:
    """Return 'ok', 'invalid', 'not-mapping', 'no-yaml', or 'mcp-kind'."""
    yaml = _load_yaml()
    if yaml is None:
        return "no-yaml"
    try:
        data = yaml.safe_load(text)
    except Exception:
        return "invalid"
    if not isinstance(data, dict):
        return "not-mapping"
    servers = data.get("mcp_servers")
    if servers is not None and not isinstance(servers, dict):
        return "mcp-kind"
    return "ok"


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return values
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        values[key.strip()] = value.strip().strip("'\"")
    return values


def _is_top_level(line: str) -> bool:
    return bool(line) and not line.startswith((" ", "\t", "#")) and ":" in line


def _find_section(lines: list[str]) -> tuple[int, int] | None:
    """Return ``(header_index, section_end)`` for the top-level mcp_servers block."""
    start = None
    for index, line in enumerate(lines):
        if _MCP_HEADER.match(line.rstrip("\n")):
            start = index
            break
    if start is None:
        return None
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if _is_top_level(lines[index]):
            end = index
            break
    return start, end


def _entry_span(
    lines: list[str], header: int, end: int, server_name: str
) -> tuple[int, int] | None:
    """Return the line span of one direct child, including interior blank lines.

    A blank line does not end the entry. Stopping there used to split a managed
    block in two and then treat the rest as a sibling.
    """
    entry_header = f"  {server_name}:"
    start = None
    for index in range(header + 1, end):
        if lines[index].rstrip("\n") == entry_header:
            start = index
            break
    if start is None:
        return None
    stop = start + 1
    while stop < end:
        line = lines[stop]
        if not line.strip():
            stop += 1
            continue
        if line.startswith("    "):
            stop += 1
            continue
        break
    return start, stop


def _block_is_managed(lines: list[str], start: int, end: int, managed_by: str) -> bool:
    return any(line.strip() == f"managed_by: {managed_by}" for line in lines[start:end])


def _collapse_blank_lines(lines: list[str]) -> list[str]:
    out: list[str] = []
    blanks = 0
    for line in lines:
        if not line.strip():
            blanks += 1
            if blanks > 2:
                continue
        else:
            blanks = 0
        out.append(line)
    return out


def _layout_error(text: str) -> str | None:
    """Reject layouts the surgical editor cannot rewrite safely.

    A 4-space indent, an inline mapping, or a second ``mcp_servers:`` key used
    to make the writer append another block. YAML keeps the last duplicate key,
    so every sibling entry disappeared with no error.
    """
    lines = text.splitlines()
    headers = [i for i, line in enumerate(lines) if line.startswith("mcp_servers:")]
    if len(headers) > 1:
        return "unsupported:duplicate-mcp-servers"
    if not headers:
        return None
    header = headers[0]
    stripped = lines[header].rstrip("\n")
    if _MCP_INLINE_EMPTY.match(stripped):
        return None
    if stripped.strip() != "mcp_servers:":
        return "unsupported:inline-mcp-servers"
    end = len(lines)
    for index in range(header + 1, len(lines)):
        if _is_top_level(lines[index]):
            end = index
            break
    for index in range(header + 1, end):
        line = lines[index]
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent != 2:
            return "unsupported:indent"
        break
    return None


def _direct_children(text: str) -> set[str]:
    lines = text.splitlines()
    section = _find_section(lines)
    if section is None:
        return set()
    header, end = section
    children: set[str] = set()
    for line in lines[header + 1 : end]:
        match = re.match(r"^  ([A-Za-z0-9_.-]+):", line)
        if match:
            children.add(match.group(1))
    return children


def _remove_entry(text: str, target: McpTarget) -> tuple[str, str]:
    lines = text.splitlines(keepends=True)
    section = _find_section(lines)
    if section is None:
        return text, "unchanged:absent"
    header, end = section
    span = _entry_span(lines, header, end, target.server_name)
    if span is None:
        return text, "unchanged:absent"
    start, stop = span
    if not _block_is_managed(lines, start, stop, target.managed_by):
        return text, "conflict:unmanaged"

    del lines[start:stop]

    section = _find_section(lines)
    if section is not None:
        header, end = section
        has_children = any(
            line.strip() and not line.lstrip().startswith("#")
            for line in lines[header + 1 : end]
        )
        if not has_children:
            del lines[header]
            if header < len(lines) and not lines[header].strip():
                del lines[header]

    new_text = "".join(_collapse_blank_lines(lines))
    return new_text, f"removed:{target.server_name}"


def _insert_or_update(text: str, target: McpTarget) -> tuple[str, str]:
    lines = text.splitlines(keepends=True)
    section = _find_section(lines)
    block = [f"{entry}\n" for entry in target.block_lines]
    written = f"written:{target.server_name}"

    if section is None:
        for index, line in enumerate(lines):
            if _MCP_INLINE_EMPTY.match(line.rstrip("\n")):
                lines[index] = "mcp_servers:\n"
                lines[index + 1 : index + 1] = block
                return "".join(lines), written

        if text and not text.endswith("\n"):
            text += "\n"
        if text and not text.endswith("\n\n"):
            text += "\n"
        appended = "mcp_servers:\n" + "\n".join(target.block_lines) + "\n"
        return text + appended, written

    header, end = section
    span = _entry_span(lines, header, end, target.server_name)
    if span is not None:
        start, stop = span
        if not _block_is_managed(lines, start, stop, target.managed_by):
            return text, "conflict:unmanaged"
        if lines[start:stop] == block:
            return text, f"unchanged:{target.server_name}"
        lines[start:stop] = block
        return "".join(lines), written

    lines[header + 1 : header + 1] = block
    return "".join(lines), written


_SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def _insert_or_update_block(
    text: str, server_name: str, managed_by: str, block_lines: list[str]
) -> tuple[str, str]:
    """Write an arbitrary managed block with the same layout rules as ``ensure``."""
    lines = text.splitlines(keepends=True)
    section = _find_section(lines)
    block = [f"{line.rstrip(chr(10))}\n" for line in block_lines]
    written = f"written:{server_name}"

    if section is None:
        for index, line in enumerate(lines):
            if _MCP_INLINE_EMPTY.match(line.rstrip("\n")):
                lines[index] = "mcp_servers:\n"
                lines[index + 1 : index + 1] = block
                return "".join(lines), written

        if text and not text.endswith("\n"):
            text += "\n"
        if text and not text.endswith("\n\n"):
            text += "\n"
        appended = "mcp_servers:\n" + "\n".join(block_lines) + "\n"
        return text + appended, written

    header, end = section
    span = _entry_span(lines, header, end, server_name)
    if span is not None:
        start, stop = span
        if not _block_is_managed(lines, start, stop, managed_by):
            return text, "conflict:unmanaged"
        if lines[start:stop] == block:
            return text, f"unchanged:{server_name}"
        lines[start:stop] = block
        return "".join(lines), written

    lines[header + 1 : header + 1] = block
    return "".join(lines), written


def ensure_managed_block(
    text: str, server_name: str, managed_by: str, block_lines: list[str]
) -> tuple[str, str]:
    """Write or update one managed ``mcp_servers`` block with caller content.

    This is the generic form of :func:`ensure`: the block lines come from the
    caller (for example the external-MCP runtime) and the entry is always
    enabled. An existing entry without ``managed_by`` is left untouched and
    reported as ``conflict:unmanaged``.

    Args:
        text: Full ``config.yaml`` contents.
        server_name: Direct child key under ``mcp_servers``.
        managed_by: Value of the ``managed_by`` marker required to overwrite.
        block_lines: Block lines without trailing newlines, starting with the
            two-space indented entry header.

    Returns:
        ``(new_text, status)`` with the same status vocabulary as
        :func:`ensure`: ``written:<name>``, ``unchanged:<name>``,
        ``conflict:unmanaged``, ``invalid:yaml``, ``unsupported:*``.
    """
    if not _SERVER_NAME_RE.fullmatch(server_name):
        return text, "unsupported:server-name"
    if not managed_by:
        return text, "unsupported:managed-by"
    if not block_lines or block_lines[0] != f"  {server_name}:":
        return text, "unsupported:block-header"
    if any("\n" in line or "\r" in line for line in block_lines):
        return text, "unsupported:block-lines"
    if not any(
        line.strip() == f"managed_by: {managed_by}" for line in block_lines
    ):
        return text, "unsupported:managed-marker"

    state = _yaml_state(text)
    if state in {"invalid", "not-mapping", "mcp-kind"}:
        return text, f"{'unsupported' if state == 'mcp-kind' else 'invalid'}:yaml"

    layout = _layout_error(text)
    if layout is not None:
        return text, layout

    before_children = _direct_children(text)
    new_text, status = _insert_or_update_block(
        text, server_name, managed_by, block_lines
    )

    if new_text != text:
        after = _yaml_state(new_text)
        if after in {"invalid", "not-mapping", "mcp-kind"}:
            return text, "invalid:yaml"
        after_children = _direct_children(new_text)
        if not before_children <= after_children:
            return text, "unsupported:sibling-loss"
        if server_name not in after_children:
            return text, f"unsupported:{server_name}-not-direct"
    return new_text, status


def ensure(text: str, target: McpTarget, *, enabled: bool) -> tuple[str, str]:
    """Return ``(new_text, status)`` for one managed entry.

    ``status`` starts with one of: written, unchanged, removed, conflict,
    invalid, unsupported.

    Args:
        text: Full ``config.yaml`` contents.
        target: Which entry to write or remove.
        enabled: True writes the placeholder block. False removes it.

    Returns:
        The rewritten text (equal to ``text`` when nothing safe could be done)
        and a status string. The status names the entry, except for layout
        failures, which name the problem instead.
    """
    state = _yaml_state(text)
    if state in {"invalid", "not-mapping", "mcp-kind"}:
        return text, f"{'unsupported' if state == 'mcp-kind' else 'invalid'}:yaml"

    layout = _layout_error(text)
    if layout is not None:
        return text, layout

    before_children = _direct_children(text)
    if enabled:
        new_text, status = _insert_or_update(text, target)
    else:
        new_text, status = _remove_entry(text, target)

    if new_text != text:
        after = _yaml_state(new_text)
        if after in {"invalid", "not-mapping", "mcp-kind"}:
            return text, "invalid:yaml"
        after_children = _direct_children(new_text)
        expected_missing = set() if enabled else {target.server_name}
        if not (before_children - expected_missing) <= after_children:
            return text, "unsupported:sibling-loss"
        if enabled and target.server_name not in after_children:
            return text, f"unsupported:{target.server_name}-not-direct"
    return new_text, status


def _resolve(value: str | None, env_name: str, env_file: dict[str, str]) -> str:
    if value is not None:
        return value.strip()
    return (os.environ.get(env_name) or env_file.get(env_name, "")).strip()


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    try:
        tmp.chmod(stat.S_IMODE(path.stat().st_mode))
    except OSError:
        pass
    os.replace(tmp, path)


def build_parser(target: McpTarget) -> argparse.ArgumentParser:
    """Build the CLI. ``--url`` and ``--token`` never get written into the file."""
    parser = argparse.ArgumentParser(description=target.description)
    parser.add_argument(
        "config",
        nargs="?",
        default=str(DEFAULT_CONFIG),
        help="Hermes profile 的 config.yaml（默认 ~/.hermes/config.yaml）",
    )
    parser.add_argument(
        "--env-file",
        default=str(REPO_ROOT / ".env"),
        help="读取 URL/token 的 env 文件（默认仓库根 .env）",
    )
    parser.add_argument(
        "--url",
        default=None,
        help=f"覆盖 {target.url_env}；显式空串 = 停用",
    )
    parser.add_argument(
        "--token",
        default=None,
        help=f"覆盖 {target.token_env}；只用于判断是否启用，不写入配置",
    )
    parser.add_argument("--disable", action="store_true", help="移除受管条目")
    parser.add_argument("--dry-run", action="store_true", help="只打印状态，不写文件")
    return parser


def run(target: McpTarget, argv: list[str] | None = None) -> int:
    """Apply ``target`` to the config path in ``argv``.

    Args:
        target: Entry to register.
        argv: CLI arguments, excluding the program name. ``None`` reads
            ``sys.argv``.

    Returns:
        0 when the entry was written, left unchanged, or removed. 1 when the
        file was left untouched because the edit would be unsafe. 2 when the
        config path does not exist.
    """
    args = build_parser(target).parse_args(argv)
    config_path = Path(args.config).expanduser()
    if not config_path.is_file():
        print(f"❌ 配置不存在: {config_path}", file=sys.stderr)
        return 2

    env_file = _parse_env_file(Path(args.env_file).expanduser())
    url = _resolve(args.url, target.url_env, env_file)
    token = _resolve(args.token, target.token_env, env_file)
    enabled = (not args.disable) and bool(url) and bool(token)

    original = config_path.read_text(encoding="utf-8")
    new_text, status = ensure(original, target, enabled=enabled)
    if (
        target.report_missing_token
        and status == f"removed:{target.server_name}"
        and url
        and not token
    ):
        status = f"removed:{target.server_name}:no-token"

    if status.startswith(("conflict", "invalid", "unsupported")):
        print(f"❌ {status}", file=sys.stderr)
        return 1

    if new_text != original and not args.dry_run:
        _write_atomic(config_path, new_text)

    print(status)
    return 0
