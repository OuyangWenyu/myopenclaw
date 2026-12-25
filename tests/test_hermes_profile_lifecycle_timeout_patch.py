"""Guard for ``docker/hermes/patch-profile-lifecycle-timeout.py`` (issue #120).

``_profile_lifecycle_verb`` waited only 5 seconds for ``serve-profile`` and
returned ``{"pending": true}`` while MCP discovery kept running.  A profile with
5 MCP servers / 93 tools needed ~5.2 s just for discovery, so every model switch
was rolled back as ``gateway_reload_serve_not_confirmed``.  The build-time
patch raises the gateway wait to 30 s and both control-socket client timeouts
to 35 s; ``set_assistant_model.reload_profile``'s docker-exec budget is 75 s.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "docker" / "hermes" / "patch-profile-lifecycle-timeout.py"
DOCKERFILE = REPO_ROOT / "docker" / "hermes" / "Dockerfile"
MODEL_SWITCH = REPO_ROOT / "scripts" / "set_assistant_model.py"


def _mod():
    spec = importlib.util.spec_from_file_location("patch_profile_lifecycle_timeout", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(path: Path, root: Path) -> int:
    mod = _mod()
    return mod.main(["--root", str(root)])


def test_server_anchor_targets_only_the_lifecycle_wait():
    mod = _mod()
    upstream = (
        "class X:\n"
        "    def handler(self):\n"
        "        try:\n"
        + mod.SERVER_OLD
        + "        except TimeoutError:\n"
        "            return {\"pending\": True}\n"
    )
    assert upstream.count(mod.SERVER_OLD) == 1
    new_text, status = mod.apply_text(upstream, mod.REPLACEMENTS[mod.SERVER_FILE])
    assert status == "written"
    assert "return future.result(timeout=30.0)" in new_text
    assert "timeout=5.0" not in new_text
    compile(new_text, "run_profile_reconcile.py", "exec")


def test_client_anchors_update_both_requests():
    mod = _mod()
    upstream = (
        "def request_unserve_profile(home: Path, name: str):\n"
        '    return query_gateway_control(home, "unserve-profile", params={"name": name}, timeout=8.0)\n'
        "\n\n"
        "def request_serve_profile_hot(home: Path, name: str):\n"
        '    return query_gateway_control(home, "serve-profile", params={"name": name}, timeout=8.0)\n'
        "\n\n"
        "def migrate_gateway_profile_identity(home: Path, old_name: str, new_name: str):\n"
        "    ...\n"
    )
    assert upstream.count(mod.CLIENT_UNSERVE_OLD) == 1
    assert upstream.count(mod.CLIENT_SERVE_OLD) == 1
    new_text, status = mod.apply_text(upstream, mod.REPLACEMENTS[mod.CLIENT_FILE])
    assert status == "written"
    assert new_text.count("timeout=35.0") == 2
    assert 'unserve-profile", params={"name": name}, timeout=35.0' in new_text
    assert 'serve-profile", params={"name": name}, timeout=35.0' in new_text
    compile(new_text, "control_socket.py", "exec")


def test_apply_is_idempotent():
    mod = _mod()
    upstream = mod.SERVER_OLD
    once, status1 = mod.apply_text(upstream, mod.REPLACEMENTS[mod.SERVER_FILE])
    twice, status2 = mod.apply_text(once, mod.REPLACEMENTS[mod.SERVER_FILE])
    assert status1 == "written" and status2 == "already"
    assert once == twice


def test_missing_anchor_is_loud():
    mod = _mod()
    with pytest.raises(mod.PatchAnchorError, match="anchor count=0"):
        mod.apply_text("return future.result(timeout=10.0)\n", mod.REPLACEMENTS[mod.SERVER_FILE])


def test_ambiguous_anchor_is_loud():
    mod = _mod()
    with pytest.raises(mod.PatchAnchorError, match="anchor count=2"):
        mod.apply_text(mod.SERVER_OLD * 2, mod.REPLACEMENTS[mod.SERVER_FILE])


def test_cli_writes_files_and_is_idempotent(tmp_path):
    mod = _mod()
    (tmp_path / "gateway").mkdir()
    server_text = (
        "class X:\n    def handler(self):\n        try:\n"
        + mod.SERVER_OLD
        + "        except TimeoutError:\n            pass\n"
    )
    (tmp_path / mod.SERVER_FILE).write_text(server_text, encoding="utf-8")
    (tmp_path / mod.CLIENT_FILE).write_text(
        "def f():\n"
        + mod.CLIENT_UNSERVE_OLD
        + "\n\ndef g():\n"
        + mod.CLIENT_SERVE_OLD,
        encoding="utf-8",
    )
    assert _run(tmp_path, tmp_path) == 0
    assert "timeout=30.0" in (tmp_path / mod.SERVER_FILE).read_text(encoding="utf-8")
    client = (tmp_path / mod.CLIENT_FILE).read_text(encoding="utf-8")
    assert client.count("timeout=35.0") == 2
    assert _run(tmp_path, tmp_path) == 0


def test_cli_exits_nonzero_on_anchor_mismatch(tmp_path):
    mod = _mod()
    (tmp_path / "gateway").mkdir()
    (tmp_path / mod.SERVER_FILE).write_text("different upstream\n", encoding="utf-8")
    (tmp_path / mod.CLIENT_FILE).write_text("different upstream\n", encoding="utf-8")
    assert _run(tmp_path, tmp_path) == 1


def test_cli_exits_two_on_missing_file(tmp_path):
    assert _run(tmp_path, tmp_path) == 2


def test_dockerfile_copies_and_runs_the_patch_at_build_time():
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "COPY patch-profile-lifecycle-timeout.py /tmp/" in text
    assert re.search(
        r"RUN /opt/hermes/\.venv/bin/python3 /tmp/patch-profile-lifecycle-timeout\.py && \\\n",
        text,
    )


def test_docker_exec_budget_outlasts_the_new_gateway_wait():
    text = MODEL_SWITCH.read_text(encoding="utf-8")
    assert "RELOAD_SCRIPT, assistant_id, timeout=75)" in text
