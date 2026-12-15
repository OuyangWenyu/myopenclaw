#!/usr/bin/env python3
"""Create a Hermes assistant as a profile of a shared (pool) home.

One container mounts one pool home at ``/opt/data``; every assistant of that
owner lives in ``profiles/<assistant-id>/`` and a single multiplex gateway
serves them all. This module never creates a container per assistant: it writes
the profile (config, credentials, marker, desired state) and renders the pool's
compose file.

The app secret goes only to ``profiles/<id>/.env`` (mode 600); the returned
record never contains it.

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
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULTS_PATH = REPO_ROOT / "agents" / "hermes-bind" / "defaults.yaml"

# 池布局（一 owner 一容器）：容器里由根网关 multiplex 服务全部 profile；
# profile 不自起网关，因此**不写** gateway.standalone。
PROFILE_CONFIG = """\
# v0.23 的当前配置版本。缺这一行时 Hermes 把配置判成旧格式并拒绝迁移，同样退出。
# 升级 base 镜像时要跟着调（`hermes config get _config_version`）。
_config_version: 52
model:
  default: {id}
  provider: {hermes_provider}
  base_url: {base_url}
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

# The model block defaults. Callers may override it through the stdin payload
# (``{"model": {...}}``) — that is how the console renders a per-assistant model.
DEFAULT_MODEL = {
    "id": "deepseek-flash",
    "hermes_provider": "deepseek",
    "base_url": "https://api.deepseek.com",
}


class BindError(Exception):
    """The credential cannot be turned into an agent home."""


@dataclass(frozen=True)
class Credential:
    """Feishu app credential returned by ``registerApp``.

    Attributes:
        client_id: Feishu App ID (``cli_...``).
        client_secret: Feishu App Secret. Stored only in the profile ``.env``.
        open_id: Scanning user's open_id. The only allowed DM sender.
        tenant_brand: ``feishu`` or ``lark``.
    """

    client_id: str
    client_secret: str
    open_id: str
    tenant_brand: str = "feishu"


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


def _write_json_atomic(path: Path, payload: dict) -> None:
    """Write JSON through a temporary sibling, then replace atomically."""
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


SEEN_MESSAGE_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{8,128}")


def _seed_seen_message_id(profile_dir: Path, message_id: str | None) -> None:
    """Mark one ownership-proof message as already handled by the assistant.

    The proof (and anything else the user sent while the verification listener
    held the app's event stream) is replayed by Feishu once the listener closes.
    When the gateway then receives it, the new assistant answers it as chat — it
    even ran a shell command on the verification code. Hermes' Feishu adapter
    skips ids present in ``feishu_seen_message_ids.json`` (24h TTL), so seeding
    them before the gateway starts makes the replay a no-op.
    """
    _seed_seen_message_ids(profile_dir, [message_id])


def _seed_seen_message_ids(profile_dir: Path, message_ids) -> None:
    """Merge ``message_ids`` into the profile's Feishu dedup store (idempotent)."""
    wanted = []
    for message_id in message_ids or ():
        if isinstance(message_id, str) and SEEN_MESSAGE_ID_PATTERN.fullmatch(message_id):
            if message_id not in wanted:
                wanted.append(message_id)
    if not wanted:
        return
    path = profile_dir / "feishu_seen_message_ids.json"
    payload: dict = {"message_ids": {}}
    try:
        existing = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(existing, dict) and isinstance(existing.get("message_ids"), dict):
            payload = {"message_ids": dict(existing["message_ids"])}
    except (OSError, ValueError):
        pass
    now = time.time()
    for message_id in wanted:
        payload["message_ids"][message_id] = now
    _write_json_atomic(path, payload)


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


def _host_can_enter(home: Path) -> bool:
    """Whether this account can traverse the pool home at all."""
    try:
        next(iter(home.iterdir()), None)
        return True
    except OSError:
        return False


def _share_pool_home(home: Path) -> None:
    """Let both the container user and this group work in the pool home.

    The image chowns ``/opt/data`` to its own user (uid 10000, mode 0700) when a
    container starts, which locks the deployment account out. The first assistant
    of a pool is written before that happens, so it works; every later one fails
    with ``Permission denied`` on a healthy pool. Hand ownership to the container
    user but keep the deployment group (gid 10000 on the host, the same account)
    able to read and write, and set the setgid bit so files created by either
    side stay group-accessible.

    Requires the deployment account to be a member of gid 10000.
    """
    image = load_defaults()["container"]["image"]
    script = (
        "chown -R 10000:10000 /assistant-data && "
        "chmod -R g+rwX /assistant-data && "
        "find /assistant-data -type d -exec chmod g+s {} +"
    )
    subprocess.run(
        [
            "docker", "run", "--rm", "--pull", "never", "--network", "none",
            "--user", "0",
            "--mount", f"type=bind,source={home},target=/assistant-data",
            "--entrypoint", "/bin/sh", image, "-c", script,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=90,
        check=False,
    )


# Hermes provider name → the env variable its client reads. A profile created for
# Aliyun therefore needs DASHSCOPE_API_KEY, not DEEPSEEK_API_KEY.
MODEL_KEY_ENV = {
    "deepseek": "DEEPSEEK_API_KEY",
    "alibaba-cn": "DASHSCOPE_API_KEY",
}


def _required_key_env(model: Mapping[str, str] | None) -> str:
    hermes_provider = (model or {}).get("hermes_provider") or DEFAULT_MODEL["hermes_provider"]
    return MODEL_KEY_ENV.get(str(hermes_provider), "DEEPSEEK_API_KEY")


def _profile_config(model: Mapping[str, str] | None = None) -> str:
    """Render ``config.yaml``, with the model block from the launch payload.

    ``provider`` here is Hermes' name (``deepseek`` / ``alibaba-cn``), which is
    not the console's provider id (``deepseek`` / ``aliyun``); the console maps
    between them before hand-off.
    """
    chosen = dict(DEFAULT_MODEL)
    if model:
        for key in ("id", "hermes_provider", "base_url"):
            value = model.get(key)
            if isinstance(value, str) and value.strip():
                chosen[key] = value.strip()
    return PROFILE_CONFIG.format(**chosen)


def materialize_profile(
    home: Path,
    credential: Credential,
    model_env: Mapping[str, str] | None = None,
    *,
    profile_id: str,
    create_home: bool = False,
    owner_id: str | None = None,
    model: Mapping[str, str] | None = None,
    challenge_message_ids: Sequence[str] | None = None,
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
    provider_env = os.environ if model_env is None else model_env
    key_env = _required_key_env(model)
    if not str(provider_env.get(key_env, "")).strip():
        raise BindError(
            f"{key_env} is required to create an agent; set it in the repo .env"
        )
    if create_home:
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not home.is_dir():
        raise BindError("pool home is missing")
    if not _host_can_enter(home):
        _share_pool_home(home)
        if not _host_can_enter(home):
            raise BindError("pool home is not writable by the deployment account")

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
            config.write_text(_profile_config(model), encoding="utf-8")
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
            # Written before the gateway starts, so a retried proof event is
            # dropped instead of answered (see _seed_seen_message_id).
            _seed_seen_message_ids(staging, challenge_message_ids)
            staging.rename(profile)
        except Exception:
            if staging.exists():
                _remove_tree(staging)
            raise
    # The container has to read what was just written as this account.
    _share_pool_home(home)
    return {
        "assistant_id": profile_id,
        "profile": profile_id,
        "home": str(home),
        "profile_dir": str(profile),
        "created": True,
        **({"owner_id": owner_id, "container_name": f"hermes-pool-{owner_id}"} if owner_id else {}),
    }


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
    * ``HERMES_POOL=1`` — without it the wrapper deletes every sibling profile's
      ``gateway_state.json`` and sweeps their gateway slots, so only one
      assistant would come back after a restart.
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
                    # 池模式开关：wrapper 保留全部 profile 的 desired_state，
                    # 并跳过「只留本 profile」的网关清扫（见 entrypoint-wrapper.sh）。
                    "HERMES_POOL": "1",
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


MODEL_ENV_KEYS = ("DEEPSEEK_API_KEY", "DASHSCOPE_API_KEY", "GLM_API_KEY")


def load_model_env(path: Path) -> dict[str, str]:
    """Read only the shared model keys from a dotenv file.

    Args:
        path: Repository ``.env`` or a test fixture. Other keys are ignored.

    Returns:
        One entry per key in :data:`MODEL_ENV_KEYS` (DeepSeek / Aliyun / GLM).
        Missing keys are empty strings.
    """
    found = {key: "" for key in MODEL_ENV_KEYS}
    if not path.is_file():
        return found
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, value = stripped.split("=", 1)
        if name in found:
            found[name] = value.strip().strip('"').strip("'")
    return found


def mark_profile_failed(home: Path, profile_id: str, reason: str) -> dict:
    """Stop folding one profile at boot and record why its creation failed.

    Only that profile's own ``gateway_state.json`` is touched, so a failed
    creation cannot disturb the assistants already served by the pool.

    Args:
        home: Pool home.
        profile_id: 8-hex assistant id, also the profile name.
        reason: Short explanation; trimmed to 500 characters.

    Returns:
        The updated ``gateway_state.json`` mapping.

    Raises:
        BindError: Invalid id, or the profile does not exist.
    """
    profile = pool_profile_dir(home, profile_id)
    if not profile.is_dir():
        raise BindError("assistant profile is missing")
    state_path = profile / "gateway_state.json"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        state = {}
    # desired_state=stopped keeps container_boot from folding a failed profile
    # into the root gateway on the next container start.
    state["desired_state"] = "stopped"
    state["status"] = "failed"
    state["failure_reason"] = reason.strip()[:500]
    _write_json_atomic(state_path, state)
    return state


def main(argv: list[str] | None = None) -> int:
    """Command line entry. ``--print-register-options`` prints JSON and exits."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--print-register-options",
        action="store_true",
        help="Print the registerApp options as JSON",
    )
    parser.add_argument(
        "--materialize-profile",
        action="store_true",
        help="Read one credential JSON object from stdin and add its profile",
    )
    parser.add_argument(
        "--mark-profile-failed",
        action="store_true",
        help="Record a failed creation on one existing pool profile",
    )
    parser.add_argument(
        "--pool-compose",
        action="store_true",
        help="Render the compose document of one pool container",
    )
    parser.add_argument("--root", help="Pool home (one container mounts it at /opt/data)")
    parser.add_argument("--owner-id", help="Owner id for --pool-compose")
    parser.add_argument("--profile-id", help="8-hex assistant id used as the profile name")
    parser.add_argument(
        "--create-pool-home", action="store_true", help="Create --root when missing"
    )
    parser.add_argument("--reason", default="", help="Failure reason for --mark-profile-failed")
    parser.add_argument("--env-file", help="Dotenv file with the two model keys")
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
                owner_id=args.owner_id,
                model=payload.get("model") if isinstance(payload.get("model"), dict) else None,
                challenge_message_ids=(
                    payload.get("challenge_message_ids")
                    if isinstance(payload.get("challenge_message_ids"), list)
                    else None
                ),
            )
            json.dump(record, sys.stdout)
            sys.stdout.write("\n")
            return 0
        if args.mark_profile_failed:
            if not args.root or not args.profile_id:
                parser.error("--mark-profile-failed requires --root and --profile-id")
            state = mark_profile_failed(Path(args.root), args.profile_id, args.reason)
            print(json.dumps({"assistant_id": args.profile_id, "status": state["status"]}))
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
