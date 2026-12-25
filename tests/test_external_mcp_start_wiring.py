"""``scripts/start.sh`` 末尾的外部 MCP 自动 apply 接线守卫。

验证四件事：
1. 无误：空信任层（无 ``pairs/*.json``）时整段跳过 —— 零调用、零输出；
2. 位置：位于 ``docker compose up`` 之后、``setup-uptime-kuma.sh`` 之前；
3. 通用：只调用 ``external_mcp.py apply``，不写死任何服务名 / ``--service``；
4. 不阻塞：``apply`` 失败或 ``hermes`` 未就绪只打印告警，主栈继续启动。

Run: uv run --with pytest pytest tests/test_external_mcp_start_wiring.py -q
"""

from __future__ import annotations

import os
import shlex
import stat
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
START_SH_PATH = REPO_ROOT / "scripts" / "start.sh"
START_SH = START_SH_PATH.read_text(encoding="utf-8")

BLOCK_START = "# ── 外部 MCP 热附着"
BLOCK_END = "# ── 幂等初始化 Uptime Kuma 监控项"
APPLY_INVOCATION = 'python3 "${REPO_ROOT}/scripts/external_mcp.py" apply'


def _block() -> str:
    start = START_SH.index(BLOCK_START)
    end = START_SH.index(BLOCK_END)
    assert start < end
    return START_SH[start:end]


class TestStartWiringStatic:
    def test_invokes_apply_generically(self):
        block = _block()
        assert APPLY_INVOCATION in block
        assert "--service" not in block, "start.sh 不应写死某个服务"
        # 真实调用只有一处；另一处 external_mcp.py 是「hermes 未就绪」提示里的手工命令
        assert block.count(APPLY_INVOCATION) == 1
        assert "external_mcp.py apply" in block

    def test_guarded_by_private_store_pairs(self):
        block = _block()
        assert "compgen -G \"${_external_mcp_store}/pairs/*.json\"" in block
        assert (
            '${MYOPENCLAW_EXTERNAL_MCP_STORE:-${XDG_CONFIG_HOME:-${HOME}/.config}'
            "/myopenclaw/external-mcp}" in block
        )

    def test_runs_after_compose_up_and_before_uptime_kuma(self):
        block_at = START_SH.index(BLOCK_START)
        last_compose_up = START_SH.rindex("docker compose up -d")
        uptime_kuma = START_SH.index("setup-uptime-kuma.sh")
        assert last_compose_up < block_at < uptime_kuma

    def test_failure_branch_warns_without_exiting(self):
        block = _block()
        assert "elif python3" in block
        assert "MATCH_*/LOCAL_*" in block
        assert not any(
            line.strip().startswith("exit") for line in block.splitlines()
        ), "apply 失败不得退出主脚本"

    def test_recreated_hermes_uses_no_reload_switch(self):
        block = _block()
        assert "--no-reload" in block
        assert "_hermes_started_before" in block
        assert 'apply ${_external_mcp_extra}' in block

    def test_shell_syntax_is_valid(self):
        result = subprocess.run(
            ["bash", "-n", str(START_SH_PATH)], capture_output=True, text=True
        )
        assert result.returncode == 0, result.stderr


def _write_exec(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _run_block(
    tmp_path: Path,
    *,
    pairs: bool,
    docker_up: bool = True,
    apply_rc: int = 0,
    recreated: bool = True,
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    store = tmp_path / "store"
    store.mkdir(parents=True, exist_ok=True)
    if pairs:
        (store / "pairs").mkdir(exist_ok=True)
        (store / "pairs" / "example-service.json").write_text("{}", encoding="utf-8")

    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    apply_script = repo / "scripts" / "external_mcp.py"
    _write_exec(
        apply_script,
        "#!/usr/bin/env python3\n"
        "import os, pathlib, sys\n"
        "pathlib.Path(os.environ['CALL_LOG']).open('a').write('python3 ' + ' '.join(sys.argv[1:]) + '\\n')\n"
        f"print('apply-run rc={apply_rc}')\n"
        f"sys.exit({apply_rc})\n",
    )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_exec(
        bin_dir / "docker",
        "#!/usr/bin/env bash\n"
        'echo "docker $*" >> "${CALL_LOG}"\n'
        'if [[ "$1" == "inspect" && "$2" == "hermes" ]]; then echo "${INSPECT_TS}"; exit 0; fi\n'
        + ("echo 'hermes Up 1 minute'\n" if docker_up else "echo 'NAME STATUS'\n"),
    )
    _write_exec(bin_dir / "sleep", "#!/usr/bin/env bash\nexit 0\n")

    call_log = tmp_path / "calls.log"
    script = (
        "set -euo pipefail\n"
        f"REPO_ROOT={shlex.quote(str(repo))}\n"
        f"_hermes_started_before={shlex.quote('BEFORE_TS' if recreated else 'SAME_TS')}\n"
        + _block()
        + "\necho AFTER_BLOCK\n"
    )
    script_path = tmp_path / "block.sh"
    script_path.write_text(script, encoding="utf-8")
    env = dict(os.environ)
    env.update(
        {
            "HOME": str(tmp_path),
            "MYOPENCLAW_EXTERNAL_MCP_STORE": str(store),
            "CALL_LOG": str(call_log),
            "INSPECT_TS": "AFTER_TS" if recreated else "SAME_TS",
            "PATH": f"{bin_dir}{os.pathsep}{env.get('PATH', '')}",
        }
    )
    env.pop("XDG_CONFIG_HOME", None)
    result = subprocess.run(
        ["bash", str(script_path)], capture_output=True, text=True, env=env
    )
    return result, call_log, apply_script


class TestStartWiringBehavior:
    def test_empty_store_is_a_total_noop(self, tmp_path):
        result, call_log, _ = _run_block(tmp_path, pairs=False)
        assert result.returncode == 0
        assert result.stdout == "AFTER_BLOCK\n"
        assert not call_log.exists(), "空信任层不得调用 docker/python"

    def test_success_path_runs_apply_and_reports_completion(self, tmp_path):
        result, call_log, _ = _run_block(tmp_path, pairs=True, apply_rc=0)
        assert result.returncode == 0
        assert "外部 MCP 热附着完成" in result.stdout
        assert "AFTER_BLOCK" in result.stdout
        calls = call_log.read_text(encoding="utf-8").splitlines()
        assert any(line.startswith("docker compose ps hermes") for line in calls)
        assert any(line.startswith("python3 ") for line in calls)

    def test_recreated_hermes_passes_no_reload(self, tmp_path):
        result, call_log, _ = _run_block(tmp_path, pairs=True, recreated=True)
        assert result.returncode == 0
        calls = call_log.read_text(encoding="utf-8").splitlines()
        python_calls = [line for line in calls if line.startswith("python3 ")]
        assert len(python_calls) == 1
        assert "--no-reload" in python_calls[0]

    def test_running_hermes_does_not_pass_no_reload(self, tmp_path):
        result, call_log, _ = _run_block(tmp_path, pairs=True, recreated=False)
        assert result.returncode == 0
        calls = call_log.read_text(encoding="utf-8").splitlines()
        python_calls = [line for line in calls if line.startswith("python3 ")]
        assert len(python_calls) == 1
        assert "--no-reload" not in python_calls[0]

    def test_apply_failure_warns_but_does_not_block_startup(self, tmp_path):
        result, call_log, _ = _run_block(tmp_path, pairs=True, apply_rc=1)
        assert result.returncode == 0
        assert "外部 MCP 校验失败" in result.stdout
        assert "AFTER_BLOCK" in result.stdout
        calls = call_log.read_text(encoding="utf-8").splitlines()
        assert any(line.startswith("python3 ") for line in calls)

    def test_hermes_not_ready_warns_and_skips_apply(self, tmp_path):
        result, call_log, _ = _run_block(
            tmp_path, pairs=True, docker_up=False, apply_rc=0
        )
        assert result.returncode == 0
        assert "hermes 未就绪" in result.stdout
        assert "AFTER_BLOCK" in result.stdout
        calls = call_log.read_text(encoding="utf-8").splitlines()
        assert not any(line.startswith("python3 ") for line in calls)
