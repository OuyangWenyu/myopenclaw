"""Rendering helpers for external MCP managed config blocks and dotenv keys."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from typing import Sequence


def _load_sibling(name: str, marker: str):
    module = sys.modules.get(name)
    if module is not None and hasattr(module, marker):
        return module
    path = Path(__file__).resolve().parent / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


schema = _load_sibling("external_mcp_schema", "validate_descriptor")
ENV_PREFIX = schema.ENV_PREFIX
ID_RE = schema.ID_RE
MANAGED_BY = schema.MANAGED_BY

ENV_KEY_RE = re.compile(r"^[A-Z_][A-Z0-9_]*$")


_BARE_ENV_RE = re.compile(r"^[A-Za-z0-9_./:+=-]+$")


_PLAIN_YAML_RE = re.compile(r"^[A-Za-z0-9_./:+=@-]+$")


def env_var_name(service_id: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]", "_", service_id).upper()
    return f"{ENV_PREFIX}{slug}_TOKEN"


def format_env_value(value: str) -> str:
    """Format one dotenv value; rejects newlines and NUL."""
    if any(char in value for char in ("\n", "\r", "\x00")):
        raise ValueError("env value contains forbidden characters")
    if _BARE_ENV_RE.fullmatch(value):
        return value
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def update_env_text(text: str, key: str, value: str | None) -> str:
    """Replace, append, or remove one managed key in dotenv text."""
    if not ENV_KEY_RE.fullmatch(key):
        raise ValueError("invalid env key")
    replacement = None if value is None else f"{key}={format_env_value(value)}"
    out: list[str] = []
    replaced = False
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        stripped = body.strip()
        matched = False
        if stripped and not stripped.startswith("#"):
            name, sep, _ = stripped.removeprefix("export ").partition("=")
            if sep and name.strip() == key:
                matched = True
        if matched:
            if replacement is not None and not replaced:
                out.append(replacement + "\n")
                replaced = True
            continue
        out.append(line)
    new_text = "".join(out)
    if replacement is not None and not replaced:
        if new_text and not new_text.endswith("\n"):
            new_text += "\n"
        new_text += replacement + "\n"
    return new_text


def env_key_present(text: str, key: str) -> bool:
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        name, sep, _ = stripped.removeprefix("export ").partition("=")
        if sep and name.strip() == key:
            return True
    return False


def _yaml_scalar(value: str) -> str:
    if _PLAIN_YAML_RE.fullmatch(value) and not value.startswith(("-", "?", ":")):
        return value
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def render_managed_block(
    service_id: str, url: str, allowlist: Sequence[str]
) -> list[str]:
    """Render the managed ``mcp_servers`` block lines (no newlines)."""
    if not ID_RE.fullmatch(service_id):
        raise ValueError("invalid service_id")
    token_var = env_var_name(service_id)
    include = ", ".join(allowlist)
    return [
        f"  {service_id}:",
        f"    url: {_yaml_scalar(url)}",
        "    protocol: handshake",
        "    headers:",
        f"      Authorization: Bearer ${{{token_var}}}",
        "    tools:",
        f"      include: [{include}]",
        "      resources: false",
        "      prompts: false",
        "    connect_timeout: 60",
        "    timeout: 120",
        "    enabled: true",
        f"    managed_by: {MANAGED_BY}",
    ]


def managed_entry_state(text: str, server_name: str, managed_by: str) -> str:
    """Classify one ``mcp_servers`` child: managed / unmanaged / absent."""
    lines = text.splitlines()
    header = None
    for index, line in enumerate(lines):
        if line.rstrip("\r") == "mcp_servers:":
            header = index
            break
    if header is None:
        return "absent"
    end = len(lines)
    for index in range(header + 1, len(lines)):
        line = lines[index]
        if line and not line.startswith((" ", "\t", "#")) and ":" in line:
            end = index
            break
    entry_header = f"  {server_name}:"
    start = None
    for index in range(header + 1, end):
        if lines[index].rstrip("\r") == entry_header:
            start = index
            break
    if start is None:
        return "absent"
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
    marker = f"managed_by: {managed_by}"
    if any(line.strip() == marker for line in lines[start:stop]):
        return "managed"
    return "unmanaged"
