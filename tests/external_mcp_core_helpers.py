"""Shared fixtures for external MCP core tests."""

from __future__ import annotations

import copy
import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load(name: str, filename: str):
    module = sys.modules.get(name)
    if module is not None:
        return module
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


core = _load("external_mcp_core_under_test", "external_mcp_core.py")
ensure_core = _load("ensure_hermes_mcp_for_external_test", "ensure_hermes_mcp.py")


HOOKS = ["pre_llm_call", "post_tool_call", "post_llm_call", "pre_tool_call"]

GUARD = {
    "plugin": "example-guard",
    "min_version": "1.7",
    "hooks": list(HOOKS),
    "require_owner_binding": True,
    "plugin_settings": {"lab_review": False, "daily_quick": False},
}

POLICY = {
    "allowed_chat_types": ["dm"],
    "deny_groups": True,
    "deny_topics": True,
    "deny_missing_chat_type": True,
    "deny_subagents": True,
}

NULL_HOST = {
    "agent.image_input_mode": None,
    "delegation.inherit_mcp_toolsets": None,
}

BASE: dict = {
    "schema_version": "1",
    "service_id": "example-service",
    "protocol": {"type": "mcp", "transport": "streamable_http", "stateful": False},
    "endpoint": {
        "url": "http://example-service:8787/mcp",
        "healthcheck_url": "http://example-service:8787/healthz",
        "tls_required": False,
    },
    "transport": {
        "kind": "docker_internal",
        "network_name": "example-service-agents",
        "internal": True,
    },
    "no_proxy_hosts": ["example-service"],
    "dashboard": {
        "enabled": True,
        "url": "http://127.0.0.1:8790",
        "secret_ref": "file:///run/secrets/example_dashboard",
        "agent_access": "forbidden",
    },
    "owner_binding": {"required": True, "format": "<platform>:<sender_id>"},
    "tiers": {
        "draft": {
            "secret_ref": "file:///run/secrets/example_token",
            "required_guard": None,
            "host_config": dict(NULL_HOST),
            "session_policy": dict(POLICY),
            "server_discovered_tools": ["draft_reading", "revise_draft"],
            "model_allowlist_tools": ["draft_reading", "revise_draft"],
            "forbidden_in_allowlist": [],
        },
        "chat": {
            "secret_ref": "file:///run/secrets/example_chat",
            "required_guard": copy.deepcopy(GUARD),
            "host_config": dict(NULL_HOST),
            "session_policy": dict(POLICY),
            "server_discovered_tools": ["draft_reading", "revise_draft", "confirm_draft"],
            "model_allowlist_tools": ["draft_reading", "revise_draft", "confirm_draft"],
            "forbidden_in_allowlist": [],
        },
        "lab-review": {
            "secret_ref": "file:///run/secrets/example_chat",
            "required_guard": {
                **copy.deepcopy(GUARD),
                "plugin_settings": {"lab_review": True, "daily_quick": False},
            },
            "host_config": {
                "agent.image_input_mode": "native",
                "delegation.inherit_mcp_toolsets": False,
            },
            "session_policy": dict(POLICY),
            "server_discovered_tools": [
                "draft_reading",
                "revise_draft",
                "confirm_draft",
                "review_lab_draft",
            ],
            "model_allowlist_tools": ["draft_reading", "revise_draft", "confirm_draft"],
            "forbidden_in_allowlist": ["review_lab_draft"],
        },
    },
}

def raw() -> dict:
    return copy.deepcopy(BASE)

def descriptor() -> object:
    return core.validate_descriptor(raw())

def tier(name: str):
    return descriptor().tiers[name]
