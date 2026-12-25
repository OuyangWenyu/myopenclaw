"""Host-private store, profile paths, and atomic file helpers."""

from __future__ import annotations

import importlib.util
import json
import os
import stat
import sys
from dataclasses import dataclass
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


core = _load_sibling("external_mcp_core", "validate_descriptor")

class ExternalMcpError(Exception):
    """Storage or configuration error raised out to the CLI."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


class UsageError(Exception):
    """CLI usage error (exit code 2)."""


def default_store() -> Path:
    base = os.environ.get("MYOPENCLAW_EXTERNAL_MCP_STORE")
    if base:
        return Path(base).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME")
    root = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return root / "myopenclaw" / "external-mcp"


def default_hermes_root() -> Path:
    root = os.environ.get("HERMES_ROOT")
    return Path(root).expanduser() if root else Path.home() / ".hermes"


@dataclass(frozen=True)
class StorePaths:
    root: Path
    descriptors: Path
    pairs: Path


@dataclass(frozen=True)
class ProfilePaths:
    home: Path
    config: Path
    env: Path
    plugins: Path
    container_home: str


def store_paths(store: Path) -> StorePaths:
    root = Path(store).expanduser()
    return StorePaths(root=root, descriptors=root / "descriptors", pairs=root / "pairs")


def pair_path(store: Path, service_id: str) -> Path:
    if not _valid_id(service_id):
        raise UsageError("invalid --service")
    return store_paths(store).pairs / f"{service_id}.json"


def _valid_id(value: object) -> bool:
    return isinstance(value, str) and bool(core.ID_RE.fullmatch(value))


def _valid_profile(profile: object) -> bool:
    if not isinstance(profile, str):
        return False
    if profile == "default":
        return True
    return bool(core.ID_RE.fullmatch(profile))


def container_home_for(profile: str) -> str:
    if not _valid_profile(profile):
        raise ValueError("invalid profile")
    if profile == "default":
        return "/opt/data"
    return f"/opt/data/profiles/{profile}"


def profile_paths(hermes_root: Path, profile: str) -> ProfilePaths:
    if not _valid_profile(profile):
        raise ValueError("invalid profile")
    root = Path(hermes_root).expanduser()
    if profile == "default":
        home = root
    else:
        home = root / "profiles" / profile
    return ProfilePaths(
        home=home,
        config=home / "config.yaml",
        env=home / ".env",
        plugins=home / "plugins",
        container_home=container_home_for(profile),
    )


def atomic_write(path: Path, text: str, *, mode: int = 0o600) -> None:
    if not path.parent.is_dir():
        raise ExternalMcpError(core.LOCAL_WRITE_FAILED, "missing_dir")
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except OSError as exc:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise ExternalMcpError(
            core.LOCAL_WRITE_FAILED, f"write_failed:{type(exc).__name__}"
        ) from None


def _ensure_store_dirs(paths: StorePaths) -> None:
    for directory in (paths.root, paths.descriptors, paths.pairs):
        try:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(directory, 0o700)
        except OSError as exc:
            raise ExternalMcpError(
                core.LOCAL_WRITE_FAILED, f"store_dir:{type(exc).__name__}"
            ) from None


def _config_mode(path: Path) -> int:
    try:
        return stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return 0o644


def _read_text_or_empty(path: Path) -> str:
    try:
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        raise ExternalMcpError(
            core.LOCAL_WRITE_FAILED, f"read_failed:{type(exc).__name__}"
        ) from None


def load_pairs(store: Path) -> list[dict[str, Any]]:
    paths = store_paths(store)
    if not paths.pairs.is_dir():
        return []
    pairs: list[dict[str, Any]] = []
    for path in sorted(paths.pairs.glob("*.json")):
        if path.name.startswith("."):
            continue
        if not core.ID_RE.fullmatch(path.stem):
            raise ExternalMcpError(core.LOCAL_CONFIG_CONFLICT, f"pair_name:{path.name}")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ExternalMcpError(
                core.LOCAL_CONFIG_CONFLICT, f"pair_json:{path.name}"
            ) from None
        if not isinstance(data, dict):
            raise ExternalMcpError(core.LOCAL_CONFIG_CONFLICT, f"pair_json:{path.name}")
        pairs.append(data)
    return pairs


def load_pair(store: Path, service_id: str) -> dict[str, Any] | None:
    path = pair_path(store, service_id)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ExternalMcpError(
            core.LOCAL_CONFIG_CONFLICT, f"pair_json:{service_id}.json"
        ) from None
    if not isinstance(data, dict):
        raise ExternalMcpError(core.LOCAL_CONFIG_CONFLICT, f"pair_json:{service_id}.json")
    return data


def save_descriptor(store: Path, service_id: str, text: str) -> None:
    paths = store_paths(store)
    _ensure_store_dirs(paths)
    atomic_write(paths.descriptors / f"{service_id}.json", text, mode=0o600)


def save_pair(store: Path, service_id: str, record: Mapping[str, Any]) -> None:
    paths = store_paths(store)
    _ensure_store_dirs(paths)
    text = json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    atomic_write(paths.pairs / f"{service_id}.json", text, mode=0o600)
