"""Rendering and ensure_managed_block tests for external MCP config/env output.

Run: uv run --with pytest --with pyyaml pytest tests/test_external_mcp_render.py -q
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
import yaml

def _load_helpers():
    module = sys.modules.get("external_mcp_core_helpers")
    if module is not None:
        return module
    path = Path(__file__).resolve().parent / "external_mcp_core_helpers.py"
    spec = importlib.util.spec_from_file_location("external_mcp_core_helpers", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


helpers = _load_helpers()
core = helpers.core
ensure_core = helpers.ensure_core
BASE_CONFIG = """\
mcp_servers:
  zotero:
    url: http://zotero-mcp:8002/mcp
    enabled: true
"""


def _block(allowlist: list[str] | None = None) -> list[str]:
    return core.render_managed_block(
        "example-service",
        "http://example-service:8787/mcp",
        allowlist or ["draft_reading"],
    )


def test_env_var_name_and_format_value() -> None:
    assert (
        core.env_var_name("example-service")
        == "MYOPENCLAW_EXTERNAL_EXAMPLE_SERVICE_TOKEN"
    )
    assert core.env_var_name("a.b-c") == "MYOPENCLAW_EXTERNAL_A_B_C_TOKEN"
    assert core.format_env_value("abc-DEF_123") == "abc-DEF_123"
    assert core.format_env_value("has space") == '"has space"'
    assert core.format_env_value('q"uote\\slash') == '"q\\"uote\\\\slash"'
    for bad in ("line\nbreak", "nul\x00", "cr\r"):
        with pytest.raises(ValueError):
            core.format_env_value(bad)


def test_update_env_text_round_trip() -> None:
    key = "MYOPENCLAW_EXTERNAL_EXAMPLE_SERVICE_TOKEN"
    value = "a" * 32
    written = core.update_env_text("FOO=1\n# comment\nBAR=2\n", key, value)
    assert written == f"FOO=1\n# comment\nBAR=2\n{key}={value}\n"
    assert core.update_env_text(written, key, value) == written
    replaced = core.update_env_text(written, key, "b" * 32)
    assert replaced == f"FOO=1\n# comment\nBAR=2\n{key}={'b' * 32}\n"
    removed = core.update_env_text(replaced, key, None)
    assert removed == "FOO=1\n# comment\nBAR=2\n"
    assert core.update_env_text(removed, key, None) == removed
    no_trailing = core.update_env_text("FOO=1", key, value)
    assert no_trailing == f"FOO=1\n{key}={value}\n"
    duplicates = core.update_env_text(
        f"{key}=old\nFOO=1\n{key}=older\n", key, value
    )
    assert duplicates == f"{key}={value}\nFOO=1\n"
    assert core.env_key_present(written, key)
    assert not core.env_key_present(removed, key)
    assert not core.env_key_present(f"# {key}=x\n", key)


def test_render_managed_block_exact_shape() -> None:
    lines = core.render_managed_block(
        "example-service",
        "http://example-service:8787/mcp",
        ["draft_reading", "revise_draft"],
    )
    assert lines == [
        "  example-service:",
        "    url: http://example-service:8787/mcp",
        "    protocol: handshake",
        "    headers:",
        "      Authorization: Bearer ${MYOPENCLAW_EXTERNAL_EXAMPLE_SERVICE_TOKEN}",
        "    tools:",
        "      include: [draft_reading, revise_draft]",
        "      resources: false",
        "      prompts: false",
        "    connect_timeout: 60",
        "    timeout: 120",
        "    enabled: true",
        "    managed_by: external-mcp",
    ]


def test_managed_entry_state() -> None:
    text, _ = ensure_core.ensure_managed_block(
        "mcp_servers:\n  sibling:\n    url: x\n",
        "example-service",
        core.MANAGED_BY,
        core.render_managed_block(
            "example-service", "http://example-service/mcp", ["a_tool"]
        ),
    )
    assert core.managed_entry_state(text, "example-service", core.MANAGED_BY) == "managed"
    assert core.managed_entry_state(text, "sibling", core.MANAGED_BY) == "unmanaged"
    assert core.managed_entry_state(text, "missing", core.MANAGED_BY) == "absent"
    assert core.managed_entry_state("other: 1\n", "example-service", core.MANAGED_BY) == "absent"


def test_ensure_managed_block_writes_and_preserves_siblings() -> None:
    text, status = ensure_core.ensure_managed_block(
        BASE_CONFIG, "example-service", core.MANAGED_BY, _block()
    )
    assert status == "written:example-service"
    servers = yaml.safe_load(text)["mcp_servers"]
    assert servers["zotero"]["url"] == "http://zotero-mcp:8002/mcp"
    entry = servers["example-service"]
    assert entry["protocol"] == "handshake"
    assert entry["url"] == "http://example-service:8787/mcp"
    assert entry["tools"] == {
        "include": ["draft_reading"],
        "resources": False,
        "prompts": False,
    }
    assert entry["connect_timeout"] == 60
    assert entry["timeout"] == 120
    assert entry["enabled"] is True
    assert entry["managed_by"] == "external-mcp"


def test_ensure_managed_block_idempotent_and_updates() -> None:
    once, _ = ensure_core.ensure_managed_block(
        BASE_CONFIG, "example-service", core.MANAGED_BY, _block()
    )
    twice, status = ensure_core.ensure_managed_block(
        once, "example-service", core.MANAGED_BY, _block()
    )
    assert status == "unchanged:example-service"
    assert twice == once
    updated, status = ensure_core.ensure_managed_block(
        once,
        "example-service",
        core.MANAGED_BY,
        _block(["draft_reading", "revise_draft"]),
    )
    assert status == "written:example-service"
    servers = yaml.safe_load(updated)["mcp_servers"]
    assert servers["example-service"]["tools"]["include"] == [
        "draft_reading",
        "revise_draft",
    ]
    assert "zotero" in servers


def test_ensure_managed_block_appends_section_when_absent() -> None:
    text, status = ensure_core.ensure_managed_block(
        "model: x\n", "example-service", core.MANAGED_BY, _block()
    )
    assert status == "written:example-service"
    data = yaml.safe_load(text)
    assert data["model"] == "x"
    assert "example-service" in data["mcp_servers"]


def test_ensure_managed_block_inline_empty_section() -> None:
    text, status = ensure_core.ensure_managed_block(
        "mcp_servers: {}\n", "example-service", core.MANAGED_BY, _block()
    )
    assert status == "written:example-service"
    assert "example-service" in yaml.safe_load(text)["mcp_servers"]


def test_ensure_managed_block_conflict_with_unmanaged_entry() -> None:
    config = "mcp_servers:\n  example-service:\n    url: http://custom.example/mcp\n"
    new_text, status = ensure_core.ensure_managed_block(
        config, "example-service", core.MANAGED_BY, _block()
    )
    assert status == "conflict:unmanaged"
    assert new_text == config


def test_ensure_managed_block_rejects_unsafe_layouts() -> None:
    duplicate = (
        "mcp_servers:\n  a:\n    url: x\nmcp_servers:\n  b:\n    url: y\n"
    )
    assert ensure_core.ensure_managed_block(
        duplicate, "example-service", core.MANAGED_BY, _block()
    ) == (duplicate, "unsupported:duplicate-mcp-servers")
    inline = "mcp_servers: {a: {url: x}}\n"
    assert ensure_core.ensure_managed_block(
        inline, "example-service", core.MANAGED_BY, _block()
    ) == (inline, "unsupported:inline-mcp-servers")
    bad_indent = "mcp_servers:\n    zotero:\n        url: x\n"
    assert ensure_core.ensure_managed_block(
        bad_indent, "example-service", core.MANAGED_BY, _block()
    ) == (bad_indent, "unsupported:indent")
    bad_header = _block()
    bad_header[0] = "  other:"
    assert ensure_core.ensure_managed_block(
        BASE_CONFIG, "example-service", core.MANAGED_BY, bad_header
    ) == (BASE_CONFIG, "unsupported:block-header")
    no_marker = [line for line in _block() if "managed_by" not in line]
    assert ensure_core.ensure_managed_block(
        BASE_CONFIG, "example-service", core.MANAGED_BY, no_marker
    ) == (BASE_CONFIG, "unsupported:managed-marker")
    newline_block = _block()
    newline_block[-1] = newline_block[-1] + "\n"
    assert ensure_core.ensure_managed_block(
        BASE_CONFIG, "example-service", core.MANAGED_BY, newline_block
    ) == (BASE_CONFIG, "unsupported:block-lines")


def test_ensure_managed_block_removal_is_compatible_with_ensure() -> None:
    written, _ = ensure_core.ensure_managed_block(
        BASE_CONFIG, "example-service", core.MANAGED_BY, _block()
    )
    target = ensure_core.McpTarget(
        server_name="example-service",
        managed_by="external-mcp",
        url_env="",
        token_env="",
        description="test",
    )
    removed, status = ensure_core.ensure(written, target, enabled=False)
    assert status == "removed:example-service"
    servers = yaml.safe_load(removed)["mcp_servers"]
    assert "example-service" not in servers
    assert "zotero" in servers
