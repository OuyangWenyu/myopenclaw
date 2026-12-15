#!/usr/bin/env python3
"""Manage the user console's MCP entries in a bound Hermes owner profile."""

import http.client
import io
import json
import os
import re
import ssl
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

MARKER = "agent-user-system"
HOST = "jupyterhub.waterism.com"
PRIVATE_HOST = "10.48.0.81"
PROFILE_ROOT = Path("/opt/data/profiles")


@dataclass(frozen=True)
class Service:
    server: str
    key_name: str
    port: int
    probe_tool: str
    result_field: str = ""
    result_type: type = dict


SERVICES = {
    "git-info": Service("agent-user-git-info", "AGENT_USER_GIT_MCP_KEY", 8767, "query_authors"),
    "yuque": Service("agent-user-yuque", "AGENT_USER_YUQUE_MCP_KEY", 18001, "list_repos"),
    "server-monitoring": Service(
        "agent-user-server-monitoring", "AGENT_USER_SERVER_MONITORING_MCP_KEY",
        8765, "list_servers", "servers", list,
    ),
    "zhixun": Service(
        "agent-user-zhixun", "AGENT_USER_ZHIXUN_MCP_KEY",
        18202, "list_available_stations", "stations",
    ),
    "dailyinfo": Service(
        "agent-user-dailyinfo", "AGENT_USER_DAILYINFO_MCP_KEY",
        8768, "dailyinfo_list_briefings", "briefings", list,
    ),
}


def profile_paths(profile_id):
    owner = PROFILE_ROOT / profile_id
    config, env = owner / "config.yaml", owner / ".env"
    if (
        not re.fullmatch(r"[a-f0-9]{8}", profile_id)
        or owner.resolve() != owner
        or config.is_symlink()
        or not config.is_file()
    ):
        raise ValueError("invalid_owner_profile")
    if not env.exists() and not env.is_symlink():
        try:
            descriptor = os.open(env, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            try:
                owner = config.stat()
                os.fchown(descriptor, owner.st_uid, owner.st_gid)
            finally:
                os.close(descriptor)
    if env.is_symlink() or not env.is_file():
        raise ValueError("invalid_owner_profile")
    return config, env


def atomic_write(path, text):
    original = path.stat()
    with tempfile.NamedTemporaryFile(
        dir=path.parent, encoding="utf-8", mode="w", delete=False
    ) as temp:
        pending = Path(temp.name)
        try:
            temp.write(text)
            temp.flush()
            os.fsync(temp.fileno())
            os.chown(pending, original.st_uid, original.st_gid)
            os.chmod(pending, 0o600 if path.name == ".env" else original.st_mode & 0o777)
            os.replace(pending, path)
        finally:
            pending.unlink(missing_ok=True)


# Characters that cannot be written into a dotenv line *bare*: whitespace,
# quotes, '#' (starts an inline comment in some parsers) and backslash.
_ENV_BARE_UNSAFE = re.compile(r"[\s\"'#\\]")


def _env_line_pattern(name):
    return r"(?m)^[ \t]*(?:export[ \t]+)?" + re.escape(name) + r"[ \t]*=.*(?:\n|$)"


def raw_env_value(text, name):
    """Return the value of ``name`` exactly as written, without quote stripping.

    ``python-dotenv`` strips surrounding quotes, but a consumer that expands a
    ``${VAR}`` placeholder verbatim (Hermes profile env → MCP Authorization
    header) does not. Writing ``KEY="value"`` therefore produced
    ``Authorization: Bearer "value"`` → 401 from the MCP server, while every
    dotenv-based check still passed. This reader mirrors the strict consumer.
    """
    prefix = name + "="
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("export "):
            stripped = stripped[len("export "):].lstrip()
        if stripped.startswith(prefix):
            return stripped[len(prefix):]
    return None


def drop_env_secret(text, name):
    """Remove the ``name`` line (bare, quoted or ``export``-prefixed)."""
    return re.sub(_env_line_pattern(name), "", text)


def append_env_secret(text, name, key):
    """Append ``name=key`` with the value written bare — never JSON-quoted."""
    if not re.fullmatch(r"[!-~]{32,512}", key or "") or _ENV_BARE_UNSAFE.search(key):
        raise ValueError("invalid_git_mcp_key")
    if text and not text.endswith("\n"):
        text += "\n"
    return text + f"{name}={key}\n"


def config_and_env(config_text, env_text, mode, key, service, ca_file=None, *, private=False):
    private = private or service == SERVICES["dailyinfo"]
    from dotenv import dotenv_values
    from ensure_hermes_mcp import McpTarget, ensure

    class AssistantTarget(McpTarget):
        @property
        def block_lines(self):
            return [
                f"  {service.server}:",
                f"    url: {'http' if private else 'https'}://{PRIVATE_HOST if private else HOST}:{service.port}/mcp",
                *([f"    ssl_verify: {json.dumps(str(ca_file))}"] if ca_file else []),
                "    headers:",
                "      Authorization: Bearer ${" + service.key_name + "}",
                "    tools:",
                "      resources: false",
                "      prompts: false",
                "    connect_timeout: 8",
                "    timeout: 20",
                "    enabled: true",
                f"    managed_by: {MARKER}",
            ]

    enabled = mode == "enable"
    key_name = service.key_name
    target = AssistantTarget(service.server, MARKER, "", key_name, "Assistant MCP")
    updated_config, status = ensure(config_text, target, enabled=enabled)
    if not status.startswith(("written:", "unchanged:", "removed:")):
        raise ValueError("git_mcp_config_conflict")
    updated_env = drop_env_secret(env_text, key_name)
    before = dotenv_values(stream=io.StringIO(env_text), interpolate=False)
    after = dotenv_values(stream=io.StringIO(updated_env), interpolate=False)
    before.pop(key_name, None)
    if before != after:
        raise ValueError("git_mcp_environment_conflict")
    if enabled:
        if not re.fullmatch(r"[!-~]{32,512}", key):
            raise ValueError("invalid_git_mcp_key")
        updated_env = append_env_secret(updated_env, key_name, key)
    resolved = dotenv_values(stream=io.StringIO(updated_env))
    if resolved.get(key_name) != (key if enabled else None):
        raise ValueError("git_mcp_key_roundtrip_failed")
    # dotenv strips quotes, so it cannot catch a quoted value. The strict reader
    # mirrors the consumer that expands ${VAR} verbatim: fail loud rather than
    # ship a credential that turns into `Bearer "…"` at the MCP server.
    if enabled and raw_env_value(updated_env, key_name) != key:
        raise ValueError("git_mcp_key_not_plain")
    if not enabled and key_name in resolved:
        raise ValueError("git_mcp_key_removal_failed")
    return updated_config, updated_env


def probe_tools(service, profile_id):
    import logging

    from dotenv import load_dotenv

    logging.disable(logging.CRITICAL)
    os.environ["HERMES_HOME"] = str(PROFILE_ROOT / profile_id)
    load_dotenv(PROFILE_ROOT / profile_id / ".env", override=True)
    sys.path.insert(0, "/opt/hermes")
    from tools.mcp_tool_discovery import discover_mcp_tools
    from tools.mcp_tool_handlers import _make_tool_handler
    from tools.mcp_tool_lifecycle import shutdown_mcp_servers

    try:
        names = discover_mcp_tools([service.server])
        if not any(name.endswith("_" + service.probe_tool) for name in names):
            raise ValueError("unexpected_mcp_tools")
        arguments = {
            "query_authors": {"since": "2026-10-01T00:00:00Z", "until": "2026-10-02T00:00:00Z"},
            "list_available_stations": {"size": 1},
            "dailyinfo_list_briefings": {"limit": 1},
        }.get(service.probe_tool, {})
        result = _make_tool_handler(service.server, service.probe_tool, 15)(arguments)
        payload = json.loads(result) if isinstance(result, str) else result
        if not payload or (
            isinstance(payload, dict) and (payload.get("error") or payload.get("isError"))
        ):
            raise ValueError("mcp_call_failed")
        if service.probe_tool == "list_repos" or service.result_field:
            data = payload.get("structuredContent") or payload.get("result", payload)
            if isinstance(data, str):
                data = json.loads(data)
            if not isinstance(data, dict) or data.get("error"):
                raise ValueError("invalid_mcp_business_result")
            if service.result_field:
                if not isinstance(data.get(service.result_field), service.result_type):
                    raise ValueError("unexpected_mcp_business_result")
            elif data.get("status") != "complete":
                raise ValueError("yuque_mcp_call_failed")
    finally:
        shutdown_mcp_servers()


def change_profile(mode, source, service_id, *, private=False, profile_id):
    private = private or service_id == "dailyinfo"
    config, env = profile_paths(profile_id)
    key = sys.stdin.read(513) if mode == "enable" else ""
    old_config, old_env = config.read_text(encoding="utf-8"), env.read_text(encoding="utf-8")
    service = SERVICES[service_id]
    ca_file = None
    if service_id == "dailyinfo" and mode == "enable" and not private:
        candidate = PROFILE_ROOT / profile_id / "agent-user-dailyinfo-ca.pem"
        if candidate.is_symlink():
            raise ValueError("invalid_dailyinfo_ca_path")
        if candidate.is_file():
            ca_file = candidate
    updated_config, updated_env = config_and_env(
        old_config, old_env, mode, key, service, ca_file, private=private,
    )
    if mode == "enable":
        # Check the fixed endpoint without sending a credential.
        if private:
            connection = http.client.HTTPConnection(PRIVATE_HOST, service.port, timeout=5)
        else:
            context = ssl.create_default_context(cafile=str(ca_file)) if ca_file else None
            connection = http.client.HTTPSConnection(HOST, service.port, timeout=5, context=context)
        try:
            connection.request(
                "POST", "/mcp",
                body='{"jsonrpc":"2.0","id":1,"method":"tools/list"}',
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                },
            )
            if connection.getresponse().status != 401:
                raise ValueError("unexpected_git_mcp_route")
        finally:
            connection.close()

    changes = [(config, old_config, updated_config), (env, old_env, updated_env)]
    if mode == "enable":
        changes.reverse()
    written = []
    try:
        for path, previous, updated in changes:
            if previous != updated:
                atomic_write(path, updated)
                written.append((path, previous))
        if mode == "enable":
            subprocess.run(
                [sys.executable, "-c", source, "probe", service_id, profile_id],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=45,
                check=True,
            )
    except BaseException:
        for path, previous in reversed(written):
            atomic_write(path, previous)
        raise


def profile_ready(started_at, profile_id):
    from datetime import datetime

    # 池里没有 per-profile 状态文件：根 gateway_state.json 的
    # platforms["<id>:feishu"] 才是这个助手自己的连接状态。
    state_path = PROFILE_ROOT.parent / "gateway_state.json"
    started = datetime.fromisoformat(started_at.replace("Z", "+00:00")).timestamp()
    if state_path.stat().st_mtime < started:
        raise ValueError("stale_gateway_state")
    state = json.loads(state_path.read_text(encoding="utf-8"))
    platform = (state.get("platforms") or {}).get(f"{profile_id}:feishu") or {}
    if platform.get("state") != "connected":
        raise ValueError("owner_gateway_not_connected")


def verify_removed(service, profile_id):
    import yaml
    from dotenv import dotenv_values

    config, env = profile_paths(profile_id)
    servers = yaml.safe_load(config.read_text(encoding="utf-8")).get("mcp_servers") or {}
    if service.server in servers or service.key_name in dotenv_values(env, interpolate=False):
        raise ValueError("mcp_still_configured")


def docker(*args, timeout=10, payload=b""):
    return subprocess.run(
        ["docker", *args], input=payload, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        timeout=timeout, check=True,
    ).stdout.decode().strip()


def mount_path(value):
    if os.name == "nt":
        match = re.fullmatch(r"/(?:run/desktop/mnt/host|host_mnt)/([a-zA-Z])(/.*)", value)
        if match:
            value = f"{match[1]}:{match[2]}"
    return Path(value).resolve(strict=True)


def safe_is_dir(path):
    """``path.is_dir()`` that reads "cannot look inside" as "not there".

    A pool home belongs to the container user (0700), so a host-side ``stat``
    raises ``PermissionError`` instead of answering. Probes must never abort an
    operation: the container itself is asked when the filesystem cannot answer.
    """
    try:
        return path.is_dir() and not path.is_symlink()
    except OSError:
        return False


def pool_containers():
    """``(container_name, pool_owner)`` for every pool container, running or not."""
    try:
        listing = docker(
            "ps", "--all", "--filter", "label=com.myopenclaw.pool-owner",
            "--format", '{{.Names}}|{{.Label "com.myopenclaw.pool-owner"}}',
        )
    except Exception:  # noqa: BLE001 - discovery must not fail the caller
        return []
    pairs = []
    for line in str(listing).splitlines():
        name, _, owner = line.partition("|")
        if name.strip() and owner.strip():
            pairs.append((name.strip(), owner.strip()))
    return pairs


def container_has_profile(container, assistant_id):
    """Whether *container* holds this profile — the authority on the question."""
    if not container:
        return False
    try:
        docker("exec", container, "test", "-d", f"/opt/data/profiles/{assistant_id}", timeout=20)
    except Exception:  # noqa: BLE001 - missing profile and dead container look alike
        return False
    return True


def _pool_home(root, assistant_id):
    """Resolve the assistant's pool home (``root`` is the assistants root or a pool home)."""
    root = Path(root).resolve(strict=True)
    if safe_is_dir(root / "profiles" / assistant_id):
        return root
    for child in sorted(path for path in root.iterdir() if safe_is_dir(path)):
        if not child.name.startswith(".") and safe_is_dir(child / "profiles" / assistant_id):
            return child
    for container, owner in pool_containers():
        candidate = root / owner
        if safe_is_dir(candidate) and container_has_profile(container, assistant_id):
            return candidate
    raise ValueError("assistant_profile_not_found")


def _pool_container(home):
    """Container name from the pool's compose file (one service per pool)."""
    import yaml

    compose = home / "compose.yml"
    if compose.is_symlink() or not compose.is_file():
        return None
    document = yaml.safe_load(compose.read_text(encoding="utf-8")) or {}
    for name, service in (document.get("services") or {}).items():
        if isinstance(service, dict) and service.get("container_name"):
            return str(service["container_name"])
        return name
    return None


def manage(root, assistant_id, mode, service_id="git-info"):
    """Enable/disable one MCP service for one profile of a pool container.

    Note: the pool gateway reloads its config only on restart, so this restarts
    the **whole pool container** — every assistant served by it reconnects.
    """
    if service_id not in SERVICES:
        raise ValueError("unknown_mcp_service")
    if mode not in {"enable", "disable"} or not re.fullmatch(r"[a-f0-9]{8}", assistant_id):
        raise ValueError("invalid_managed_request")
    home = _pool_home(root, assistant_id)
    container = _pool_container(home)
    if not container:
        raise ValueError("invalid_compose_document")
    container_id, mounts_text = docker(
        "inspect", "--format", "{{.Id}}|{{json .Mounts}}", container,
    ).split("|", 1)
    mounts = [item for item in json.loads(mounts_text) if item["Destination"] == "/opt/data"]
    if (
        len(mounts) != 1
        or mounts[0]["Type"] != "bind"
        or not mounts[0]["RW"]
        or mount_path(mounts[0]["Source"]) != home
    ):
        raise ValueError("invalid_container_mount")
    # 池里没有 /opt/data/bind.json：助手的存在性由 profiles/<id>/SOUL.md 证明。
    docker(
        "exec", "--user", "0", container_id, "python", "-c",
        "from pathlib import Path; p=Path('/opt/data/profiles/" + assistant_id
        + "'); assert p.is_dir() and not p.is_symlink() and (p / 'SOUL.md').is_file()",
    )
    source = Path(__file__).read_text(encoding="utf-8")
    editor = Path(__file__).with_name("ensure_hermes_mcp.py").read_text(encoding="utf-8")
    payload = json.dumps({
        "editor": editor,
        "source": source,
        "key": sys.stdin.read(513),
        "profile_id": assistant_id,
        "private": os.environ.get("AGENT_ASSISTANT_MCP_PRIVATE") == "1",
    }).encode()
    docker("exec", "-i", container_id, "python", "-c", source, "apply", mode, service_id,
           assistant_id, timeout=60, payload=payload)
    # 不重启容器：让 host 网关重扫 profile（control 面 rescan-profiles）。它会重新进入
    # _load_secondary_profile_config（每次都是新的 _load_gateway_config），从而重载
    # 这个 profile 的 mcp_servers，其他助手的连接不受影响。
    try:
        docker(
            "exec", container_id, "python", "-c",
            "import sys; sys.path.insert(0, '/opt/hermes'); "
            "from pathlib import Path; "
            "from gateway.control_socket import rescan_gateway_profiles; "
            "sys.exit(0 if rescan_gateway_profiles(Path('/opt/data')) else 1)",
            timeout=45,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        # 老网关没有 rescan-profiles verb：退回重启容器（会波及整池，只能是兜底）。
        docker("restart", "-t", "10", container_id, timeout=25)
    started = datetime.now(timezone.utc).isoformat()
    deadline = time.monotonic() + 50
    while True:
        try:
            docker("exec", container_id, "python", "-c", source, "ready", started,
                   assistant_id, timeout=4)
            break
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            if time.monotonic() >= deadline:
                raise
            time.sleep(1)
    check = "probe" if mode == "enable" else "verify-removed"
    docker("exec", container_id, "python", "-c", source, check, service_id, assistant_id,
           timeout=45)


def main(args):
    if len(args) in {4, 5} and args[0] == "--managed-v1":
        manage(*args[1:])
    elif args[0] == "apply":
        from types import ModuleType

        payload = json.load(sys.stdin)
        editor = ModuleType("ensure_hermes_mcp")
        editor.__file__ = "/opt/hermes/ensure_hermes_mcp.py"
        sys.modules[editor.__name__] = editor
        exec(payload["editor"], editor.__dict__)
        sys.stdin = io.StringIO(payload["key"])
        change_profile(
            args[1], payload["source"], args[2],
            private=payload.get("private") is True, profile_id=payload["profile_id"],
        )
    elif len(args) == 3 and args[0] == "probe":
        probe_tools(SERVICES[args[1]], args[2])
    elif len(args) == 3 and args[0] == "verify-removed":
        verify_removed(SERVICES[args[1]], args[2])
    elif args[0] == "ready":
        profile_ready(args[1], args[2])
    else:
        raise ValueError("invalid_managed_request")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Exception:
        sys.exit(1)
