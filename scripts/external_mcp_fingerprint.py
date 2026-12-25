"""Fingerprint helpers for external MCP pairing records."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any, Mapping


def _load_sibling(name: str, marker: str):
    module = sys.modules.get(name)
    if module is not None and hasattr(module, marker):
        return module
    path = Path(__file__).resolve().parent / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


schema = _load_sibling("external_mcp_schema", "validate_descriptor")
Descriptor = schema.Descriptor
GuardRequirement = schema.GuardRequirement
Transport = schema.Transport


def guard_dict(guard: GuardRequirement | None) -> dict[str, Any] | None:
    if guard is None:
        return None
    return {
        "plugin": guard.plugin,
        "min_version": guard.min_version,
        "hooks": list(guard.hooks),
        "require_owner_binding": guard.require_owner_binding,
        "plugin_settings": dict(guard.plugin_settings),
    }


def transport_dict(transport: Transport) -> dict[str, Any]:
    return {
        "kind": transport.kind,
        "network_name": transport.network_name,
        "internal": transport.internal,
    }


def host_config_dict(host_config: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "agent.image_input_mode": host_config.get("agent.image_input_mode"),
        "delegation.inherit_mcp_toolsets": host_config.get(
            "delegation.inherit_mcp_toolsets"
        ),
    }


def fingerprint_digest(fingerprint: Mapping[str, Any]) -> str:
    payload = json.dumps(
        fingerprint, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def fingerprint_inputs(
    descriptor: Descriptor,
    tier_id: str,
    target_profile: str,
    owner_binding_sha256: str | None,
) -> dict[str, Any]:
    tier = descriptor.tiers[tier_id]
    return {
        "service_id": descriptor.service_id,
        "endpoint_url": descriptor.endpoint.url,
        "transport": transport_dict(descriptor.transport),
        "tier_id": tier_id,
        "target_profile": target_profile,
        "required_guard": guard_dict(tier.required_guard),
        "host_config": host_config_dict(tier.host_config),
        "owner_binding_sha256": owner_binding_sha256,
    }


def build_fingerprint(
    service_id: str,
    endpoint_url: str,
    transport: Mapping[str, Any],
    tier_id: str,
    target_profile: str,
    required_guard: Mapping[str, Any] | None,
    host_config: Mapping[str, Any],
    owner_binding_sha256: str | None,
) -> tuple[dict[str, Any], str]:
    """Build the canonical fingerprint dict and its sha256."""
    fingerprint = {
        "service_id": service_id,
        "endpoint_url": endpoint_url,
        "transport": {
            "kind": transport["kind"],
            "network_name": transport["network_name"],
            "internal": transport["internal"],
        },
        "tier_id": tier_id,
        "target_profile": target_profile,
        "required_guard": required_guard,
        "host_config": {
            "agent.image_input_mode": host_config["agent.image_input_mode"],
            "delegation.inherit_mcp_toolsets": host_config[
                "delegation.inherit_mcp_toolsets"
            ],
        },
        "owner_binding_sha256": owner_binding_sha256,
    }
    return fingerprint, fingerprint_digest(fingerprint)
