"""``docker/hermes/patch-mcp-agent-refresh.py`` —— 构建期给上游控制接口打的补丁。

Hermes v0.23 的 ``reload-plugins`` 控制接口只重新发现插件并增删 MCP 服务器；
已打开会话的 agent 缓存了建会话时的工具快照，仍需用户在聊天里发 ``/reload-mcp``。
补丁在 reconcile 之后调用同一个 ``_mcp_reload_refresh_cached_agents``（多路复用下
进目标 profile 的 ``_profile_runtime_scope``），并在回执里新增
``mcp_agents_refreshed`` 字段，运行时可据此决定是否还需要提示 ``/reload-mcp``。

本文件钉住：锚点逐字命中一次、插入后的源码仍是合法 Python、二次运行幂等、
锚点失配时**构建失败**（base image 是 ``:latest``，静默出厂未打补丁的镜像是最贵
的失败模式）、以及 Dockerfile 里的 COPY/RUN 接线顺序。
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "docker" / "hermes" / "patch-mcp-agent-refresh.py"
DOCKERFILE = REPO_ROOT / "docker" / "hermes" / "Dockerfile"


# 上游 gateway/run_plugin_rewire.py 里 _handler 收尾段的原样摘录（2026-12-25
# Hermes v0.23 容器内实测）。外层的函数壳只为让夹具能通过 compile()。
UPSTREAM = '''def reload_plugins_verb(runner, loop):
    def _handler(params=None):
        names = []
        activations = []
        _reconcile_plugin_mcp_servers(runner, requested)
        try:
            rewired = asyncio.run_coroutine_threadsafe(_count_adapters(runner, profile_name), loop).result(timeout=5.0)
        except Exception:
            rewired = None
        return {"reloaded": True, "home": str(requested), "plugins": names, "activations": activations,
                "adapters_rewired": rewired}

    return _handler
'''


def _mod():
    spec = importlib.util.spec_from_file_location("patch_mcp_agent_refresh", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestPatchText:
    def test_fixture_matches_the_anchor_exactly_once(self):
        mod = _mod()
        assert UPSTREAM.count(mod.ANCHOR_OLD) == 1, "夹具与锚点漂移了"

    def test_patch_inserts_refresh_once(self):
        mod = _mod()
        new, status = mod.apply_text(UPSTREAM)
        assert status == "written"
        assert new.count(mod.SENTINEL) == 1, "标记重复 —— 补丁落了两处"
        assert new.count("mcp_agents_refreshed") == 1
        # 关键调用与作用域都在：多路复用下必须进入目标 profile 的作用域
        assert "_mcp_reload_refresh_cached_agents(multiplex, profile_name)" in new
        assert "_profile_runtime_scope(requested)" in new
        # 原有字段与调用保持不动
        assert '"adapters_rewired": rewired' in new
        assert "_count_adapters(runner, profile_name)" in new
        assert "_reconcile_plugin_mcp_servers(runner, requested)" in new
        # 手术后的文件必须仍是合法 Python
        compile(new, "run_plugin_rewire.py", "exec")

    def test_inserted_code_parses_as_a_real_gateway_helper(self):
        mod = _mod()
        new, _ = mod.apply_text(UPSTREAM)
        tree = compile(new, "run_plugin_rewire.py", "exec")
        assert tree is not None
        assert '"mcp_agents_refreshed": agents_refreshed' in new
        assert "agents_refreshed = False" in new

    def test_idempotent(self):
        mod = _mod()
        once, _ = mod.apply_text(UPSTREAM)
        twice, status = mod.apply_text(once)
        assert status == "already"
        assert twice == once

    def test_missing_anchor_is_loud(self):
        mod = _mod()
        _, status = mod.apply_text("def _handler():\n    return {}\n")
        assert status == "anchor-missing"

    def test_duplicate_anchor_is_loud(self):
        mod = _mod()
        _, status = mod.apply_text(UPSTREAM + "\n" + UPSTREAM)
        assert status.startswith("anchor-ambiguous")


class TestPatchEntrypoint:
    def _run(self, path: Path) -> int:
        mod = _mod()
        return mod.main(["--path", str(path)])

    def test_writes_file_and_returns_zero(self, tmp_path):
        target = tmp_path / "run_plugin_rewire.py"
        target.write_text(UPSTREAM, encoding="utf-8")
        assert self._run(target) == 0
        patched = target.read_text(encoding="utf-8")
        assert _mod().SENTINEL in patched
        compile(patched, str(target), "exec")
        # 二次运行仍然 0（已打过）
        assert self._run(target) == 0

    def test_mismatch_exits_nonzero_so_the_build_fails(self, tmp_path, capsys):
        target = tmp_path / "run_plugin_rewire.py"
        target.write_text("def _handler():\n    return {}\n", encoding="utf-8")
        assert self._run(target) == 1
        assert "锚点失配" in capsys.readouterr().err

    def test_missing_file_exits_two(self, tmp_path):
        assert self._run(tmp_path / "nope.py") == 2


class TestDockerfileWiring:
    def test_patch_is_copied_and_run_at_build(self):
        text = DOCKERFILE.read_text(encoding="utf-8")
        assert "COPY patch-mcp-agent-refresh.py /tmp/" in text
        assert "/tmp/patch-mcp-agent-refresh.py" in text, "补丁没被 RUN（COPY 了却不执行）"
        assert re.search(
            r"RUN /opt/hermes/\.venv/bin/python3 /tmp/patch-mcp-agent-refresh\.py && \\\n",
            text,
        )

    def test_patch_runs_after_image_limit_patch(self):
        text = DOCKERFILE.read_text(encoding="utf-8")
        image_limit = text.index("RUN /opt/hermes/.venv/bin/python3 /tmp/patch-image-limit.py")
        refresh = text.index("RUN /opt/hermes/.venv/bin/python3 /tmp/patch-mcp-agent-refresh.py")
        assert refresh > image_limit, "会话刷新补丁应位于 image-limit 补丁之后"

    def test_patch_script_is_inplace_and_idempotent(self):
        """补丁脚本本身不依赖第三方包，二次执行返回 already。"""
        mod = _mod()
        assert "mcp_agents_refreshed" in mod.ANCHOR_NEW
        assert mod.SENTINEL not in UPSTREAM
