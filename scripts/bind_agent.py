#!/usr/bin/env python3
"""Create an isolated Hermes home from a Feishu app credential.

The app secret is written only to the agent ``.env`` (mode 600). ``bind.json``
and the generated compose file record the app id and the scanning user's
open_id, never the secret.

Run with ``uv run --with pyyaml python3 scripts/bind_agent.py``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Mapping

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULTS_PATH = REPO_ROOT / "agents" / "hermes-bind" / "defaults.yaml"

# 形态 A（一助手一容器）：容器里只有一个 profile，它自己起网关，必须 standalone。
_STANDALONE_PROFILE_HEADER = """\
# v0.23 起「一个 profile 一个网关」是 opt-in：不加 gateway.standalone，
# `gateway run --profile owner` 会与 root 槽抢同一个飞书 app_id，抢不到就退出（#96）。
# 扫码助手是独立数据目录、独立飞书应用，必须 standalone。
gateway:
  standalone: true
"""

# 形态 C（一容器多助手）共用的配置主体：不写 gateway.standalone，
# 由容器里的 multiplex 根网关统一服务所有 profile。
_PROFILE_CONFIG_BODY = """\
# v0.23 的当前配置版本。缺这一行时 Hermes 把配置判成旧格式并拒绝迁移，同样退出。
# 升级 base 镜像时要跟着调（`hermes config get _config_version`）。
_config_version: 52
model:
  default: deepseek-flash
  provider: deepseek
  base_url: https://api.deepseek.com
fallback_providers:
  - zai
fallback_model:
  provider: zai
  model: glm-5.3-flash
agent:
  reasoning_overrides:
    glm-5.3-flash: low
platforms:
  api_server:
    # 容器里 root 网关已经占了 8642；owner 再绑会冲突（api_server 对聊天无用）。
    enabled: false
memory:
  memory_enabled: true
  # v0.23 只有 builtin 这个内置实现；写 local 会报
  # "not installed and not in the plugin catalog"（#96）。
  # builtin = 记忆只落在本 profile 的数据目录，不进 TDAI 共享记忆。
  provider: builtin
"""

# 形态 A 的完整模板：与迁移前的字节保持一致，避免动到已在跑的助手。
PROFILE_CONFIG = _STANDALONE_PROFILE_HEADER + _PROFILE_CONFIG_BODY

# 形态 C 的模板：同一容器里多个 profile 共用 root 网关，
# 谁都不许 standalone（否则又变成「一个 profile 一个网关」，正是 #96 的冲突源）。
PROFILE_CONFIG_POOL = _PROFILE_CONFIG_BODY


class BindError(Exception):
    """The credential cannot be turned into an agent home."""


@dataclass(frozen=True)
class Credential:
    """Feishu app credential returned by ``registerApp``.

    Attributes:
        client_id: Feishu App ID (``cli_...``).
        client_secret: Feishu App Secret. Stored only in the agent ``.env``.
        open_id: Scanning user's open_id. The only allowed DM sender.
        tenant_brand: ``feishu`` or ``lark``.
    """

    client_id: str
    client_secret: str
    open_id: str
    tenant_brand: str = "feishu"


@dataclass(frozen=True)
class BindResult:
    """Outcome of :func:`materialize`.

    Attributes:
        agent_id: Directory name under the agents root.
        home: Absolute path of that directory.
        compose_text: Compose document covering every materialized agent.
        created: False when ``client_id`` already had a home.
    """

    agent_id: str
    home: Path
    compose_text: str
    created: bool
    creation_id: str | None = None


def load_defaults(path: Path | None = None) -> dict:
    """Load ``bind-defaults.yaml``.

    Args:
        path: Override for tests. Defaults to the committed file.

    Returns:
        The parsed mapping.
    """
    defaults_path = path or DEFAULTS_PATH
    loaded = yaml.safe_load(defaults_path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise BindError(f"{defaults_path} must be a mapping")
    return loaded


def materialize(
    root: Path,
    credential: Credential,
    model_env: Mapping[str, str] | None = None,
    *,
    creation_id: str | None = None,
) -> BindResult:
    """Write one agent home, or return the home that already uses this app id.

    Args:
        root: Directory that holds every scanned agent (``~/.hermes-agents``).
        credential: App id, secret, and the scanning user's open_id.
        model_env: Source for ``DEEPSEEK_API_KEY`` and ``GLM_API_KEY``.
            Defaults to the process environment.
        creation_id: Persisted task ID for a dedicated Compose project.

    Returns:
        The home and its Compose configuration.

    Raises:
        BindError: ``open_id`` is empty, or the primary model key is missing.
            Nothing is created in either case.
    """
    open_id = credential.open_id.strip()
    if not open_id:
        raise BindError("open_id is required; refusing to start a pairing-mode gateway")

    if creation_id is not None and not re.fullmatch(r"[0-9a-f]{32}", creation_id):
        raise BindError("invalid creation ID")

    with _binding_lock(root):
        return _materialize_binding(root, credential, model_env, open_id, creation_id)


@contextmanager
def _binding_lock(root: Path):
    """Keep the duplicate check and atomic publication in one critical section."""
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".binding.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def _materialize_binding(
    root: Path,
    credential: Credential,
    model_env: Mapping[str, str] | None,
    open_id: str,
    creation_id: str | None,
) -> BindResult:
    existing = _find_client(root, credential.client_id)
    if existing is not None:
        home, record = existing
        if creation_id is not None:
            raise BindError("Feishu app already belongs to an assistant")
        existing_creation = record.get("creation_id")
        return BindResult(
            agent_id=record["agent_id"],
            home=home,
            compose_text=(
                (home / "compose.yml").read_text(encoding="utf-8")
                if existing_creation
                else _write_compose(root)
            ),
            created=False,
            creation_id=existing_creation,
        )

    defaults = load_defaults()
    source = os.environ if model_env is None else model_env
    if not str(source.get("DEEPSEEK_API_KEY", "")).strip():
        raise BindError(
            "DEEPSEEK_API_KEY is required to create an agent; set it in the repo .env"
        )
    agent_id = creation_id[:8] if creation_id else _new_agent_id(root)
    staging = root / f".{creation_id or agent_id}.tmp"
    home = root / agent_id
    if home.exists():
        raise BindError("assistant directory already exists")
    try:
        staging.mkdir(mode=0o700 if creation_id else 0o777, parents=True, exist_ok=False)
    except FileExistsError as error:
        raise BindError("assistant directory is being prepared") from error
    compose_text = None
    try:
        _write_profile(staging)
        _write_env(staging, credential, open_id, defaults, model_env)
        record = {
            "agent_id": agent_id,
            "client_id": credential.client_id,
            "open_id": open_id,
            "tenant_brand": credential.tenant_brand,
            "container_name": f"hermes-bind-{agent_id}",
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "status": "ready",
        }
        if creation_id is not None:
            record["creation_id"] = creation_id
            compose_text = _compose_document(
                [(home, record)], defaults, project=f"hermes-bind-{creation_id}"
            )
            (staging / "compose.yml").write_text(compose_text, encoding="utf-8")
        _write_json_atomic(staging / "bind.json", record)
        if home.exists():
            raise BindError("assistant directory already exists")
        staging.rename(home)
    except Exception:
        if staging.exists():
            _remove_tree(staging)
        raise

    return BindResult(
        agent_id=agent_id,
        home=home,
        compose_text=compose_text if compose_text is not None else _write_compose(root),
        created=True,
        creation_id=creation_id,
    )


def _write_json_atomic(path: Path, payload: dict) -> None:
    """Write JSON through a temporary sibling, then replace atomically."""
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def mark_failed(root: Path, agent_id: str, reason: str) -> dict:
    """Record why a bound agent never reached a usable state.

    Args:
        root: Agents root that holds every scanned agent.
        agent_id: Directory name under ``root``.
        reason: Short explanation shown to the operator.

    Returns:
        The updated ``bind.json`` mapping.

    Raises:
        BindError: The id is not a plain directory name, or no ``bind.json``
            exists for it.
    """
    if not agent_id or agent_id in {".", ".."} or "/" in agent_id or "\\" in agent_id:
        raise BindError("agent_id must be a plain directory name")
    bind_path = root / agent_id / "bind.json"
    if not bind_path.is_file():
        raise BindError(f"bind.json not found for agent {agent_id}")
    record = json.loads(bind_path.read_text(encoding="utf-8"))
    record["status"] = "failed"
    record["failure_reason"] = reason.strip()[:500]
    record["failed_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_json_atomic(bind_path, record)
    return record


def _new_agent_id(root: Path) -> str:
    """Return an 8-hex-char id that does not already exist under ``root``."""
    import secrets

    while True:
        agent_id = secrets.token_hex(4)
        if not (root / agent_id).exists() and not (root / f".{agent_id}.tmp").exists():
            return agent_id


VOICE_DIR = REPO_ROOT / "docker" / "hermes" / "voice"


def _install_voice_capability(config: Path) -> None:
    """Give a newly created agent the DeepSeek voice capability by default.

    The capability module lives in the Hermes image build context and is
    stdlib-only, so this runs under the host ``uv run`` interpreter without
    pulling PyYAML.  A missing/broken module fails the bind instead of
    silently creating a voiceless agent.
    """
    try:
        if str(VOICE_DIR) not in sys.path:
            sys.path.insert(0, str(VOICE_DIR))
        from voice_config import ensure_voice_config
    except Exception as exc:  # noqa: BLE001 - surfaced as a bind failure
        raise BindError(f"voice capability module is missing: {exc}") from exc
    status = ensure_voice_config(config, activate=True, auto_tts="true", voice="stella")
    if status.startswith("error:"):
        raise BindError(f"voice capability injection failed: {status}")


def _write_profile(home: Path) -> None:
    config = home / "profiles" / "owner" / "config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text(PROFILE_CONFIG, encoding="utf-8")
    _install_voice_capability(config)
    # The image can bootstrap its default gateway before the owner gateway.
    (home / "config.yaml").write_bytes(config.read_bytes())


def _env_lines(
    credential: Credential,
    open_id: str,
    defaults: dict,
    model_env: Mapping[str, str] | None,
) -> list[str]:
    """Render the ``KEY=value`` dotenv lines for one assistant.

    Args:
        credential: App id/secret and the scanning user's open_id.
        open_id: The only allowed DM sender.
        defaults: Parsed ``agents/hermes-bind/defaults.yaml``.
        model_env: Source for the model keys; defaults to the process environment.

    Returns:
        One ``KEY=value`` string per key in ``container.env_keys``.

    Raises:
        BindError: A value would break the dotenv format.
    """
    source = os.environ if model_env is None else model_env
    fixed = defaults["container"]["fixed_env"]
    lines: list[str] = []
    for key in defaults["container"]["env_keys"]:
        if key in fixed:
            value = str(fixed[key])
        elif key == "FEISHU_APP_ID":
            value = credential.client_id
        elif key == "FEISHU_APP_SECRET":
            value = credential.client_secret
        elif key == "FEISHU_ALLOWED_USERS":
            value = open_id
        else:
            value = str(source.get(key, ""))
        if "\n" in value or "\r" in value:
            raise BindError(f"{key} contains a newline")
        lines.append(f"{key}={value}")
    return lines


def _write_env(
    home: Path,
    credential: Credential,
    open_id: str,
    defaults: dict,
    model_env: Mapping[str, str] | None,
) -> None:
    lines = _env_lines(credential, open_id, defaults, model_env)
    env_path = home / ".env"
    # 飞书凭据写进 **profile 目录**，不写容器级 .env。
    # 容器级 env 对所有 profile 可见，root/default 网关会拿它去连同一个飞书应用，
    # 把 owner 的独立网关挤掉（feishu_app_lock，见 #96）。挪进 profiles/owner/.env
    # 之后，Hermes 只给 owner 加载这些变量，root 网关没有凭据也就不会去连。
    platform_lines = [
        line for line in lines if line.split("=", 1)[0].startswith(("FEISHU_",))
    ]
    shared_lines = [line for line in lines if line not in platform_lines]

    env_path.write_text("\n".join(shared_lines) + "\n", encoding="utf-8")
    env_path.chmod(stat.S_IRUSR | stat.S_IWUSR)

    if platform_lines:
        profile_env = home / "profiles" / "owner" / ".env"
        profile_env.parent.mkdir(parents=True, exist_ok=True)
        profile_env.write_text("\n".join(platform_lines) + "\n", encoding="utf-8")
        profile_env.chmod(stat.S_IRUSR | stat.S_IWUSR)


POOL_PROFILE_PATTERN = re.compile(r"[a-f0-9]{8}")

# Hermes 靠 ``profiles/<p>/SOUL.md`` 判断"这是一个真 profile"
# （container_boot._named_profile_dirs）。缺了它，pool 里的助手开机不会被
# fold 进根网关，表现是"建了但永远不上线"。首启后 Hermes 会按自己的模板改写。
PROFILE_SOUL = """\
# SOUL

你是本助手的唯一主人使用的聊天助手。
"""


def _set_env_line(lines: list[str], key: str, value: str) -> list[str]:
    """Return *lines* with ``KEY=value`` set, replacing an existing entry."""
    kept = [line for line in lines if line.split("=", 1)[0].strip() != key]
    kept.append(f"{key}={value}")
    return kept


def pool_profile_dir(home: Path, profile_id: str) -> Path:
    """Return the profile directory of one assistant inside a pool home."""
    if not POOL_PROFILE_PATTERN.fullmatch(profile_id):
        raise BindError("invalid assistant id")
    return home / "profiles" / profile_id


def _used_client_ids(home: Path) -> set[str]:
    """Best-effort scan of the pool's existing profiles for their Feishu app ids.

    Files under ``profiles/`` may already be owned by the container user (0700),
    so an unreadable profile is skipped instead of failing the whole bind.
    """
    found: set[str] = set()
    root = home / "profiles"
    if not root.is_dir():
        return found
    for child in sorted(path for path in root.iterdir() if path.is_dir()):
        try:
            text = (child / ".env").read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for line in text.splitlines():
            name, _, value = line.partition("=")
            if name.strip() == "FEISHU_APP_ID" and value.strip():
                found.add(value.strip().strip('"').strip("'"))
    return found


def materialize_profile(
    home: Path,
    credential: Credential,
    model_env: Mapping[str, str] | None = None,
    *,
    profile_id: str,
    create_home: bool = False,
) -> dict[str, object]:
    """Add one assistant as a profile of a shared (pool) home — layout C.

    Layout written under ``home``::

        profiles/<id>/config.yaml        model / memory / tts (no gateway.standalone)
        profiles/<id>/.env               this assistant's Feishu app, model and MCP keys
        profiles/<id>/SOUL.md            the profile marker the image looks for
        profiles/<id>/gateway_state.json desired_state=running

    Unlike :func:`materialize`, nothing is written to the home root and no
    container is created: one container hosts every profile of one owner and a
    single root gateway serves them all.

    Args:
        home: Pool home; one container mounts it at ``/opt/data``.
        credential: App id/secret and the scanning user's open_id.
        model_env: Source for the model keys. Defaults to the process environment.
        profile_id: 8 lowercase hex chars; the profile name and assistant id.
        create_home: Create the pool home when it does not exist yet.

    Returns:
        A record naming the assistant, its profile, and the pool home.

    Raises:
        BindError: Empty open_id, invalid id, duplicated profile, a pool home
            that is missing (and ``create_home`` is false), or a Feishu app id
            already used by another profile in this pool.
    """
    open_id = credential.open_id.strip()
    if not open_id:
        raise BindError("open_id is required; refusing to start a pairing-mode gateway")
    profile = pool_profile_dir(home, profile_id)
    if create_home:
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not home.is_dir():
        raise BindError("pool home is missing")

    with _binding_lock(home):
        if profile.exists():
            raise BindError("assistant profile already exists")
        staging = profile.parent / f".{profile_id}.tmp"
        if staging.exists():
            raise BindError("assistant profile is being prepared")
        # One Feishu app must belong to exactly one profile in this container:
        # two profiles polling the same app would double-bind its events.
        if credential.client_id and credential.client_id in _used_client_ids(home):
            raise BindError("Feishu app already belongs to an assistant")
        staging.mkdir(parents=True, mode=0o700)
        try:
            config = staging / "config.yaml"
            config.write_text(PROFILE_CONFIG_POOL, encoding="utf-8")
            _install_voice_capability(config)
            env_path = staging / ".env"
            env_lines = _set_env_line(
                _env_lines(credential, open_id, load_defaults(), model_env),
                # defaults.yaml pins HERMES_PROFILE=owner for layout A. In a pool
                # the profile name is the assistant id, so the identity env must
                # follow it instead of claiming to be "owner".
                "HERMES_PROFILE",
                profile_id,
            )
            env_path.write_text("\n".join(env_lines) + "\n", encoding="utf-8")
            env_path.chmod(stat.S_IRUSR | stat.S_IWUSR)
            (staging / "SOUL.md").write_text(PROFILE_SOUL, encoding="utf-8")
            _write_json_atomic(
                staging / "gateway_state.json",
                # desired_state=running is what container_boot folds into the
                # root slot; gateway_state says "last known runtime state".
                {"desired_state": "running", "gateway_state": "running"},
            )
            staging.rename(profile)
        except Exception:
            if staging.exists():
                _remove_tree(staging)
            raise
    return {
        "assistant_id": profile_id,
        "profile": profile_id,
        "home": str(home),
        "profile_dir": str(profile),
        "created": True,
    }


def _find_client(root: Path, client_id: str) -> tuple[Path, dict] | None:
    if not root.is_dir():
        return None
    for home, record in _ready_agents(root):
        if record.get("client_id") == client_id:
            return home, record
    return None


def _ready_agents(root: Path) -> list[tuple[Path, dict]]:
    found: list[tuple[Path, dict]] = []
    if not root.is_dir():
        return found
    for child in sorted(path for path in root.iterdir() if path.is_dir()):
        if child.name.startswith("."):
            continue
        try:
            record = json.loads((child / "bind.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        except PermissionError:
            record = _read_container_binding(child)
        found.append((child, record))
    return found


_CONTAINER_BINDING_READER = """\
import json
import os
import stat

with os.fdopen(os.open("/opt/data/bind.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK),
               encoding="utf-8") as file:
    info = os.fstat(file.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_size > 16384:
        raise ValueError("invalid binding record")
    record = json.loads(file.read(16385))
fields = ("agent_id", "container_name", "client_id", "creation_id")
print(json.dumps({key: record[key] for key in fields if key in record}))
"""


def _docker_binding_output(args: list[str]) -> str:
    return subprocess.run(
        ["docker", *args], check=True, capture_output=True, encoding="utf-8", timeout=4,
    ).stdout


def _read_container_binding(home: Path) -> dict:
    """Read a protected binding only from the running container for this home."""
    message = "could not verify an existing assistant binding"
    if not re.fullmatch(r"[0-9a-f]{8}", home.name) or home.is_symlink():
        raise BindError(message)
    name = f"hermes-bind-{home.name}"
    try:
        expected_source = str(home.resolve(strict=True))
        container_id, actual_name, running, mounts = _docker_binding_output(
            [
                "container", "inspect", "--format",
                "{{.Id}}\n{{.Name}}\n{{.State.Running}}\n{{json .Mounts}}",
                name,
            ],
        ).splitlines()
        if not (
            re.fullmatch(r"[0-9a-f]{64}", container_id)
            and actual_name == f"/{name}"
            and running == "true"
            and any(
                mount["Type"] == "bind"
                and mount["Source"] == expected_source
                and mount["Destination"] == "/opt/data"
                for mount in json.loads(mounts)
            )
        ):
            raise BindError(message)
        record = json.loads(_docker_binding_output(
            [
                "exec", "--user", "0", "--workdir", "/", container_id,
                "python", "-I", "-B", "-S", "-c", _CONTAINER_BINDING_READER,
            ],
        ))
        if (
            record["agent_id"] == home.name
            and record["container_name"] == name
            and isinstance(record["client_id"], str)
            and record["client_id"]
        ):
            return record
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        pass
    raise BindError(message)


@contextmanager
def shared_compose_lock(root: Path):
    """Serialize changes to the Compose file used by assistants created in legacy mode."""
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".compose.lock").open("a+b") as handle:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def write_shared_compose(root: Path, text: str):
    output = NamedTemporaryFile(dir=root, encoding="utf-8", mode="w", delete=False)
    temporary = Path(output.name)
    try:
        with output:
            output.write(text)
        temporary.replace(root / "compose.yml")
    finally:
        temporary.unlink(missing_ok=True)


def _write_compose(root: Path) -> str:
    """Rewrite ``compose.yml`` from the homes currently on disk.

    Args:
        root: Agents root.

    Returns:
        The compose document text.
    """
    with shared_compose_lock(root):
        agents = [(home, record) for home, record in _ready_agents(root) if "creation_id" not in record]
        text = _compose_document(agents, load_defaults(), project="hermes-bind")
        write_shared_compose(root, text)
        return text


def _compose_document(agents, defaults, *, project: str) -> str:
    services: dict = {}
    network = defaults["container"]["network"]
    for home, record in agents:
        service = record["container_name"]
        services[service] = {
            "image": defaults["container"]["image"],
            "container_name": service,
            "restart": "unless-stopped",
            "command": defaults["container"]["command"],
            "env_file": [str(home / ".env")],
            "volumes": [
                f"{home}:/opt/data",
                "email-config-none:/opt/data/.config/himalaya",
                "email-tokens-none:/opt/data/.config/ortie",
            ],
            "deploy": {
                "resources": {
                    "limits": {
                        "memory": defaults["container"]["memory"],
                        "cpus": str(defaults["container"]["cpus"]),
                    }
                }
            },
            "networks": [network],
        }
        if creation_id := record.get("creation_id"):
            services[service]["labels"] = {"com.myopenclaw.creation-id": creation_id}
            services[service]["logging"] = {
                "driver": "local",
                "options": {"max-size": "10m", "max-file": "3"},
            }
    document = {
        "name": project,
        "services": services,
        "networks": {
            network: {
                "external": True,
                "name": defaults["container"]["network_name"],
            }
        },
        "volumes": {"email-config-none": None, "email-tokens-none": None},
    }
    return yaml.safe_dump(document, sort_keys=False)


POOL_OWNER_PATTERN = re.compile(r"[a-zA-Z0-9_-]{1,40}")


def pool_compose_document(
    home: Path,
    defaults: dict,
    *,
    owner_id: str,
    memory: str | None = None,
    cpus: str | None = None,
) -> str:
    """Render the Compose document of one pool container (layout C).

    One service, one container, one **root multiplex gateway**: every assistant
    lives as a profile under ``home`` and the gateway serves them all.

    Deliberate omissions, each load-bearing:

    * no ``env_file`` — credentials stay in ``profiles/<id>/.env``. A
      container-level env is visible to every profile, and a root gateway that
      sees an app id connects to it and locks the owning profile out
      (``feishu_app_lock``).
    * no ``HERMES_PROFILE`` — the wrapper then keeps the root slot (``default``)
      and the named slots are folded into it by ``container_boot``.
    * ``gateway run --replace`` — the root gateway takes over the home and
      reconnects every bot of this container after a restart.

    Args:
        home: Pool home mounted at ``/opt/data``.
        defaults: Parsed ``agents/hermes-bind/defaults.yaml``.
        owner_id: Owner this container belongs to; also its label value.
        memory: Override for the container memory limit.
        cpus: Override for the container CPU limit.

    Returns:
        The Compose document as YAML text.

    Raises:
        BindError: ``owner_id`` is not a safe compose identifier.
    """
    if not POOL_OWNER_PATTERN.fullmatch(owner_id):
        raise BindError("invalid pool owner id")
    network = defaults["container"]["network"]
    service = f"hermes-pool-{owner_id}"
    document = {
        "name": service,
        "services": {
            service: {
                "image": defaults["container"]["image"],
                "container_name": service,
                "restart": "unless-stopped",
                "command": "gateway run --replace",
                "environment": {
                    "TZ": str(defaults["container"]["fixed_env"].get("TZ", "Asia/Shanghai")),
                },
                "volumes": [
                    f"{home}:/opt/data",
                    "email-config-none:/opt/data/.config/himalaya",
                    "email-tokens-none:/opt/data/.config/ortie",
                ],
                "deploy": {
                    "resources": {
                        "limits": {
                            "memory": memory or defaults["container"]["memory"],
                            "cpus": str(cpus or defaults["container"]["cpus"]),
                        }
                    }
                },
                "logging": {
                    "driver": "local",
                    "options": {"max-size": "10m", "max-file": "3"},
                },
                "labels": {"com.myopenclaw.pool-owner": owner_id},
                "networks": [network],
            }
        },
        "networks": {
            network: {
                "external": True,
                "name": defaults["container"]["network_name"],
            }
        },
        "volumes": {"email-config-none": None, "email-tokens-none": None},
    }
    return yaml.safe_dump(document, sort_keys=False)


def write_pool_compose(
    home: Path,
    defaults: dict,
    *,
    owner_id: str,
    memory: str | None = None,
    cpus: str | None = None,
) -> str:
    """Write ``<home>/compose.yml`` for a pool container and return its text."""
    text = pool_compose_document(home, defaults, owner_id=owner_id, memory=memory, cpus=cpus)
    home.mkdir(parents=True, exist_ok=True)
    (home / "compose.yml").write_text(text, encoding="utf-8")
    return text


def _remove_tree(path: Path) -> None:
    for child in sorted(path.rglob("*"), reverse=True):
        if child.is_file() or child.is_symlink():
            child.unlink()
        else:
            child.rmdir()
    path.rmdir()


LOOPBACK_HOST = "127.0.0.1"

PAGE_HTML = """\
<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>绑定飞书助手</title></head>
<body>
<p>在这台电脑上打开本页，用飞书扫码新建一个只负责聊天的助手。</p>
<p>应用密钥不会显示在这个页面上。</p>
</body>
</html>
"""


def page_html() -> str:
    """Return the bind page. It has no credential fields.

    Returns:
        A static HTML document.
    """
    return PAGE_HTML


def serve(host: str = LOOPBACK_HOST, port: int = 8766) -> None:
    """Serve the bind page on loopback until the process is stopped.

    Args:
        host: Must be ``127.0.0.1``. Any other address is refused.
        port: TCP port on that address.

    Raises:
        BindError: ``host`` is not the loopback address. The socket is not opened.
    """
    if host != LOOPBACK_HOST:
        raise BindError("the bind page listens on 127.0.0.1 only")

    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - stdlib handler name
            body = page_html().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            """Drop access logs so a request cannot echo a credential."""
            return

    server = ThreadingHTTPServer((host, port), _Handler)
    try:
        server.serve_forever()
    finally:
        server.server_close()


MODEL_ENV_KEYS = ("DEEPSEEK_API_KEY", "GLM_API_KEY")


def load_model_env(path: Path) -> dict[str, str]:
    """Read only the shared model keys from a dotenv file.

    Args:
        path: Repository ``.env`` or a test fixture. Other keys are ignored.

    Returns:
        ``DEEPSEEK_API_KEY`` and ``GLM_API_KEY``. Missing keys are empty strings.
    """
    found = {key: "" for key in MODEL_ENV_KEYS}
    if not path.is_file():
        return found
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, value = stripped.split("=", 1)
        if name in found:
            found[name] = value.strip().strip('"').strip("'")
    return found


def launch_record(root: Path, result: BindResult) -> dict[str, object]:
    """Describe how to start the container. The app secret is not included.

    Args:
        root: Agents root that holds ``compose.yml``.
        result: Outcome of :func:`materialize`.

    Returns:
        Container name, compose path, and the exact ``docker compose up`` argv.
    """
    container = f"hermes-bind-{result.agent_id}"
    creation_id = result.creation_id
    compose_file = str((result.home if creation_id else root) / "compose.yml")
    project = f"hermes-bind-{creation_id}" if creation_id else "hermes-bind"
    record = {
        "agent_id": result.agent_id,
        "container_name": container,
        "compose_file": compose_file,
        "created": result.created,
        "up_command": [
            "docker",
            "compose",
            "-f",
            compose_file,
            "-p",
            project,
            "up",
            "-d",
            *(["--pull", "never", "--no-build"] if creation_id else []),
            container,
        ],
    }
    if creation_id:
        record["compose_project"] = project
    return record


def materialize_stdin(
    root: Path, payload: dict, env_file: Path, *, creation_id: str | None = None
) -> dict[str, object]:
    """Turn one credential object into a home and a launch record.

    Args:
        root: Agents root, normally ``~/.hermes-agents``.
        payload: ``client_id``, ``client_secret``, ``open_id``, ``tenant_brand``.
        env_file: Dotenv file that supplies the two model keys.
        creation_id: Persisted task ID for a dedicated Compose project.

    Returns:
        The public launch record.

    Raises:
        BindError: ``open_id`` is empty, or the record would contain the secret.
    """
    credential = Credential(
        client_id=str(payload.get("client_id", "")),
        client_secret=str(payload.get("client_secret", "")),
        open_id=str(payload.get("open_id", "")),
        tenant_brand=str(payload.get("tenant_brand") or "feishu"),
    )
    result = materialize(root, credential, model_env=load_model_env(env_file), creation_id=creation_id)
    record = launch_record(root, result)
    encoded = json.dumps(record)
    if credential.client_secret and credential.client_secret in encoded:
        raise BindError("launch record must not contain the app secret")
    return record


def main(argv: list[str] | None = None) -> int:
    """Command line entry. ``--print-register-options`` prints JSON and exits."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--print-register-options",
        action="store_true",
        help="Print the registerApp options as JSON",
    )
    parser.add_argument(
        "--materialize-stdin",
        action="store_true",
        help="Read one credential JSON object from stdin and write its home",
    )
    parser.add_argument(
        "--mark-failed",
        action="store_true",
        help="Mark an existing agent's bind.json as failed",
    )
    parser.add_argument("--root", help="Agents root")
    parser.add_argument("--agent-id", help="Agent directory name for --mark-failed")
    parser.add_argument("--creation-id", help="Task ID for an isolated managed assistant")
    parser.add_argument("--reason", default="", help="Failure reason for --mark-failed")
    parser.add_argument("--env-file", help="Dotenv file with the two model keys")
    parser.add_argument(
        "--materialize-profile",
        action="store_true",
        help="Layout C: add one assistant profile into a shared pool home",
    )
    parser.add_argument("--profile-id", help="8-hex assistant id used as the profile name")
    parser.add_argument(
        "--create-pool-home", action="store_true", help="Create --root when missing"
    )
    parser.add_argument(
        "--pool-compose",
        action="store_true",
        help="Layout C: render the compose document of one pool container",
    )
    parser.add_argument("--owner-id", help="Owner id for --pool-compose")
    parser.add_argument("--pool-memory", help="Override the pool container memory limit")
    parser.add_argument("--pool-cpus", help="Override the pool container CPU limit")
    parser.add_argument(
        "--write", action="store_true", help="Write --pool-compose output to <root>/compose.yml"
    )
    args = parser.parse_args(argv)
    try:
        if args.print_register_options:
            print(json.dumps(register_options(load_defaults())))
            return 0
        if args.mark_failed:
            if not args.root or not args.agent_id:
                parser.error("--mark-failed requires --root and --agent-id")
            record = mark_failed(Path(args.root), args.agent_id, args.reason)
            print(json.dumps({"agent_id": record["agent_id"], "status": record["status"]}))
            return 0
        if args.materialize_profile:
            if not args.root or not args.profile_id or not args.env_file:
                parser.error("--materialize-profile requires --root, --profile-id and --env-file")
            payload = json.load(sys.stdin)
            record = materialize_profile(
                Path(args.root),
                Credential(
                    client_id=str(payload.get("client_id", "")),
                    client_secret=str(payload.get("client_secret", "")),
                    open_id=str(payload.get("open_id", "")),
                    tenant_brand=str(payload.get("tenant_brand") or "feishu"),
                ),
                load_model_env(Path(args.env_file)),
                profile_id=args.profile_id,
                create_home=args.create_pool_home,
            )
            json.dump(record, sys.stdout)
            sys.stdout.write("\n")
            return 0
        if args.pool_compose:
            if not args.root or not args.owner_id:
                parser.error("--pool-compose requires --root and --owner-id")
            defaults = load_defaults()
            limits = {"memory": args.pool_memory, "cpus": args.pool_cpus}
            if args.write:
                text = write_pool_compose(
                    Path(args.root), defaults, owner_id=args.owner_id, **limits
                )
            else:
                text = pool_compose_document(
                    Path(args.root), defaults, owner_id=args.owner_id, **limits
                )
            sys.stdout.write(text)
            return 0
        if args.materialize_stdin:
            if not args.root or not args.env_file:
                parser.error("--materialize-stdin requires --root and --env-file")
            payload = json.load(sys.stdin)
            record = materialize_stdin(
                Path(args.root), payload, Path(args.env_file), creation_id=args.creation_id
            )
            json.dump(record, sys.stdout)
            sys.stdout.write("\n")
            return 0
    except BindError as error:
        print(f"bind_agent.py: {error}", file=sys.stderr)
        return 1
    parser.error("nothing to do")
    return 2


def register_options(defaults: dict) -> dict:
    """Build the ``registerApp`` options for a new chat-only bot.

    Args:
        defaults: Parsed ``bind-defaults.yaml``.

    Returns:
        A JSON-ready dict. ``createOnly`` is true and the preset is off.
    """
    feishu = defaults["feishu"]
    return {
        "createOnly": bool(feishu["create_only"]),
        "appPreset": {"name": feishu["name"]},
        "addons": {
            "preset": bool(feishu["preset"]),
            "scopes": {
                "tenant": list(feishu["scopes"]),
                "user": list(feishu["user_scopes"]),
            },
            "events": {
                "items": {
                    "tenant": list(feishu["events"]),
                    "user": [],
                }
            },
            "callbacks": {"items": list(feishu["callbacks"])},
        },
    }


if __name__ == "__main__":
    raise SystemExit(main())
