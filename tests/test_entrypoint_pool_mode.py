"""entrypoint-wrapper 的**池模式**（一容器多助手）行为测试。

池容器由一个根网关 multiplex 服务 ``profiles/`` 下全部助手，所以 wrapper 里
两段「单 profile」逻辑必须让路：

1. ``desired_state`` 段：非池模式下会**删掉**其他 profile 的
   ``gateway_state.json``（缺文件 → 不自动启动）。池里这么做等于重启后只剩
   一个助手上线，所以池模式要反过来——给每个带 ``SOUL.md`` 标记的 profile
   补齐 ``desired_state=running``。
2. 网关隔离清扫段：非池模式只留 ``HERMES_PROFILE`` 的槽位，其余 kill+disable；
   池里那正是要服务的兄弟 profile，整段跳过。

两个块都按注释锚点从 wrapper 里**抽取**后用真实 bash 跑（锚点缺失则失败，
不静默通过）。``python3`` 需在 PATH 上（desired_state 段用它写 JSON）。

Run: uv run --with pytest pytest tests/test_entrypoint_pool_mode.py -v
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
WRAPPER = REPO_ROOT / "docker" / "hermes" / "entrypoint-wrapper.sh"

STATE_START = "# ── Ensure profile auto-starts after container restart"
STATE_END = "# ── Profile-scoped gateway isolation"
SWEEP_START = "# ── Profile-scoped gateway isolation"
SWEEP_END = "# Hand off to s6-overlay init"


def _extract(start_anchor: str, end_anchor: str) -> str:
    text = WRAPPER.read_text(encoding="utf-8")
    start = text.index(start_anchor)  # ValueError if the anchor is renamed
    end = text.index(end_anchor)
    assert start < end
    return text[start:end]


def _home(tmp_path: Path, profiles: dict[str, str]) -> Path:
    """Build a pool home; each value is the profile's gateway_state.json text."""
    home = tmp_path / "home"
    (home / "profiles").mkdir(parents=True)
    for name, state in profiles.items():
        profile = home / "profiles" / name
        profile.mkdir()
        (profile / "SOUL.md").write_text("# SOUL\n", encoding="utf-8")
        if state is not None:
            (profile / "gateway_state.json").write_text(state, encoding="utf-8")
    return home


def _run_state_block(home: Path, *, pool: bool, profile: str = "default") -> subprocess.CompletedProcess[str]:
    prelude = (
        "set -euo pipefail\n"
        f"HERMES_HOME={str(home)!r}\n"
        f"HERMES_PROFILE={profile!r}\n"
        f"PROFILE=${{HERMES_PROFILE:-default}}\n"
        f"HERMES_POOL={'1' if pool else '0'}\n"
    )
    script = prelude + _extract(STATE_START, STATE_END)
    return subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, check=False,
        env={**os.environ, "PATH": os.environ.get("PATH", "/usr/bin:/bin")},
    )


def _run_sweep_block(tmp_path: Path, *, pool: bool) -> tuple[subprocess.CompletedProcess[str], str]:
    """Run the isolation sweep with a fake s6-svc that records every call."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.log"
    (bin_dir / "s6-svc").write_text(
        '#!/usr/bin/env bash\necho "$1 $(basename "$2")" >> "$S6_FAKE_LOG"\n',
        encoding="utf-8",
    )
    (bin_dir / "s6-svstat").write_text(
        '#!/usr/bin/env bash\necho "down (exited 0)"\n', encoding="utf-8",
    )
    for name in ("s6-svc", "s6-svstat"):
        (bin_dir / name).chmod(0o755)
    svc_root = tmp_path / "service"
    for name in ("gateway-default", "gateway-aabbccdd"):
        (svc_root / name).mkdir(parents=True)

    prelude = (
        "set -euo pipefail\n"
        f"S6_SVC={str(bin_dir / 's6-svc')!r}\n"
        f"GW_SVC_ROOT={str(svc_root)!r}\n"
        "GW_SWEEP_PASSES=1\nGW_SWEEP_INTERVAL=0\nGW_SWEEP_WAIT=0\n"
        f"HERMES_PROFILE='default'\n"
        f"HERMES_POOL={'1' if pool else '0'}\n"
    )
    script = prelude + _extract(SWEEP_START, SWEEP_END)
    completed = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "S6_FAKE_LOG": str(log)},
    )
    calls = log.read_text(encoding="utf-8") if log.exists() else ""
    return completed, calls


def test_pool_mode_keeps_every_profile_autostartable(tmp_path: Path) -> None:
    """A pool must not lose siblings' desired_state at boot."""
    home = _home(
        tmp_path,
        {
            "aabbccdd": json.dumps({"desired_state": "running", "gateway_state": "running"}),
            "11223344": None,  # 缺状态文件：池模式要补齐
        },
    )
    completed = _run_state_block(home, pool=True)
    assert completed.returncode == 0, completed.stderr

    for name in ("aabbccdd", "11223344"):
        state = json.loads(
            (home / "profiles" / name / "gateway_state.json").read_text(encoding="utf-8")
        )
        assert state["desired_state"] == "running", name
    assert "池模式" in completed.stdout


def test_non_pool_mode_still_drops_sibling_state(tmp_path: Path) -> None:
    """The single-profile behaviour is unchanged outside a pool."""
    home = _home(
        tmp_path,
        {
            "aabbccdd": json.dumps({"desired_state": "running"}),
            "11223344": json.dumps({"desired_state": "running"}),
        },
    )
    completed = _run_state_block(home, pool=False, profile="aabbccdd")
    assert completed.returncode == 0, completed.stderr
    assert (home / "profiles" / "aabbccdd" / "gateway_state.json").is_file()
    assert not (home / "profiles" / "11223344" / "gateway_state.json").exists()


def test_pool_mode_skips_the_gateway_sweep(tmp_path: Path) -> None:
    """No slot may be killed: every profile in the pool is served by the root."""
    completed, calls = _run_sweep_block(tmp_path, pool=True)
    assert completed.returncode == 0, completed.stderr
    assert "池模式" in completed.stdout
    assert calls == "", f"pool mode must not touch s6 slots, got: {calls}"


def test_non_pool_mode_still_sweeps(tmp_path: Path) -> None:
    """Outside a pool the sweep still kills other profiles' slots."""
    completed, calls = _run_sweep_block(tmp_path, pool=False)
    assert completed.returncode == 0, completed.stderr
    assert "gateway-aabbccdd" in calls
