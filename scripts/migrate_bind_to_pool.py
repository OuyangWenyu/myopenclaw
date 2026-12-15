#!/usr/bin/env python3
"""Migrate legacy layout-A scanned Hermes agents into a pool home (layout C).

Layout A (one container per scanned assistant, ``hermes-bind-<id>``) stored
one full home under ``~/.hermes-agents/<id>/``: Feishu credentials in the
root ``.env``, runtime profile in ``profiles/owner/`` (sessions, memories,
skills, cron, state DBs, SOUL.md, config.yaml), and ``bind.json`` metadata.

Layout C puts every assistant of one owner under ``<pool-root>/<owner>/`` as
``profiles/<8hex>/`` served by one root multiplex gateway.  This script reads
a legacy home (read-only), materializes the canonical pool profile through
``bind_agent.materialize_profile`` (so env keys, ``HERMES_PROFILE=<id>``,
voice, SOUL.md and ``gateway_state.json`` follow the current schema), copies
the runtime data over, and rewrites the profile ``config.yaml`` for v0.23.

The legacy home is never modified or deleted; run ``docker compose -f
<legacy-compose> stop`` first (or pass ``--stop-legacy``) so SQLite files are
quiesced and the Feishu websocket is released before the pool connects.

Run with ``uv run --with pyyaml python3 scripts/migrate_bind_to_pool.py``.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Mapping, Sequence

import yaml

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
VOICE_DIR = REPO_ROOT / "docker" / "hermes" / "voice"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
if str(VOICE_DIR) not in sys.path:
    sys.path.insert(0, str(VOICE_DIR))

import bind_agent  # noqa: E402  (path setup above)
from voice_config import ensure_voice_config  # noqa: E402

AGENT_ID_PATTERN = re.compile(r"[a-f0-9]{8}")
DEFAULT_ROOT = Path.home() / ".hermes-agents"
DEFAULT_OWNER_ID = "local"

# Runtime glue that must not be copied from the old profile: the pool writes its
# own gateway_state.json, and stale pid/lock/socket files would confuse boot.
STALE_RUNTIME_FILES = frozenset(
    {
        "config.yaml",
        "gateway_state.json",
        "gateway.pid",
        "gateway.lock",
        "gateway.sock",
        ".env",
    }
)


class MigrationError(Exception):
    """A legacy home cannot be migrated safely."""


def _target_config_version() -> int:
    """Read ``_config_version`` from the canonical profile template."""
    match = re.search(r"^_config_version:\s*(\d+)\s*$", bind_agent.PROFILE_CONFIG, re.M)
    if not match:
        raise MigrationError("bind_agent.PROFILE_CONFIG has no _config_version")
    return int(match.group(1))


def _read_dotenv(path: Path) -> dict[str, str]:
    """Parse simple KEY=value lines (BOM-tolerant; comments and quotes handled)."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, value = stripped.split("=", 1)
        name = name.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        values[name] = value
    return values


def discover_legacy_homes(root: Path) -> list[Path]:
    """Find layout-A homes: 8-hex dirs carrying ``bind.json`` + ``profiles/owner``."""
    if not root.is_dir():
        return []
    found: list[Path] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or not AGENT_ID_PATTERN.fullmatch(child.name):
            continue
        if (child / "bind.json").is_file() and (child / "profiles" / "owner").is_dir():
            found.append(child)
    return found


def _read_bind_record(legacy_home: Path) -> dict:
    path = legacy_home / "bind.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise MigrationError(f"{legacy_home.name}: cannot read bind.json: {exc}") from exc
    if not isinstance(data, dict):
        raise MigrationError(f"{legacy_home.name}: bind.json must be an object")
    return data


def _legacy_container_name(record: Mapping, agent_id: str) -> str:
    name = str(record.get("container_name") or "").strip()
    return name or f"hermes-bind-{agent_id}"


def _container_running(container_name: str) -> bool | None:
    """True/False for an inspectable container; None when it does not exist."""
    try:
        result = subprocess.run(
            ["docker", "inspect", "--format", "{{.State.Running}}", container_name],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip().lower() == "true"


def _stop_container(container_name: str) -> bool:
    try:
        result = subprocess.run(
            ["docker", "stop", container_name],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def _model_from_legacy_config(config: Mapping) -> dict[str, str] | None:
    """Translate the legacy ``model:`` block to the binder's model mapping."""
    block = config.get("model")
    if not isinstance(block, dict):
        return None
    chosen: dict[str, str] = {}
    id_ = block.get("default") or block.get("id")
    provider = block.get("provider") or block.get("hermes_provider")
    base_url = block.get("base_url")
    if isinstance(id_, str) and id_.strip():
        chosen["id"] = id_.strip()
    if isinstance(provider, str) and provider.strip():
        chosen["hermes_provider"] = provider.strip()
    if isinstance(base_url, str) and base_url.strip():
        chosen["base_url"] = base_url.strip()
    return chosen or None


def _model_env(legacy_env: Mapping[str, str], env_file: Path | None) -> dict[str, str]:
    """Legacy model keys first; the repository .env fills any gaps."""
    fallback = bind_agent.load_model_env(env_file) if env_file else {}
    merged = dict(fallback)
    for key in bind_agent.MODEL_ENV_KEYS:
        value = str(legacy_env.get(key, "")).strip()
        if value:
            merged[key] = value
    return merged


def _transform_config(legacy_config: dict) -> dict:
    """Rewrite a layout-A profile config for v0.23 pool mode.

    Keeps every customization (model, fallbacks, agent overrides, tts/stt/voice,
    platforms.feishu.home_channel, ...); only touches the keys that v0.23 and
    pool multiplexing require.
    """
    config = copy.deepcopy(legacy_config)

    config["_config_version"] = _target_config_version()

    memory = config.get("memory")
    if memory is None:
        memory = {}
    if not isinstance(memory, dict):
        raise MigrationError("config.yaml: memory must be a mapping")
    memory["provider"] = "builtin"
    memory.setdefault("memory_enabled", True)
    config["memory"] = memory

    platforms = config.get("platforms")
    if platforms is None:
        platforms = {}
    if not isinstance(platforms, dict):
        raise MigrationError("config.yaml: platforms must be a mapping")
    api_server = platforms.get("api_server")
    if api_server is None or not isinstance(api_server, dict):
        api_server = {}
    # The pool root gateway already binds 8642; a per-profile api_server would
    # collide (the old #96/#100 api_server DEGRADED symptom).
    api_server["enabled"] = False
    platforms["api_server"] = api_server
    config["platforms"] = platforms

    gateway = config.get("gateway")
    if isinstance(gateway, dict):
        gateway.pop("standalone", None)
        if not gateway:
            config.pop("gateway", None)

    return config


def _write_yaml_atomic(path: Path, document: dict) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".migrate_config_", suffix=".yaml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            # width 设大：PyYAML 默认在 80 列折行，会把长 command 字符串拆成
            # 续行，随后 voice_config 的行编辑器认不出折行并写坏 YAML。
            yaml.safe_dump(document, handle, sort_keys=False, allow_unicode=True, width=1_000_000)
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _is_special_file(path: Path) -> bool:
    try:
        mode = path.lstat().st_mode
    except OSError:
        return True
    return stat.S_ISSOCK(mode) or stat.S_ISFIFO(mode)


def _copy_runtime_data(legacy_profile: Path, profile: Path) -> int:
    """Copy everything except replaced config/state and stale runtime glue."""
    copied = 0
    for child in sorted(legacy_profile.iterdir()):
        if child.name in STALE_RUNTIME_FILES or _is_special_file(child):
            continue
        target = profile / child.name
        if child.is_dir() and not child.is_symlink():
            shutil.copytree(child, target, dirs_exist_ok=True, symlinks=True)
            copied += sum(1 for _ in child.rglob("*"))
        elif child.is_symlink():
            if target.exists() or target.is_symlink():
                target.unlink()
            target.symlink_to(os.readlink(child))
            copied += 1
        else:
            shutil.copy2(child, target)
            copied += 1
    return copied


def migrate_legacy_agent(
    legacy_home: Path,
    pool_root: Path,
    *,
    owner_id: str = DEFAULT_OWNER_ID,
    env_file: Path | None = None,
    stop_legacy: bool = False,
    check_running: bool = True,
) -> dict[str, object]:
    """Migrate one layout-A home into ``<pool_root>/<owner_id>/profiles/<id>/``.

    Args:
        legacy_home: Existing ``~/.hermes-agents/<8hex>/`` directory.
        pool_root: Assistants root; the pool home is ``pool_root / owner_id``.
        owner_id: Pool owner id (interactive scans use ``local``).
        env_file: Repository ``.env`` used as a fallback for model keys.
        stop_legacy: Stop the legacy container when it is still running.
        check_running: Set False in unit tests that do not own Docker.

    Returns:
        A public record describing the migrated profile (never contains secrets).

    Raises:
        MigrationError: The legacy home is malformed, the old container is still
            running, or the pool profile cannot be created.
    """
    legacy_home = legacy_home.resolve()
    agent_id = legacy_home.name
    if not AGENT_ID_PATTERN.fullmatch(agent_id):
        raise MigrationError(f"{legacy_home}: directory name is not an 8-hex assistant id")
    legacy_profile = legacy_home / "profiles" / "owner"
    if not (legacy_home / "bind.json").is_file() or not legacy_profile.is_dir():
        raise MigrationError(f"{legacy_home}: not a layout-A home (bind.json + profiles/owner)")
    if not bind_agent.POOL_OWNER_PATTERN.fullmatch(owner_id):
        raise MigrationError("invalid pool owner id")

    record = _read_bind_record(legacy_home)
    legacy_env = _read_dotenv(legacy_home / ".env")
    client_id = legacy_env.get("FEISHU_APP_ID", "").strip()
    client_secret = legacy_env.get("FEISHU_APP_SECRET", "").strip()
    allowed_users = legacy_env.get("FEISHU_ALLOWED_USERS", "").strip()
    open_id = str(record.get("open_id") or "").strip() or allowed_users.split(",")[0].strip()
    if not client_id or not client_secret:
        raise MigrationError(f"{agent_id}: legacy .env lacks FEISHU_APP_ID / FEISHU_APP_SECRET")
    if not open_id:
        raise MigrationError(f"{agent_id}: bind.json has no open_id")
    if allowed_users and open_id not in {u.strip() for u in allowed_users.split(",")}:
        raise MigrationError(f"{agent_id}: FEISHU_ALLOWED_USERS does not include bind.json open_id")

    if check_running:
        container = _legacy_container_name(record, agent_id)
        running = _container_running(container)
        if running and not stop_legacy:
            raise MigrationError(
                f"{agent_id}: legacy container {container} is still running; "
                "stop it first (or pass --stop-legacy) so the Feishu websocket "
                "is released and SQLite files are quiesced"
            )
        if running and stop_legacy and not _stop_container(container):
            raise MigrationError(f"{agent_id}: failed to stop legacy container {container}")

    try:
        legacy_config = yaml.safe_load((legacy_profile / "config.yaml").read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise MigrationError(f"{agent_id}: cannot read profile config.yaml: {exc}") from exc
    if not isinstance(legacy_config, dict):
        raise MigrationError(f"{agent_id}: profile config.yaml must be a mapping")

    pool_home = pool_root / owner_id
    credential = bind_agent.Credential(
        client_id=client_id,
        client_secret=client_secret,
        open_id=open_id,
        tenant_brand=str(record.get("tenant_brand") or "feishu"),
    )
    try:
        bind_agent.materialize_profile(
            pool_home,
            credential,
            _model_env(legacy_env, env_file),
            profile_id=agent_id,
            create_home=True,
            owner_id=owner_id,
            model=_model_from_legacy_config(legacy_config),
        )
    except bind_agent.BindError as exc:
        raise MigrationError(f"{agent_id}: materialize failed: {exc}") from exc

    profile = bind_agent.pool_profile_dir(pool_home, agent_id)
    copied = _copy_runtime_data(legacy_profile, profile)

    # SOUL.md was copied by _copy_runtime_data when present; otherwise the
    # materialized template stays.
    if allowed_users:
        env_path = profile / ".env"
        lines = env_path.read_text(encoding="utf-8").splitlines()
        lines = bind_agent._set_env_line(lines, "FEISHU_ALLOWED_USERS", allowed_users)
        env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        env_path.chmod(stat.S_IRUSR | stat.S_IWUSR)

    config_path = profile / "config.yaml"
    _write_yaml_atomic(config_path, _transform_config(legacy_config))
    voice_status = ensure_voice_config(
        config_path, activate=True, auto_tts="true", voice="stella", backup=False
    )
    if str(voice_status).startswith("error:"):
        raise MigrationError(f"{agent_id}: voice capability injection failed: {voice_status}")

    bind_agent._write_json_atomic(
        profile / "gateway_state.json",
        {"desired_state": "running", "gateway_state": "running"},
    )
    bind_agent._share_pool_home(pool_home)
    return {
        "assistant_id": agent_id,
        "profile": agent_id,
        "home": str(pool_home),
        "profile_dir": str(profile),
        "legacy_home": str(legacy_home),
        "owner_id": owner_id,
        "container_name": f"hermes-pool-{owner_id}",
        "copied": copied,
    }


def migrate(
    root: Path,
    *,
    pool_root: Path | None = None,
    owner_id: str = DEFAULT_OWNER_ID,
    env_file: Path | None = None,
    stop_legacy: bool = False,
    legacy_homes: Sequence[Path] | None = None,
    check_running: bool = True,
) -> list[dict[str, object]]:
    """Migrate every layout-A home under *root* (or the explicit *legacy_homes*).

    Also renders ``<pool-home>/compose.yml`` so ``docker compose up -d`` can
    start the single multiplex container right after the script returns.
    """
    if legacy_homes:
        homes = [Path(home).resolve() for home in legacy_homes]
    else:
        homes = discover_legacy_homes(root)
    if not homes:
        raise MigrationError(f"no layout-A bind homes found under {root}")
    pool_root = pool_root or root

    migrated: list[dict[str, object]] = []
    for home in homes:
        migrated.append(
            migrate_legacy_agent(
                home,
                pool_root,
                owner_id=owner_id,
                env_file=env_file,
                stop_legacy=stop_legacy,
                check_running=check_running,
            )
        )
    pool_home = pool_root / owner_id
    bind_agent.write_pool_compose(
        pool_home, bind_agent.load_defaults(), owner_id=owner_id
    )
    return migrated


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Migrate layout-A scanned Hermes homes into a pool home (layout C)."
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=DEFAULT_ROOT,
        help=f"Assistants root scanned for layout-A dirs (default: {DEFAULT_ROOT})",
    )
    parser.add_argument(
        "--pool-root",
        type=Path,
        default=None,
        help="Where the pool home <owner>/ is created (default: same as --root)",
    )
    parser.add_argument(
        "--owner-id",
        default=DEFAULT_OWNER_ID,
        help=f"Pool owner id; container is hermes-pool-<owner> (default: {DEFAULT_OWNER_ID})",
    )
    parser.add_argument(
        "--legacy-home",
        action="append",
        default=None,
        help="Explicit legacy home to migrate (repeatable; default: auto-discover)",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=REPO_ROOT / ".env",
        help="Repository .env used as fallback for model keys",
    )
    parser.add_argument(
        "--stop-legacy",
        action="store_true",
        help="Stop a running hermes-bind-<id> container before migrating",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(list(argv) if argv is not None else None)
    try:
        migrated = migrate(
            args.root,
            pool_root=args.pool_root,
            owner_id=args.owner_id,
            env_file=args.env_file,
            stop_legacy=args.stop_legacy,
            legacy_homes=args.legacy_home,
        )
    except MigrationError as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 1
    pool_home = (args.pool_root or args.root) / args.owner_id
    for item in migrated:
        print(
            f"✅ {item['assistant_id']} → {item['profile_dir']} "
            f"(copied {item['copied']} entries; legacy home kept at {item['legacy_home']})"
        )
    print(f"📦 pool compose: {pool_home / 'compose.yml'}")
    print(
        f"   启动: docker compose -f {pool_home / 'compose.yml'} "
        f"-p hermes-pool-{args.owner_id} up -d"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
