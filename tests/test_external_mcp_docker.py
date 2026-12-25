"""Docker adapter whitelist, reload stdin, and probe-script tests.

Run: uv run --with pytest --with pyyaml pytest tests/test_external_mcp_docker.py -q
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


mod = _load("external_mcp_docker_under_test", "external_mcp.py")
NETWORK = "example-service-agents"


def test_docker_cli_command_whitelist() -> None:
    client = mod.DockerCLI()
    allowed = [
        ("inspect", "hermes", "--format", "{{.State.Running}}"),
        ("inspect", "hermes", "--format", "{{json .Config.Env}}"),
        (
            "inspect",
            "hermes",
            "--format",
            "{{range $k,$v := .NetworkSettings.Networks}}{{println $k}}{{end}}",
        ),
        ("network", "inspect", NETWORK, "--format", "{{.Internal}}"),
        ("network", "connect", NETWORK, "hermes"),
        ("network", "disconnect", NETWORK, "hermes"),
        (
            "exec",
            "-i",
            "hermes",
            "/opt/hermes/.venv/bin/python3",
            "-c",
            mod.PROBE_SCRIPT,
        ),
        (
            "exec",
            "-i",
            "-u",
            "hermes",
            "-e",
            "HERMES_HOME=/opt/data",
            "hermes",
            "/opt/hermes/.venv/bin/python",
            "-",
        ),
        (
            "exec",
            "-i",
            "-u",
            "hermes",
            "-e",
            "HERMES_HOME=/opt/data/profiles/coder",
            "hermes",
            "python3",
            "-",
        ),
    ]
    for command in allowed:
        assert client.validate_command(command), command

    rejected = [
        ("rm", "-rf", "/"),
        ("exec", "-u", "root", "-e", "HERMES_HOME=/opt/data", "hermes", "python3", "-"),
        ("exec", "-i", "-u", "root", "-e", "HERMES_HOME=/opt/data", "hermes", "python3", "-"),
        ("exec", "-i", "-u", "hermes", "-e", "HERMES_HOME=/etc", "hermes", "python3", "-"),
        # Reload script reads ``python -`` from stdin: without -i docker closes it.
        ("exec", "-u", "hermes", "-e", "HERMES_HOME=/opt/data", "hermes", "python3", "-"),
        ("exec", "-i", "hermes", "/bin/sh", "-"),
        ("network", "connect", "bad net", "hermes"),
        ("inspect", "hermes", "--format", "{{.Config}}"),
        ("inspect", "../etc", "--format", "{{.State.Running}}"),
    ]
    for command in rejected:
        assert not client.validate_command(command), command
    compile(mod.PROBE_SCRIPT, "probe_script", "exec")
    assert "reload_running_gateway" in mod.RELOAD_SCRIPT
    assert mod.HERMES_CONTAINER_USER == "hermes"


def test_reload_command_keeps_stdin_open(monkeypatch: pytest.MonkeyPatch) -> None:
    client = mod.DockerCLI()
    seen: list[tuple[str, ...]] = []

    def fake_exec(command, *, input_text=None, timeout=15.0):
        seen.append(tuple(command))
        return subprocess.CompletedProcess(
            command, 0, '{"reloaded": true, "mcp_agents_refreshed": true}\n', ""
        )

    monkeypatch.setattr(client, "_exec", fake_exec)
    result = client.reload("default", "hermes")
    assert result == {"reloaded": True, "mcp_agents_refreshed": True}
    assert seen and seen[0][:2] == ("exec", "-i")
    assert seen[0][-1] == "-"


def test_probe_script_against_local_http_server() -> None:
    token = "probe-token-0123456789abcdef"
    state = {"tools": ["draft_reading", "revise_draft"], "seen": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            if self.path == "/healthz":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")
            else:
                self.send_response(404)
                self.end_headers()

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length) or b"{}")
            state["seen"].append(self.headers.get("Authorization"))
            if self.headers.get("Authorization") != f"Bearer {token}":
                self.send_response(401)
                self.end_headers()
                return
            if body.get("method") == "initialize":
                payload = json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "result": {"protocolVersion": "2025-03-26"},
                    }
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Mcp-Session-Id", "session-1")
                self.end_headers()
                self.wfile.write(
                    f"event: message\ndata: {payload}\n\n".encode("utf-8")
                )
            elif body.get("method") == "tools/list":
                payload = json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "result": {
                            "tools": [{"name": name} for name in state["tools"]]
                        },
                    }
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(payload.encode("utf-8"))
            else:
                self.send_response(400)
                self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        base = f"http://127.0.0.1:{port}"

        def run_probe(probe_token: str) -> dict:
            payload = json.dumps(
                {
                    "healthcheck_url": base + "/healthz",
                    "url": base + "/mcp",
                    "token": probe_token,
                }
            )
            result = subprocess.run(
                [sys.executable, "-c", mod.PROBE_SCRIPT],
                input=payload,
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            assert result.returncode == 0, result.stderr
            assert probe_token not in result.stdout
            assert probe_token not in result.stderr
            return json.loads(result.stdout.strip().splitlines()[-1])

        ok = run_probe(token)
        assert ok == {"ok": True, "tools": ["draft_reading", "revise_draft"]}
        unauthorized = run_probe("wrong-token-0123456789abcdef")
        assert unauthorized["ok"] is False
        assert unauthorized["phase"] == "initialize"
        assert unauthorized["status"] == 401
    finally:
        server.shutdown()
        server.server_close()
