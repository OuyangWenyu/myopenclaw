#!/usr/bin/env python3
"""CLI and formatting for the external trusted MCP hot-attach runtime."""

from __future__ import annotations

import argparse
import dataclasses
import importlib.util
import json
import sys
from pathlib import Path
from typing import Sequence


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
validate = _load_sibling("external_mcp_validate", "validate_service")
apply = _load_sibling("external_mcp_apply", "apply_service")

ExternalMcpError = store.ExternalMcpError
UsageError = store.UsageError
default_store = store.default_store
default_hermes_root = store.default_hermes_root
load_pairs = store.load_pairs
load_pair = store.load_pair
_valid_id = store._valid_id
_valid_profile = store._valid_profile
_resolve_deps = validate._resolve_deps
pair_service = validate.pair_service
validate_service = validate.validate_service
load_pair_descriptor = validate.load_pair_descriptor
Deps = validate.Deps
ValidationResult = validate.ValidationResult
PairResult = validate.PairResult
apply_service = apply.apply_service
revoke_service = apply.revoke_service
detach_service = apply.detach_service
unpair_service = apply.unpair_service
status_services = apply.status_services
ServiceResult = apply.ServiceResult
DockerCLI = docker.DockerCLI
DockerUnavailable = docker.DockerUnavailable
DockerCommandError = docker.DockerCommandError
PROBE_SCRIPT = docker.PROBE_SCRIPT
RELOAD_SCRIPT = docker.RELOAD_SCRIPT
CONTAINER_USER = docker.CONTAINER_USER
PYTHON_CANDIDATES = docker.PYTHON_CANDIDATES

# Re-export the public helpers so existing ``external_mcp.<name>`` callers keep
# working. None of the tests monkeypatch these attributes, so plain aliases are
# sufficient.
for _module in (store, docker, validate, apply):
    for _name in dir(_module):
        if _name.startswith("_") or _name in {
            "core",
            "store",
            "docker",
            "validate",
            "apply",
            "ensure_mcp",
        }:
            continue
        globals().setdefault(_name, getattr(_module, _name))
del _module, _name

RELOAD_HINT = "如当前有已打开的会话，请在目标 profile 的私聊发 /reload-mcp 刷新工具表。"


def _format_detail(detail: object) -> str:
    if detail is None:
        return ""
    if isinstance(detail, str):
        return detail
    if isinstance(detail, dict) and set(detail) == {"guard_reason"}:
        return f"guard_reason={detail['guard_reason']}"
    return json.dumps(detail, ensure_ascii=False, sort_keys=True)


def _result_to_dict(result: ServiceResult) -> dict[str, object]:
    data = dataclasses.asdict(result)
    data["status"] = result.status
    return data


def _pair_result_to_dict(result: PairResult) -> dict[str, object]:
    data: dict[str, object] = {
        "service_id": result.service_id,
        "code": result.code,
        "detail": result.detail,
        "status": "paired" if result.code is None else "failed",
    }
    if result.code is None:
        data["fingerprint_sha256"] = result.fingerprint_sha256
    return data


def _changed_labels(result: ServiceResult) -> str:
    labels: list[str] = []
    if result.config_changed:
        labels.append("config")
    if result.env_changed:
        labels.append("env")
    if result.connected_now:
        labels.append("network")
    return ",".join(labels)


def _print_service_result(result: ServiceResult) -> None:
    detail_text = _format_detail(result.detail)
    if result.code:
        line = f"failed:{result.service_id} {result.code}"
        if detail_text:
            line += f" {detail_text}"
        print(line)
    elif result.dry_run:
        changes = _changed_labels(result)
        print(f"dry-run:{result.service_id} {changes or 'unchanged'}")
        if result.skipped:
            print(f"skipped:{result.service_id} {','.join(result.skipped)}")
    elif result.config_changed or result.env_changed or result.connected_now:
        print(f"applied:{result.service_id} {_changed_labels(result)}")
    else:
        print(f"unchanged:{result.service_id}")
    for warning in result.warnings:
        print(f"warning:{result.service_id} {warning}")


def _parse_secret_files_arg(items: Sequence[str]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for item in items:
        ref, sep, path_text = item.partition("=")
        if not sep or not ref or not path_text:
            raise UsageError("--secret-file 需要 REF=HOST_PATH")
        try:
            core.parse_file_ref(ref)
        except core.SecretRefError:
            raise UsageError("--secret-file 的 REF 必须是 file:// 绝对路径") from None
        host_path = Path(path_text).expanduser()
        if not host_path.is_absolute():
            raise UsageError("--secret-file 的宿主路径必须是绝对路径")
        mapping[ref] = str(host_path)
    return mapping


def _run_apply(
    args: argparse.Namespace, store: Path, hermes_root: Path, deps: Deps | None
) -> int:
    pairs = load_pairs(store)
    service_filter = getattr(args, "service", None)
    if service_filter is not None and not _valid_id(service_filter):
        raise UsageError("invalid --service")
    if not pairs:
        if service_filter is not None:
            result = ServiceResult(service_filter, code=core.MATCH_UNPAIRED)
            if args.json:
                print(json.dumps({"results": [_result_to_dict(result)]}, ensure_ascii=False))
            else:
                _print_service_result(result)
            return 1
        if args.json:
            print(
                json.dumps(
                    {
                        "results": [],
                        "message": "no paired external MCP services",
                    },
                    ensure_ascii=False,
                )
            )
        else:
            print("no paired external MCP services")
        return 0
    if service_filter is not None:
        selected = [pair for pair in pairs if pair.get("service_id") == service_filter]
        if not selected:
            result = ServiceResult(service_filter, code=core.MATCH_UNPAIRED)
            if args.json:
                print(json.dumps({"results": [_result_to_dict(result)]}, ensure_ascii=False))
            else:
                _print_service_result(result)
            return 1
        pairs = selected
    active = _resolve_deps(deps, hermes_root)
    no_reload = bool(getattr(args, "no_reload", False))
    results = [
        apply_service(
            pair,
            store,
            active,
            dry_run=bool(args.dry_run),
            reload_enabled=not no_reload,
        )
        for pair in pairs
    ]
    needs_reload_hint = any(
        result.status == "applied" and not result.agents_refreshed
        for result in results
    ) and not no_reload
    if args.json:
        payload: dict[str, object] = {
            "results": [_result_to_dict(result) for result in results]
        }
        if needs_reload_hint:
            payload["hint"] = RELOAD_HINT
        print(json.dumps(payload, ensure_ascii=False))
    else:
        for result in results:
            _print_service_result(result)
        if needs_reload_hint:
            print(RELOAD_HINT)
    return 1 if any(result.code for result in results) else 0


def _run_status(
    args: argparse.Namespace, store: Path, deps: Deps | None, hermes_root: Path
) -> int:
    pairs = load_pairs(store)
    if not pairs:
        if args.json:
            print(
                json.dumps(
                    {
                        "services": [],
                        "message": "no paired external MCP services",
                    },
                    ensure_ascii=False,
                )
            )
        else:
            print("no paired external MCP services")
        return 0
    active = _resolve_deps(deps, hermes_root)
    entries = status_services(store, active, pairs)
    if args.json:
        print(json.dumps({"services": entries}, ensure_ascii=False))
    else:
        for entry in entries:
            print(
                "service={service_id} tier={tier_id} profile={target_profile} "
                "container={target_container} config_entry={config_entry} "
                "env_key={env_key} env_var={env_var} network={network}".format(**entry)
            )
    return 0


def _run_detach(
    args: argparse.Namespace, store: Path, deps: Deps | None, hermes_root: Path
) -> int:
    service_id = args.service
    if not _valid_id(service_id):
        raise UsageError("invalid --service")
    pair = load_pair(store, service_id)
    if pair is None:
        print(f"error: no pair for {service_id}", file=sys.stderr)
        return 2
    active = _resolve_deps(deps, hermes_root)
    result = detach_service(pair, store, active)
    if args.json:
        print(json.dumps(_result_to_dict(result), ensure_ascii=False))
    else:
        print(f"detached:{service_id}")
        for warning in result.warnings:
            print(f"warning:{service_id} {warning}")
    return 0


def _run_unpair(
    args: argparse.Namespace, store: Path, deps: Deps | None, hermes_root: Path
) -> int:
    service_id = args.service
    if not _valid_id(service_id):
        raise UsageError("invalid --service")
    pair = load_pair(store, service_id)
    active = _resolve_deps(deps, hermes_root) if pair is not None else None
    result = unpair_service(store, service_id, active)
    if args.json:
        print(json.dumps(_result_to_dict(result), ensure_ascii=False))
    else:
        print(f"unpaired:{service_id}")
        for warning in result.warnings:
            print(f"warning:{service_id} {warning}")
    return 0


def _add_common(parser: argparse.ArgumentParser, *, suppress: bool) -> None:
    default_store_arg = argparse.SUPPRESS if suppress else None
    parser.add_argument("--store", default=default_store_arg, help="信任层目录")
    parser.add_argument("--hermes-root", default=default_store_arg, help="Hermes 根目录")
    parser.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS if suppress else False,
        help="JSON 输出（apply/status）",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="通用外部 MCP 热附着运行时（合同 schema v1）"
    )
    _add_common(parser, suppress=False)
    sub = parser.add_subparsers(dest="action", required=True)
    common = argparse.ArgumentParser(add_help=False)
    _add_common(common, suppress=True)

    pair_parser = sub.add_parser("pair", parents=[common], help="一次性显式配对")
    pair_parser.add_argument("--service", required=True)
    pair_parser.add_argument("--descriptor", required=True)
    pair_parser.add_argument("--tier", required=True)
    pair_parser.add_argument("--profile", required=True)
    pair_parser.add_argument("--container", default="hermes")
    pair_parser.add_argument(
        "--secret-file", action="append", default=[], metavar="REF=HOST_PATH"
    )

    apply_parser = sub.add_parser(
        "apply", parents=[common], help="按配对记录热附着（失败即关闭）"
    )
    apply_parser.add_argument("--service", default=None)
    apply_parser.add_argument("--dry-run", action="store_true")
    apply_parser.add_argument(
        "--no-reload",
        action="store_true",
        help="只写网络/凭据/配置，不调用网关重载（供 start.sh 在容器刚重建时使用）",
    )

    sub.add_parser("status", parents=[common], help="查看配对与附着状态")

    detach_parser = sub.add_parser(
        "detach", parents=[common], help="撤销附着但保留配对"
    )
    detach_parser.add_argument("--service", required=True)

    unpair_parser = sub.add_parser(
        "unpair", parents=[common], help="撤销并删除配对记录"
    )
    unpair_parser.add_argument("--service", required=True)
    return parser


def main(argv: Sequence[str] | None = None, *, deps: Deps | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    store = Path(args.store).expanduser() if args.store else default_store()
    hermes_root = (
        Path(args.hermes_root).expanduser()
        if args.hermes_root
        else default_hermes_root()
    )
    try:
        if args.action == "pair":
            secret_files = _parse_secret_files_arg(args.secret_file)
            result = pair_service(
                store,
                hermes_root,
                service_id=args.service,
                descriptor_path=Path(args.descriptor).expanduser(),
                tier_id=args.tier,
                profile=args.profile,
                container=args.container,
                secret_files=secret_files,
            )
            if result.code is not None:
                if args.json:
                    print(json.dumps(_pair_result_to_dict(result), ensure_ascii=False))
                else:
                    detail_text = _format_detail(result.detail)
                    line = f"failed:{args.service} {result.code}"
                    if detail_text:
                        line += f" {detail_text}"
                    print(line)
                return 1
            fingerprint = result.fingerprint_sha256 or ""
            if args.json:
                print(json.dumps(_pair_result_to_dict(result), ensure_ascii=False))
            else:
                print(f"paired:{result.service_id} fingerprint={fingerprint[:12]}")
            return 0
        if args.action == "apply":
            return _run_apply(args, store, hermes_root, deps)
        if args.action == "status":
            return _run_status(args, store, deps, hermes_root)
        if args.action == "detach":
            return _run_detach(args, store, deps, hermes_root)
        if args.action == "unpair":
            return _run_unpair(args, store, deps, hermes_root)
    except UsageError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except ExternalMcpError as exc:
        detail_text = _format_detail(exc.detail)
        print(f"error: {exc.code} {detail_text}".rstrip(), file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    sys.exit(main())
