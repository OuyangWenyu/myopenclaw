#!/usr/bin/env python3
# [myopenclaw] Build-time text surgery on the upstream Hermes image:
# make the control-socket ``reload-plugins`` verb refresh cached agent tool
# snapshots, so a hot-attached MCP server is visible to already-open sessions
# without a manual ``/reload-mcp``.
#
# 现状（Hermes v0.23）：``gateway/run_plugin_rewire.py::reload_plugins_verb`` 的
# 控制接口处理器只做三件事 —— 重新发现插件、``_reconcile_plugin_mcp_servers``
# 增删 MCP 服务器、数一遍适配器。已打开会话的 agent 在 build 时缓存了工具快照，
# 仅增删服务器不会让下一轮看到新工具（``/reload-mcp`` 里才调用
# ``_mcp_reload_refresh_cached_agents``）。
#
# 补法：在 reconcile 之后、``_count_adapters`` 之前，调用同一个缓存刷新助手
# （多路复用下进 ``_profile_runtime_scope(requested)``，与 ``/reload-mcp`` 路径
# 一致），并把结果放进回执的 ``mcp_agents_refreshed`` 字段 —— 运行时可据此判断
# 是否已热刷新、还是需要提示用户手动 ``/reload-mcp``（旧镜像/未打补丁）。
#
# 纯增量：只新增回执字段与刷新动作，不改变既有返回字段和调用方语义。
#
# Runs inside ``docker compose build hermes``. Base image is
# ``nousresearch/hermes-agent:latest`` (unpinned) — the anchor must occur EXACTLY
# ONCE, and any mismatch exits non-zero so the BUILD fails loudly instead of
# silently shipping an unpatched image. Idempotent: a second run on an
# already-patched file exits 0.
#
# Contract with tests/test_hermes_mcp_agent_refresh_patch.py:
#   - ANCHOR_OLD / ANCHOR_NEW / SENTINEL are imported by the test to build its
#     fixture; changing them here means updating the fixture there.
#   - SENTINEL is the idempotency marker; it must stay unique in the file.

import argparse
import os
import shutil
import sys
from pathlib import Path

DEFAULT_PATH = "/opt/hermes/gateway/run_plugin_rewire.py"

SENTINEL = "[myopenclaw] refresh cached agent tools after reload-plugins"

# 上游 ``_handler`` 的收尾整段（reconcile → 数适配器 → 返回回执）。锚点带上首尾
# 行，必须恰好命中一次。
ANCHOR_OLD = '''        _reconcile_plugin_mcp_servers(runner, requested)
        try:
            rewired = asyncio.run_coroutine_threadsafe(_count_adapters(runner, profile_name), loop).result(timeout=5.0)
        except Exception:
            rewired = None
        return {"reloaded": True, "home": str(requested), "plugins": names, "activations": activations,
                "adapters_rewired": rewired}
'''

ANCHOR_NEW = f'''        _reconcile_plugin_mcp_servers(runner, requested)
        # {SENTINEL}
        # reconcile reconnects servers but open sessions keep their build-time
        # tool snapshot until a cached-agent refresh (same helper /reload-mcp
        # calls). Do it here so the control socket alone is enough; report the
        # outcome so callers can tell whether an open chat sees the new tools.
        multiplex = bool(getattr(getattr(runner, "config", None), "multiplex_profiles", False))
        agents_refreshed = False
        try:
            async def _refresh_cached_agents() -> None:
                if multiplex:
                    from gateway.run import _profile_runtime_scope
                    with _profile_runtime_scope(requested):
                        runner._mcp_reload_refresh_cached_agents(multiplex, profile_name)
                else:
                    runner._mcp_reload_refresh_cached_agents(multiplex, profile_name)

            asyncio.run_coroutine_threadsafe(_refresh_cached_agents(), loop).result(timeout=5.0)
            agents_refreshed = True
        except Exception:
            agents_refreshed = False
        try:
            rewired = asyncio.run_coroutine_threadsafe(_count_adapters(runner, profile_name), loop).result(timeout=5.0)
        except Exception:
            rewired = None
        return {{"reloaded": True, "home": str(requested), "plugins": names, "activations": activations,
                "adapters_rewired": rewired, "mcp_agents_refreshed": agents_refreshed}}
'''


def apply_text(text: str) -> tuple[str, str]:
    """返回 ``(新文本, 状态)``；状态为 ``written`` / ``already`` / ``anchor-missing``。"""
    if SENTINEL in text:
        return text, "already"
    count = text.count(ANCHOR_OLD)
    if count == 0:
        return text, "anchor-missing"
    if count > 1:
        return text, f"anchor-ambiguous:{count}"
    return text.replace(ANCHOR_OLD, ANCHOR_NEW, 1), "written"


def apply_file(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    new_text, status = apply_text(text)
    if status == "written":
        tmp = path.with_name(path.name + ".myopenclaw-tmp")
        tmp.write_text(new_text, encoding="utf-8")
        os.replace(tmp, path)
        shutil.rmtree(path.parent / "__pycache__", ignore_errors=True)
    return status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", type=Path, default=Path(DEFAULT_PATH))
    args = parser.parse_args(argv)

    path: Path = args.path
    if not path.is_file():
        print(f"[patch-mcp-agent-refresh] 目标文件不存在: {path}", file=sys.stderr)
        return 2
    status = apply_file(path)
    if status == "written":
        print(f"[patch-mcp-agent-refresh] patched OK ({path})")
        return 0
    if status == "already":
        print("[patch-mcp-agent-refresh] already patched — nothing to do")
        return 0
    # 锚点失配 = 上游改了这段代码，必须让 BUILD 失败，不能静默出厂未打补丁的镜像
    print(
        f"[patch-mcp-agent-refresh] 锚点失配（{status}）—— 上游 run_plugin_rewire.py 结构变了，"
        f"请重新对齐 ANCHOR_OLD 后再构建",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
