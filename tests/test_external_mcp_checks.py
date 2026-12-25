"""Checks tests for external MCP secrets, proxy, YAML lookup, guard, owner, toolset.

Run: uv run --with pytest --with pyyaml pytest tests/test_external_mcp_checks.py -q
"""

from __future__ import annotations

import dataclasses
import importlib.util
import sys
from pathlib import Path

import pytest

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
HOOKS = helpers.HOOKS
NULL_HOST = helpers.NULL_HOST
tier = helpers.tier

def test_parse_file_ref() -> None:
    assert core.parse_file_ref("file:///run/secrets/x") == Path("/run/secrets/x")
    for bad in ("http://x/y", "file://relative", "file:///", "file:///a\nb", 5):
        with pytest.raises(core.SecretRefError):
            core.parse_file_ref(bad)


def test_resolve_secret_ref_prefers_mapping() -> None:
    mapping = {"file:///run/secrets/x": "/host/secrets/x"}
    assert core.resolve_secret_ref("file:///run/secrets/x", mapping) == Path(
        "/host/secrets/x"
    )
    assert core.resolve_secret_ref("file:///run/secrets/y", mapping) == Path(
        "/run/secrets/y"
    )
    assert core.resolve_secret_ref("file:///run/secrets/x", {"file:///run/secrets/x": "rel"}) is None
    assert core.resolve_secret_ref("http://x", None) is None


def test_validate_secret_value_rules() -> None:
    good = "a" * 32
    assert core.validate_secret_value(f"  {good}\n") == (good, "")
    assert core.validate_secret_value("") == (None, "empty")
    assert core.validate_secret_value("   \n") == (None, "empty")
    assert core.validate_secret_value("a" * 15) == (None, "length")
    assert core.validate_secret_value("a" * 513) == (None, "length")
    assert core.validate_secret_value("a" * 16)[0] == "a" * 16
    assert core.validate_secret_value("a" * 512)[0] == "a" * 512
    assert core.validate_secret_value("abc def ghi jkl mno")[0] is None
    assert core.validate_secret_value("abcdefghijklmnop\x00")[0] is None
    assert core.validate_secret_value("abcdefghijklmnop\tq")[0] is None


def test_secrets_distinct() -> None:
    assert core.secrets_distinct([("ref_a", "a" * 16), ("ref_b", "b" * 16)])
    assert core.secrets_distinct([("ref_a", "a" * 16), ("ref_a", "a" * 16)])
    assert not core.secrets_distinct([("ref_a", "a" * 16), ("ref_b", "a" * 16)])


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"NO_PROXY": "other"},
        {"HTTP_PROXY": ""},
        {"HTTP_PROXY": "http://proxy", "NO_PROXY": "*", "no_proxy": "*"},
        {"Https_Proxy": "http://p", "NO_PROXY": "example-service", "no_proxy": "example-service"},
        {"ALL_PROXY": "socks5://p", "NO_PROXY": ".example-service", "no_proxy": ".example-service"},
        {"HTTP_PROXY": "http://p", "NO_PROXY": "*.example-service", "no_proxy": "*.example-service"},
        {"HTTP_PROXY": "http://p", "NO_PROXY": " a , example-service ", "no_proxy": "example-service"},
    ],
)
def test_proxy_bypass_passes(env: dict) -> None:
    ok, detail = core.check_proxy_bypass(env, ["example-service"])
    assert ok, detail


@pytest.mark.parametrize(
    "env,detail_part",
    [
        ({"HTTPS_PROXY": "http://p"}, "missing:"),
        ({"HTTPS_PROXY": "http://p", "NO_PROXY": "*"}, "no_proxy"),
        ({"HTTPS_PROXY": "http://p", "no_proxy": "*"}, "NO_PROXY"),
        (
            {"HTTPS_PROXY": "http://p", "NO_PROXY": "other", "no_proxy": "*"},
            "uncovered:example-service",
        ),
        (
            {"HTTPS_PROXY": "http://p", "NO_PROXY": "*", "no_proxy": "other"},
            "uncovered:example-service",
        ),
        (
            {"HTTPS_PROXY": "http://p", "NO_PROXY": " ", "no_proxy": "*"},
            "NO_PROXY",
        ),
    ],
)
def test_proxy_bypass_fails(env: dict, detail_part: str) -> None:
    ok, detail = core.check_proxy_bypass(env, ["example-service"])
    assert not ok
    assert detail_part in detail


def test_version_comparison() -> None:
    assert core.version_tuple("1.7") == (1, 7)
    assert core.version_ge("1.7", "1.7")
    assert core.version_ge("1.10", "1.7")
    assert core.version_ge("1.7.0", "1.7")
    assert core.version_ge("2", "1.9.9")
    assert not core.version_ge("1.6", "1.7")
    assert not core.version_ge("1.7", "1.10")
    with pytest.raises(ValueError):
        core.version_tuple("v1")


CONFIG = """\
# top comment
plugins:
  entries:
    example-guard:
      settings:
        owner: "feishu:user1"
        lab_review: false
        daily_quick: true
        quoted_single: 'it''s'
        escaped: "a\\"b\\\\c"
        number: 12
        ratio: 1.5
        nothing: null
        tilde: ~
        bool_upper: True
        empty_value:
    "quoted-key":
      settings:
        ok: yes
agent:
  image_input_mode: native
delegation:
  inherit_mcp_toolsets: false
mcp_servers:
  zotero:
    url: http://zotero-mcp:8002/mcp
"""


def test_lookup_scalars_parses_types_and_quotes() -> None:
    paths = [
        ("plugins", "entries", "example-guard", "settings", "owner"),
        ("plugins", "entries", "example-guard", "settings", "lab_review"),
        ("plugins", "entries", "example-guard", "settings", "daily_quick"),
        ("plugins", "entries", "example-guard", "settings", "quoted_single"),
        ("plugins", "entries", "example-guard", "settings", "escaped"),
        ("plugins", "entries", "example-guard", "settings", "number"),
        ("plugins", "entries", "example-guard", "settings", "ratio"),
        ("plugins", "entries", "example-guard", "settings", "nothing"),
        ("plugins", "entries", "example-guard", "settings", "tilde"),
        ("plugins", "entries", "example-guard", "settings", "bool_upper"),
        ("plugins", "entries", "example-guard", "settings", "empty_value"),
        ("plugins", "entries", "quoted-key", "settings", "ok"),
        ("agent", "image_input_mode"),
        ("delegation", "inherit_mcp_toolsets"),
        ("mcp_servers", "zotero", "url"),
        ("agent", "missing"),
    ]
    values = core.lookup_scalars(CONFIG, paths)
    assert values[("plugins", "entries", "example-guard", "settings", "owner")] == "feishu:user1"
    assert values[("plugins", "entries", "example-guard", "settings", "lab_review")] is False
    assert values[("plugins", "entries", "example-guard", "settings", "daily_quick")] is True
    assert values[("plugins", "entries", "example-guard", "settings", "quoted_single")] == "it's"
    assert values[("plugins", "entries", "example-guard", "settings", "escaped")] == 'a"b\\c'
    assert values[("plugins", "entries", "example-guard", "settings", "number")] == 12
    assert values[("plugins", "entries", "example-guard", "settings", "ratio")] == 1.5
    assert values[("plugins", "entries", "example-guard", "settings", "nothing")] is None
    assert values[("plugins", "entries", "example-guard", "settings", "tilde")] is None
    assert values[("plugins", "entries", "example-guard", "settings", "bool_upper")] is True
    assert values[("plugins", "entries", "example-guard", "settings", "empty_value")] is None
    assert values[("plugins", "entries", "quoted-key", "settings", "ok")] == "yes"
    assert values[("agent", "image_input_mode")] == "native"
    assert values[("delegation", "inherit_mcp_toolsets")] is False
    assert values[("mcp_servers", "zotero", "url")] == "http://zotero-mcp:8002/mcp"
    assert ("agent", "missing") not in values


def test_parse_plugin_manifest() -> None:
    text = """\
name: "example-guard"
version: "1.7"
description: test
provides_hooks:
  - pre_llm_call
  - post_tool_call
"""
    manifest = core.parse_plugin_manifest(text)
    assert manifest == {
        "name": "example-guard",
        "version": "1.7",
        "provides_hooks": ["pre_llm_call", "post_tool_call"],
    }
    inline = core.parse_plugin_manifest(
        "name: example-guard\nversion: 1.7\nprovides_hooks: [a_hook, b_hook]\n"
    )
    assert inline["version"] == "1.7"
    assert inline["provides_hooks"] == ["a_hook", "b_hook"]
    empty = core.parse_plugin_manifest("description: only\n")
    assert empty == {"name": None, "version": None, "provides_hooks": []}


def test_check_guard_paths() -> None:
    guard = tier("lab-review").required_guard
    host = tier("lab-review").host_config
    manifest = {
        "name": "example-guard",
        "version": "1.7",
        "provides_hooks": list(HOOKS),
    }
    ok_config = """\
plugins:
  entries:
    example-guard:
      settings:
        lab_review: true
        daily_quick: false
agent:
  image_input_mode: native
delegation:
  inherit_mcp_toolsets: false
"""
    assert core.check_guard(manifest, ok_config, guard, host) == (None, None)
    assert core.check_guard(None, ok_config, guard, host) == (
        core.MATCH_GUARD_MISSING,
        "plugin_missing",
    )
    missing_hook = {**manifest, "provides_hooks": HOOKS[:-1]}
    code, detail = core.check_guard(missing_hook, ok_config, guard, host)
    assert code == core.MATCH_GUARD_MISSING
    assert detail == "hooks_missing:pre_tool_call"
    low = {**manifest, "version": "1.6"}
    assert core.check_guard(low, ok_config, guard, host)[0] == core.MATCH_GUARD_VERSION_LOW

    bad_setting = ok_config.replace("lab_review: true", "lab_review: false")
    code, detail = core.check_guard(manifest, bad_setting, guard, host)
    assert (code, detail) == (core.MATCH_GUARD_MISSING, "plugin_settings:lab_review")

    type_mismatch = ok_config.replace("lab_review: true", "lab_review: 1")
    code, detail = core.check_guard(manifest, type_mismatch, guard, host)
    assert (code, detail) == (core.MATCH_GUARD_MISSING, "plugin_settings:lab_review")

    bad_host = ok_config.replace("inherit_mcp_toolsets: false", "inherit_mcp_toolsets: true")
    code, detail = core.check_guard(manifest, bad_host, guard, host)
    assert (code, detail) == (
        core.MATCH_GUARD_MISSING,
        "host_config:delegation.inherit_mcp_toolsets",
    )
    missing_host = ok_config.replace("agent:\n  image_input_mode: native\n", "")
    code, detail = core.check_guard(manifest, missing_host, guard, host)
    assert (code, detail) == (
        core.MATCH_GUARD_MISSING,
        "host_config:agent.image_input_mode",
    )


def test_check_guard_null_host_config_is_skipped() -> None:
    guard = tier("chat").required_guard
    config = """\
plugins:
  entries:
    example-guard:
      settings:
        lab_review: false
        daily_quick: false
"""
    manifest = {"name": "example-guard", "version": "1.7", "provides_hooks": list(HOOKS)}
    assert core.check_guard(manifest, config, guard) == (None, None)
    assert core.check_guard(manifest, config, guard, dict(NULL_HOST)) == (None, None)


def test_check_owner_paths() -> None:
    guard = tier("chat").required_guard
    config = """\
plugins:
  entries:
    example-guard:
      settings:
        owner: "feishu:user1"
"""
    owner_sha = core.hash_owner("feishu:user1")
    assert core.check_owner(config, guard, owner_sha) == (None, None)
    assert core.check_owner("plugins:\n  entries: {}\n", guard, owner_sha) == (
        core.MATCH_OWNER_UNBOUND,
        {"guard_reason": "OWNER_UNSET"},
    )
    assert core.check_owner(
        "plugins:\n  entries:\n    example-guard:\n      settings:\n        owner: 123\n",
        guard,
        owner_sha,
    ) == (core.MATCH_OWNER_UNBOUND, {"guard_reason": "OWNER_UNSET"})
    invalid = config.replace("feishu:user1", "no-colon")
    assert core.check_owner(invalid, guard, owner_sha) == (
        core.MATCH_OWNER_UNBOUND,
        {"guard_reason": "OWNER_INVALID"},
    )
    spaced = config.replace("feishu:user1", "feishu: user1")
    assert core.check_owner(spaced, guard, owner_sha) == (
        core.MATCH_OWNER_UNBOUND,
        {"guard_reason": "OWNER_INVALID"},
    )
    assert core.check_owner(config, guard, core.hash_owner("feishu:other")) == (
        core.MATCH_OWNER_UNBOUND,
        {"guard_reason": "OWNER_MISMATCH"},
    )
    assert core.check_owner(config, None, None) == (None, None)
    no_binding = core.GuardRequirement(
        plugin=guard.plugin,
        min_version=guard.min_version,
        hooks=guard.hooks,
        require_owner_binding=False,
        plugin_settings=guard.plugin_settings,
    )
    assert core.check_owner("", no_binding, None) == (None, None)


def test_check_toolset_paths() -> None:
    lab = tier("lab-review")
    discovered = [
        "draft_reading",
        "revise_draft",
        "confirm_draft",
        "review_lab_draft",
    ]
    assert core.check_toolset(discovered, lab) == (None, None)
    code, detail = core.check_toolset(discovered[:-1], lab)
    assert code == core.MATCH_TOOLSET_MISMATCH
    assert detail["missing"] == ["review_lab_draft"]
    code, detail = core.check_toolset(discovered + ["extra_tool"], lab)
    assert code == core.MATCH_TOOLSET_MISMATCH
    assert detail["extra"] == ["extra_tool"]
    code, detail = core.check_toolset(discovered + ["revise_draft"], lab)
    assert code == core.MATCH_TOOLSET_MISMATCH
    assert detail["duplicates"] == ["revise_draft"]

    exposed = dataclasses.replace(
        lab,
        model_allowlist_tools=lab.model_allowlist_tools + ("review_lab_draft",),
    )
    code, detail = core.check_toolset(discovered, exposed)
    assert code == core.MATCH_FORBIDDEN_TOOL_EXPOSED
    assert detail == {"forbidden": ["review_lab_draft"]}

    unaccounted = dataclasses.replace(lab, forbidden_in_allowlist=())
    code, detail = core.check_toolset(discovered, unaccounted)
    assert code == core.MATCH_TOOLSET_MISMATCH
    assert detail == {"missing": [], "extra": ["review_lab_draft"]}
