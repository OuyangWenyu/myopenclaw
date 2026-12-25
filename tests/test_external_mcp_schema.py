"""Schema and fingerprint tests for external MCP descriptors (v1).

Run: uv run --with pytest --with pyyaml pytest tests/test_external_mcp_schema.py -q
"""

from __future__ import annotations

import importlib.util
import json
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
raw = helpers.raw
descriptor = helpers.descriptor
HOOKS = helpers.HOOKS
NULL_HOST = helpers.NULL_HOST

def _set(path: list, value):
    def mutate(data: dict) -> None:
        target = data
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value

    return mutate


def _delete(path: list):
    def mutate(data: dict) -> None:
        target = data
        for key in path[:-1]:
            target = target[key]
        del target[path[-1]]

    return mutate


INVALID_CASES = [
    ("schema_version", _set(["schema_version"], "2")),
    ("unknown_top", _set(["extra"], 1)),
    ("missing_owner", _delete(["owner_binding"])),
    ("protocol_stateful", _set(["protocol", "stateful"], True)),
    ("protocol_transport", _set(["protocol", "transport"], "sse")),
    ("protocol_type", _set(["protocol", "type"], "grpc")),
    ("protocol_keys", _set(["protocol", "extra"], True)),
    ("endpoint_tls_http", _set(["endpoint", "tls_required"], True)),
    ("endpoint_url", _set(["endpoint", "url"], "ftp://example-service/mcp")),
    ("transport_kind", _set(["transport", "kind"], "host")),
    ("transport_internal_false", _set(["transport", "internal"], False)),
    ("transport_network_null", _set(["transport", "network_name"], None)),
    ("transport_network_bad", _set(["transport", "network_name"], "bad network")),
    ("no_proxy_bad", _set(["no_proxy_hosts"], ["bad host"])),
    ("owner_format_empty", _set(["owner_binding", "format"], "")),
    ("dashboard_agent_access", _set(["dashboard", "agent_access"], "allowed")),
    ("dashboard_secret_ref", _set(["dashboard", "secret_ref"], "https://x/y")),
    ("tiers_empty", _set(["tiers"], {})),
    ("tier_id_bad", lambda data: data["tiers"].__setitem__("bad id", data["tiers"]["draft"])),
    ("tier_missing_key", _delete(["tiers", "draft", "required_guard"])),
    ("tier_unknown_key", _set(["tiers", "draft", "extra"], True)),
    ("secret_ref_relative", _set(["tiers", "draft", "secret_ref"], "/run/secrets/x")),
    ("secret_ref_http", _set(["tiers", "draft", "secret_ref"], "https://x/y")),
    ("guard_hooks_empty", _set(["tiers", "chat", "required_guard", "hooks"], [])),
    ("guard_hook_bad", _set(["tiers", "chat", "required_guard", "hooks"], ["BadHook"])),
    ("guard_min_version", _set(["tiers", "chat", "required_guard", "min_version"], "v1")),
    ("guard_plugin_bad", _set(["tiers", "chat", "required_guard", "plugin"], "bad plugin")),
    (
        "guard_settings_key",
        _set(["tiers", "chat", "required_guard", "plugin_settings"], {"BadKey": False}),
    ),
    (
        "guard_settings_value",
        _set(["tiers", "chat", "required_guard", "plugin_settings"], {"lab_review": [1]}),
    ),
    ("host_config_missing", _set(["tiers", "chat", "host_config"], {})),
    (
        "host_config_extra",
        _set(
            ["tiers", "chat", "host_config"],
            {**NULL_HOST, "extra.key": None},
        ),
    ),
    (
        "host_config_value",
        _set(
            ["tiers", "chat", "host_config"],
            {"agent.image_input_mode": 1, "delegation.inherit_mcp_toolsets": None},
        ),
    ),
    (
        "session_allowed_empty",
        _set(["tiers", "draft", "session_policy", "allowed_chat_types"], []),
    ),
    ("session_flag_type", _set(["tiers", "draft", "session_policy", "deny_groups"], 1)),
    ("tools_duplicate", _set(["tiers", "draft", "server_discovered_tools"], ["a", "a"])),
    ("tools_bad_name", _set(["tiers", "draft", "server_discovered_tools"], ["bad tool"])),
    ("allowlist_not_subset", _set(["tiers", "draft", "model_allowlist_tools"], ["other"])),
    ("forbidden_duplicate", _set(["tiers", "draft", "forbidden_in_allowlist"], ["a", "a"])),
    (
        "raw_secret_hex",
        _set(["owner_binding", "format"], "0123456789abcdef0123456789abcdef"),
    ),
]


def test_valid_descriptor_parses_from_json_and_yaml() -> None:
    parsed = core.parse_descriptor(json.dumps(raw()))
    assert parsed.service_id == "example-service"
    assert set(parsed.tiers) == {"draft", "chat", "lab-review"}
    assert parsed.transport.network_name == "example-service-agents"
    assert parsed.dashboard is not None and parsed.dashboard.agent_access == "forbidden"
    yaml_parsed = core.parse_descriptor(yaml.safe_dump(raw()))
    assert yaml_parsed.service_id == "example-service"
    assert core.dump_descriptor(parsed) == core.dump_descriptor(yaml_parsed)


def test_private_tls_transport_allows_null_network() -> None:
    data = raw()
    data["transport"] = {"kind": "private_tls", "network_name": None, "internal": False}
    parsed = core.validate_descriptor(data)
    assert parsed.transport.kind == "private_tls"
    assert parsed.transport.network_name is None


@pytest.mark.parametrize(
    "mutate", [case for _, case in INVALID_CASES],
    ids=[name for name, _ in INVALID_CASES],
)
def test_invalid_descriptor_is_schema_invalid(mutate) -> None:
    data = raw()
    mutate(data)
    with pytest.raises(core.DescriptorError) as excinfo:
        core.validate_descriptor(data)
    assert excinfo.value.code == core.MATCH_SCHEMA_INVALID


def test_raw_secret_base64_is_rejected() -> None:
    data = raw()
    data["tiers"]["draft"]["secret_ref"] = "file:///run/secrets/example_token"
    data["tiers"]["draft"]["required_guard"] = None
    data["owner_binding"]["format"] = "A" * 40
    with pytest.raises(core.DescriptorError) as excinfo:
        core.validate_descriptor(data)
    assert excinfo.value.detail == "raw_secret_suspected"


def test_unparseable_text_is_schema_invalid() -> None:
    with pytest.raises(core.DescriptorError) as excinfo:
        core.parse_descriptor("not json or yaml: [")
    assert excinfo.value.code == core.MATCH_SCHEMA_INVALID


def test_non_string_yaml_keys_are_schema_invalid() -> None:
    top = raw()
    top[1] = "x"
    with pytest.raises(core.DescriptorError) as excinfo:
        core.validate_descriptor(top)
    assert excinfo.value.code == core.MATCH_SCHEMA_INVALID

    endpoint = raw()
    endpoint["endpoint"][1] = "x"
    with pytest.raises(core.DescriptorError) as excinfo:
        core.validate_descriptor(endpoint)
    assert excinfo.value.code == core.MATCH_SCHEMA_INVALID

    with pytest.raises(core.DescriptorError) as excinfo:
        core.parse_descriptor('schema_version: "1"\n1: x\n')
    assert excinfo.value.code == core.MATCH_SCHEMA_INVALID


def test_raw_secret_heuristic_skips_urls_paths_and_versions() -> None:
    assert not core._looks_like_raw_secret("https://example.com/" + "a" * 40)
    assert not core._looks_like_raw_secret("/run/secrets/" + "a" * 40)
    assert not core._looks_like_raw_secret("file:///run/secrets/x")
    assert not core._looks_like_raw_secret("1.2.3")
    assert core._looks_like_raw_secret("0123456789abcdef0123456789abcdef")
    assert core._looks_like_raw_secret("A" * 40)


def test_fingerprint_is_stable_and_matches_documented_formula() -> None:
    desc = descriptor()
    inputs = core.fingerprint_inputs(desc, "chat", "default", "b" * 64)
    fingerprint, digest = core.build_fingerprint(**inputs)
    again_fp, again_digest = core.build_fingerprint(
        **core.fingerprint_inputs(desc, "chat", "default", "b" * 64)
    )
    assert fingerprint == again_fp
    assert digest == again_digest
    payload = json.dumps(
        fingerprint, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    import hashlib

    assert digest == hashlib.sha256(payload).hexdigest()
    assert set(fingerprint) == {
        "service_id",
        "endpoint_url",
        "transport",
        "tier_id",
        "target_profile",
        "required_guard",
        "host_config",
        "owner_binding_sha256",
    }
    assert fingerprint["required_guard"]["hooks"] == HOOKS
    assert fingerprint["owner_binding_sha256"] == "b" * 64


def test_fingerprint_changes_with_authorization_fields() -> None:
    desc = descriptor()
    baseline = core.fingerprint_inputs(desc, "chat", "default", None)
    _, base_digest = core.build_fingerprint(**baseline)
    for changes in (
        {"endpoint_url": "http://example-service:8788/mcp"},
        {"transport": {**baseline["transport"], "network_name": "other-net"}},
        {"tier_id": "draft"},
        {"target_profile": "coder"},
        {"owner_binding_sha256": "c" * 64},
        {
            "required_guard": {
                **baseline["required_guard"],
                "min_version": "1.8",
            }
        },
        {
            "host_config": {
                "agent.image_input_mode": "native",
                "delegation.inherit_mcp_toolsets": None,
            }
        },
    ):
        changed = {**baseline, **changes}
        _, digest = core.build_fingerprint(**changed)
        assert digest != base_digest
