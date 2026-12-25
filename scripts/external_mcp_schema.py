"""Schema, dataclasses, and validation for external MCP descriptors (v1).

Pure logic: no I/O, no subprocess, no Docker, no PyYAML import at module load.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

SCHEMA_VERSION = "1"

MANAGED_BY = "external-mcp"

ENV_PREFIX = "MYOPENCLAW_EXTERNAL_"

MIN_SECRET_LEN = 16

MAX_SECRET_LEN = 512

MATCH_UNPAIRED = "MATCH_UNPAIRED"

MATCH_SCHEMA_INVALID = "MATCH_SCHEMA_INVALID"

MATCH_PAIRING_DRIFT = "MATCH_PAIRING_DRIFT"

MATCH_SECRET_INVALID = "MATCH_SECRET_INVALID"

MATCH_NETWORK_UNREACHABLE = "MATCH_NETWORK_UNREACHABLE"

MATCH_PROXY_BYPASS_MISSING = "MATCH_PROXY_BYPASS_MISSING"

MATCH_GUARD_MISSING = "MATCH_GUARD_MISSING"

MATCH_GUARD_VERSION_LOW = "MATCH_GUARD_VERSION_LOW"

MATCH_OWNER_UNBOUND = "MATCH_OWNER_UNBOUND"

MATCH_SESSION_DENIED = "MATCH_SESSION_DENIED"

MATCH_TOOLSET_MISMATCH = "MATCH_TOOLSET_MISMATCH"

MATCH_FORBIDDEN_TOOL_EXPOSED = "MATCH_FORBIDDEN_TOOL_EXPOSED"

LOCAL_DOCKER_UNAVAILABLE = "LOCAL_DOCKER_UNAVAILABLE"

LOCAL_CONFIG_CONFLICT = "LOCAL_CONFIG_CONFLICT"

LOCAL_WRITE_FAILED = "LOCAL_WRITE_FAILED"

LOCAL_RELOAD_UNAVAILABLE = "LOCAL_RELOAD_UNAVAILABLE"

LOCAL_AGENT_REFRESH_UNAVAILABLE = "LOCAL_AGENT_REFRESH_UNAVAILABLE"

REASON_CODES = (
    MATCH_UNPAIRED,
    MATCH_SCHEMA_INVALID,
    MATCH_PAIRING_DRIFT,
    MATCH_SECRET_INVALID,
    MATCH_NETWORK_UNREACHABLE,
    MATCH_PROXY_BYPASS_MISSING,
    MATCH_GUARD_MISSING,
    MATCH_GUARD_VERSION_LOW,
    MATCH_OWNER_UNBOUND,
    MATCH_SESSION_DENIED,
    MATCH_TOOLSET_MISMATCH,
    MATCH_FORBIDDEN_TOOL_EXPOSED,
    LOCAL_DOCKER_UNAVAILABLE,
    LOCAL_CONFIG_CONFLICT,
    LOCAL_WRITE_FAILED,
    LOCAL_RELOAD_UNAVAILABLE,
    LOCAL_AGENT_REFRESH_UNAVAILABLE,
)

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")

TOOL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

HOOK_RE = re.compile(r"^[a-z][a-z0-9_]*$")

VERSION_RE = re.compile(r"^[0-9]+(\.[0-9]+)*$")

NO_PROXY_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")

OWNER_RE = re.compile(r"^[^:\s]+:[^\s:]+$")

CHAT_TYPE_RE = re.compile(r"^[^\s]+$")

_TOP_LEVEL_KEYS = frozenset(
    {
        "schema_version",
        "service_id",
        "protocol",
        "endpoint",
        "transport",
        "no_proxy_hosts",
        "dashboard",
        "owner_binding",
        "tiers",
    }
)

_TIER_KEYS = frozenset(
    {
        "secret_ref",
        "required_guard",
        "host_config",
        "session_policy",
        "server_discovered_tools",
        "model_allowlist_tools",
        "forbidden_in_allowlist",
    }
)

_HOST_CONFIG_KEYS = frozenset(
    {"agent.image_input_mode", "delegation.inherit_mcp_toolsets"}
)

class DescriptorError(Exception):
    """Schema rejection. ``code`` is always ``MATCH_SCHEMA_INVALID``."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.code = MATCH_SCHEMA_INVALID
        self.detail = detail

class SecretRefError(ValueError):
    """A ``secret_ref`` is not a usable ``file://`` reference."""

@dataclass(frozen=True)
class Endpoint:
    url: str
    healthcheck_url: str
    tls_required: bool

@dataclass(frozen=True)
class Transport:
    kind: str
    network_name: str | None
    internal: bool

@dataclass(frozen=True)
class Dashboard:
    enabled: bool
    url: str
    secret_ref: str
    agent_access: str

@dataclass(frozen=True)
class OwnerBinding:
    required: bool
    format: str

@dataclass(frozen=True)
class GuardRequirement:
    plugin: str
    min_version: str
    hooks: tuple[str, ...]
    require_owner_binding: bool
    plugin_settings: Mapping[str, Any] = field(default_factory=dict)

@dataclass(frozen=True)
class SessionPolicy:
    allowed_chat_types: tuple[str, ...]
    deny_groups: bool
    deny_topics: bool
    deny_missing_chat_type: bool
    deny_subagents: bool

@dataclass(frozen=True)
class Tier:
    secret_ref: str
    required_guard: GuardRequirement | None
    host_config: Mapping[str, Any]
    session_policy: SessionPolicy
    server_discovered_tools: tuple[str, ...]
    model_allowlist_tools: tuple[str, ...]
    forbidden_in_allowlist: tuple[str, ...]

@dataclass(frozen=True)
class Descriptor:
    raw: Mapping[str, Any]
    service_id: str
    endpoint: Endpoint
    transport: Transport
    no_proxy_hosts: tuple[str, ...]
    dashboard: Dashboard | None
    owner_binding: OwnerBinding
    tiers: Mapping[str, Tier]

def _require_mapping(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise DescriptorError(f"{label}_not_object")
    return value

def _exact_keys(obj: Mapping[str, Any], expected: Iterable[str], label: str) -> None:
    expected_set = set(expected)
    keys = set(obj)
    if any(not isinstance(key, str) for key in keys):
        raise DescriptorError(f"{label}_keys:non_string_key")
    if keys != expected_set:
        missing = sorted(expected_set - keys)
        extra = sorted(keys - expected_set)
        detail = f"{label}_keys"
        if missing:
            detail += ":missing=" + ",".join(missing)
        if extra:
            detail += ":extra=" + ",".join(extra)
        raise DescriptorError(detail)

def _string_list(
    value: object,
    label: str,
    pattern: re.Pattern[str],
    *,
    unique: bool = True,
    non_empty: bool = False,
) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise DescriptorError(f"{label}_not_list")
    if non_empty and not value:
        raise DescriptorError(f"{label}_empty")
    seen: set[str] = set()
    items: list[str] = []
    for item in value:
        if not isinstance(item, str) or not pattern.fullmatch(item):
            raise DescriptorError(f"{label}_item")
        if unique and item in seen:
            raise DescriptorError(f"{label}_duplicate")
        seen.add(item)
        items.append(item)
    return tuple(items)

def parse_file_ref(ref: object) -> Path:
    """Parse a ``file://`` reference into an absolute host path."""
    if not isinstance(ref, str) or not ref.startswith("file://"):
        raise SecretRefError("secret_ref_not_file")
    path_text = ref[len("file://") :]
    if not path_text.startswith("/") or len(path_text) <= 1:
        raise SecretRefError("secret_ref_not_absolute")
    if "\x00" in path_text or "\n" in path_text or "\r" in path_text:
        raise SecretRefError("secret_ref_control")
    return Path(path_text)

def _valid_url(value: object) -> bool:
    if not isinstance(value, str):
        return False
    if not value.startswith(("http://", "https://")):
        return False
    if len(value.split("://", 1)[1]) == 0:
        return False
    return not any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value)

def _require_file_ref(value: object, label: str) -> str:
    try:
        parse_file_ref(value)
    except SecretRefError as exc:
        raise DescriptorError(f"{label}:{exc}") from None
    assert isinstance(value, str)
    return value

def _parse_endpoint(value: object) -> Endpoint:
    endpoint = _require_mapping(value, "endpoint")
    _exact_keys(endpoint, ("url", "healthcheck_url", "tls_required"), "endpoint")
    url = endpoint["url"]
    healthcheck_url = endpoint["healthcheck_url"]
    tls_required = endpoint["tls_required"]
    if not _valid_url(url):
        raise DescriptorError("endpoint_url")
    if not _valid_url(healthcheck_url):
        raise DescriptorError("endpoint_healthcheck_url")
    if not isinstance(tls_required, bool):
        raise DescriptorError("endpoint_tls_required")
    if tls_required and not (
        url.startswith("https://") and healthcheck_url.startswith("https://")
    ):
        raise DescriptorError("endpoint_tls_required")
    return Endpoint(url=url, healthcheck_url=healthcheck_url, tls_required=tls_required)

def _parse_transport(value: object) -> Transport:
    transport = _require_mapping(value, "transport")
    _exact_keys(transport, ("kind", "network_name", "internal"), "transport")
    kind = transport["kind"]
    network_name = transport["network_name"]
    internal = transport["internal"]
    if kind not in ("docker_internal", "private_tls"):
        raise DescriptorError("transport_kind")
    if not isinstance(internal, bool):
        raise DescriptorError("transport_internal")
    if kind == "docker_internal":
        if not isinstance(network_name, str) or not ID_RE.fullmatch(network_name):
            raise DescriptorError("transport_network_name")
        if internal is not True:
            raise DescriptorError("transport_internal")
    elif network_name is not None:
        if not isinstance(network_name, str) or not ID_RE.fullmatch(network_name):
            raise DescriptorError("transport_network_name")
    return Transport(kind=kind, network_name=network_name, internal=internal)

def _parse_dashboard(value: object) -> Dashboard:
    dashboard = _require_mapping(value, "dashboard")
    _exact_keys(
        dashboard,
        ("enabled", "url", "secret_ref", "agent_access"),
        "dashboard",
    )
    if not isinstance(dashboard["enabled"], bool):
        raise DescriptorError("dashboard_enabled")
    if not _valid_url(dashboard["url"]):
        raise DescriptorError("dashboard_url")
    secret_ref = _require_file_ref(
        dashboard["secret_ref"], "dashboard.secret_ref"
    )
    if dashboard["agent_access"] != "forbidden":
        raise DescriptorError("dashboard_agent_access")
    return Dashboard(
        enabled=dashboard["enabled"],
        url=dashboard["url"],
        secret_ref=secret_ref,
        agent_access=dashboard["agent_access"],
    )

def _parse_owner_binding(value: object) -> OwnerBinding:
    binding = _require_mapping(value, "owner_binding")
    _exact_keys(binding, ("required", "format"), "owner_binding")
    if not isinstance(binding["required"], bool):
        raise DescriptorError("owner_binding_required")
    fmt = binding["format"]
    if not isinstance(fmt, str) or not fmt:
        raise DescriptorError("owner_binding_format")
    return OwnerBinding(required=binding["required"], format=fmt)

def _parse_guard(value: object, label: str) -> GuardRequirement | None:
    if value is None:
        return None
    guard = _require_mapping(value, f"{label}.required_guard")
    _exact_keys(
        guard,
        (
            "plugin",
            "min_version",
            "hooks",
            "require_owner_binding",
            "plugin_settings",
        ),
        f"{label}.required_guard",
    )
    plugin = guard["plugin"]
    if not isinstance(plugin, str) or not ID_RE.fullmatch(plugin):
        raise DescriptorError(f"{label}.guard_plugin")
    min_version = guard["min_version"]
    if not isinstance(min_version, str) or not VERSION_RE.fullmatch(min_version):
        raise DescriptorError(f"{label}.guard_min_version")
    hooks = _string_list(
        guard["hooks"], f"{label}.guard_hooks", HOOK_RE, unique=True, non_empty=True
    )
    if not isinstance(guard["require_owner_binding"], bool):
        raise DescriptorError(f"{label}.guard_require_owner_binding")
    settings = _require_mapping(guard["plugin_settings"], f"{label}.guard_plugin_settings")
    clean_settings: dict[str, Any] = {}
    for key, raw in settings.items():
        if not isinstance(key, str) or not HOOK_RE.fullmatch(key):
            raise DescriptorError(f"{label}.guard_plugin_settings_key")
        if not (raw is None or isinstance(raw, (bool, int, float, str))):
            raise DescriptorError(f"{label}.guard_plugin_settings_value")
        clean_settings[key] = raw
    return GuardRequirement(
        plugin=plugin,
        min_version=min_version,
        hooks=hooks,
        require_owner_binding=guard["require_owner_binding"],
        plugin_settings=clean_settings,
    )

def _parse_tier(value: object, label: str) -> Tier:
    tier = _require_mapping(value, label)
    _exact_keys(tier, _TIER_KEYS, label)
    secret_ref = _require_file_ref(tier["secret_ref"], f"{label}.secret_ref")
    guard = _parse_guard(tier["required_guard"], label)

    host = _require_mapping(tier["host_config"], f"{label}.host_config")
    if set(host) != _HOST_CONFIG_KEYS:
        raise DescriptorError(f"{label}.host_config_keys")
    for key, raw in host.items():
        if not (raw is None or isinstance(raw, (bool, str))):
            raise DescriptorError(f"{label}.host_config_value")

    policy = _require_mapping(tier["session_policy"], f"{label}.session_policy")
    _exact_keys(
        policy,
        (
            "allowed_chat_types",
            "deny_groups",
            "deny_topics",
            "deny_missing_chat_type",
            "deny_subagents",
        ),
        f"{label}.session_policy",
    )
    allowed = _string_list(
        policy["allowed_chat_types"],
        f"{label}.allowed_chat_types",
        CHAT_TYPE_RE,
        unique=True,
        non_empty=True,
    )
    for flag in ("deny_groups", "deny_topics", "deny_missing_chat_type", "deny_subagents"):
        if not isinstance(policy[flag], bool):
            raise DescriptorError(f"{label}.{flag}")

    discovered = _string_list(
        tier["server_discovered_tools"], f"{label}.server_discovered_tools", TOOL_RE
    )
    allowlist = _string_list(
        tier["model_allowlist_tools"], f"{label}.model_allowlist_tools", TOOL_RE
    )
    forbidden = _string_list(
        tier["forbidden_in_allowlist"], f"{label}.forbidden_in_allowlist", TOOL_RE
    )
    if not set(allowlist) <= set(discovered):
        raise DescriptorError(f"{label}.model_allowlist_not_subset")
    return Tier(
        secret_ref=secret_ref,
        required_guard=guard,
        host_config=dict(host),
        session_policy=SessionPolicy(
            allowed_chat_types=allowed,
            deny_groups=policy["deny_groups"],
            deny_topics=policy["deny_topics"],
            deny_missing_chat_type=policy["deny_missing_chat_type"],
            deny_subagents=policy["deny_subagents"],
        ),
        server_discovered_tools=discovered,
        model_allowlist_tools=allowlist,
        forbidden_in_allowlist=forbidden,
    )

def _walk_string_values(value: object) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _walk_string_values(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk_string_values(item)

def _looks_like_raw_secret(value: str) -> bool:
    if not (
        re.fullmatch(r"[A-Fa-f0-9]{32,}", value)
        or re.fullmatch(r"[A-Za-z0-9+/=_-]{40,}", value)
    ):
        return False
    if "://" in value or value.startswith(("/", "~", ".")):
        return False
    if VERSION_RE.fullmatch(value):
        return False
    return True

def validate_descriptor(obj: object) -> Descriptor:
    """Strictly validate a schema v1 descriptor and return its typed form."""
    if not isinstance(obj, dict):
        raise DescriptorError("descriptor_not_object")
    keys = set(obj)
    if any(not isinstance(key, str) for key in keys):
        raise DescriptorError("top_level_key:non_string")
    unknown = sorted(keys - _TOP_LEVEL_KEYS)
    if unknown:
        raise DescriptorError("unknown_top_level:" + ",".join(unknown))
    required = _TOP_LEVEL_KEYS - {"dashboard"}
    missing = sorted(required - keys)
    if missing:
        raise DescriptorError("missing_top_level:" + ",".join(missing))

    schema_version = obj["schema_version"]
    if not isinstance(schema_version, str) or schema_version != SCHEMA_VERSION:
        raise DescriptorError("schema_version")
    service_id = obj["service_id"]
    if not isinstance(service_id, str) or not ID_RE.fullmatch(service_id):
        raise DescriptorError("service_id")

    protocol = _require_mapping(obj["protocol"], "protocol")
    _exact_keys(protocol, ("type", "transport", "stateful"), "protocol")
    if (
        protocol["type"] != "mcp"
        or protocol["transport"] != "streamable_http"
        or protocol["stateful"] is not False
    ):
        raise DescriptorError("protocol")

    endpoint = _parse_endpoint(obj["endpoint"])
    transport = _parse_transport(obj["transport"])
    no_proxy_hosts = _string_list(
        obj["no_proxy_hosts"], "no_proxy_hosts", NO_PROXY_RE, unique=False
    )
    dashboard = (
        _parse_dashboard(obj["dashboard"]) if "dashboard" in obj else None
    )
    owner_binding = _parse_owner_binding(obj["owner_binding"])

    tiers_raw = obj["tiers"]
    if not isinstance(tiers_raw, dict) or not tiers_raw:
        raise DescriptorError("tiers")
    tiers: dict[str, Tier] = {}
    for tier_id, tier_obj in tiers_raw.items():
        if not isinstance(tier_id, str) or not ID_RE.fullmatch(tier_id):
            raise DescriptorError("tier_id")
        tiers[tier_id] = _parse_tier(tier_obj, f"tiers.{tier_id}")

    for value in _walk_string_values(obj):
        if _looks_like_raw_secret(value):
            raise DescriptorError("raw_secret_suspected")

    try:
        raw = json.loads(json.dumps(obj, ensure_ascii=False))
    except (TypeError, ValueError) as exc:
        raise DescriptorError(f"descriptor_not_json:{type(exc).__name__}") from None

    return Descriptor(
        raw=raw,
        service_id=service_id,
        endpoint=endpoint,
        transport=transport,
        no_proxy_hosts=no_proxy_hosts,
        dashboard=dashboard,
        owner_binding=owner_binding,
        tiers=tiers,
    )

def parse_descriptor(text: str) -> Descriptor:
    """Parse JSON (or optional YAML) descriptor text and validate it."""
    data: object
    try:
        data = json.loads(text)
    except ValueError:
        try:
            import yaml  # type: ignore[import-not-found]
        except ImportError:
            raise DescriptorError("yaml_unavailable") from None
        try:
            data = yaml.safe_load(text)
        except Exception:
            raise DescriptorError("descriptor_unparseable") from None
    return validate_descriptor(data)

def dump_descriptor(descriptor: Descriptor) -> str:
    return json.dumps(descriptor.raw, ensure_ascii=False, indent=2, sort_keys=True)
