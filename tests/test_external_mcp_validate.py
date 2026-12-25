"""Pairing and validation tests for the external MCP runtime.

Run: uv run --with pytest --with pyyaml pytest tests/test_external_mcp_validate.py -q
"""

from __future__ import annotations

import importlib.util
import json
import stat
import subprocess
import sys
from pathlib import Path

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

def test_empty_store_apply_is_a_noop(tmp_path: Path, capsys) -> None:
    store = tmp_path / "store"
    hermes_root = tmp_path / "hermes"
    hermes_root.mkdir()
    deps = mod.Deps(
        docker=ExplodingDocker(),
        probe=lambda *a: None,
        reload=lambda *a: None,
        hermes_root=hermes_root,
    )
    rc = mod.main(
        ["apply", "--store", str(store), "--hermes-root", str(hermes_root)], deps=deps
    )
    assert rc == 0
    assert "no paired external MCP services" in capsys.readouterr().out
    assert not store.exists()


def test_empty_store_status_is_a_noop(tmp_path: Path, capsys) -> None:
    store = tmp_path / "store"
    hermes_root = tmp_path / "hermes"
    hermes_root.mkdir()
    rc = mod.main(
        ["status", "--store", str(store), "--hermes-root", str(hermes_root)]
    )
    assert rc == 0
    assert "no paired external MCP services" in capsys.readouterr().out


def test_cli_entrypoint_is_wired_for_execution(tmp_path: Path) -> None:
    store = tmp_path / "store"
    hermes_root = tmp_path / "hermes"
    hermes_root.mkdir()
    script = helpers.REPO_ROOT / "scripts" / "external_mcp.py"
    result = subprocess.run(
        [
            sys.executable,
            str(script),
            "apply",
            "--store",
            str(store),
            "--hermes-root",
            str(hermes_root),
            "--json",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["results"] == []
    assert payload["message"] == "no paired external MCP services"
    assert not store.exists()


def test_empty_store_json_outputs_are_valid_json(tmp_path: Path, capsys) -> None:
    store = tmp_path / "store"
    hermes_root = tmp_path / "hermes"
    hermes_root.mkdir()
    deps = mod.Deps(
        docker=ExplodingDocker(),
        probe=lambda *a: None,
        reload=lambda *a: None,
        hermes_root=hermes_root,
    )
    base = ["--store", str(store), "--hermes-root", str(hermes_root), "--json"]
    assert mod.main(["apply", *base], deps=deps) == 0
    apply_payload = json.loads(capsys.readouterr().out)
    assert apply_payload["results"] == []
    assert apply_payload["message"] == "no paired external MCP services"
    assert mod.main(["status", *base], deps=deps) == 0
    status_payload = json.loads(capsys.readouterr().out)
    assert status_payload["services"] == []
    assert status_payload["message"] == "no paired external MCP services"
    assert not store.exists()


def test_pair_success_writes_private_store_and_hashes_owner(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    result = pair_workspace(ws)
    assert result.code is None
    assert result.fingerprint_sha256 is not None
    assert len(result.fingerprint_sha256) == 64

    store_root = ws.store
    assert stat.S_IMODE(store_root.stat().st_mode) == 0o700
    assert stat.S_IMODE((store_root / "descriptors").stat().st_mode) == 0o700
    assert stat.S_IMODE((store_root / "pairs").stat().st_mode) == 0o700
    pair_path = store_root / "pairs" / f"{SERVICE}.json"
    descriptor_copy = store_root / "descriptors" / f"{SERVICE}.json"
    assert stat.S_IMODE(pair_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(descriptor_copy.stat().st_mode) == 0o600

    record = json.loads(pair_path.read_text(encoding="utf-8"))
    assert record["schema_version"] == "1"
    assert record["service_id"] == SERVICE
    assert record["tier_id"] == "chat"
    assert record["target_profile"] == "default"
    assert record["target_container"] == "hermes"
    assert record["descriptor"] == f"descriptors/{SERVICE}.json"
    assert record["secret_files"] == ws.mapping
    assert record["owner_binding_sha256"] == core.hash_owner(OWNER)
    assert record["fingerprint_sha256"] == result.fingerprint_sha256
    assert core.fingerprint_digest(record["fingerprint"]) == result.fingerprint_sha256
    assert record["paired_at"].endswith("Z")

    pair_text = pair_path.read_text(encoding="utf-8")
    descriptor_text = descriptor_copy.read_text(encoding="utf-8")
    for blob in (pair_text, descriptor_text):
        assert OWNER not in blob
        for value in SECRETS.values():
            assert value not in blob
    parsed_copy = json.loads(descriptor_text)
    assert parsed_copy["service_id"] == SERVICE


def test_pair_cli_prints_identifier_and_fingerprint_prefix(
    tmp_path: Path, capsys
) -> None:
    ws = make_workspace(tmp_path, tier="draft")
    argv = [
        "pair",
        "--store",
        str(ws.store),
        "--hermes-root",
        str(ws.hermes_root),
        "--service",
        SERVICE,
        "--descriptor",
        str(ws.descriptor_path),
        "--tier",
        "draft",
        "--profile",
        "default",
    ]
    for ref, path in ws.mapping.items():
        argv += ["--secret-file", f"{ref}={path}"]
    rc = mod.main(argv)
    out = capsys.readouterr().out.strip()
    assert rc == 0
    assert out.startswith(f"paired:{SERVICE} fingerprint=")
    prefix = out.split("fingerprint=", 1)[1]
    assert len(prefix) == 12
    assert SECRETS[SECRET_BY_TIER["draft"]] not in out
    record = mod.load_pair(ws.store, SERVICE)
    assert record is not None
    assert record["fingerprint_sha256"].startswith(prefix)


def test_pair_requires_owner_binding_when_tier_demands_it(tmp_path: Path) -> None:
    for owner, reason in ((None, "OWNER_UNSET"), ("nocolon", "OWNER_INVALID")):
        ws = make_workspace(tmp_path / reason.lower(), tier="chat", owner=owner)
        result = pair_workspace(ws)
        assert result.code == core.MATCH_OWNER_UNBOUND
        assert result.detail == {"guard_reason": reason}
        assert not (ws.store / "pairs" / f"{SERVICE}.json").exists()


def test_pair_draft_tier_does_not_need_owner(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="draft", owner=None, with_plugin=False)
    result = pair_workspace(ws)
    assert result.code is None
    record = mod.load_pair(ws.store, SERVICE)
    assert record is not None
    assert record["owner_binding_sha256"] is None


def test_pair_secret_failures(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path / "missing", tier="draft")
    ws.secret_files[SECRET_BY_TIER["draft"]].unlink()
    result = pair_workspace(ws)
    assert result.code == core.MATCH_SECRET_INVALID
    assert result.detail == "secret_missing"

    oversized = make_workspace(tmp_path / "oversized", tier="draft", owner=None, with_plugin=False)
    oversized.secret_files[SECRET_BY_TIER["draft"]].write_bytes(b"a" * 70000)
    result = pair_workspace(oversized)
    assert result.code == core.MATCH_SECRET_INVALID
    assert result.detail == "secret_too_large"

    duplicate = make_workspace(
        tmp_path / "duplicate",
        tier="chat",
        secret_contents={
            "file:///run/secrets/example_chat": "shared-secret-value-0123456789",
            "file:///run/secrets/example_dashboard": "shared-secret-value-0123456789",
        },
    )
    result = pair_workspace(duplicate)
    assert result.code == core.MATCH_SECRET_INVALID
    assert result.detail == "secret_duplicate"


def test_dashboard_secret_ref_cannot_be_used_by_a_tier(tmp_path: Path) -> None:
    bad = descriptor_dict()
    bad["tiers"]["chat"]["secret_ref"] = bad["dashboard"]["secret_ref"]
    ws = make_workspace(tmp_path, tier="chat", descriptor=bad)
    result = pair_workspace(ws)
    assert result.code == core.MATCH_SECRET_INVALID
    assert result.detail == "secret_duplicate"


def test_pair_does_not_store_descriptor_if_pair_write_fails(
    tmp_path: Path, monkeypatch
) -> None:
    ws = make_workspace(tmp_path, tier="chat")

    def fail_write(*args, **kwargs) -> None:
        raise mod.ExternalMcpError(core.LOCAL_WRITE_FAILED, "disk")

    monkeypatch.setattr(mod.validate, "save_pair", fail_write)
    result = pair_workspace(ws)
    assert result.code == core.LOCAL_WRITE_FAILED
    assert not (ws.store / "descriptors" / f"{SERVICE}.json").exists()
    assert not (ws.store / "pairs" / f"{SERVICE}.json").exists()


def test_pair_schema_and_unknown_tier(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path / "schema", tier="draft")
    bad = descriptor_dict()
    bad["schema_version"] = "2"
    ws.descriptor_path.write_text(json.dumps(bad), encoding="utf-8")
    assert pair_workspace(ws).code == core.MATCH_SCHEMA_INVALID

    ws2 = make_workspace(tmp_path / "tier", tier="draft")
    result = pair_workspace(ws2, tier="nope")
    assert result.code == core.MATCH_PAIRING_DRIFT


def test_dry_run_still_reports_static_failures(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="chat", version="1.6")
    assert pair_workspace(ws).code is None
    deps = exploding_deps(ws)
    result = apply_pair(ws, deps, dry_run=True)
    assert result.code == core.MATCH_GUARD_VERSION_LOW
    assert result.revoked is False
    assert not ws.env.exists()


def test_dry_run_reports_static_toolset_violations(tmp_path: Path) -> None:
    uncovered = descriptor_dict()
    uncovered["tiers"]["lab-review"]["forbidden_in_allowlist"] = []
    ws = make_workspace(tmp_path / "uncovered", tier="lab-review", descriptor=uncovered)
    assert pair_workspace(ws).code is None
    result = apply_pair(ws, exploding_deps(ws), dry_run=True)
    assert result.code == core.MATCH_TOOLSET_MISMATCH
    assert result.detail == {"missing": [], "extra": ["review_lab_draft"]}

    exposed = descriptor_dict()
    exposed["tiers"]["lab-review"]["model_allowlist_tools"] = (
        exposed["tiers"]["lab-review"]["model_allowlist_tools"] + ["review_lab_draft"]
    )
    ws2 = make_workspace(tmp_path / "exposed", tier="lab-review", descriptor=exposed)
    assert pair_workspace(ws2).code is None
    result = apply_pair(ws2, exploding_deps(ws2), dry_run=True)
    assert result.code == core.MATCH_FORBIDDEN_TOOL_EXPOSED
    assert result.detail == {"forbidden": ["review_lab_draft"]}


def test_pairing_drift_revokes_existing_attachment(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    deps = attach_workspace(ws)
    copy_path = ws.store / "descriptors" / f"{SERVICE}.json"
    data = json.loads(copy_path.read_text(encoding="utf-8"))
    data["endpoint"]["url"] = "http://example-service:8788/mcp"
    copy_path.write_text(json.dumps(data), encoding="utf-8")
    result = apply_pair(ws, deps)
    assert result.code == core.MATCH_PAIRING_DRIFT
    assert result.revoked is True
    assert_revoked(ws, deps.docker)


def test_type_tampered_fingerprint_is_drift(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="draft", owner=None, with_plugin=False)
    assert pair_workspace(ws).code is None
    pair_path = ws.store / "pairs" / f"{SERVICE}.json"
    record = json.loads(pair_path.read_text(encoding="utf-8"))
    record["fingerprint"]["transport"]["internal"] = 1
    pair_path.write_text(json.dumps(record), encoding="utf-8")
    result = apply_pair(ws, exploding_deps(ws), dry_run=True)
    assert result.code == core.MATCH_PAIRING_DRIFT
    assert result.detail == "fingerprint"


def test_pair_descriptor_path_is_scoped_to_descriptors(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    assert pair_workspace(ws).code is None
    pair_path = ws.store / "pairs" / f"{SERVICE}.json"
    record = json.loads(pair_path.read_text(encoding="utf-8"))
    record["descriptor"] = f"pairs/{SERVICE}.json"
    pair_path.write_text(json.dumps(record), encoding="utf-8")
    result = apply_pair(ws, exploding_deps(ws), dry_run=True)
    assert result.code == core.MATCH_SCHEMA_INVALID
    assert result.detail == "descriptor_path"


def test_transport_drift_revokes_previously_approved_network(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    deps = attach_workspace(ws)
    copy_path = ws.store / "descriptors" / f"{SERVICE}.json"
    data = json.loads(copy_path.read_text(encoding="utf-8"))
    data["transport"]["network_name"] = "other-network"
    copy_path.write_text(json.dumps(data), encoding="utf-8")
    result = apply_pair(ws, deps)
    assert result.code == core.MATCH_PAIRING_DRIFT
    assert result.revoked is True
    assert_revoked(ws, deps.docker)


def test_schema_invalid_descriptor_revokes_existing_attachment(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    deps = attach_workspace(ws)
    (ws.store / "descriptors" / f"{SERVICE}.json").write_text("[]", encoding="utf-8")
    result = apply_pair(ws, deps)
    assert result.code == core.MATCH_SCHEMA_INVALID
    assert result.revoked is True
    assert_revoked(ws, deps.docker)


@pytest.mark.parametrize(
    "mutate,expected",
    [
        ("delete_secret", core.MATCH_SECRET_INVALID),
        ("duplicate_secret", core.MATCH_SECRET_INVALID),
    ],
)
def test_secret_failure_revokes_existing_attachment(
    tmp_path: Path, mutate: str, expected: str
) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    deps = attach_workspace(ws)
    if mutate == "delete_secret":
        ws.secret_files[SECRET_BY_TIER["chat"]].unlink()
    else:
        chat_value = ws.secret_files[SECRET_BY_TIER["chat"]].read_text(encoding="utf-8")
        ws.secret_files["file:///run/secrets/example_dashboard"].write_text(
            chat_value, encoding="utf-8"
        )
    result = apply_pair(ws, deps)
    assert result.code == expected
    assert result.revoked is True
    assert_revoked(ws, deps.docker)


def test_proxy_bypass_missing_revokes_existing_attachment(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    deps = attach_workspace(ws)
    deps.docker.env = {"HTTPS_PROXY": "http://proxy.invalid"}
    result = apply_pair(ws, deps)
    assert result.code == core.MATCH_PROXY_BYPASS_MISSING
    assert "no_proxy" in str(result.detail)
    assert result.revoked is True
    assert_revoked(ws, deps.docker)


def test_proxy_bypass_present_allows_apply(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    assert pair_workspace(ws).code is None
    docker = FakeDocker(
        env={
            "HTTPS_PROXY": "http://proxy.invalid",
            "NO_PROXY": "example-service",
            "no_proxy": "example-service",
        }
    )
    deps = make_deps(ws, docker=docker, probe=FakeProbe(tier="chat"))
    assert apply_pair(ws, deps).code is None


def test_guard_failures_revoke_existing_attachment(tmp_path: Path) -> None:
    # Missing plugin manifest.
    ws = make_workspace(tmp_path / "missing", tier="lab-review")
    deps = attach_workspace(ws)
    ws.plugin_yaml.unlink()
    result = apply_pair(ws, deps)
    assert result.code == core.MATCH_GUARD_MISSING
    assert result.detail == "plugin_missing"
    assert result.revoked is True
    assert_revoked(ws, deps.docker)

    # Missing required hook.
    ws = make_workspace(tmp_path / "hooks", tier="chat")
    deps = attach_workspace(ws)
    ws.plugin_yaml.write_text(
        manifest_text(hooks=HOOKS[:-1]), encoding="utf-8"
    )
    result = apply_pair(ws, deps)
    assert result.code == core.MATCH_GUARD_MISSING
    assert result.detail == "hooks_missing:pre_tool_call"
    assert result.revoked is True
    assert_revoked(ws, deps.docker)

    # Version too low.
    ws = make_workspace(tmp_path / "version", tier="chat")
    deps = attach_workspace(ws)
    ws.plugin_yaml.write_text(manifest_text(version="1.6"), encoding="utf-8")
    result = apply_pair(ws, deps)
    assert result.code == core.MATCH_GUARD_VERSION_LOW
    assert result.revoked is True
    assert_revoked(ws, deps.docker)

    # plugin_settings mismatch.
    ws = make_workspace(tmp_path / "settings", tier="lab-review")
    deps = attach_workspace(ws)
    text = ws.config.read_text(encoding="utf-8")
    ws.config.write_text(text.replace("lab_review: true", "lab_review: false"), encoding="utf-8")
    result = apply_pair(ws, deps)
    assert result.code == core.MATCH_GUARD_MISSING
    assert result.detail == "plugin_settings:lab_review"
    assert result.revoked is True
    assert_revoked(ws, deps.docker)

    # host_config mismatch.
    ws = make_workspace(tmp_path / "host", tier="lab-review")
    deps = attach_workspace(ws)
    text = ws.config.read_text(encoding="utf-8")
    ws.config.write_text(
        text.replace("inherit_mcp_toolsets: false", "inherit_mcp_toolsets: true"),
        encoding="utf-8",
    )
    result = apply_pair(ws, deps)
    assert result.code == core.MATCH_GUARD_MISSING
    assert result.detail == "host_config:delegation.inherit_mcp_toolsets"
    assert result.revoked is True
    assert_revoked(ws, deps.docker)


@pytest.mark.parametrize(
    "replacement,reason",
    [
        ('owner: "feishu:other"', "OWNER_MISMATCH"),
        ("owner: 123", "OWNER_UNSET"),
        ('owner: "nocolon"', "OWNER_INVALID"),
    ],
)
def test_owner_failure_revokes_existing_attachment(
    tmp_path: Path, replacement: str, reason: str
) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    deps = attach_workspace(ws)
    text = ws.config.read_text(encoding="utf-8")
    ws.config.write_text(text.replace(f'owner: "{OWNER}"', replacement), encoding="utf-8")
    result = apply_pair(ws, deps)
    assert result.code == core.MATCH_OWNER_UNBOUND
    assert result.detail == {"guard_reason": reason}
    assert result.revoked is True
    assert_revoked(ws, deps.docker)


def test_toolset_mismatch_revokes_existing_attachment(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    deps = attach_workspace(ws)
    deps.probe.result = {"ok": True, "tools": TOOLS["chat"][:-1]}
    result = apply_pair(ws, deps)
    assert result.code == core.MATCH_TOOLSET_MISMATCH
    assert result.detail["missing"] == ["confirm_draft"]
    assert result.revoked is True
    assert_revoked(ws, deps.docker)


def test_extra_observed_tool_revokes_existing_attachment(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    deps = attach_workspace(ws)
    deps.probe.result = {"ok": True, "tools": TOOLS["chat"] + ["surprise_tool"]}
    result = apply_pair(ws, deps)
    assert result.code == core.MATCH_TOOLSET_MISMATCH
    assert result.detail["extra"] == ["surprise_tool"]
    assert result.revoked is True
    assert_revoked(ws, deps.docker)


def test_forbidden_tool_exposed_is_rejected(tmp_path: Path) -> None:
    bad = descriptor_dict()
    bad["tiers"]["lab-review"]["model_allowlist_tools"] = (
        bad["tiers"]["lab-review"]["model_allowlist_tools"] + ["review_lab_draft"]
    )
    ws = make_workspace(tmp_path, tier="lab-review", descriptor=bad)
    assert pair_workspace(ws).code is None
    docker = FakeDocker()
    deps = make_deps(
        ws, docker=docker, probe=FakeProbe(tier="lab-review"), reload=FakeReload()
    )
    result = apply_pair(ws, deps)
    assert result.code == core.MATCH_FORBIDDEN_TOOL_EXPOSED
    assert result.detail == {"forbidden": ["review_lab_draft"]}
    assert result.revoked is True
    assert_revoked(ws, docker)


@pytest.mark.parametrize(
    "docker_kwargs,probe_result,expected",
    [
        ({"running": False}, None, core.MATCH_NETWORK_UNREACHABLE),
        ({"internal": None}, None, core.MATCH_NETWORK_UNREACHABLE),
        ({"internal": False}, None, core.MATCH_NETWORK_UNREACHABLE),
        (
            {},
            {"ok": False, "phase": "health", "status": 503},
            core.MATCH_NETWORK_UNREACHABLE,
        ),
        (
            {},
            {"ok": False, "phase": "initialize", "status": 401},
            core.MATCH_SECRET_INVALID,
        ),
        (
            {},
            {"ok": False, "phase": "initialize", "status": 500},
            core.MATCH_TOOLSET_MISMATCH,
        ),
        (
            {},
            {"ok": False, "phase": "tools", "status": 500},
            core.MATCH_TOOLSET_MISMATCH,
        ),
        (
            {},
            {"ok": False, "phase": "initialize", "status": None},
            core.MATCH_NETWORK_UNREACHABLE,
        ),
    ],
)
def test_validation_failure_codes_without_attaching(
    tmp_path: Path, docker_kwargs: dict, probe_result: dict | None, expected: str
) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    assert pair_workspace(ws).code is None
    docker = FakeDocker(**docker_kwargs)
    probe = FakeProbe(tier="chat")
    if probe_result is not None:
        probe.result = probe_result
    deps = make_deps(ws, docker=docker, probe=probe, reload=FakeReload())
    before = ws.config.read_text(encoding="utf-8")
    result = apply_pair(ws, deps)
    assert result.code == expected
    assert ws.config.read_text(encoding="utf-8") == before
    assert not ws.env.exists()


def test_docker_unavailable_revokes_files(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    deps = attach_workspace(ws)
    deps.docker.unavailable = True
    result = apply_pair(ws, deps)
    assert result.code == core.LOCAL_DOCKER_UNAVAILABLE
    assert result.revoked is True
    data = yaml.safe_load(ws.config.read_text(encoding="utf-8"))
    assert SERVICE not in data["mcp_servers"]
    assert ENV_VAR not in ws.env.read_text(encoding="utf-8")


def test_unmanaged_entry_conflict_leaves_files_untouched(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    text = ws.config.read_text(encoding="utf-8")
    unmanaged_line = f"  {SERVICE}:\n    url: http://custom.example/mcp\n"
    ws.config.write_text(
        text.replace("mcp_servers:\n", "mcp_servers:\n" + unmanaged_line),
        encoding="utf-8",
    )
    before = ws.config.read_text(encoding="utf-8")
    assert pair_workspace(ws).code is None
    docker = FakeDocker()
    deps = make_deps(ws, docker=docker, probe=FakeProbe(tier="chat"), reload=FakeReload())
    result = apply_pair(ws, deps)
    assert result.code == core.LOCAL_CONFIG_CONFLICT
    assert result.detail == "conflict:unmanaged"
    assert result.revoked is True
    assert "config_unmanaged" in result.warnings
    assert ws.config.read_text(encoding="utf-8") == before
    assert not ws.env.exists()
    assert NETWORK not in docker.networks


def test_write_failure_revokes_and_reports_local_code(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    assert pair_workspace(ws).code is None
    ws.env.mkdir()
    deps = make_deps(ws, docker=FakeDocker(), probe=FakeProbe(tier="chat"))
    result = apply_pair(ws, deps)
    assert result.code == core.LOCAL_WRITE_FAILED
    assert result.revoked is True
    data = yaml.safe_load(ws.config.read_text(encoding="utf-8"))
    assert SERVICE not in data["mcp_servers"]


def test_unreadable_config_is_fail_closed_and_warns(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    assert pair_workspace(ws).code is None
    ws.config.write_bytes(b"\xff\xfe\x00")
    deps = make_deps(ws, docker=FakeDocker(), probe=FakeProbe(tier="chat"))
    result = apply_pair(ws, deps)
    assert result.code == core.LOCAL_CONFIG_CONFLICT
    assert result.detail == "config_unreadable"
    assert result.revoked is True
    assert "config_revoke_failed" in result.warnings
    assert NETWORK not in deps.docker.networks


def test_unreadable_guard_manifest_is_guard_missing(tmp_path: Path) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    assert pair_workspace(ws).code is None
    ws.plugin_yaml.write_bytes(b"\xff\xfe")
    deps = make_deps(ws, docker=FakeDocker(), probe=FakeProbe(tier="chat"))
    result = apply_pair(ws, deps)
    assert result.code == core.MATCH_GUARD_MISSING
    assert result.detail == "plugin_missing"
    assert result.revoked is True


def test_status_handles_unreadable_config(tmp_path: Path, capsys) -> None:
    ws = make_workspace(tmp_path, tier="chat")
    assert pair_workspace(ws).code is None
    ws.config.write_bytes(b"\xff\xfe")
    deps = make_deps(ws, docker=FakeDocker(), probe=FakeProbe(tier="chat"))
    rc = mod.main(
        [
            "status",
            "--store",
            str(ws.store),
            "--hermes-root",
            str(ws.hermes_root),
            "--json",
        ],
        deps=deps,
    )
    assert rc == 0
    entry = json.loads(capsys.readouterr().out)["services"][0]
    assert entry["config_entry"] == "unknown"
