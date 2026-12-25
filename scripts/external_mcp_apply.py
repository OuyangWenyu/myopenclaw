"""Apply, revoke, detach/unpair, and status orchestration for external MCP services."""

from __future__ import annotations

import importlib.util
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence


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


core = _load_sibling("external_mcp_core", "validate_descriptor")
store = _load_sibling("external_mcp_store", "profile_paths")
validate = _load_sibling("external_mcp_validate", "validate_service")
ensure_mcp = _load_sibling("ensure_hermes_mcp", "ensure_managed_block")

ExternalMcpError = store.ExternalMcpError
UsageError = store.UsageError
_valid_id = store._valid_id
_valid_profile = store._valid_profile
profile_paths = store.profile_paths
store_paths = store.store_paths
load_pair = store.load_pair
load_pairs = store.load_pairs
atomic_write = store.atomic_write
_config_mode = store._config_mode
_read_text_or_empty = store._read_text_or_empty
default_hermes_root = store.default_hermes_root
Deps = validate.Deps
load_pair_descriptor = validate.load_pair_descriptor
validate_service = validate.validate_service

@dataclass(frozen=True)
class ServiceResult:
    service_id: str
    code: str | None = None
    detail: object = None
    config_changed: bool = False
    env_changed: bool = False
    connected_now: bool = False
    reloaded: bool | None = None
    agents_refreshed: bool = False
    warnings: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()
    dry_run: bool = False
    revoked: bool = False

    @property
    def status(self) -> str:
        if self.code:
            return "failed"
        if self.dry_run:
            return "dry-run"
        if self.config_changed or self.env_changed or self.connected_now:
            return "applied"
        if self.revoked:
            return "revoked"
        return "unchanged"


def _remove_managed_entry(text: str, service_id: str) -> tuple[str, str]:
    target = ensure_mcp.McpTarget(
        server_name=service_id,
        managed_by=core.MANAGED_BY,
        url_env="",
        token_env="",
        description="external-mcp",
    )
    return ensure_mcp.ensure(text, target, enabled=False)


def _add_warning(warnings: list[str], code: str) -> None:
    if code not in warnings:
        warnings.append(code)


def _check_activations(
    result: Mapping[str, Any], guard: Any, warnings: list[str]
) -> None:
    activations = result.get("activations")
    hooks: object = None
    names = {guard.plugin, guard.plugin.replace("-", "_")}
    if isinstance(activations, Mapping):
        entry = activations.get(guard.plugin)
        if entry is None:
            entry = activations.get(guard.plugin.replace("-", "_"))
        if isinstance(entry, Mapping):
            hooks = entry.get("hooks")
        elif isinstance(entry, list):
            hooks = entry
    elif isinstance(activations, list):
        # Hermes reload-plugins answers with a list of activation summaries:
        # {"name": ..., "activated_now": {"hooks": [...]}, ...}.
        for item in activations:
            if not isinstance(item, Mapping):
                continue
            item_names = {
                value
                for value in (item.get("name"), item.get("key"))
                if isinstance(value, str)
            }
            if not item_names & names:
                continue
            now = item.get("activated_now")
            if isinstance(now, Mapping):
                hooks = now.get("hooks")
            elif isinstance(item.get("hooks"), list):
                hooks = item.get("hooks")
            if hooks is not None:
                break
    if not isinstance(hooks, list) or any(hook not in hooks for hook in guard.hooks):
        _add_warning(warnings, "guard_activation_missing")


def _call_reload(
    deps: Deps,
    profile: str,
    container: str,
    guard: Any,
    warnings: list[str],
) -> tuple[bool, bool]:
    try:
        result = deps.reload(profile, container)
    except Exception:
        result = None
    if not isinstance(result, Mapping) or result.get("reloaded") is not True:
        _add_warning(warnings, core.LOCAL_RELOAD_UNAVAILABLE)
        return False, False
    agents_refreshed = result.get("mcp_agents_refreshed") is True
    if not agents_refreshed:
        # Old Hermes image (no build-time patch) or the gateway could not
        # refresh cached agents: callers must still tell users about /reload-mcp.
        _add_warning(warnings, core.LOCAL_AGENT_REFRESH_UNAVAILABLE)
    if guard is not None:
        _check_activations(result, guard, warnings)
    return True, agents_refreshed


def revoke_service(
    pair: Mapping[str, Any],
    store: Path,
    deps: Deps,
    *,
    descriptor: Any | None = None,
) -> list[str]:
    warnings: list[str] = []
    hermes_root = deps.hermes_root or default_hermes_root()
    service_id = pair.get("service_id") if isinstance(pair, Mapping) else None
    profile = pair.get("target_profile") if isinstance(pair, Mapping) else None
    container = pair.get("target_container") if isinstance(pair, Mapping) else None
    if _valid_id(service_id) and _valid_profile(profile):
        try:
            paths = profile_paths(hermes_root, profile)
        except ValueError:
            paths = None
        if paths is not None:
            if paths.config.is_file():
                try:
                    text = paths.config.read_text(encoding="utf-8")
                    new_text, status = _remove_managed_entry(text, service_id)
                    if status.startswith("removed"):
                        atomic_write(
                            paths.config, new_text, mode=_config_mode(paths.config)
                        )
                    elif status == "conflict:unmanaged":
                        _add_warning(warnings, "config_unmanaged")
                    elif status.startswith(("invalid", "unsupported")):
                        _add_warning(warnings, "config_revoke_failed")
                except (OSError, ExternalMcpError, ValueError):
                    _add_warning(warnings, "config_revoke_failed")
            if paths.env.is_file():
                try:
                    env_text = paths.env.read_text(encoding="utf-8")
                    new_env = core.update_env_text(
                        env_text, core.env_var_name(service_id), None
                    )
                    if new_env != env_text:
                        atomic_write(paths.env, new_env, mode=0o600)
                except (OSError, ExternalMcpError, ValueError):
                    _add_warning(warnings, "env_revoke_failed")
    network_name: object = None
    has_pair_transport = False
    if isinstance(pair, Mapping) and isinstance(pair.get("fingerprint"), Mapping):
        transport = pair["fingerprint"].get("transport")
        if isinstance(transport, Mapping):
            has_pair_transport = True
            network_name = transport.get("network_name")
    if not has_pair_transport and descriptor is not None:
        network_name = descriptor.transport.network_name
    if _valid_id(network_name) and _valid_id(container):
        try:
            networks = deps.docker.container_networks(container)
            if network_name in networks:
                deps.docker.network_disconnect(network_name, container)
        except Exception:
            pass
    if _valid_profile(profile) and _valid_id(container):
        try:
            deps.reload(profile, container)
        except Exception:
            pass
    return warnings


def apply_service(
    pair: Mapping[str, Any],
    store: Path,
    deps: Deps,
    *,
    dry_run: bool = False,
    reload_enabled: bool = True,
) -> ServiceResult:
    service_id = pair.get("service_id") if isinstance(pair, Mapping) else None
    label = service_id if _valid_id(service_id) else "<invalid>"
    descriptor, code, detail = load_pair_descriptor(store, pair)
    if descriptor is None:
        warnings: list[str] = []
        revoked = False
        if not dry_run:
            warnings = revoke_service(pair, store, deps)
            revoked = True
        return ServiceResult(
            label,
            code=code,
            detail=detail,
            warnings=tuple(warnings),
            dry_run=dry_run,
            revoked=revoked,
        )

    validation = validate_service(
        pair, descriptor, deps, apply_mutations=not dry_run, dry_run=dry_run
    )
    if validation.code is not None:
        warnings = []
        revoked = False
        if not dry_run:
            warnings = revoke_service(pair, store, deps, descriptor=descriptor)
            revoked = True
        return ServiceResult(
            label,
            code=validation.code,
            detail=validation.detail,
            warnings=tuple(warnings),
            skipped=validation.skipped,
            dry_run=dry_run,
            revoked=revoked,
        )

    tier = validation.tier
    profile = pair["target_profile"]
    container = pair["target_container"]
    hermes_root = deps.hermes_root or default_hermes_root()
    paths = profile_paths(hermes_root, profile)
    try:
        config_text = _read_text_or_empty(paths.config)
        env_text = _read_text_or_empty(paths.env)
    except ExternalMcpError as exc:
        warnings = (
            revoke_service(pair, store, deps, descriptor=descriptor)
            if not dry_run
            else []
        )
        return ServiceResult(
            label,
            code=exc.code,
            detail=exc.detail,
            warnings=tuple(warnings),
            skipped=validation.skipped,
            dry_run=dry_run,
            revoked=not dry_run,
        )

    block_lines = core.render_managed_block(
        descriptor.service_id,
        descriptor.endpoint.url,
        tier.model_allowlist_tools,
    )
    new_config, config_status = ensure_mcp.ensure_managed_block(
        config_text, descriptor.service_id, core.MANAGED_BY, block_lines
    )
    if config_status.startswith(("conflict", "invalid", "unsupported")):
        warnings = (
            revoke_service(pair, store, deps, descriptor=descriptor)
            if not dry_run
            else []
        )
        return ServiceResult(
            label,
            code=core.LOCAL_CONFIG_CONFLICT,
            detail=config_status,
            warnings=tuple(warnings),
            skipped=validation.skipped,
            dry_run=dry_run,
            revoked=not dry_run,
        )

    new_env = core.update_env_text(
        env_text, validation.secret_var, validation.secret_value
    )
    env_changed = new_env != env_text
    config_changed = new_config != config_text
    existing_state = core.managed_entry_state(
        config_text, descriptor.service_id, core.MANAGED_BY
    )
    if dry_run:
        return ServiceResult(
            label,
            config_changed=config_changed,
            env_changed=env_changed,
            skipped=validation.skipped,
            dry_run=True,
        )

    warnings = []
    config_mode = _config_mode(paths.config)
    reloaded: bool | None = None
    agents_refreshed = False
    changed_any = config_changed or env_changed or validation.connected_now
    try:
        if env_changed:
            atomic_write(paths.env, new_env, mode=0o600)
        if reload_enabled and existing_state == "managed" and changed_any:
            # Gateway reconcile only reconnects removed/added MCP servers, so
            # token rotation or network reattach must also drop the entry and
            # reload before writing the (possibly identical) managed block.
            stripped_text, removed_status = _remove_managed_entry(
                config_text, descriptor.service_id
            )
            if removed_status.startswith("removed"):
                atomic_write(paths.config, stripped_text, mode=config_mode)
                _call_reload(
                    deps, profile, container, tier.required_guard, warnings
                )
            atomic_write(paths.config, new_config, mode=config_mode)
            reloaded, agents_refreshed = _call_reload(
                deps, profile, container, tier.required_guard, warnings
            )
        elif config_changed:
            atomic_write(paths.config, new_config, mode=config_mode)
            if reload_enabled:
                reloaded, agents_refreshed = _call_reload(
                    deps, profile, container, tier.required_guard, warnings
                )
        elif changed_any and reload_enabled:
            reloaded, agents_refreshed = _call_reload(
                deps, profile, container, tier.required_guard, warnings
            )
    except ExternalMcpError as exc:
        revoke_warnings = revoke_service(pair, store, deps, descriptor=descriptor)
        merged = list(dict.fromkeys([*warnings, *revoke_warnings]))
        return ServiceResult(
            label,
            code=exc.code,
            detail=exc.detail,
            config_changed=config_changed,
            env_changed=env_changed,
            connected_now=validation.connected_now,
            warnings=tuple(merged),
            skipped=validation.skipped,
            dry_run=False,
            revoked=True,
        )
    return ServiceResult(
        label,
        config_changed=config_changed,
        env_changed=env_changed,
        connected_now=validation.connected_now,
        reloaded=reloaded,
        agents_refreshed=agents_refreshed,
        warnings=tuple(warnings),
        skipped=validation.skipped,
    )


def detach_service(pair: Mapping[str, Any], store: Path, deps: Deps) -> ServiceResult:
    service_id = pair.get("service_id") if isinstance(pair, Mapping) else None
    label = service_id if _valid_id(service_id) else "<invalid>"
    warnings = revoke_service(pair, store, deps)
    return ServiceResult(label, revoked=True, warnings=tuple(warnings))


def unpair_service(
    store: Path, service_id: str, deps: Deps | None
) -> ServiceResult:
    if not _valid_id(service_id):
        raise UsageError("invalid --service")
    pair = load_pair(store, service_id)
    warnings: list[str] = []
    if pair is not None and deps is not None:
        warnings = revoke_service(pair, store, deps)
    paths = store_paths(store)
    pair_path = paths.pairs / f"{service_id}.json"
    descriptor_rel: Path | None = None
    if isinstance(pair, Mapping) and isinstance(pair.get("descriptor"), str):
        rel = Path(pair["descriptor"])
        if (
            not rel.is_absolute()
            and len(rel.parts) >= 2
            and rel.parts[0] == "descriptors"
            and ".." not in rel.parts
        ):
            descriptor_rel = rel
    if descriptor_rel is None:
        descriptor_rel = Path("descriptors") / f"{service_id}.json"
    descriptor_path = paths.root / descriptor_rel
    try:
        pair_path.unlink(missing_ok=True)
        descriptor_path.unlink(missing_ok=True)
    except (OSError, ValueError) as exc:
        raise ExternalMcpError(
            core.LOCAL_WRITE_FAILED, f"unpair_delete:{type(exc).__name__}"
        ) from None
    return ServiceResult(service_id, revoked=True, warnings=tuple(warnings))


def status_services(
    store: Path,
    deps: Deps,
    pairs: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    items = list(pairs) if pairs is not None else load_pairs(store)
    hermes_root = deps.hermes_root or default_hermes_root()
    entries: list[dict[str, Any]] = []
    for pair in items:
        service_id = pair.get("service_id")
        profile = pair.get("target_profile")
        container = pair.get("target_container")
        config_entry = "unknown"
        env_key = "unknown"
        env_var = core.env_var_name(service_id) if _valid_id(service_id) else None
        if _valid_id(service_id) and _valid_profile(profile):
            paths = profile_paths(hermes_root, profile)
            if not paths.config.is_file():
                config_entry = "missing"
            else:
                try:
                    text = paths.config.read_text(encoding="utf-8")
                    config_entry = core.managed_entry_state(
                        text, service_id, core.MANAGED_BY
                    )
                except (OSError, ValueError):
                    config_entry = "unknown"
            if not paths.env.is_file():
                env_key = "missing"
            else:
                try:
                    env_text = paths.env.read_text(encoding="utf-8")
                    env_key = (
                        "present"
                        if env_var and core.env_key_present(env_text, env_var)
                        else "absent"
                    )
                except (OSError, ValueError):
                    env_key = "unknown"
        network_name: object = None
        if isinstance(pair.get("fingerprint"), Mapping):
            transport = pair["fingerprint"].get("transport")
            if isinstance(transport, Mapping):
                network_name = transport.get("network_name")
        if network_name is None:
            network = "not_applicable"
        elif _valid_id(network_name) and _valid_id(container):
            try:
                networks = deps.docker.container_networks(container)
                network = "connected" if network_name in networks else "disconnected"
            except Exception:
                network = "unknown"
        else:
            network = "unknown"
        entries.append(
            {
                "service_id": service_id,
                "tier_id": pair.get("tier_id"),
                "target_profile": profile,
                "target_container": container,
                "config_entry": config_entry,
                "env_key": env_key,
                "env_var": env_var,
                "network": network,
            }
        )
    return entries
