"""创建助手时把"验证期间收到的消息"预置进 Feishu 去重表。

背景（2026-12-09 实测）：验证码由独立监听器在网关启动前收取；监听器关闭后
飞书会重投这些事件，刚上线的网关把它们当普通消息，于是助手"回答"了验证码
（还跑了一条 shell 命令去分析那串 hex）。Hermes 的飞书适配器会跳过
``feishu_seen_message_ids.json`` 里的消息 id（TTL 24h），所以只要在网关启动前
把监听器见过的所有 id 写进去，重投就会被丢弃。

第一版实现取错了字段路径（``event.event.message.message_id``，SDK 实际把事件
平铺成 ``event.message.*``），导致一条都没写进去——本文件的用例同时钉住
字段路径与批量写入。
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "bind_agent.py"
PROOF_ID = "om_x100b7eb8e1d9e8a0c32def0f979432d"
OTHER_ID = "om_x100b7eb8ff3884a4c42f357071ed8b0"


def _load():
    spec = importlib.util.spec_from_file_location("bind_agent_seen", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def bind_agent():
    return _load()


def _materialize(bind_agent, tmp_path, **kwargs):
    return bind_agent.materialize_profile(
        tmp_path,
        bind_agent.Credential("cli_test", "secret", "ou_test", "feishu"),
        model_env={"DEEPSEEK_API_KEY": "sk-test", "GLM_API_KEY": ""},
        profile_id="aabbccdd",
        create_home=True,
        owner_id="owner1",
        **kwargs,
    )


def _seen(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))["message_ids"]


def test_every_proof_window_message_is_seeded(bind_agent, tmp_path):
    record = _materialize(bind_agent, tmp_path, challenge_message_ids=[PROOF_ID, OTHER_ID])
    seen_file = Path(record["profile_dir"]) / "feishu_seen_message_ids.json"
    assert seen_file.is_file(), "去重表必须随 profile 一起产生"
    entries = _seen(seen_file)
    assert set(entries) == {PROOF_ID, OTHER_ID}
    assert all(isinstance(value, (int, float)) for value in entries.values())
    profile = Path(record["profile_dir"])
    for name in ("config.yaml", ".env", "SOUL.md", "gateway_state.json"):
        assert (profile / name).is_file(), name


def test_no_seed_without_proof_messages(bind_agent, tmp_path):
    record = _materialize(bind_agent, tmp_path)
    seen_file = Path(record["profile_dir"]) / "feishu_seen_message_ids.json"
    assert not seen_file.exists(), "没有验证消息时不应凭空写文件"


@pytest.mark.parametrize("bad", ["", "short", "has space", "x" * 200, None, 123])
def test_invalid_message_ids_are_filtered(bind_agent, tmp_path, bad):
    record = _materialize(bind_agent, tmp_path, challenge_message_ids=[bad])
    seen_file = Path(record["profile_dir"]) / "feishu_seen_message_ids.json"
    assert not seen_file.exists()


def test_valid_ids_survive_alongside_invalid_ones(bind_agent, tmp_path):
    record = _materialize(
        bind_agent, tmp_path, challenge_message_ids=[PROOF_ID, "bad id", OTHER_ID]
    )
    entries = _seen(Path(record["profile_dir"]) / "feishu_seen_message_ids.json")
    assert set(entries) == {PROOF_ID, OTHER_ID}


def test_existing_entries_are_preserved(bind_agent, tmp_path):
    """幂等：已有去重表时只追加，不清空历史。"""
    target = tmp_path / "profiles" / "aabbccdd"
    target.mkdir(parents=True)
    (target / "feishu_seen_message_ids.json").write_text(
        json.dumps({"message_ids": {"om_existing0000001": 1796786949.6}}),
        encoding="utf-8",
    )
    bind_agent._seed_seen_message_ids(target, [PROOF_ID])
    entries = _seen(target / "feishu_seen_message_ids.json")
    assert entries["om_existing0000001"] == 1796786949.6
    assert PROOF_ID in entries


def test_corrupt_file_is_replaced_not_fatal(bind_agent, tmp_path):
    target = tmp_path
    (target / "feishu_seen_message_ids.json").write_text("{not json", encoding="utf-8")
    bind_agent._seed_seen_message_ids(target, [PROOF_ID])
    assert PROOF_ID in _seen(target / "feishu_seen_message_ids.json")


def test_listener_reads_the_flat_event_shape():
    """SDK 把事件平铺成 ``{event_type, message, sender, ...}``。

    第一版实现写的是 ``event.event.message.message_id``，永远取不到值，
    去重表于是为空——正是"助手仍然回复"的直接原因。
    """
    scanner = (REPO_ROOT / "scripts" / "feishu_scan_owner.mjs").read_text(encoding="utf-8")
    assert "export function eventMessageId(event)" in scanner
    assert "event?.message?.message_id ?? event?.event?.message?.message_id" in scanner
    assert "message_ids: [...seenMessageIds]" in scanner


def test_message_id_extraction_runs_in_node(tmp_path):
    """真跑 node：平铺事件取得到 id，缺失/非法值返回 null。"""
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        pytest.skip("node 不可用")
    script = tmp_path / "probe.mjs"
    scanner_url = (REPO_ROOT / "scripts" / "feishu_scan_owner.mjs").as_uri()
    script.write_text(
        "import { eventMessageId } from "
        f"{scanner_url!r};\n"
        "const flat = { event_type: 'im.message.receive_v1', message: { message_id: 'om_flat0001' } };\n"
        "const nested = { event_type: 'im.message.receive_v1', event: { message: { message_id: 'om_nested01' } } };\n"
        "console.log(JSON.stringify([\n"
        "  eventMessageId(flat),\n"
        "  eventMessageId(nested),\n"
        "  eventMessageId({ event_type: 'x' }),\n"
        "  eventMessageId({ message: { message_id: 42 } }),\n"
        "]));\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [node, str(script)], capture_output=True, text=True, timeout=60, check=False
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.strip().splitlines()[-1]) == [
        "om_flat0001",
        "om_nested01",
        None,
        None,
    ]


def test_node_scripts_forward_every_seen_message_id():
    register = (REPO_ROOT / "scripts" / "feishu_register_app.mjs").read_text(encoding="utf-8")
    assert "challengeMessageIds: verified.message_ids" in register
    assert "challenge_message_ids: request.challengeMessageIds" in register