"""守卫：MCP key 必须以**裸值**写进 profile 的 .env。

背景（线上事故，2026-12-08）：`config_and_env` 曾用 `json.dumps(key)` 写 env 行，
得到 `AGENT_USER_YUQUE_MCP_KEY="f1bcc…"`。写完之后用 `dotenv_values()` 回读校验 ——
python-dotenv 会剥掉引号，所以校验通过。但 Hermes 网关展开 `${VAR}` 占位符时**不剥引号**，
于是请求头变成 `Authorization: Bearer "f1bcc…"`，MCP 服务端判为无效 → 401，
助手的工具列表变成 0、且进入 retry cooldown，表现为“这助手用不了”。

这组测试钉两件事：
1. 写入是裸值（不带 JSON 引号）；
2. 有一个**不剥引号**的严格读取器，能当场发现带引号的旧值。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "manage_assistant_git_mcp.py"

KEY = "f1bcc3f8d2cfd72b2124df7c9e8a5b60"  # 32 位，与真实 key 同形


def _load():
    spec = importlib.util.spec_from_file_location("manage_assistant_git_mcp_env", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def mc():
    return _load()


class TestBareWrite:
    def test_appends_without_quotes(self, mc):
        out = mc.append_env_secret("", "AGENT_USER_YUQUE_MCP_KEY", KEY)
        assert out == f"AGENT_USER_YUQUE_MCP_KEY={KEY}\n"
        assert '"' not in out

    def test_keeps_existing_lines_and_fixes_missing_newline(self, mc):
        out = mc.append_env_secret("A=1", "K", KEY)
        assert out.startswith("A=1\n")
        assert out.endswith(f"K={KEY}\n")

    @pytest.mark.parametrize("bad", ['has space', 'has"quote', "has'quote", "has#hash", "has\\slash"])
    def test_refuses_values_that_cannot_be_bare(self, mc, bad):
        with pytest.raises(ValueError, match="invalid_git_mcp_key"):
            mc.append_env_secret("", "K", bad)

    def test_refuses_short_or_empty(self, mc):
        for bad in ("", "short"):
            with pytest.raises(ValueError, match="invalid_git_mcp_key"):
                mc.append_env_secret("", "K", bad)


class TestStrictReader:
    def test_reads_quoted_value_verbatim(self, mc):
        # 这正是事故现场的形态：dotenv 会说它是好的，严格读取器能看见引号。
        text = f'K="{KEY}"\n'
        assert mc.raw_env_value(text, "K") == f'"{KEY}"'

    def test_reads_bare_value(self, mc):
        assert mc.raw_env_value(f"K={KEY}\n", "K") == KEY

    def test_reads_export_form(self, mc):
        assert mc.raw_env_value(f"export K={KEY}\n", "K") == KEY

    def test_missing_returns_none(self, mc):
        assert mc.raw_env_value("A=1\n", "K") is None


class TestRewriteLegacyQuotedLine:
    def test_drop_then_append_yields_bare_value(self, mc):
        legacy = f'A=1\nK="{KEY}"\nB=2\n'
        rewritten = mc.append_env_secret(mc.drop_env_secret(legacy, "K"), "K", KEY)
        assert mc.raw_env_value(rewritten, "K") == KEY
        assert re_line(rewritten, "K") == f"K={KEY}"
        # 无关行不受影响
        assert "A=1" in rewritten and "B=2" in rewritten

    def test_drop_handles_export_and_bare(self, mc):
        assert mc.drop_env_secret(f"export K={KEY}\n", "K") == ""
        assert mc.drop_env_secret(f"K={KEY}\n", "K") == ""


def re_line(text, name):
    prefix = name + "="
    for line in text.splitlines():
        if line.startswith(prefix):
            return line
    return None


def test_writer_no_longer_json_quotes_keys():
    """源码级守卫：任何人重新引入 `json.dumps(key)` 都会红。"""
    source = SCRIPT.read_text(encoding="utf-8")
    assert "json.dumps(key)" not in source
    assert "append_env_secret(updated_env, key_name, key)" in source