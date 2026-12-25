"""Pairing and fail-closed validation orchestration for external MCP services."""

from __future__ import annotations

import importlib.util
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping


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
docker = _load_sibling("external_mcp_docker", "DockerCLI")

ExternalMcpError = store.ExternalMcpError
UsageError = store.UsageError
DockerUnavailable = docker.DockerUnavailable
DockerCommandError = docker.DockerCommandError
DockerCLI = docker.DockerCLI
_valid_id = store._valid_id
_valid_profile = store._valid_profile
profile_paths = store.profile_paths
_read_text_or_empty = store._read_text_or_empty
store_paths = store.store_paths
save_descriptor = store.save_descriptor
save_pair = store.save_pair
default_hermes_root = store.default_hermes_root

@dataclass(frozen=True)
class Deps:
    docker: Any
    probe: Callable[[str, str, str, str], Mapping[str, Any]]
    reload: Callable[[str, str], Mapping[str, Any] | None]
    hermes_root: Path | None = None


def _resolve_deps(deps: Deps | None, hermes_root: Path) -> Deps:
    if deps is None:
        client = DockerCLI()
        return Deps(
            docker=client,
            probe=client.probe,
            reload=client.reload,
            hermes_root=hermes_root,
        )
    if deps.hermes_root is None:
        return Deps(
            docker=deps.docker,
            probe=deps.probe,
            reload=deps.reload,
            hermes_root=hermes_root,
        )
    return deps


@dataclass(frozen=True)
class ValidationResult:
    code: str | None
    detail: object = None
    descriptor: Any | None = None
    tier_id: str | None = None
    tier: Any | None = None
    secret_value: str | None = None
    secret_var: str | None = None
    observed_tools: tuple[str, ...] = ()
    connected_now: bool = False
    skipped: tuple[str, ...] = ()


@dataclass(frozen=True)
class PairResult:
    code: str | None
    detail: object = None
    service_id: str | None = None
    fingerprint_sha256: str | None = None


def _load_secret(ref: str, secret_files: Mapping[str, str]) -> tuple[str | None, str]:
    path = core.resolve_secret_ref(ref, secret_files)
    if path is None:
        return None, "secret_unresolvable"
    if not path.exists():
        return None, "secret_missing"
    if not path.is_file():
        return None, "secret_not_file"
    try:
        if path.stat().st_size > core.MAX_SECRET_LEN * 128:
            return None, "secret_too_large"
        raw = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return None, "secret_encoding"
    except OSError:
        return None, "secret_unreadable"
    return core.validate_secret_value(raw)


def _check_distinct_secrets(
    descriptor: Any,
    secret_files: Mapping[str, str],
    selected_ref: str,
    selected_value: str,
) -> bool:
    if descriptor.dashboard is not None:
        dashboard_ref = descriptor.dashboard.secret_ref
        if any(
            tier.secret_ref == dashboard_ref for tier in descriptor.tiers.values()
        ):
            return False
    refs: list[str] = []
    for tier in descriptor.tiers.values():
        if tier.secret_ref not in refs:
            refs.append(tier.secret_ref)
    if descriptor.dashboard is not None and descriptor.dashboard.secret_ref not in refs:
        refs.append(descriptor.dashboard.secret_ref)
    pairs: list[tuple[str, str]] = []
    for ref in refs:
        if ref == selected_ref:
            pairs.append((ref, selected_value))
            continue
        value, _ = _load_secret(ref, secret_files)
        if value is not None:
            pairs.append((ref, value))
    return core.secrets_distinct(pairs)


def validate_service(
    pair: Mapping[str, Any],
    descriptor: Any,
    deps: Deps,
    *,
    apply_mutations: bool = True,
    dry_run: bool = False,
    probe_result: Mapping[str, Any] | None = None,
) -> ValidationResult:
    """Run every fail-closed check in contract order; return the first failure."""
    skipped = ("network", "proxy", "probe", "toolset") if dry_run else ()
    hermes_root = deps.hermes_root or default_hermes_root()

    def fail(code: str, detail: object, **extra: Any) -> ValidationResult:
        return ValidationResult(
            code=code,
            detail=detail,
            descriptor=descriptor,
            skipped=skipped,
            **extra,
        )

    if not isinstance(pair, Mapping) or pair.get("schema_version") != core.SCHEMA_VERSION:
        return fail(core.MATCH_PAIRING_DRIFT, "pair_schema")
    service_id = pair.get("service_id")
    tier_id = pair.get("tier_id")
    profile = pair.get("target_profile")
    container = pair.get("target_container")
    if not _valid_id(service_id) or service_id != descriptor.service_id:
        return fail(core.MATCH_PAIRING_DRIFT, "service_id")
    if not isinstance(tier_id, str) or tier_id not in descriptor.tiers:
        return fail(core.MATCH_PAIRING_DRIFT, "tier_unknown")
    if not _valid_profile(profile):
        return fail(core.MATCH_PAIRING_DRIFT, "target_profile")
    if not _valid_id(container):
        return fail(core.MATCH_PAIRING_DRIFT, "target_container")
    owner_sha = pair.get("owner_binding_sha256")
    if owner_sha is not None and not isinstance(owner_sha, str):
        return fail(core.MATCH_PAIRING_DRIFT, "owner_binding_sha256")
    secret_files = pair.get("secret_files") or {}
    if not isinstance(secret_files, Mapping) or not all(
        isinstance(key, str) and isinstance(value, str)
        for key, value in secret_files.items()
    ):
        return fail(core.MATCH_PAIRING_DRIFT, "secret_files")

    tier = descriptor.tiers[tier_id]
    extra = {"tier_id": tier_id, "tier": tier}
    try:
        inputs = core.fingerprint_inputs(descriptor, tier_id, profile, owner_sha)
        fingerprint, digest = core.build_fingerprint(**inputs)
    except (KeyError, TypeError):
        return fail(core.MATCH_PAIRING_DRIFT, "fingerprint", **extra)
    stored_fingerprint = pair.get("fingerprint")
    if (
        pair.get("fingerprint_sha256") != digest
        or not isinstance(stored_fingerprint, Mapping)
        or stored_fingerprint != fingerprint
        or core.fingerprint_digest(stored_fingerprint) != digest
    ):
        return fail(core.MATCH_PAIRING_DRIFT, "fingerprint", **extra)

    secret_value, secret_reason = _load_secret(tier.secret_ref, secret_files)
    if secret_value is None:
        return fail(core.MATCH_SECRET_INVALID, secret_reason, **extra)
    if not _check_distinct_secrets(
        descriptor, secret_files, tier.secret_ref, secret_value
    ):
        return fail(core.MATCH_SECRET_INVALID, "secret_duplicate", **extra)
    secret_var = core.env_var_name(descriptor.service_id)

    observed: tuple[str, ...] = ()
    connected_now = False
    if not dry_run:
        try:
            running = deps.docker.container_running(container)
        except DockerUnavailable:
            return fail(core.LOCAL_DOCKER_UNAVAILABLE, "docker_unavailable", **extra)
        except DockerCommandError:
            running = False
        if not running:
            return fail(core.MATCH_NETWORK_UNREACHABLE, "container_not_running", **extra)

        transport = descriptor.transport
        if transport.network_name is not None:
            try:
                internal = deps.docker.network_internal(transport.network_name)
            except DockerUnavailable:
                return fail(core.LOCAL_DOCKER_UNAVAILABLE, "docker_unavailable", **extra)
            except DockerCommandError:
                internal = None
            if internal is None:
                return fail(core.MATCH_NETWORK_UNREACHABLE, "network_missing", **extra)
            if bool(internal) is not transport.internal:
                return fail(
                    core.MATCH_NETWORK_UNREACHABLE,
                    "network_internal_mismatch",
                    **extra,
                )
            try:
                networks = deps.docker.container_networks(container)
            except DockerUnavailable:
                return fail(core.LOCAL_DOCKER_UNAVAILABLE, "docker_unavailable", **extra)
            except DockerCommandError:
                networks = set()
            if transport.network_name not in networks and apply_mutations:
                try:
                    connected = deps.docker.network_connect(
                        transport.network_name, container
                    )
                except DockerUnavailable:
                    return fail(core.LOCAL_DOCKER_UNAVAILABLE, "docker_unavailable", **extra)
                except DockerCommandError:
                    return fail(
                        core.MATCH_NETWORK_UNREACHABLE,
                        "network_connect_failed",
                        **extra,
                    )
                connected_now = True if connected is None else bool(connected)

        if probe_result is not None:
            probe: dict[str, Any] = dict(probe_result)
        else:
            try:
                raw_probe = deps.probe(
                    container,
                    descriptor.endpoint.healthcheck_url,
                    descriptor.endpoint.url,
                    secret_value,
                )
            except DockerUnavailable:
                return fail(core.LOCAL_DOCKER_UNAVAILABLE, "docker_unavailable", **extra)
            except Exception:
                raw_probe = {"ok": False, "phase": "probe", "status": None}
            probe = (
                dict(raw_probe)
                if isinstance(raw_probe, Mapping)
                else {"ok": False, "phase": "probe", "status": None}
            )
        if probe.get("ok") is not True:
            phase = probe.get("phase")
            status = probe.get("status")
            detail = {"phase": phase, "status": status}
            if phase == "health":
                return fail(core.MATCH_NETWORK_UNREACHABLE, detail, **extra)
            if phase == "initialize" and status in (401, 403):
                return fail(core.MATCH_SECRET_INVALID, detail, **extra)
            if status is None and phase in ("health", "initialize", "tools", "probe"):
                return fail(core.MATCH_NETWORK_UNREACHABLE, detail, **extra)
            return fail(core.MATCH_TOOLSET_MISMATCH, detail, **extra)
        tools_raw = probe.get("tools")
        if isinstance(tools_raw, list):
            observed = tuple(
                item if isinstance(item, str) else repr(item) for item in tools_raw
            )
        else:
            observed = ()

        try:
            env = deps.docker.container_env(container)
        except DockerUnavailable:
            return fail(core.LOCAL_DOCKER_UNAVAILABLE, "docker_unavailable", **extra)
        except DockerCommandError:
            return fail(core.MATCH_NETWORK_UNREACHABLE, "container_env_failed", **extra)
        proxy_ok, proxy_detail = core.check_proxy_bypass(
            env if isinstance(env, Mapping) else {},
            descriptor.no_proxy_hosts,
        )
        if not proxy_ok:
            return fail(core.MATCH_PROXY_BYPASS_MISSING, proxy_detail, **extra)

    paths = profile_paths(hermes_root, profile)
    try:
        config_text = _read_text_or_empty(paths.config)
    except ExternalMcpError:
        return fail(core.LOCAL_CONFIG_CONFLICT, "config_unreadable", **extra)

    guard = tier.required_guard
    if guard is not None:
        manifest_path = paths.plugins / guard.plugin / "plugin.yaml"
        manifest: dict[str, object] | None = None
        if manifest_path.is_file():
            try:
                manifest = core.parse_plugin_manifest(
                    manifest_path.read_text(encoding="utf-8")
                )
            except (OSError, ValueError):
                manifest = None
        code, detail = core.check_guard(manifest, config_text, guard, tier.host_config)
        if code is not None:
            return fail(code, detail, **extra)
        owner_code, owner_detail = core.check_owner(config_text, guard, owner_sha)
        if owner_code is not None:
            return fail(owner_code, owner_detail, **extra)

    if dry_run:
        # No probe runs in dry-run, but descriptor-level allowlist/forbidden
        # consistency is still static and checkable.
        code, detail = core.check_toolset(list(tier.server_discovered_tools), tier)
    else:
        code, detail = core.check_toolset(observed, tier)
    if code is not None:
        return fail(code, detail, **extra)

    return ValidationResult(
        code=None,
        detail=None,
        descriptor=descriptor,
        tier_id=tier_id,
        tier=tier,
        secret_value=secret_value,
        secret_var=secret_var,
        observed_tools=observed,
        connected_now=connected_now,
        skipped=skipped,
    )


def pair_service(
    store: Path,
    hermes_root: Path,
    *,
    service_id: str,
    descriptor_path: Path,
    tier_id: str,
    profile: str,
    container: str = "hermes",
    secret_files: Mapping[str, str] | None = None,
) -> PairResult:
    if not _valid_id(service_id):
        return PairResult(core.MATCH_SCHEMA_INVALID, "service_id", service_id=service_id)
    if not _valid_profile(profile):
        raise UsageError("invalid --profile")
    if not _valid_id(container):
        raise UsageError("invalid --container")
    try:
        text = Path(descriptor_path).expanduser().read_text(encoding="utf-8")
    except (OSError, ValueError):
        raise UsageError("descriptor 文件无法读取") from None
    try:
        descriptor = core.parse_descriptor(text)
    except core.DescriptorError as exc:
        return PairResult(exc.code, exc.detail, service_id=service_id)
    if descriptor.service_id != service_id:
        return PairResult(
            core.MATCH_SCHEMA_INVALID, "service_id_mismatch", service_id=service_id
        )
    if tier_id not in descriptor.tiers:
        return PairResult(
            core.MATCH_PAIRING_DRIFT, f"tier_unknown:{tier_id}", service_id=service_id
        )
    tier = descriptor.tiers[tier_id]
    mapping = dict(secret_files or {})
    for key, value in mapping.items():
        if not isinstance(key, str) or not isinstance(value, str) or not value:
            raise UsageError("invalid --secret-file")
    secret_value, reason = _load_secret(tier.secret_ref, mapping)
    if secret_value is None:
        return PairResult(core.MATCH_SECRET_INVALID, reason, service_id=service_id)
    if not _check_distinct_secrets(descriptor, mapping, tier.secret_ref, secret_value):
        return PairResult(
            core.MATCH_SECRET_INVALID, "secret_duplicate", service_id=service_id
        )

    paths = profile_paths(hermes_root, profile)
    try:
        config_text = _read_text_or_empty(paths.config)
    except ExternalMcpError as exc:
        return PairResult(exc.code, exc.detail, service_id=service_id)
    owner_sha: str | None = None
    guard = tier.required_guard
    if guard is not None and guard.require_owner_binding:
        owner_path = ("plugins", "entries", guard.plugin, "settings", "owner")
        owner = core.lookup_scalars(config_text, [owner_path]).get(owner_path)
        if not isinstance(owner, str):
            return PairResult(
                core.MATCH_OWNER_UNBOUND,
                {"guard_reason": "OWNER_UNSET"},
                service_id=service_id,
            )
        if not core.OWNER_RE.fullmatch(owner):
            return PairResult(
                core.MATCH_OWNER_UNBOUND,
                {"guard_reason": "OWNER_INVALID"},
                service_id=service_id,
            )
        owner_sha = core.hash_owner(owner)

    try:
        inputs = core.fingerprint_inputs(descriptor, tier_id, profile, owner_sha)
        fingerprint, digest = core.build_fingerprint(**inputs)
    except (KeyError, TypeError):
        return PairResult(core.MATCH_SCHEMA_INVALID, "fingerprint", service_id=service_id)
    record = {
        "schema_version": core.SCHEMA_VERSION,
        "service_id": service_id,
        "tier_id": tier_id,
        "target_profile": profile,
        "target_container": container,
        "descriptor": f"descriptors/{service_id}.json",
        "secret_files": mapping,
        "owner_binding_sha256": owner_sha,
        "fingerprint": fingerprint,
        "fingerprint_sha256": digest,
        "paired_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    try:
        # Write the approval record first: if the descriptor copy write then
        # fails, the stored fingerprint no longer matches the old descriptor
        # and validation fails closed instead of applying new descriptor
        # content under an older approval.
        save_pair(store, service_id, record)
        save_descriptor(store, service_id, core.dump_descriptor(descriptor))
    except ExternalMcpError as exc:
        return PairResult(exc.code, exc.detail, service_id=service_id)
    return PairResult(
        None, None, service_id=service_id, fingerprint_sha256=digest
    )


def load_pair_descriptor(
    store: Path, pair: Mapping[str, Any]
) -> tuple[Any | None, str | None, object]:
    service_id = pair.get("service_id") if isinstance(pair, Mapping) else None
    if not _valid_id(service_id):
        return None, core.MATCH_PAIRING_DRIFT, "pair_service_id"
    rel = pair.get("descriptor") if isinstance(pair, Mapping) else None
    if not isinstance(rel, str) or not rel:
        return None, core.MATCH_SCHEMA_INVALID, "descriptor_path"
    rel_path = Path(rel)
    if (
        rel_path.is_absolute()
        or len(rel_path.parts) < 2
        or rel_path.parts[0] != "descriptors"
        or any(part in ("", ".", "..") for part in rel_path.parts)
    ):
        return None, core.MATCH_SCHEMA_INVALID, "descriptor_path"
    path = store_paths(store).root / rel_path
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None, core.MATCH_SCHEMA_INVALID, "descriptor_unreadable"
    try:
        return core.parse_descriptor(text), None, None
    except core.DescriptorError as exc:
        return None, exc.code, exc.detail
