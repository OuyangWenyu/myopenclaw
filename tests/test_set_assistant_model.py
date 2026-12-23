"""助手级切换模型（P2）：只换 model 段，绝不碰到 mcp_servers 等既有配置。

这些用例全部是纯函数级（不连 docker），因为真正的风险是"写坏别人的配置"，
不是容器编排。CLI 编排部分由用户在真实环境验收。
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "set_assistant_model.py"

OLD_CONFIG = """\
_config_version: 52
model:
  default: deepseek-flash
  provider: deepseek
  base_url: https://api.deepseek.com
fallback_providers:
  - zai
fallback_model:
  provider: zai
  model: glm-5.3-flash
agent:
  reasoning_overrides:
    glm-5.3-flash: low
mcp_servers:
  agent-user-yuque:
    url: http://10.48.0.81:18001/mcp
    headers:
      Authorization: Bearer ${AGENT_USER_YUQUE_MCP_KEY}
    enabled: true
memory:
  memory_enabled: true
  provider: builtin
"""

OLD_ENV = """\
DEEPSEEK_API_KEY=sk-deepseek-key-000000000000000000
DASHSCOPE_API_KEY=
GLM_API_KEY=
HERMES_PROFILE=a1b2c3d4
FEISHU_APP_ID=cli_x
"""

ALIYUN = {
    "hermes_provider": "alibaba-cn",
    "model_id": "deepseek-v4.1-flash-1017",
    "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
}


def _load():
    spec = importlib.util.spec_from_file_location("set_assistant_model", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def mod():
    return _load()


class TestModelBlock:
    def test_replaces_only_the_model_block(self, mod):
        new = mod.replace_model_block(
            OLD_CONFIG, ALIYUN["model_id"], ALIYUN["hermes_provider"], ALIYUN["base_url"]
        )
        assert "default: deepseek-v4.1-flash-1017" in new
        assert "provider: alibaba-cn" in new
        assert ALIYUN["base_url"] in new
        # 其他段一律原样保留
        assert "mcp_servers:" in new
        assert "agent-user-yuque" in new
        assert "memory:\n  memory_enabled: true" in new
        assert "_config_version: 52" in new
        # 旧值不能残留
        assert "default: deepseek-flash" not in new

    def test_missing_block_is_refused(self, mod):
        with pytest.raises(mod.SwapError, match="model_block_missing"):
            mod.replace_model_block("_config_version: 52\n", "m", "deepseek", "https://x")

    def test_invalid_values_are_refused(self, mod):
        for bad in ("", "  ", "a\nb"):
            with pytest.raises(mod.SwapError):
                mod.render_model_block(bad, "deepseek", "https://x")


class TestValidation:
    def test_validation_passes_for_a_clean_swap(self, mod):
        new = mod.replace_model_block(
            OLD_CONFIG, ALIYUN["model_id"], ALIYUN["hermes_provider"], ALIYUN["base_url"]
        )
        mod.validate_swap(OLD_CONFIG, new, model_id=ALIYUN["model_id"])

    def test_validation_catches_a_dropped_section(self, mod):
        stripped = OLD_CONFIG.split("mcp_servers:")[0]  # 模拟"整份重渲染"把 MCP 抹掉
        new = mod.replace_model_block(
            OLD_CONFIG, ALIYUN["model_id"], ALIYUN["hermes_provider"], ALIYUN["base_url"]
        )
        with pytest.raises(mod.SwapError, match="config_top_level_changed"):
            mod.validate_swap(stripped, new, model_id=ALIYUN["model_id"])

    def test_validation_catches_a_changed_mcp_value(self, mod):
        new = mod.replace_model_block(
            OLD_CONFIG, ALIYUN["model_id"], ALIYUN["hermes_provider"], ALIYUN["base_url"]
        ).replace("http://10.48.0.81:18001/mcp", "http://evil/mcp")
        with pytest.raises(mod.SwapError, match="config_section_changed:mcp_servers"):
            mod.validate_swap(OLD_CONFIG, new, model_id=ALIYUN["model_id"])


class TestEnvKey:
    def test_key_is_written_bare(self, mod):
        key = "sk-ws-H.YYYLRID.LC6P.MEUxxxx"
        env = mod.upsert_env_key(OLD_ENV, "DASHSCOPE_API_KEY", key)
        assert f"DASHSCOPE_API_KEY={key}\n" in env
        assert '"' + key not in env
        assert mod._raw_env_value(env, "DASHSCOPE_API_KEY") == key
        # 其他行不受影响
        assert "HERMES_PROFILE=a1b2c3d4" in env
        assert "DEEPSEEK_API_KEY=sk-deepseek-key-000000000000000000" in env

    def test_existing_line_is_replaced_not_duplicated(self, mod):
        env = mod.upsert_env_key(OLD_ENV, "DASHSCOPE_API_KEY", "sk-new-000000000000000000")
        assert env.count("DASHSCOPE_API_KEY=") == 1

    @pytest.mark.parametrize("bad", ['has space', 'has"quote', "has#hash", "x\ny"])
    def test_unsafe_keys_are_refused(self, mod, bad):
        with pytest.raises(mod.SwapError, match="invalid_model_key"):
            mod.upsert_env_key(OLD_ENV, "DASHSCOPE_API_KEY", bad)


class TestPlanSwap:
    def test_plan_returns_summary_and_keeps_mcp(self, mod):
        new_config, new_env, summary = mod.plan_swap(
            OLD_CONFIG,
            OLD_ENV,
            hermes_provider=ALIYUN["hermes_provider"],
            model_id=ALIYUN["model_id"],
            base_url=ALIYUN["base_url"],
            key="sk-ws-H.YYYLRID.LC6P.MEUxxxx",
        )
        assert summary["key_written"] is True
        assert summary["hermes_provider"] == "alibaba-cn"
        assert "mcp_servers:" in new_config
        assert "DASHSCOPE_API_KEY=sk-ws-H.YYYLRID.LC6P.MEUxxxx" in new_env

    def test_plan_without_key_leaves_env_untouched(self, mod):
        _config, new_env, summary = mod.plan_swap(
            OLD_CONFIG,
            OLD_ENV,
            hermes_provider=ALIYUN["hermes_provider"],
            model_id=ALIYUN["model_id"],
            base_url=ALIYUN["base_url"],
            key=None,
        )
        assert summary["key_written"] is False
        assert new_env == OLD_ENV

    def test_plan_refuses_unknown_provider_with_key(self, mod):
        with pytest.raises(mod.SwapError, match="unknown_model_provider"):
            mod.plan_swap(
                OLD_CONFIG,
                OLD_ENV,
                hermes_provider="gemini",
                model_id="x",
                base_url="https://x",
                key="sk-000000000000000000",
            )


def test_switch_refuses_a_bad_assistant_id(tmp_path, mod):
    with pytest.raises(mod.SwapError, match="invalid_assistant_id"):
        mod.switch(tmp_path, "NOTHEX!!", hermes_provider="deepseek",
                   model_id="m", base_url="https://x", key=None, verify=False)


class TestSwitchOrchestration:
    """switch() 的编排（写→重载→等待→探测→失败回滚），用桩替代 docker。"""

    def _wire(self, monkeypatch, mod, tmp_path, *, verify_error=None, serve_error=None):
        state = {
            "config": OLD_CONFIG,
            "env": OLD_ENV,
            "writes": [],   # (config, env, suffix, backup)
            "rescans": 0,
            "verified": 0,
        }

        monkeypatch.setattr(mod, "pool_home", lambda root, aid: tmp_path)
        monkeypatch.setattr(mod, "pool_container", lambda home: "hermes-pool-test")
        monkeypatch.setattr(
            mod, "read_profile",
            lambda container, aid: {"config.yaml": state["config"], ".env": state["env"]},
        )

        def write_profile(container, aid, config, env, *, suffix, backup):
            state["writes"].append((config, env, suffix, backup))
            if backup:  # 首次写盘才改状态；回滚那次不覆盖"已写"的事实
                state["config"], state["env"] = config, env

        monkeypatch.setattr(mod, "write_profile", write_profile)
        monkeypatch.setattr(mod, "reload_profile", lambda container, aid: state.__setitem__(
            "rescans", state["rescans"] + 1
        ) or {"unserve": {"unserved": aid}, "serve": {"served": aid}})

        def wait_ready(container, aid, *, timeout=90):
            if serve_error:
                raise serve_error

        monkeypatch.setattr(mod, "wait_ready", wait_ready)

        def verify_config(container, aid, *, model_id, hermes_provider):
            state["verified"] += 1
            if verify_error:
                raise verify_error

        monkeypatch.setattr(mod, "verify_config", verify_config)
        return state

    def test_success_path(self, monkeypatch, tmp_path, mod):
        if not (tmp_path / "profiles" / "a1b2c3d4").is_dir():
            (tmp_path / "profiles" / "a1b2c3d4").mkdir(parents=True)
        state = self._wire(monkeypatch, mod, tmp_path)
        record = mod.switch(
            tmp_path, "a1b2c3d4",
            hermes_provider=ALIYUN["hermes_provider"],
            model_id=ALIYUN["model_id"],
            base_url=ALIYUN["base_url"],
            key="sk-ws-H.YYYLRID.LC6P.MEUxxxx",
            verify=True,
        )
        assert record["key_written"] is True
        assert record["container"] == "hermes-pool-test"
        assert state["rescans"] == 1 and state["verified"] == 1
        # 备份一次、写一次
        assert len(state["writes"]) == 1 and state["writes"][0][3] is True
        assert "mcp_servers:" in state["config"]
        assert record["backup_suffix"].startswith(".bak-model-")

    def test_verify_failure_rolls_back(self, monkeypatch, tmp_path, mod):
        (tmp_path / "profiles" / "a1b2c3d4").mkdir(parents=True)
        state = self._wire(
            monkeypatch, mod, tmp_path, verify_error=mod.SwapError("hermes_exit_1")
        )
        with pytest.raises(mod.SwapError, match="hermes_exit_1"):
            mod.switch(
                tmp_path, "a1b2c3d4",
                hermes_provider=ALIYUN["hermes_provider"],
                model_id=ALIYUN["model_id"],
                base_url=ALIYUN["base_url"],
                key="sk-ws-H.YYYLRID.LC6P.MEUxxxx",
                verify=True,
            )
        # 回滚写回原字节 + 再重载一次
        assert len(state["writes"]) == 2
        rolled_back = state["writes"][-1]
        assert rolled_back[0] == OLD_CONFIG and rolled_back[1] == OLD_ENV
        assert rolled_back[3] is False
        assert state["rescans"] == 2

    def test_pending_serve_continues_to_wait_ready_without_rollback(self, monkeypatch, tmp_path, mod):
        (tmp_path / "profiles" / "a1b2c3d4").mkdir(parents=True)
        original_reload_profile = mod.reload_profile
        state = self._wire(monkeypatch, mod, tmp_path)
        # Exercise the real reload_profile answer check instead of _wire's stub.
        monkeypatch.setattr(mod, "reload_profile", original_reload_profile)
        pending = {
            "unserve": {"unserved": "a1b2c3d4"},
            "serve": {"pending": True, "served_profiles": ["a1b2c3d4"]},
        }
        calls = []
        monkeypatch.setattr(
            mod, "docker",
            lambda *args, **kwargs: calls.append(args[2:]) or json.dumps(pending),
        )
        record = mod.switch(
            tmp_path, "a1b2c3d4",
            hermes_provider=ALIYUN["hermes_provider"],
            model_id=ALIYUN["model_id"],
            base_url=ALIYUN["base_url"],
            key=None,
            verify=True,
        )
        # The pending answer is accepted: one write, then wait_ready + verify (no rollback reload).
        assert record["assistant_id"] == "a1b2c3d4"
        assert len(calls) == 1
        assert len(state["writes"]) == 1
        assert state["verified"] == 1

    def test_not_served_rolls_back(self, monkeypatch, tmp_path, mod):
        (tmp_path / "profiles" / "a1b2c3d4").mkdir(parents=True)
        state = self._wire(
            monkeypatch, mod, tmp_path, serve_error=mod.SwapError("profile_not_served_after_swap")
        )
        with pytest.raises(mod.SwapError, match="profile_not_served_after_swap"):
            mod.switch(
                tmp_path, "a1b2c3d4",
                hermes_provider=ALIYUN["hermes_provider"],
                model_id=ALIYUN["model_id"],
                base_url=ALIYUN["base_url"],
                key=None,
                verify=False,
            )
        assert state["writes"][-1][0] == OLD_CONFIG
        assert state["verified"] == 0


class TestReloadProfilePending:
    """Hermes returns pending when serve outlives its 5s control wait."""

    def _reload(self, monkeypatch, mod, answer):
        monkeypatch.setattr(mod, "docker", lambda *args, **kwargs: json.dumps(answer))
        return mod.reload_profile("hermes-pool-test", "a1b2c3d4")

    def test_pending_serve_is_accepted_as_in_progress(self, monkeypatch, mod):
        answer = {
            "unserve": {"unserved": "a1b2c3d4"},
            "serve": {"pending": True, "served_profiles": ["a1b2c3d4"]},
        }
        assert self._reload(monkeypatch, mod, answer) == answer

    def test_serve_error_still_refused(self, monkeypatch, mod):
        answer = {
            "unserve": {"unserved": "a1b2c3d4"},
            "serve": {"error": "profile was removed or parked during startup"},
        }
        with pytest.raises(mod.SwapError, match="gateway_reload_serve_not_confirmed"):
            self._reload(monkeypatch, mod, answer)

    def test_incomplete_unserve_still_refused(self, monkeypatch, mod):
        answer = {
            "unserve": {"pending": True},
            "serve": {"pending": True},
        }
        with pytest.raises(mod.SwapError, match="gateway_reload_unserved_not_confirmed"):
            self._reload(monkeypatch, mod, answer)
