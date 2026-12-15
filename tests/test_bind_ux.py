"""Behavior tests for the bind script's closing UX.

These tests never talk to a real Docker daemon: the ``docker`` binary on PATH
is a small shell script that records its argv and answers ``logs`` according
to ``FAKE_DOCKER_MODE``.
"""

from __future__ import annotations

import json
import os
import socket
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "feishu_register_app.mjs"

FAKE_DOCKER = """#!/usr/bin/env bash
set -u
printf '%s\\n' "$*" >> "${FAKE_DOCKER_CALLS:?}"
if [ "$1" = "logs" ]; then
  case "${FAKE_DOCKER_MODE:-silent}" in
    connected)
      echo "[Lark] connected to wss://example.invalid/ws"
      exit 0
      ;;
    crash)
      echo "container is not running" >&2
      exit 1
      ;;
    *)
      exit 0
      ;;
  esac
fi
if [ "$1" = "exec" ]; then
  case "$*" in
    *"cat /opt/data/gateway_state.json"*)
      # 池的运行时状态：由 FAKE_DOCKER_STATE 指向的 JSON 文件提供
      if [ -n "${FAKE_DOCKER_STATE:-}" ] && [ -f "${FAKE_DOCKER_STATE}" ]; then
        cat "${FAKE_DOCKER_STATE}"
        exit 0
      fi
      echo "cat: /opt/data/gateway_state.json: No such file or directory" >&2
      exit 1
      ;;
    *) exit 0 ;;
  esac
fi
exit 0
"""


@pytest.fixture()
def fake_docker(tmp_path: Path) -> tuple[Path, Path]:
    """Put a recording ``docker`` stub on PATH."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(FAKE_DOCKER, encoding="utf-8")
    docker.chmod(docker.stat().st_mode | stat.S_IXUSR)
    calls = tmp_path / "calls.log"
    calls.write_text("", encoding="utf-8")
    return bin_dir, calls


def _run_node(
    args: list[str],
    fake_docker: tuple[Path, Path],
    mode: str,
    timeout: float = 30,
    state: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    bin_dir, calls = fake_docker
    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
    env["FAKE_DOCKER_CALLS"] = str(calls)
    env["FAKE_DOCKER_MODE"] = mode
    if state is not None:
        env["FAKE_DOCKER_STATE"] = str(state)
    return subprocess.run(
        ["node", str(SCRIPT), *args],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )


def test_wait_connection_succeeds_when_logs_show_the_websocket(
    fake_docker: tuple[Path, Path],
) -> None:
    completed = _run_node(
        [
            "--wait-connection",
            "hermes-bind-test",
            "--timeout-ms",
            "2000",
            "--interval-ms",
            "50",
        ],
        fake_docker,
        "connected",
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["ok"] is True
    _, calls = fake_docker
    assert "logs --tail 200 hermes-bind-test" in calls.read_text(encoding="utf-8")


def test_wait_connection_reports_timeout_with_exit_code_three(
    fake_docker: tuple[Path, Path],
) -> None:
    completed = _run_node(
        [
            "--wait-connection",
            "hermes-bind-test",
            "--timeout-ms",
            "300",
            "--interval-ms",
            "50",
        ],
        fake_docker,
        "silent",
    )
    assert completed.returncode == 3, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["ok"] is False
    assert payload["reason"]


def test_wait_connection_reports_a_docker_log_failure(
    fake_docker: tuple[Path, Path],
) -> None:
    completed = _run_node(
        [
            "--wait-connection",
            "hermes-bind-test",
            "--timeout-ms",
            "200",
            "--interval-ms",
            "50",
        ],
        fake_docker,
        "crash",
    )
    assert completed.returncode == 3, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["ok"] is False
    assert "docker logs failed" in payload["reason"]


def test_serve_check_refuses_an_occupied_port(tmp_path: Path) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
        holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        port = holder.getsockname()[1]
        completed = subprocess.run(
            [
                "node",
                str(SCRIPT),
                "--serve-check",
                "https://example.invalid/verify?code=abc",
                "--port",
                str(port),
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    assert completed.returncode == 1, completed.stderr
    assert str(port) in completed.stderr
    assert "lsof" in completed.stderr
    assert "client_secret" not in completed.stdout + completed.stderr


def test_mark_profile_failed_stops_only_that_profile(tmp_path: Path) -> None:
    """A failed creation records its reason and stops folding, siblings untouched."""
    pool = tmp_path / "pool"
    profile = pool / "profiles" / "aabbccdd"
    sibling = pool / "profiles" / "11223344"
    for entry in (profile, sibling):
        entry.mkdir(parents=True)
        (entry / "gateway_state.json").write_text(
            json.dumps({"desired_state": "running", "gateway_state": "running"}),
            encoding="utf-8",
        )

    completed = subprocess.run(
        [
            sys.executable,
            "scripts/bind_agent.py",
            "--mark-profile-failed",
            "--root",
            str(pool),
            "--profile-id",
            "aabbccdd",
            "--reason",
            "no websocket",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    updated = json.loads((profile / "gateway_state.json").read_text(encoding="utf-8"))
    assert updated["desired_state"] == "stopped"
    assert updated["status"] == "failed"
    assert updated["failure_reason"] == "no websocket"
    assert not (profile / "gateway_state.json.tmp").exists()
    # 同池其他助手不受影响
    untouched = json.loads((sibling / "gateway_state.json").read_text(encoding="utf-8"))
    assert untouched == {"desired_state": "running", "gateway_state": "running"}


def test_mark_profile_failed_reports_a_missing_profile_without_a_traceback(
    tmp_path: Path,
) -> None:
    completed = subprocess.run(
        [
            sys.executable,
            "scripts/bind_agent.py",
            "--mark-profile-failed",
            "--root",
            str(tmp_path / "pool"),
            "--profile-id",
            "deadbeef",
            "--reason",
            "gone",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 1
    assert "assistant profile is missing" in completed.stderr
    assert "Traceback" not in completed.stderr

    assert "Traceback" not in completed.stderr

# ── 池的就绪判定：served_profiles（根 gateway_state.json）+ wss 日志 ──

POOL_READY = [
    "--pool-ready",
    "hermes-pool-owner1",
    "--profile-id",
    "aabbccdd",
    "--timeout-ms",
    "1500",
    "--interval-ms",
    "50",
]


def test_pool_ready_requires_a_profile_id(
    fake_docker: tuple[Path, Path],
) -> None:
    completed = _run_node(["--pool-ready", "hermes-pool-owner1"], fake_docker, "silent")
    assert completed.returncode == 1
    assert "--profile-id" in completed.stderr


def test_pool_ready_passes_when_served_and_connected(
    fake_docker: tuple[Path, Path], tmp_path: Path
) -> None:
    state = tmp_path / "gateway_state.json"
    state.write_text(
        json.dumps(
            {
                "served_profiles": ["default", "11223344", "aabbccdd"],
                "platforms": {
                    "11223344:feishu": {"state": "retrying"},
                    "aabbccdd:feishu": {"state": "connected"},
                },
            }
        ),
        encoding="utf-8",
    )
    completed = _run_node(POOL_READY, fake_docker, "connected", state=state)
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == {
        "ok": True,
        "served": True,
        "platform": "connected",
        "reason": "",
    }


def test_pool_ready_waits_for_the_feishu_link_not_just_the_serve(
    fake_docker: tuple[Path, Path], tmp_path: Path
) -> None:
    """served 但飞书还在 retrying 时不算就绪（日志里有别人的 wss 也不行）。"""
    state = tmp_path / "gateway_state.json"
    state.write_text(
        json.dumps(
            {
                "served_profiles": ["default", "aabbccdd"],
                "platforms": {"aabbccdd:feishu": {"state": "retrying"}},
            }
        ),
        encoding="utf-8",
    )
    completed = _run_node(POOL_READY, fake_docker, "connected", state=state)
    assert completed.returncode == 3
    payload = json.loads(completed.stdout)
    assert payload["served"] is True
    assert payload["platform"] == "retrying"
    assert "retrying" in payload["reason"]


def test_pool_ready_times_out_when_the_profile_is_not_served(
    fake_docker: tuple[Path, Path], tmp_path: Path
) -> None:
    state = tmp_path / "gateway_state.json"
    state.write_text(json.dumps({"served_profiles": ["11223344"]}), encoding="utf-8")
    completed = _run_node(POOL_READY, fake_docker, "connected", state=state)
    assert completed.returncode == 3
    payload = json.loads(completed.stdout)
    assert payload["ok"] is False
    assert payload["served"] is False


def test_pool_ready_reports_an_unreadable_state_file(
    fake_docker: tuple[Path, Path],
) -> None:
    completed = _run_node(POOL_READY, fake_docker, "connected")
    assert completed.returncode == 3
    assert json.loads(completed.stdout)["reason"] == "gateway_state.json unreadable"
