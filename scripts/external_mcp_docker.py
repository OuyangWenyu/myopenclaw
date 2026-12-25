"""Whitelisted Docker adapter, in-container probe, and reload scripts."""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Sequence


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


store = _load_sibling("external_mcp_store", "profile_paths")
_valid_id = store._valid_id
container_home_for = store.container_home_for

HERMES_CONTAINER_USER = "hermes"

CONTAINER_USER = HERMES_CONTAINER_USER


PYTHON_CANDIDATES = (
    "/opt/hermes/.venv/bin/python3",
    "/opt/hermes/.venv/bin/python",
    "python3",
)


RELOAD_SCRIPT = (
    "from hermes_cli.plugins_activation import reload_running_gateway\n"
    "import json\n"
    "r = reload_running_gateway()\n"
    "print(json.dumps(r if isinstance(r, dict) else {'reloaded': bool(r)}))\n"
)


PROBE_SCRIPT = r'''import json, sys, urllib.error, urllib.request

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def request(url, data=None, headers=None, method=None):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with OPENER.open(req, timeout=10) as resp:
            return resp.status, dict(resp.headers), resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace") if getattr(exc, "fp", None) else ""
        return exc.code, dict(exc.headers or {}), body
    except Exception as exc:
        return None, {}, str(exc)


def messages(body):
    text = body.strip()
    if not text:
        return []
    if text.startswith(("{", "[")):
        try:
            return [json.loads(text)]
        except ValueError:
            pass
    found = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("data:"):
            payload = line[5:].strip()
            if payload:
                try:
                    found.append(json.loads(payload))
                except ValueError:
                    pass
    return found


def result_of(items, wanted_id):
    for message in items:
        if isinstance(message, dict) and "result" in message:
            if message.get("id") == wanted_id:
                return message
    return None


def emit(payload):
    print(json.dumps(payload))
    sys.exit(0)


def main():
    payload = json.load(sys.stdin)
    health_url = payload["healthcheck_url"]
    url = payload["url"]
    token = payload["token"]
    status, _, _ = request(health_url, method="GET")
    if status != 200:
        emit({"ok": False, "phase": "health", "status": status})
    init_headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "Authorization": "Bearer " + token,
        "MCP-Protocol-Version": "2025-03-26",
    }
    init_body = json.dumps({
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "myopenclaw-external-mcp", "version": "1"},
        },
    }).encode("utf-8")
    status, headers, body = request(url, data=init_body, headers=init_headers, method="POST")
    if status is None:
        emit({"ok": False, "phase": "initialize", "status": None, "error": body[:200]})
    if status in (401, 403) or status != 200:
        emit({"ok": False, "phase": "initialize", "status": status})
    if result_of(messages(body), 1) is None:
        emit({"ok": False, "phase": "initialize", "status": status})
    session_id = None
    for key, value in headers.items():
        if key.lower() == "mcp-session-id":
            session_id = value
    tools_headers = dict(init_headers)
    if session_id:
        tools_headers["Mcp-Session-Id"] = session_id
    list_body = json.dumps({
        "jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {},
    }).encode("utf-8")
    status, _, body = request(url, data=list_body, headers=tools_headers, method="POST")
    if status is None:
        emit({"ok": False, "phase": "tools", "status": None, "error": body[:200]})
    if status != 200:
        emit({"ok": False, "phase": "tools", "status": status})
    listed = result_of(messages(body), 2)
    if listed is None:
        emit({"ok": False, "phase": "tools", "status": status})
    tools = listed["result"].get("tools", [])
    names = [item.get("name") for item in tools if isinstance(item, dict)]
    emit({"ok": True, "tools": [name for name in names if isinstance(name, str)]})


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        emit({"ok": False, "phase": "initialize", "status": None, "error": str(exc)[:200]})
'''


class DockerUnavailable(RuntimeError):
    """The docker executable cannot be reached."""


class DockerCommandError(RuntimeError):
    """A whitelisted docker command failed or timed out."""


def _last_json_line(stdout: str) -> object | None:
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return None


def _python_missing(text: str) -> bool:
    lowered = text.lower()
    return any(
        marker in lowered
        for marker in (
            "executable file not found",
            "no such file or directory",
            "oci runtime exec failed",
            "python3: not found",
        )
    )


INSPECT_FORMATS = (
    "{{.State.Running}}",
    "{{json .Config.Env}}",
    "{{range $k,$v := .NetworkSettings.Networks}}{{println $k}}{{end}}",
)


class DockerCLI:
    """Whitelisted docker adapter (no shell, fixed argv shapes)."""

    container_user = CONTAINER_USER
    python_candidates = PYTHON_CANDIDATES

    def __init__(
        self,
        docker: str = "docker",
        *,
        inspect_timeout: float = 15.0,
        probe_timeout: float = 45.0,
        reload_timeout: float = 30.0,
    ) -> None:
        self.docker = docker
        self.inspect_timeout = inspect_timeout
        self.probe_timeout = probe_timeout
        self.reload_timeout = reload_timeout

    def validate_command(self, command: Sequence[str]) -> bool:
        parts = tuple(command)
        if (
            len(parts) == 4
            and parts[0] == "inspect"
            and _valid_id(parts[1])
            and parts[2] == "--format"
            and parts[3] in INSPECT_FORMATS
        ):
            return True
        if (
            len(parts) == 5
            and parts[:2] == ("network", "inspect")
            and _valid_id(parts[2])
            and parts[3] == "--format"
            and parts[4] == "{{.Internal}}"
        ):
            return True
        if (
            len(parts) == 4
            and parts[:2] in (("network", "connect"), ("network", "disconnect"))
            and _valid_id(parts[2])
            and _valid_id(parts[3])
        ):
            return True
        if (
            len(parts) == 6
            and parts[:2] == ("exec", "-i")
            and _valid_id(parts[2])
            and parts[3] in self.python_candidates
            and parts[4] == "-c"
            and parts[5] == PROBE_SCRIPT
        ):
            return True
        return (
            # ``-i`` matters: the reload script arrives on stdin (``python -``)
            # and without it docker exec closes stdin, so the gateway is never
            # asked to reload and the empty output reads as unavailable.
            len(parts) == 9
            and parts[:3] == ("exec", "-i", "-u")
            and parts[3] == self.container_user
            and parts[4] == "-e"
            and bool(
                re.fullmatch(
                    r"HERMES_HOME=/opt/data(?:/profiles/[A-Za-z0-9][A-Za-z0-9_.-]{0,63})?",
                    parts[5],
                )
            )
            and _valid_id(parts[6])
            and parts[7] in self.python_candidates
            and parts[8] == "-"
        )

    def _exec(
        self,
        command: tuple[str, ...],
        *,
        input_text: str | None = None,
        timeout: float = 15.0,
    ) -> subprocess.CompletedProcess[str]:
        if not self.validate_command(command):
            raise DockerCommandError("unsupported_command")
        try:
            return subprocess.run(
                [self.docker, *command],
                input=input_text,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise DockerUnavailable("docker_not_found") from exc
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise DockerCommandError(type(exc).__name__) from exc

    def container_running(self, container: str) -> bool:
        try:
            result = self._exec(
                ("inspect", container, "--format", "{{.State.Running}}"),
                timeout=self.inspect_timeout,
            )
        except DockerUnavailable:
            raise
        except DockerCommandError:
            return False
        return result.returncode == 0 and result.stdout.strip() == "true"

    def container_env(self, container: str) -> dict[str, str]:
        result = self._exec(
            ("inspect", container, "--format", "{{json .Config.Env}}"),
            timeout=self.inspect_timeout,
        )
        if result.returncode != 0:
            raise DockerCommandError("inspect_env_failed")
        try:
            raw = json.loads(result.stdout.strip() or "[]")
        except ValueError as exc:
            raise DockerCommandError("inspect_env_parse") from exc
        if not isinstance(raw, list):
            raise DockerCommandError("inspect_env_parse")
        env: dict[str, str] = {}
        for item in raw:
            if isinstance(item, str) and "=" in item:
                key, value = item.split("=", 1)
                env[key] = value
        return env

    def container_networks(self, container: str) -> set[str]:
        result = self._exec(
            (
                "inspect",
                container,
                "--format",
                "{{range $k,$v := .NetworkSettings.Networks}}{{println $k}}{{end}}",
            ),
            timeout=self.inspect_timeout,
        )
        if result.returncode != 0:
            return set()
        return {line.strip() for line in result.stdout.splitlines() if line.strip()}

    def network_internal(self, network: str) -> bool | None:
        result = self._exec(
            ("network", "inspect", network, "--format", "{{.Internal}}"),
            timeout=self.inspect_timeout,
        )
        if result.returncode != 0:
            return None
        return result.stdout.strip().lower() == "true"

    def network_connect(self, network: str, container: str) -> bool:
        if network in self.container_networks(container):
            return False
        result = self._exec(
            ("network", "connect", network, container), timeout=self.inspect_timeout
        )
        if result.returncode != 0:
            raise DockerCommandError("network_connect_failed")
        return True

    def network_disconnect(self, network: str, container: str) -> None:
        try:
            if network not in self.container_networks(container):
                return
            self._exec(
                ("network", "disconnect", network, container),
                timeout=self.inspect_timeout,
            )
        except (DockerUnavailable, DockerCommandError):
            pass

    def probe(
        self, container: str, healthcheck_url: str, url: str, token: str
    ) -> dict[str, Any]:
        payload = json.dumps(
            {"healthcheck_url": healthcheck_url, "url": url, "token": token}
        )
        last_error = "python_unavailable"
        for python in self.python_candidates:
            command = ("exec", "-i", container, python, "-c", PROBE_SCRIPT)
            try:
                result = self._exec(
                    command, input_text=payload, timeout=self.probe_timeout
                )
            except DockerUnavailable:
                return {"ok": False, "phase": "probe", "status": None}
            except DockerCommandError as exc:
                last_error = str(exc)
                if last_error == "TimeoutExpired":
                    break
                continue
            combined = (result.stderr or "") + (result.stdout or "")
            if result.returncode != 0 and _python_missing(combined):
                last_error = "python_missing"
                continue
            parsed = _last_json_line(result.stdout or "")
            if parsed is not None:
                return parsed
            return {"ok": False, "phase": "probe", "status": None, "error": "invalid_output"}
        return {"ok": False, "phase": "probe", "status": None, "error": last_error}

    def reload(self, profile: str, container: str) -> dict[str, Any] | None:
        try:
            home = container_home_for(profile)
        except ValueError:
            return None
        for python in self.python_candidates:
            command = (
                "exec",
                "-i",
                "-u",
                self.container_user,
                "-e",
                f"HERMES_HOME={home}",
                container,
                python,
                "-",
            )
            try:
                result = self._exec(
                    command, input_text=RELOAD_SCRIPT, timeout=self.reload_timeout
                )
            except (DockerUnavailable, DockerCommandError):
                return None
            if result.returncode != 0 and _python_missing(result.stderr or ""):
                continue
            parsed = _last_json_line(result.stdout or "")
            if isinstance(parsed, dict):
                return parsed
            return None
        return None
