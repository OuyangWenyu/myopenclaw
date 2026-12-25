"""Shared fixtures for external MCP pairing, validation, and apply tests."""

from __future__ import annotations

import importlib.util
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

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


mod = _load("external_mcp_under_test", "external_mcp.py")
core = mod.core

SERVICE = "example-service"


NETWORK = "example-service-agents"


URL = "http://example-service:8787/mcp"


HEALTH_URL = "http://example-service:8787/healthz"


GUARD_PLUGIN = "example-guard"


HOOKS = ["pre_llm_call", "post_tool_call", "post_llm_call", "pre_tool_call"]


ENV_VAR = "MYOPENCLAW_EXTERNAL_EXAMPLE_SERVICE_TOKEN"


OWNER = "feishu:user1"


TOOLS = {
    "draft": ["draft_reading", "revise_draft"],
    "chat": ["draft_reading", "revise_draft", "confirm_draft"],
    "lab-review": [
        "draft_reading",
        "revise_draft",
        "confirm_draft",
        "review_lab_draft",
    ],
}


ALLOW = {
    "draft": ["draft_reading", "revise_draft"],
    "chat": ["draft_reading", "revise_draft", "confirm_draft"],
    "lab-review": ["draft_reading", "revise_draft", "confirm_draft"],
}


SECRETS = {
    "file:///run/secrets/example_token": "draft-token-0123456789abcdef",
    "file:///run/secrets/example_chat": "chat-token-0123456789abcdef0",
    "file:///run/secrets/example_dashboard": "dashboard-token-0123456789ab",
}


SECRET_BY_TIER = {
    "draft": "file:///run/secrets/example_token",
    "chat": "file:///run/secrets/example_chat",
    "lab-review": "file:///run/secrets/example_chat",
}


NULL_HOST = {
    "agent.image_input_mode": None,
    "delegation.inherit_mcp_toolsets": None,
}


POLICY = {
    "allowed_chat_types": ["dm"],
    "deny_groups": True,
    "deny_topics": True,
    "deny_missing_chat_type": True,
    "deny_subagents": True,
}


def _tier(
    *,
    secret_ref: str,
    guard: dict | None,
    host: dict,
    discovered: list[str],
    allowlist: list[str],
    forbidden: list[str],
) -> dict:
    return {
        "secret_ref": secret_ref,
        "required_guard": guard,
        "host_config": host,
        "session_policy": dict(POLICY),
        "server_discovered_tools": list(discovered),
        "model_allowlist_tools": list(allowlist),
        "forbidden_in_allowlist": list(forbidden),
    }


def descriptor_dict() -> dict:
    goon_guard = {
        "plugin": GUARD_PLUGIN,
        "min_version": "1.7",
        "hooks": list(HOOKS),
        "require_owner_binding": True,
        "plugin_settings": {"lab_review": False, "daily_quick": False},
    }
    lab_guard = {
        **goon_guard,
        "plugin_settings": {"lab_review": True, "daily_quick": False},
    }
    tiers = {
        "draft": _tier(
            secret_ref=SECRET_BY_TIER["draft"],
            guard=None,
            host=dict(NULL_HOST),
            discovered=TOOLS["draft"],
            allowlist=ALLOW["draft"],
            forbidden=[],
        ),
        "chat": _tier(
            secret_ref=SECRET_BY_TIER["chat"],
            guard=goon_guard,
            host=dict(NULL_HOST),
            discovered=TOOLS["chat"],
            allowlist=ALLOW["chat"],
            forbidden=[],
        ),
        "lab-review": _tier(
            secret_ref=SECRET_BY_TIER["lab-review"],
            guard=lab_guard,
            host={
                "agent.image_input_mode": "native",
                "delegation.inherit_mcp_toolsets": False,
            },
            discovered=TOOLS["lab-review"],
            allowlist=ALLOW["lab-review"],
            forbidden=["review_lab_draft"],
        ),
    }
    return {
        "schema_version": "1",
        "service_id": SERVICE,
        "protocol": {"type": "mcp", "transport": "streamable_http", "stateful": False},
        "endpoint": {
            "url": URL,
            "healthcheck_url": HEALTH_URL,
            "tls_required": False,
        },
        "transport": {
            "kind": "docker_internal",
            "network_name": NETWORK,
            "internal": True,
        },
        "no_proxy_hosts": [SERVICE],
        "dashboard": {
            "enabled": True,
            "url": "http://127.0.0.1:8790",
            "secret_ref": "file:///run/secrets/example_dashboard",
            "agent_access": "forbidden",
        },
        "owner_binding": {"required": True, "format": "<platform>:<sender_id>"},
        "tiers": tiers,
    }


def profile_config(
    tier: str,
    *,
    owner: str | None = OWNER,
    settings: dict | None = None,
    host: dict | None = None,
) -> str:
    tiers = descriptor_dict()["tiers"]
    guard = tiers[tier]["required_guard"]
    if settings is None:
        settings = dict(guard["plugin_settings"]) if guard else {
            "lab_review": False,
            "daily_quick": False,
        }
    if host is None:
        host = tiers[tier]["host_config"]
    lines = ["model: test", "plugins:", "  entries:", f"    {GUARD_PLUGIN}:", "      settings:"]
    if owner is not None:
        lines.append(f'        owner: "{owner}"')
    for key, value in settings.items():
        if isinstance(value, bool):
            rendered = "true" if value else "false"
        elif value is None:
            rendered = "null"
        elif isinstance(value, str):
            rendered = f'"{value}"'
        else:
            rendered = str(value)
        lines.append(f"        {key}: {rendered}")
    image_mode = host.get("agent.image_input_mode")
    lines += [
        "agent:",
        f"  image_input_mode: {image_mode if image_mode is not None else 'null'}",
    ]
    inherit = host.get("delegation.inherit_mcp_toolsets")
    if isinstance(inherit, bool):
        inherit_text = "true" if inherit else "false"
    else:
        inherit_text = "null"
    lines += [
        "delegation:",
        f"  inherit_mcp_toolsets: {inherit_text}",
        "mcp_servers:",
        "  zotero:",
        "    url: http://zotero-mcp:8002/mcp",
    ]
    return "\n".join(lines) + "\n"


def manifest_text(
    *,
    version: str = "1.7",
    hooks: list[str] | None = None,
) -> str:
    lines = [
        f'name: "{GUARD_PLUGIN}"',
        f'version: "{version}"',
        "provides_hooks:",
    ]
    lines += [f"  - {hook}" for hook in (HOOKS if hooks is None else hooks)]
    return "\n".join(lines) + "\n"


@dataclass
class Workspace:
    tmp_path: Path
    store: Path
    hermes_root: Path
    profile_home: Path
    config: Path
    env: Path
    plugin_yaml: Path
    descriptor_path: Path
    mapping: dict[str, str]
    secret_files: dict[str, Path]
    tier: str


def make_workspace(
    tmp_path: Path,
    *,
    tier: str = "chat",
    profile: str = "default",
    container: str = "hermes",
    version: str = "1.7",
    hooks: list[str] | None = None,
    owner: str | None = OWNER,
    with_plugin: bool = True,
    config_text: str | None = None,
    descriptor: dict | None = None,
    secret_contents: dict[str, str] | None = None,
) -> Workspace:
    store = tmp_path / "store"
    hermes_root = tmp_path / "hermes"
    profile_home = hermes_root if profile == "default" else hermes_root / "profiles" / profile
    profile_home.mkdir(parents=True, exist_ok=True)
    config = profile_home / "config.yaml"
    env = profile_home / ".env"
    config.write_text(
        config_text if config_text is not None else profile_config(tier, owner=owner),
        encoding="utf-8",
    )
    secrets_dir = tmp_path / "secret-files"
    secrets_dir.mkdir(exist_ok=True)
    contents = dict(SECRETS)
    if secret_contents:
        contents.update(secret_contents)
    mapping: dict[str, str] = {}
    secret_files: dict[str, Path] = {}
    for index, (ref, value) in enumerate(contents.items()):
        path = secrets_dir / f"secret-{index}"
        path.write_text(value, encoding="utf-8")
        mapping[ref] = str(path)
        secret_files[ref] = path
    plugin_yaml = profile_home / "plugins" / GUARD_PLUGIN / "plugin.yaml"
    if with_plugin:
        plugin_yaml.parent.mkdir(parents=True, exist_ok=True)
        plugin_yaml.write_text(manifest_text(version=version, hooks=hooks), encoding="utf-8")
    descriptor_path = tmp_path / "descriptor.json"
    descriptor_path.write_text(
        json.dumps(descriptor if descriptor is not None else descriptor_dict()),
        encoding="utf-8",
    )
    return Workspace(
        tmp_path=tmp_path,
        store=store,
        hermes_root=hermes_root,
        profile_home=profile_home,
        config=config,
        env=env,
        plugin_yaml=plugin_yaml,
        descriptor_path=descriptor_path,
        mapping=mapping,
        secret_files=secret_files,
        tier=tier,
    )


def pair_workspace(
    ws: Workspace,
    *,
    tier: str | None = None,
    profile: str = "default",
    container: str = "hermes",
) -> Any:
    return mod.pair_service(
        ws.store,
        ws.hermes_root,
        service_id=SERVICE,
        descriptor_path=ws.descriptor_path,
        tier_id=tier or ws.tier,
        profile=profile,
        container=container,
        secret_files=ws.mapping,
    )


class FakeDocker:
    def __init__(
        self,
        *,
        running: bool = True,
        networks: set[str] | None = None,
        internal: bool | None = True,
        env: dict[str, str] | None = None,
        unavailable: bool = False,
    ) -> None:
        self.running = running
        self.networks = set(networks or set())
        self.internal = internal
        self.env = dict(env or {})
        self.unavailable = unavailable
        self.calls: list[tuple] = []
        self.connect_calls: list[tuple[str, str]] = []
        self.disconnect_calls: list[tuple[str, str]] = []

    def _check(self) -> None:
        if self.unavailable:
            raise mod.DockerUnavailable("docker_unavailable")

    def container_running(self, container: str) -> bool:
        self._check()
        self.calls.append(("running", container))
        return self.running

    def container_env(self, container: str) -> dict[str, str]:
        self._check()
        self.calls.append(("env", container))
        return dict(self.env)

    def container_networks(self, container: str) -> set[str]:
        self._check()
        self.calls.append(("networks", container))
        return set(self.networks)

    def network_internal(self, network: str) -> bool | None:
        self._check()
        self.calls.append(("internal", network))
        return self.internal

    def network_connect(self, network: str, container: str) -> bool:
        self._check()
        self.calls.append(("connect", network, container))
        self.connect_calls.append((network, container))
        if network in self.networks:
            return False
        self.networks.add(network)
        return True

    def network_disconnect(self, network: str, container: str) -> None:
        self._check()
        self.calls.append(("disconnect", network, container))
        self.disconnect_calls.append((network, container))
        self.networks.discard(network)


class FakeProbe:
    def __init__(self, result: dict | None = None, *, tier: str = "chat") -> None:
        self.result = result if result is not None else {"ok": True, "tools": list(TOOLS[tier])}
        self.calls: list[tuple[str, str, str, str]] = []

    def __call__(
        self, container: str, healthcheck_url: str, url: str, token: str
    ) -> dict:
        self.calls.append((container, healthcheck_url, url, token))
        return self.result


_UNSET = object()


class FakeReload:
    def __init__(
        self,
        result: Any = _UNSET,
        *,
        config_path: Path | None = None,
    ) -> None:
        self.result = (
            {"reloaded": True, "activations": {GUARD_PLUGIN: {"hooks": list(HOOKS)}}}
            if result is _UNSET
            else result
        )
        self.config_path = config_path
        self.calls: list[tuple[str, str]] = []
        self.config_snapshots: list[str | None] = []

    def __call__(self, profile: str, container: str) -> dict | None:
        self.calls.append((profile, container))
        if self.config_path is not None:
            try:
                self.config_snapshots.append(self.config_path.read_text(encoding="utf-8"))
            except OSError:
                self.config_snapshots.append(None)
        return self.result


def make_deps(
    ws: Workspace,
    *,
    tier: str | None = None,
    docker: Any | None = None,
    probe: Any | None = None,
    reload: Any | None = None,
) -> Any:
    tier_name = tier or ws.tier
    return mod.Deps(
        docker=docker if docker is not None else FakeDocker(),
        probe=probe if probe is not None else FakeProbe(tier=tier_name),
        reload=reload if reload is not None else FakeReload(),
        hermes_root=ws.hermes_root,
    )


def apply_pair(ws: Workspace, deps: Any, *, dry_run: bool = False) -> Any:
    pair = mod.load_pair(ws.store, SERVICE)
    assert pair is not None
    return mod.apply_service(pair, ws.store, deps, dry_run=dry_run)


class ExplodingDocker:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"docker.{name} must not be called")


def exploding_deps(ws: Workspace) -> Any:
    def fail_probe(*args: Any) -> Any:
        raise AssertionError("probe must not be called")

    def fail_reload(*args: Any) -> Any:
        raise AssertionError("reload must not be called")

    return mod.Deps(
        docker=ExplodingDocker(),
        probe=fail_probe,
        reload=fail_reload,
        hermes_root=ws.hermes_root,
    )


def attach_workspace(ws: Workspace, *, reload_obj: Any | None = None) -> Any:
    assert pair_workspace(ws).code is None
    deps = make_deps(
        ws,
        docker=FakeDocker(),
        probe=FakeProbe(tier=ws.tier),
        reload=reload_obj if reload_obj is not None else FakeReload(),
    )
    result = apply_pair(ws, deps)
    assert result.code is None, result
    assert result.status == "applied"
    return deps


def assert_revoked(ws: Workspace, docker: FakeDocker) -> None:
    data = yaml.safe_load(ws.config.read_text(encoding="utf-8"))
    assert SERVICE not in (data.get("mcp_servers") or {})
    assert "zotero" in data["mcp_servers"]
    assert not ws.env.exists() or ENV_VAR not in ws.env.read_text(encoding="utf-8")
    assert NETWORK not in docker.networks
