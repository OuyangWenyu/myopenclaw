"""Apply, reload, detach, status, and CLI tests for external MCP runtime.

Run: uv run --with pytest --with pyyaml pytest tests/test_external_mcp_apply.py -q
"""

from __future__ import annotations

import importlib.util
import json
import stat
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml


def _load_helpers():
    module = sys.modules.get("external_mcp_test_helpers")
    if module is not None:
        return module
    path = Path(__file__).resolve().parent / "external_mcp_helpers.py"
    spec = importlib.util.spec_from_file_location("external_mcp_test_helpers", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


helpers = _load_helpers()
mod = helpers.mod
core = helpers.core
SERVICE = helpers.SERVICE
NETWORK = helpers.NETWORK
URL = helpers.URL
HEALTH_URL = helpers.HEALTH_URL
GUARD_PLUGIN = helpers.GUARD_PLUGIN
HOOKS = helpers.HOOKS
ENV_VAR = helpers.ENV_VAR
OWNER = helpers.OWNER
TOOLS = helpers.TOOLS
ALLOW = helpers.ALLOW
SECRETS = helpers.SECRETS
SECRET_BY_TIER = helpers.SECRET_BY_TIER
descriptor_dict = helpers.descriptor_dict
profile_config = helpers.profile_config
manifest_text = helpers.manifest_text
make_workspace = helpers.make_workspace
pair_workspace = helpers.pair_workspace
FakeDocker = helpers.FakeDocker
FakeProbe = helpers.FakeProbe
FakeReload = helpers.FakeReload
make_deps = helpers.make_deps
apply_pair = helpers.apply_pair
ExplodingDocker = helpers.ExplodingDocker
exploding_deps = helpers.exploding_deps
attach_workspace = helpers.attach_workspace
assert_revoked = helpers.assert_revoked

def test_apply_attaches_network_env_config_and_reloads(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    assert pair_workspace(ws).code is None
    docker = FakeDocker()
    probe = FakeProbe(tier="chat")
    reload = FakeReload()
    deps = make_deps(ws, docker=docker, probe=probe, reload=reload)

    result = apply_pair(ws, deps)
    assert result.code is None
    assert result.status == "applied"
    assert result.config_changed and result.env_changed and result.connected_now
    assert result.reloaded is True
    assert result.agents_refreshed is False
    # The default fake reload mimics an unpatched Hermes image (no
    # mcp_agents_refreshed field) — callers get a warning instead of silence.
    assert result.warnings == (core.LOCAL_AGENT_REFRESH_UNAVAILABLE,)

    assert docker.connect_calls == [(NETWORK, "hermes")]
    assert NETWORK in docker.networks
    assert len(probe.calls) == 1
    assert probe.calls[0][:3] == ("hermes", HEALTH_URL, URL)
    assert reload.calls == [("default", "hermes")]

    env_text = ws.env.read_text(encoding="utf-8")
    assert env_text == f"{ENV_VAR}={SECRETS[SECRET_BY_TIER['chat']]}\n"
    assert stat.S_IMODE(ws.env.stat().st_mode) == 0o600

    data = yaml.safe_load(ws.config.read_text(encoding="utf-8"))
    servers = data["mcp_servers"]
    assert servers["zotero"]["url"] == "http://zotero-mcp:8002/mcp"
    entry = servers[SERVICE]
    assert entry == {
        "url": URL,
        "protocol": "handshake",
        "headers": {"Authorization": f"Bearer ${{{ENV_VAR}}}"},
        "tools": {
            "include": ALLOW["chat"],
            "resources": False,
            "prompts": False,
        },
        "connect_timeout": 60,
        "timeout": 120,
        "enabled": True,
        "managed_by": "external-mcp",
    }
    assert data["plugins"]["entries"][GUARD_PLUGIN]["settings"]["owner"] == OWNER


def test_apply_lab_review_never_exposes_forbidden_tool(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="lab-review")
    assert pair_workspace(ws).code is None
    docker = FakeDocker()
    deps = make_deps(
        ws, docker=docker, probe=FakeProbe(tier="lab-review"), reload=FakeReload()
    )
    result = apply_pair(ws, deps)
    assert result.code is None
    data = yaml.safe_load(ws.config.read_text(encoding="utf-8"))
    include = data["mcp_servers"][SERVICE]["tools"]["include"]
    assert include == ALLOW["lab-review"]
    assert "review_lab_draft" not in include


def test_apply_draft_tier_without_guard_plugin(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="draft", with_plugin=False, owner=None)
    assert pair_workspace(ws).code is None
    deps = make_deps(ws, docker=FakeDocker(), probe=FakeProbe(tier="draft"))
    result = apply_pair(ws, deps)
    assert result.code is None
    data = yaml.safe_load(ws.config.read_text(encoding="utf-8"))
    assert data["mcp_servers"][SERVICE]["tools"]["include"] == ALLOW["draft"]


def test_second_apply_is_idempotent(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    assert pair_workspace(ws).code is None
    docker = FakeDocker()
    probe = FakeProbe(tier="chat")
    reload = FakeReload()
    deps = make_deps(ws, docker=docker, probe=probe, reload=reload)

    first = apply_pair(ws, deps)
    assert first.status == "applied"
    config_after_first = ws.config.read_text(encoding="utf-8")
    env_after_first = ws.env.read_text(encoding="utf-8")

    second = apply_pair(ws, deps)
    assert second.code is None
    assert second.status == "unchanged"
    assert not second.config_changed and not second.env_changed and not second.connected_now
    assert second.reloaded is None
    assert second.agents_refreshed is False
    assert docker.connect_calls == [(NETWORK, "hermes")]
    assert len(reload.calls) == 1
    assert ws.config.read_text(encoding="utf-8") == config_after_first
    assert ws.env.read_text(encoding="utf-8") == env_after_first


def test_dry_run_makes_no_changes_and_skips_dynamic_checks(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    assert pair_workspace(ws).code is None
    before_config = ws.config.read_text(encoding="utf-8")
    deps = exploding_deps(ws)

    result = apply_pair(ws, deps, dry_run=True)
    assert result.code is None
    assert result.dry_run is True
    assert result.status == "dry-run"
    assert result.config_changed and result.env_changed
    assert not result.connected_now
    assert {"network", "probe", "toolset"} <= set(result.skipped)
    assert ws.config.read_text(encoding="utf-8") == before_config
    assert not ws.env.exists()


def test_managed_block_update_uses_two_phase_reload(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    reload = FakeReload(config_path=ws.config)
    deps = attach_workspace(ws, reload_obj=reload)
    assert len(reload.calls) == 1

    text = ws.config.read_text(encoding="utf-8")
    stale = text.replace(
        f"include: [{', '.join(ALLOW['chat'])}]",
        "include: [draft_reading]",
    )
    assert stale != text
    ws.config.write_text(stale, encoding="utf-8")

    result = apply_pair(ws, deps)
    assert result.code is None
    assert result.status == "applied"
    assert result.config_changed and not result.env_changed
    assert result.connected_now is False
    assert result.reloaded is True
    assert len(reload.calls) == 3
    assert reload.config_snapshots[1] is not None
    assert f"  {SERVICE}:" not in reload.config_snapshots[1]
    assert reload.config_snapshots[2] is not None
    assert f"  {SERVICE}:" in reload.config_snapshots[2]
    final = yaml.safe_load(ws.config.read_text(encoding="utf-8"))
    assert final["mcp_servers"][SERVICE]["tools"]["include"] == ALLOW["chat"]


def test_reload_unavailable_only_warns(tmp_path: Path) -> None:
    for payload in (None, {"reloaded": False}):
        ws = make_workspace(tmp_path / ("none" if payload is None else "false"), tier="chat")
        assert pair_workspace(ws).code is None
        deps = make_deps(
            ws, docker=FakeDocker(), probe=FakeProbe(tier="chat"), reload=FakeReload(payload)
        )
        result = apply_pair(ws, deps)
        assert result.code is None
        assert result.reloaded is False
        assert result.agents_refreshed is False
        assert core.LOCAL_RELOAD_UNAVAILABLE in result.warnings
        assert core.LOCAL_AGENT_REFRESH_UNAVAILABLE not in result.warnings
        data = yaml.safe_load(ws.config.read_text(encoding="utf-8"))
        assert SERVICE in data["mcp_servers"]


def test_missing_guard_activation_only_warns(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    assert pair_workspace(ws).code is None
    deps = make_deps(
        ws,
        docker=FakeDocker(),
        probe=FakeProbe(tier="chat"),
        reload=FakeReload({"reloaded": True, "activations": {}}),
    )
    result = apply_pair(ws, deps)
    assert result.code is None
    assert "guard_activation_missing" in result.warnings


def test_guard_activation_list_shape_from_live_gateway(tmp_path: Path) -> None:
    """Hermes answers reload-plugins with a list of activation summaries."""
    ws = make_workspace(tmp_path, tier="chat")
    assert pair_workspace(ws).code is None
    activations = [
        {"name": "other-plugin", "activated_now": {"hooks": ["pre_llm_call"]}},
        {
            "name": GUARD_PLUGIN,
            "activated_now": {"hooks": list(HOOKS)},
            "deferred": {},
        },
    ]
    deps = make_deps(
        ws,
        docker=FakeDocker(),
        probe=FakeProbe(tier="chat"),
        reload=FakeReload({"reloaded": True, "activations": activations}),
    )
    result = apply_pair(ws, deps)
    assert result.code is None
    assert "guard_activation_missing" not in result.warnings


def test_guard_activation_list_shape_matches_plugin_key(tmp_path: Path) -> None:
    """The summary's display name may differ; the registry key still identifies the guard."""
    ws = make_workspace(tmp_path, tier="chat")
    assert pair_workspace(ws).code is None
    activations = [
        {
            "name": "Example Guard",
            "key": GUARD_PLUGIN,
            "activated_now": {"hooks": list(HOOKS)},
            "deferred": {},
        },
    ]
    deps = make_deps(
        ws,
        docker=FakeDocker(),
        probe=FakeProbe(tier="chat"),
        reload=FakeReload({"reloaded": True, "activations": activations}),
    )
    result = apply_pair(ws, deps)
    assert result.code is None
    assert "guard_activation_missing" not in result.warnings


def test_guard_activation_list_shape_missing_hooks_warns(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    assert pair_workspace(ws).code is None
    activations = [
        {"name": GUARD_PLUGIN, "activated_now": {"hooks": ["pre_llm_call"]}},
    ]
    deps = make_deps(
        ws,
        docker=FakeDocker(),
        probe=FakeProbe(tier="chat"),
        reload=FakeReload({"reloaded": True, "activations": activations}),
    )
    result = apply_pair(ws, deps)
    assert result.code is None
    assert "guard_activation_missing" in result.warnings


def test_detach_cleans_runtime_but_keeps_pair(tmp_path: Path, capsys) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    deps = attach_workspace(ws)
    rc = mod.main(
        [
            "detach",
            "--store",
            str(ws.store),
            "--hermes-root",
            str(ws.hermes_root),
            "--service",
            SERVICE,
        ],
        deps=deps,
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert f"detached:{SERVICE}" in out
    assert_revoked(ws, deps.docker)
    assert (ws.store / "pairs" / f"{SERVICE}.json").is_file()
    assert len(deps.reload.calls) == 2


def test_unpair_removes_pair_and_descriptor(tmp_path: Path, capsys) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    deps = attach_workspace(ws)
    rc = mod.main(
        [
            "unpair",
            "--store",
            str(ws.store),
            "--hermes-root",
            str(ws.hermes_root),
            "--service",
            SERVICE,
        ],
        deps=deps,
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert f"unpaired:{SERVICE}" in out
    assert not (ws.store / "pairs" / f"{SERVICE}.json").exists()
    assert not (ws.store / "descriptors" / f"{SERVICE}.json").exists()
    assert_revoked(ws, deps.docker)


def test_unpair_ignores_out_of_scope_descriptor_path(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    assert pair_workspace(ws).code is None
    other = ws.store / "pairs" / "other.json"
    other.write_text("{}", encoding="utf-8")
    pair_path = ws.store / "pairs" / f"{SERVICE}.json"
    record = json.loads(pair_path.read_text(encoding="utf-8"))
    record["descriptor"] = "pairs/other.json"
    pair_path.write_text(json.dumps(record), encoding="utf-8")
    result = mod.unpair_service(ws.store, SERVICE, None)
    assert result.code is None
    assert other.is_file()
    assert not (ws.store / "descriptors" / f"{SERVICE}.json").exists()


def test_detach_json_reports_revoked_without_leaking(tmp_path: Path, capsys) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    deps = attach_workspace(ws)
    rc = mod.main(
        [
            "detach",
            "--store",
            str(ws.store),
            "--hermes-root",
            str(ws.hermes_root),
            "--service",
            SERVICE,
            "--json",
        ],
        deps=deps,
    )
    raw = capsys.readouterr().out
    payload = json.loads(raw)
    assert rc == 0
    assert payload["status"] == "revoked"
    assert payload["revoked"] is True
    assert OWNER not in raw
    assert SECRETS[SECRET_BY_TIER["chat"]] not in raw
    assert_revoked(ws, deps.docker)


def test_detach_unknown_pair_exits_two(tmp_path: Path, capsys) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    rc = mod.main(
        [
            "detach",
            "--store",
            str(ws.store),
            "--hermes-root",
            str(ws.hermes_root),
            "--service",
            "unknown-service",
        ]
    )
    assert rc == 2
    assert capsys.readouterr().err


def test_status_reports_states_without_values(tmp_path: Path, capsys) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    deps = attach_workspace(ws)
    base = [
        "status",
        "--store",
        str(ws.store),
        "--hermes-root",
        str(ws.hermes_root),
        "--json",
    ]
    assert mod.main(base, deps=deps) == 0
    raw = capsys.readouterr().out
    payload = json.loads(raw)
    entry = payload["services"][0]
    assert entry == {
        "service_id": SERVICE,
        "tier_id": "chat",
        "target_profile": "default",
        "target_container": "hermes",
        "config_entry": "managed",
        "env_key": "present",
        "env_var": ENV_VAR,
        "network": "connected",
    }
    assert OWNER not in raw
    assert SECRETS[SECRET_BY_TIER["chat"]] not in raw

    text = ws.config.read_text(encoding="utf-8")
    ws.config.write_text(text.replace("    managed_by: external-mcp\n", ""), encoding="utf-8")
    ws.env.unlink()
    deps.docker.unavailable = True
    assert mod.main(base, deps=deps) == 0
    entry = json.loads(capsys.readouterr().out)["services"][0]
    assert entry["config_entry"] == "unmanaged"
    assert entry["env_key"] == "missing"
    assert entry["network"] == "unknown"


def test_apply_cli_success_hint_and_dry_run_json(tmp_path: Path, capsys) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    assert pair_workspace(ws).code is None
    deps = make_deps(ws, docker=FakeDocker(), probe=FakeProbe(tier="chat"))

    argv = [
        "apply",
        "--store",
        str(ws.store),
        "--hermes-root",
        str(ws.hermes_root),
    ]
    assert mod.main(argv, deps=deps) == 0
    out = capsys.readouterr().out
    assert f"applied:{SERVICE}" in out
    assert mod.RELOAD_HINT in out
    assert f"warning:{SERVICE} {core.LOCAL_AGENT_REFRESH_UNAVAILABLE}" in out
    assert SECRETS[SECRET_BY_TIER["chat"]] not in out
    assert OWNER not in out

    assert mod.main(argv, deps=deps) == 0
    out = capsys.readouterr().out
    assert f"unchanged:{SERVICE}" in out
    assert mod.RELOAD_HINT not in out

    missing = mod.main([*argv, "--service", "missing-service"], deps=deps)
    assert missing == 1
    assert "MATCH_UNPAIRED" in capsys.readouterr().out

    ws2 = make_workspace(tmp_path / "dry", tier="chat")
    assert pair_workspace(ws2).code is None
    dry_deps = exploding_deps(ws2)
    rc = mod.main(
        [
            "apply",
            "--store",
            str(ws2.store),
            "--hermes-root",
            str(ws2.hermes_root),
            "--dry-run",
            "--json",
        ],
        deps=dry_deps,
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    result = payload["results"][0]
    assert result["status"] == "dry-run"
    assert "probe" in result["skipped"]
    assert result["config_changed"] is True
    assert result["agents_refreshed"] is False


def test_token_rotation_forces_two_phase_reload(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    reload = FakeReload(config_path=ws.config)
    deps = attach_workspace(ws, reload_obj=reload)
    original_config = ws.config.read_text(encoding="utf-8")
    rotated = "rotated-token-0123456789abcdef"
    ws.secret_files[SECRET_BY_TIER["chat"]].write_text(rotated, encoding="utf-8")

    result = apply_pair(ws, deps)
    assert result.code is None
    assert result.status == "applied"
    assert result.env_changed is True
    assert result.config_changed is False
    assert result.connected_now is False
    assert result.reloaded is True
    assert len(reload.calls) == 3
    assert reload.config_snapshots[1] is not None
    assert f"  {SERVICE}:" not in reload.config_snapshots[1]
    assert reload.config_snapshots[2] is not None
    assert f"  {SERVICE}:" in reload.config_snapshots[2]
    assert ws.env.read_text(encoding="utf-8") == f"{ENV_VAR}={rotated}\n"
    assert ws.config.read_text(encoding="utf-8") == original_config
    assert deps.probe.calls[-1][3] == rotated


def _patched_reload_payload(
    agents_refreshed: bool = True, **overrides: Any
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "reloaded": True,
        "mcp_agents_refreshed": agents_refreshed,
        "activations": {GUARD_PLUGIN: {"hooks": list(HOOKS)}},
    }
    payload.update(overrides)
    return payload


def test_apply_agents_refreshed_when_gateway_reports_it(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    assert pair_workspace(ws).code is None
    reload = FakeReload(_patched_reload_payload(True))
    deps = make_deps(
        ws, docker=FakeDocker(), probe=FakeProbe(tier="chat"), reload=reload
    )
    result = apply_pair(ws, deps)
    assert result.code is None
    assert result.status == "applied"
    assert result.reloaded is True
    assert result.agents_refreshed is True
    assert result.warnings == ()
    assert reload.calls == [("default", "hermes")]


def test_patched_reload_still_checks_guard_activation(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    assert pair_workspace(ws).code is None
    reload = FakeReload(_patched_reload_payload(True, activations={}))
    deps = make_deps(
        ws, docker=FakeDocker(), probe=FakeProbe(tier="chat"), reload=reload
    )
    result = apply_pair(ws, deps)
    assert result.code is None
    assert result.agents_refreshed is True
    assert "guard_activation_missing" in result.warnings
    assert core.LOCAL_AGENT_REFRESH_UNAVAILABLE not in result.warnings


def test_cli_no_reload_writes_without_reload_and_no_hint(tmp_path, capsys) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    assert pair_workspace(ws).code is None
    reload = FakeReload()
    deps = make_deps(
        ws, docker=FakeDocker(), probe=FakeProbe(tier="chat"), reload=reload
    )
    rc = mod.main(
        [
            "apply",
            "--store",
            str(ws.store),
            "--hermes-root",
            str(ws.hermes_root),
            "--no-reload",
            "--json",
        ],
        deps=deps,
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    result = payload["results"][0]
    assert result["status"] == "applied"
    assert result["reloaded"] is None
    assert result["agents_refreshed"] is False
    assert "hint" not in payload
    assert reload.calls == []
    data = yaml.safe_load(ws.config.read_text(encoding="utf-8"))
    assert SERVICE in data["mcp_servers"]
    assert ENV_VAR in ws.env.read_text(encoding="utf-8")


def test_apply_cli_hint_omitted_when_agents_refreshed(tmp_path: Path, capsys) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    assert pair_workspace(ws).code is None
    deps = make_deps(
        ws,
        docker=FakeDocker(),
        probe=FakeProbe(tier="chat"),
        reload=FakeReload(_patched_reload_payload(True)),
    )
    argv = [
        "apply",
        "--store",
        str(ws.store),
        "--hermes-root",
        str(ws.hermes_root),
    ]
    assert mod.main(argv, deps=deps) == 0
    out = capsys.readouterr().out
    assert f"applied:{SERVICE}" in out
    assert mod.RELOAD_HINT not in out
    assert core.LOCAL_AGENT_REFRESH_UNAVAILABLE not in out

    ws2 = make_workspace(tmp_path / "json", tier="chat")
    assert pair_workspace(ws2).code is None
    deps2 = make_deps(
        ws2,
        docker=FakeDocker(),
        probe=FakeProbe(tier="chat"),
        reload=FakeReload(_patched_reload_payload(True)),
    )
    rc = mod.main(
        [
            "apply",
            "--store",
            str(ws2.store),
            "--hermes-root",
            str(ws2.hermes_root),
            "--json",
        ],
        deps=deps2,
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    result = payload["results"][0]
    assert result["status"] == "applied"
    assert result["agents_refreshed"] is True
    assert "hint" not in payload


def test_apply_cli_json_hint_and_flag_without_patch(tmp_path: Path, capsys) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    assert pair_workspace(ws).code is None
    deps = make_deps(
        ws,
        docker=FakeDocker(),
        probe=FakeProbe(tier="chat"),
        reload=FakeReload(_patched_reload_payload(False)),
    )
    rc = mod.main(
        [
            "apply",
            "--store",
            str(ws.store),
            "--hermes-root",
            str(ws.hermes_root),
            "--json",
        ],
        deps=deps,
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    result = payload["results"][0]
    assert result["status"] == "applied"
    assert result["agents_refreshed"] is False
    assert core.LOCAL_AGENT_REFRESH_UNAVAILABLE in result["warnings"]
    assert payload["hint"] == mod.RELOAD_HINT


class _SequenceReload:
    def __init__(self, payloads: list[dict[str, Any]]) -> None:
        self.payloads = payloads
        self.calls: list[tuple[str, str]] = []

    def __call__(self, profile: str, container: str) -> dict[str, Any]:
        self.calls.append((profile, container))
        index = min(len(self.calls) - 1, len(self.payloads) - 1)
        return self.payloads[index]


@pytest.mark.parametrize(
    "phase_results, expected",
    [
        ((True, True, False), False),
        ((True, False, True), True),
    ],
)
def test_two_phase_reload_reports_final_agents_refreshed(
    tmp_path: Path, phase_results: tuple[bool, bool, bool], expected: bool
) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    assert pair_workspace(ws).code is None
    reload = _SequenceReload(
        [_patched_reload_payload(flag) for flag in phase_results]
    )
    deps = make_deps(
        ws, docker=FakeDocker(), probe=FakeProbe(tier="chat"), reload=reload
    )
    first = apply_pair(ws, deps)
    assert first.code is None
    assert first.agents_refreshed is phase_results[0]

    text = ws.config.read_text(encoding="utf-8")
    stale = text.replace(
        f"include: [{', '.join(ALLOW['chat'])}]",
        "include: [draft_reading]",
    )
    assert stale != text
    ws.config.write_text(stale, encoding="utf-8")

    second = apply_pair(ws, deps)
    assert second.code is None
    assert second.status == "applied"
    assert second.reloaded is True
    # The two-phase answer must reflect the FINAL (target) reload, not an OR of
    # the intermediate removal reload.
    assert second.agents_refreshed is expected
    assert len(reload.calls) == 3
    if not expected:
        assert core.LOCAL_AGENT_REFRESH_UNAVAILABLE in second.warnings
