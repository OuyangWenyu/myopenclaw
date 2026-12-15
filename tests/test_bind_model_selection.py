"""binder 的模型参数化：默认仍是 deepseek-flash，显式传入时按 provider 渲染。

与之配套的 console 侧代码在 agent-user-system；这里只钉住「写进
profiles/<id>/config.yaml 的 model 段」这一层，避免两侧各写一套默认值。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "bind_agent.py"


def _load():
    spec = importlib.util.spec_from_file_location("bind_agent_model", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolve annotations through sys.modules[cls.__module__].
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def bind_agent():
    return _load()


def _model_block(text: str) -> str:
    start = text.index("model:")
    end = text.index("fallback_providers:")
    return text[start:end]


def test_default_config_keeps_deepseek(bind_agent):
    block = _model_block(bind_agent._profile_config(None))
    assert "default: deepseek-flash" in block
    assert "provider: deepseek" in block
    assert "base_url: https://api.deepseek.com" in block


def test_model_payload_is_rendered(bind_agent):
    block = _model_block(
        bind_agent._profile_config(
            {
                "id": "qwen-plus",
                "hermes_provider": "alibaba-cn",
                "base_url": "https://ws.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
            }
        )
    )
    assert "default: qwen-plus" in block
    assert "provider: alibaba-cn" in block
    assert "base_url: https://ws.cn-beijing.maas.aliyuncs.com/compatible-mode/v1" in block


def test_partial_or_invalid_payload_falls_back_per_field(bind_agent):
    block = _model_block(
        bind_agent._profile_config(
            {"id": "qwen-plus", "hermes_provider": "", "base_url": None}
        )
    )
    assert "default: qwen-plus" in block
    # 空值/None 必须回退到默认 provider 与 base_url，不能渲染出空行
    assert "provider: deepseek" in block
    assert "base_url: https://api.deepseek.com" in block


def test_materialize_profile_writes_the_chosen_model(tmp_path, bind_agent):
    record = bind_agent.materialize_profile(
        tmp_path,
        bind_agent.Credential("cli_test", "secret", "ou_test", "feishu"),
        model_env={"DASHSCOPE_API_KEY": "sk-test", "GLM_API_KEY": ""},
        profile_id="aabbccdd",
        create_home=True,
        owner_id="testowner",
        model={
            "id": "deepseek-v4.1-flash-1017",
            "hermes_provider": "alibaba-cn",
            "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        },
    )
    config = Path(record["profile_dir"]) / "config.yaml"
    block = _model_block(config.read_text(encoding="utf-8"))
    assert "default: deepseek-v4.1-flash-1017" in block
    assert "provider: alibaba-cn" in block


def test_model_env_reads_the_aliyun_key(bind_agent, tmp_path):
    """DASHSCOPE_API_KEY must survive load_model_env, otherwise an Aliyun-only
    account is rejected as if it had no key at all."""
    env = tmp_path / "model.env"
    env.write_text("DASHSCOPE_API_KEY=sk-ws-a.b.c\nGLM_API_KEY=\n", encoding="utf-8")
    loaded = bind_agent.load_model_env(env)
    assert loaded["DASHSCOPE_API_KEY"] == "sk-ws-a.b.c"
    assert loaded["DEEPSEEK_API_KEY"] == ""


def test_node_script_forwards_the_model_payload():
    """console 把 model 放进 job JSON，node 必须转交给 binder 的 stdin。"""
    source = (REPO_ROOT / "scripts" / "feishu_register_app.mjs").read_text(encoding="utf-8")
    assert "model: job.model" in source
    assert "request.model ? { model: request.model } : {}" in source