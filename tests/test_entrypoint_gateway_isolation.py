"""entrypoint-wrapper 的「profile 网关隔离」清扫块 —— 行为测试。

事故背景（2026-10-11/12）：单遍清扫 + 只等首个服务出现，在开机风暴下会扫到
不完整的服务集 → 漏杀外部 profile 的 gateway（游荡进程）；而漏掉的游荡会
把共享 gateway_state.json 写回 `desired_state=running` 自我复活（hydra）——
daoyuan/finance/coder 三容器各留一个 `gateway-default` 游荡冒充爱玛士，
邮箱=桩 → 用户 DM「时好时坏」。

加固后的清扫：等 4 个服务出现（有界）→ 多轮（每轮重扫目录、压制复活的、
重删外部 profile 的 state 文件）→ 终检 + 失败大声告警。
可覆写变量（本测试用）：S6_SVC / GW_SVC_ROOT / GW_SWEEP_PASSES /
GW_SWEEP_INTERVAL / GW_SWEEP_WAIT。

本测试从 wrapper 按注释锚点**抽取该块**，在临时 `GW_SVC_ROOT` 上以假
s6-svc/s6-svstat 跑真实 bash（`<svc_dir>/state.up` 文件模拟"服务在跑"）。
锚点缺失时测试报错而非静默通过。

Run: uv run --with pytest pytest tests/test_entrypoint_gateway_isolation.py -v
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
WRAPPER = REPO_ROOT / "docker" / "hermes" / "entrypoint-wrapper.sh"

# ── GH symlink block anchors ─────────────────────────────────────────────────
# Start: the named comment that opens the gh config symlink section.
GH_SYMLINK_START = "# ── gh config symlink — 仅显式授权的 profile 终端 home ──────────"
# End: beginning of the hosts.yml sync section (exclusive).
GH_HOSTS_SYNC_START = "# ── gh hosts.yml 自动同步"

START_ANCHOR = "# ── Profile-scoped gateway isolation"
END_ANCHOR = "# Hand off to s6-overlay init"

ALL_SVCS = ["gateway-default", "gateway-coder", "gateway-daoyuan", "gateway-finance"]


def _extract_block() -> str:
    text = WRAPPER.read_text()
    start = text.index(START_ANCHOR)  # ValueError if anchor renamed → loud failure
    end = text.index(END_ANCHOR)
    assert start < end
    return text[start:end]


def _write_fakes(bin_dir: Path) -> None:
    """假 s6-svc / s6-svstat；`<svc_dir>/state.up` 存在 = 服务在跑。"""
    svc = bin_dir / "s6-svc"
    svc.write_text("""#!/usr/bin/env bash
flag="$1"; dir="$2"
echo "s6-svc $flag $(basename "$dir")" >> "${S6_FAKE_LOG}"
case "$flag" in
  -k)
    # 重启本容器 gateway：保持 up。S6_FAKE_OWN_CRASHLOOP 指定时模拟真机 2026-11-12
    # 的现场：本 profile 起一次就退（app_id 被游荡抢占 → exit 78），kill 也救不回来。
    rm -f "$dir/state.up"
    if [ "$(basename "$dir")" != "${S6_FAKE_OWN_CRASHLOOP:-__none__}" ]; then
      touch "$dir/state.up"
    fi
    ;;
  -dk)
    n=0; [ -f "$dir/killcount" ] && n=$(cat "$dir/killcount"); n=$((n+1)); echo "$n" > "$dir/killcount"
    rm -f "$dir/state.up"
    # 模拟「复活」（hydra）：指定目录第一次被压制后再站起来
    if [ "$(basename "$dir")" = "${S6_FAKE_REVIVE:-__none__}" ] && [ "$n" -eq 1 ]; then
      touch "$dir/state.up"
    fi
    # 模拟「杀不死」：指定目录压制无效，状态保持 up
    if [ "$(basename "$dir")" = "${S6_FAKE_UNKILLABLE:-__none__}" ]; then
      touch "$dir/state.up"
    fi
    ;;
esac
exit 0
""")
    svc.chmod(svc.stat().st_mode | stat.S_IXUSR)
    svstat = bin_dir / "s6-svstat"
    svstat.write_text("""#!/usr/bin/env bash
dir="$1"
if [ -f "$dir/state.up" ]; then echo "up (pid 4242) 3 seconds"; else echo "down (exitcode 0) 3 seconds"; fi
""")
    svstat.chmod(svstat.stat().st_mode | stat.S_IXUSR)


def _run_block(
    tmp_path: Path,
    profile: str,
    revive: str | None = None,
    unkillable: str | None = None,
    pre_create_dirs: bool = True,
    wait: int = 0,
    own_down: bool = False,
) -> tuple[subprocess.CompletedProcess[str], Path, Path, Path]:
    svc_root = tmp_path / "service"
    if pre_create_dirs:
        for name in ALL_SVCS:
            d = svc_root / name
            d.mkdir(parents=True)
            (d / "state.up").touch()  # 启动窗口：全部先站着
        if own_down:
            # 模拟 2026-11-12 的真机现场：本 profile 的 gateway 被游荡抢了 app_id，
            # 启动即 exit 78，服务不在岗。
            (svc_root / f"gateway-{profile}" / "state.up").unlink()

    hermes_home = tmp_path / "hermes_home"
    (hermes_home / "profiles" / "coder").mkdir(parents=True)
    (hermes_home / "profiles" / "coder" / "gateway_state.json").write_text(
        '{"desired_state":"running"}'
    )
    (hermes_home / "gateway_state.json").write_text('{"desired_state":"running"}')

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_fakes(bin_dir)
    call_log = tmp_path / "svc-calls.log"

    script = "\n".join(
        [
            "set -euo pipefail",
            f"export HERMES_HOME={str(hermes_home)!r}",
            f"export HERMES_PROFILE={profile!r}",
            f"export GW_SVC_ROOT={str(svc_root)!r}",
            f"export S6_SVC={str(bin_dir / 's6-svc')!r}",
            f"export S6_FAKE_LOG={str(call_log)!r}",
            "export GW_SWEEP_PASSES=3",
            "export GW_SWEEP_INTERVAL=0",
            f"export GW_SWEEP_WAIT={wait}",
            _extract_block(),
            "wait",
        ]
    )
    env = os.environ.copy()
    if own_down:
        env["S6_FAKE_OWN_CRASHLOOP"] = f"gateway-{profile}"
    if revive:
        env["S6_FAKE_REVIVE"] = revive
    if unkillable:
        env["S6_FAKE_UNKILLABLE"] = unkillable
    result = subprocess.run(
        ["bash", "-c", script],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=90,
    )
    return result, call_log, svc_root, hermes_home


class TestRestrictedProfileSweep:
    """受限容器（daoyuan）：外部全灭、自家只重启一次、state 文件被清。"""

    def test_extras_suppressed_every_pass_and_own_restarted_once(self, tmp_path: Path):
        r, log, _, home = _run_block(tmp_path, "daoyuan")
        assert r.returncode == 0, r.stderr
        calls = log.read_text()
        assert (
            calls.count("s6-svc -k gateway-daoyuan") == 1
        ), "本容器 gateway 应只重启一次（多轮清扫不重复打断它）"
        for extra in ("gateway-default", "gateway-coder", "gateway-finance"):
            assert calls.count(f"s6-svc -dk {extra}") >= 3, f"{extra} 未被逐轮压制"
        assert "s6-svc -dk gateway-daoyuan" not in calls
        assert "✅ gateway 隔离完成" in r.stdout
        # state 文件**不得**被清扫删除：共享卷上的这些文件属于**其他容器**的
        # 活 gateway（2026-10-12 实测：四容器同时启动时互相删对方 state =
        # 跨容器友军火力；开启清理仅保留 wrapper 既有的一次性启动块）。
        assert (
            home / "profiles" / "coder" / "gateway_state.json"
        ).exists(), (
            "清扫删了其他 profile 的 state 文件——共享卷上是别人家活 gateway 的文件"
        )
        assert (
            home / "gateway_state.json"
        ).exists(), "清扫删了根 state 文件（属默认容器）"

    def test_revived_stray_is_suppressed_again(self, tmp_path: Path):
        """hydra 场景：第一轮压制后游荡站起来 → 后续轮次必须再次压制并显式记录。"""
        r, log, _, _ = _run_block(tmp_path, "daoyuan", revive="gateway-default")
        assert r.returncode == 0, r.stderr
        calls = log.read_text()
        assert calls.count("s6-svc -dk gateway-default") >= 2
        assert "♻️" in r.stdout, "复活的游荡被再次压制时应显式记录"
        assert "✅ gateway 隔离完成" in r.stdout

    def test_unkillable_stray_triggers_loud_warning(self, tmp_path: Path):
        """终检失败路径：杀不死的游荡必须大声告警，不得静默。"""
        r, _, _, _ = _run_block(tmp_path, "daoyuan", unkillable="gateway-default")
        assert "❌" in r.stdout, "终检失败时必须输出 ❌ 告警"
        assert "gateway-default" in r.stdout
        assert "✅ gateway 隔离完成" not in r.stdout


class TestDefaultProfileSweep:
    """默认容器（HERMES_PROFILE 为空 → default）：自家保住，其余全灭。"""

    def test_default_keeps_its_gateway_and_kills_others(self, tmp_path: Path):
        r, log, _, home = _run_block(tmp_path, "")
        assert r.returncode == 0, r.stderr
        calls = log.read_text()
        assert calls.count("s6-svc -k gateway-default") == 1
        assert "s6-svc -dk gateway-default" not in calls
        for extra in ("gateway-coder", "gateway-daoyuan", "gateway-finance"):
            assert calls.count(f"s6-svc -dk {extra}") >= 3
        assert "✅ gateway 隔离完成" in r.stdout
        # default 容器：根 state 文件属于自己；外部 profile 的文件属其他容器 —— 都不删
        assert (home / "gateway_state.json").exists()
        assert (home / "profiles" / "coder" / "gateway_state.json").exists()


class TestSweepAgainstRealBootTiming:
    """回归 2026-10-12 真机事故：服务目录**还没出现**时清扫必须存活。

    wrapper 在容器启动早期就跑，而 hermes 的服务目录是随后才被创建的 ——
    `found="$(ls ... | wc -l | tr -d ' ')"` 在 pipefail 下，ls 失败（无匹配）
    会让整个后台子壳**静默退出**：清扫一行没干，四容器全留 default 游荡。
    合成 fixture 一开始就把目录建好，所以此前四个用例全绿也漏掉了它。
    """

    def test_survives_when_no_service_dirs_yet(self, tmp_path: Path):
        r, _, _, _ = _run_block(tmp_path, "daoyuan", pre_create_dirs=False, wait=5)
        assert r.returncode == 0, (
            "wait 循环在服务目录尚未出现时把清扫子壳打死了（pipefail + ls 失败）: "
            + r.stderr
        )
        # 2026-11-12 修：等不到服务树时**不许**再假报"✅ 隔离完成" —— 那正是真机上
        # 四容器各留两个游荡、爱码士/道元 exit 78 的那次。改为大声告警。
        assert "✅ gateway 隔离完成" not in r.stdout, "服务树没出现却仍然报「隔离完成」"
        assert "隔离可能扫漏" in r.stdout, "服务树缺失没有告警"

    def test_own_gateway_down_is_brought_up_after_sweep(self, tmp_path: Path):
        """本 profile 被游荡抢了 app_id → exit 78；清完外部要把它拉起来一次。"""
        r, call_log, _, _ = _run_block(tmp_path, "daoyuan", own_down=True)
        assert r.returncode == 0, r.stderr
        log = call_log.read_text()
        assert "s6-svc -u gateway-daoyuan" in log, "没有尝试拉起本 profile 的 gateway"
        assert "本 profile gateway 未在岗" in r.stdout
        # 拉起之后仍应只留自家的服务在跑
        assert "s6-svc -dk gateway-default" in log


class TestSlotRootAutoDetect:
    """回归 2026-11-16 实测：v0.23 起 s6 槽根在 /run/hermes-service。

    写死 /run/service 会让 found 恒为 0 —— 清扫空等 900s 后一行没干（主容器与
    扫码容器都踩到）。槽根必须在 GW_SVC_ROOT 未注入时自动探测，并保留旧镜像
    的 /run/service 回退（be3f7a7）。
    """

    def test_sweep_block_detects_v023_slot_root_with_fallback(self):
        block = _extract_block()
        assert (
            'GW_SVC_ROOT="${GW_SVC_ROOT:-}"' in block
        ), "GW_SVC_ROOT 默认写死路径会让 v0.23 的清扫永远扫不到槽"
        assert "/run/hermes-service/gateway-*" in block
        assert "GW_SVC_ROOT=/run/hermes-service" in block
        assert "GW_SVC_ROOT=/run/service" in block, "旧镜像布局的回退不能丢"


# ── GH symlink helpers ───────────────────────────────────────────────────────


def _extract_gh_symlink_block() -> str:
    """Extract the gh config symlink section (up to the hosts.yml sync block)."""
    text = WRAPPER.read_text(encoding="utf-8")
    start = text.index(GH_SYMLINK_START)
    end = text.index(GH_HOSTS_SYNC_START)
    assert start < end
    return text[start:end]


def _run_gh_symlink_block(
    tmp_path: Path,
    hermes_home: Path,
) -> subprocess.CompletedProcess[str]:
    """Extract the gh symlink block, substitute /opt/data paths with tmp paths,
    and run it in a subprocess so the test can inspect the resulting symlinks.

    Path substitutions applied:
      /opt/data   → hermes_home  (the per-test hermes data root)
      /root       → tmp_path/fake_root  (avoids touching the real /root dir)
      /opt/gh-config → tmp_path/gh_config_target  (symlink target)
    """
    block = _extract_gh_symlink_block()
    fake_root = tmp_path / "fake_root"
    (fake_root / ".config").mkdir(parents=True, exist_ok=True)
    gh_config_target = tmp_path / "opt_gh_config"
    gh_config_target.mkdir(exist_ok=True)

    patched = (
        block.replace("/opt/data", str(hermes_home))
        .replace("/root", str(fake_root))
        .replace("/opt/gh-config", str(gh_config_target))
    )
    script = "set -euo pipefail\n" + patched
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )


class TestGhDaoyuanSymlink:
    """daoyuan must receive a gh config symlink; finance and default must NOT.

    Phase 2 requires GH_ENABLED_PROFILE_HOMES to include
    'profiles/daoyuan/home' and the loop to create home/.config when only the
    profile directory (not the terminal home) already exists.

    Every test here that checks daoyuan is RED because:
      - 'profiles/daoyuan/home' is absent from GH_ENABLED_PROFILE_HOMES.
      - The loop skips profiles whose terminal home dir does not yet exist.
    """

    def test_daoyuan_in_gh_enabled_profile_homes_static(self) -> None:
        """Static: 'profiles/daoyuan/home' must appear in GH_ENABLED_PROFILE_HOMES.

        RED because: the assignment currently reads
            GH_ENABLED_PROFILE_HOMES="profiles/coder/home"
        and daoyuan is absent.
        """
        block = _extract_gh_symlink_block()
        for line in block.splitlines():
            stripped = line.strip()
            if stripped.startswith(
                "GH_ENABLED_PROFILE_HOMES="
            ) and not stripped.startswith("#"):
                assert "daoyuan" in stripped, (
                    f"'profiles/daoyuan/home' is missing from "
                    f"GH_ENABLED_PROFILE_HOMES assignment: {stripped!r}"
                )
                return
        # Fallback: check if the variable has a ${...-default} form covering daoyuan
        assert "daoyuan" in block, (
            "GH_ENABLED_PROFILE_HOMES assignment not found or daoyuan absent "
            "from the gh symlink block"
        )

    def test_daoyuan_home_config_created_and_gh_symlinked(self, tmp_path: Path) -> None:
        """Runtime: when profiles/daoyuan/ exists but home/.config does not,
        the wrapper must mkdir home/.config and create a gh symlink.

        RED because: (a) daoyuan is not in GH_ENABLED_PROFILE_HOMES, and
        (b) even after adding it the loop skips when the terminal home dir
        does not yet exist — but the plan requires the wrapper to CREATE it.
        """
        hermes_home = tmp_path / "hermes_home"
        # daoyuan profile dir exists; terminal home does NOT.
        (hermes_home / "profiles" / "daoyuan").mkdir(parents=True)
        # coder has a full home/.config already (must keep working).
        (hermes_home / "profiles" / "coder" / "home" / ".config").mkdir(parents=True)

        r = _run_gh_symlink_block(tmp_path, hermes_home)
        assert r.returncode == 0, r.stderr

        daoyuan_gh = hermes_home / "profiles" / "daoyuan" / "home" / ".config" / "gh"
        assert daoyuan_gh.exists(), (
            f"profiles/daoyuan/home/.config/gh symlink was not created; "
            f"stdout: {r.stdout!r}"
        )

    def test_finance_does_not_receive_gh_symlink(self, tmp_path: Path) -> None:
        """finance must NOT receive a gh symlink regardless of whether its home exists.

        This is a negative guard: passes now, must stay GREEN after Coding Agent
        changes GH_ENABLED_PROFILE_HOMES to add daoyuan.
        """
        hermes_home = tmp_path / "hermes_home"
        (hermes_home / "profiles" / "finance" / "home" / ".config").mkdir(parents=True)
        # coder dir to satisfy the existing list entry.
        (hermes_home / "profiles" / "coder" / "home" / ".config").mkdir(parents=True)

        r = _run_gh_symlink_block(tmp_path, hermes_home)
        assert r.returncode == 0, r.stderr

        finance_gh = hermes_home / "profiles" / "finance" / "home" / ".config" / "gh"
        assert not finance_gh.exists(), (
            "finance profile must NOT have a gh config symlink; "
            f"stdout: {r.stdout!r}"
        )

    def test_default_home_does_not_receive_gh_symlink(self, tmp_path: Path) -> None:
        """The default-profile terminal home must NOT receive a gh symlink.

        (default profile authenticates via hosts.yml written at container start,
        not via a profile-home symlink.)
        RED/GREEN: passes now, must stay GREEN.
        """
        hermes_home = tmp_path / "hermes_home"
        # Simulate the default-profile terminal home.
        (hermes_home / "home" / ".config").mkdir(parents=True)
        (hermes_home / "profiles" / "coder" / "home" / ".config").mkdir(parents=True)

        r = _run_gh_symlink_block(tmp_path, hermes_home)
        assert r.returncode == 0, r.stderr

        default_gh = hermes_home / "home" / ".config" / "gh"
        assert not default_gh.exists(), (
            "default-profile terminal home must not have a gh symlink; "
            f"stdout: {r.stdout!r}"
        )

    def test_legacy_global_gh_dirs_removed(self, tmp_path: Path) -> None:
        """The three legacy global gh dirs must be removed by the cleanup block.

        Passes now (cleanup is already in the wrapper); kept as regression guard.
        """
        hermes_home = tmp_path / "hermes_home"
        # Pre-create the legacy directories.
        (hermes_home / ".config" / "gh").mkdir(parents=True)
        (hermes_home / "home" / ".config" / "gh").mkdir(parents=True)
        (hermes_home / "profiles" / "coder" / "home" / ".config").mkdir(parents=True)

        r = _run_gh_symlink_block(tmp_path, hermes_home)
        assert r.returncode == 0, r.stderr

        assert not (
            hermes_home / ".config" / "gh"
        ).exists(), "/opt/data/.config/gh was not removed"
        assert not (
            hermes_home / "home" / ".config" / "gh"
        ).exists(), "/opt/data/home/.config/gh was not removed"
