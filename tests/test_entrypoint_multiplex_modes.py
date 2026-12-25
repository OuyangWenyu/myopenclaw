"""Phase 2 RED tests for HERMES_SKIP_INIT mode in entrypoint-wrapper.sh.

These tests assert behaviour that does not yet exist in the wrapper.  Every
test in this module is expected to FAIL (RED) until the Coding Agent adds the
SKIP_INIT block and the matching guards in the state/sweep blocks.

Injectable environment variables for the SKIP_INIT block
---------------------------------------------------------
The Coding Agent MUST implement the following as overridable env vars with the
defaults shown.  Production defaults must remain the real container paths.

  HERMES_SKIP_INIT_BIN_ROOT   (default: /usr/local/libexec/hermes-real)
      Directory to which Phase 1 moved the real himalaya / ortie binaries.
      When HERMES_SKIP_INIT=1 AND HERMES_PROFILE is non-empty the wrapper
      must overwrite both binaries in this directory with deny stubs (exit 126)
      in addition to the PATH wrappers at /usr/local/bin/.

  HERMES_SKIP_INIT_S6_SETUIDGID   (default: s6-setuidgid)
      Binary used to drop privileges to user hermes before exec'ing the target.
      The wrapper must call:
          <SETUIDGID> hermes <target> [<args>...]
      In tests a recording shell script is injected here.

  HERMES_SKIP_INIT_HERMES_BIN   (default: /opt/hermes/.venv/bin/hermes)
      Hermes CLI binary prepended when the target command is not a PATH
      executable.  In tests a recording shell script is injected here.

  HERMES_DATA_ROOT   (default: /opt/data)
      Data directory written into HOME by the SKIP_INIT block.

Run:
    uv run --with pytest pytest tests/test_entrypoint_multiplex_modes.py -v
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
WRAPPER = REPO_ROOT / "docker" / "hermes" / "entrypoint-wrapper.sh"

# ── Anchors ─────────────────────────────────────────────────────────────────
# This anchor MUST be added by the Coding Agent.  Its absence causes every
# anchor-dependent test to report a clean "implementation missing" failure.
SKIP_INIT_START = (
    "# ── HERMES_SKIP_INIT: bypass s6-overlay and exec target as hermes user ──"
)

# Reuse the pool-mode anchors to extract the state and sweep blocks.
STATE_START = "# ── Ensure profile auto-starts after container restart"
STATE_END = "# ── Profile-scoped gateway isolation"
SWEEP_START = "# ── Profile-scoped gateway isolation"
SWEEP_END = "# Hand off to s6-overlay init"
EMAIL_DENY_ANCHOR = "# ── Email capability gate: 默认 profile（爱玛士）独占 ────────"


# ── Helpers ──────────────────────────────────────────────────────────────────


def _extract(start_anchor: str, end_anchor: str) -> str:
    """Extract the wrapper text between two comment anchors (exclusive of end)."""
    text = WRAPPER.read_text(encoding="utf-8")
    start = text.index(start_anchor)
    end = text.index(end_anchor)
    assert start < end
    return text[start:end]


def _extract_skip_init_block() -> str:
    """Extract the SKIP_INIT routing block; fail loudly when anchor is missing."""
    text = WRAPPER.read_text(encoding="utf-8")
    if SKIP_INIT_START not in text:
        pytest.fail(
            f"SKIP_INIT block anchor not found in wrapper — "
            f"Coding Agent must add: {SKIP_INIT_START!r}"
        )
    # The block ends where the state block begins.
    return _extract(SKIP_INIT_START, STATE_START)


def _make_fake_bin(bin_dir: Path, name: str, body: str) -> Path:
    """Write an executable shell script into bin_dir and return its path."""
    p = bin_dir / name
    p.write_text(body, encoding="utf-8")
    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return p


def _run_state_block(
    home: Path,
    *,
    profile: str = "",
    pool: bool = False,
    skip_init: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run the gateway-state block extracted from the wrapper."""
    prelude = (
        "\n".join(
            [
                "set -euo pipefail",
                f"HERMES_HOME={str(home)!r}",
                f"HERMES_PROFILE={profile!r}",
                "PROFILE=${HERMES_PROFILE:-default}",
                f"HERMES_POOL={'1' if pool else '0'}",
                f"HERMES_SKIP_INIT={'1' if skip_init else '0'}",
            ]
        )
        + "\n"
    )
    script = prelude + _extract(STATE_START, STATE_END)
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PATH": os.environ.get("PATH", "/usr/bin:/bin")},
    )


def _run_sweep_block(
    tmp_path: Path,
    *,
    profile: str = "coder",
    pool: bool = False,
    skip_init: bool = False,
) -> tuple[subprocess.CompletedProcess[str], str]:
    """Run the gateway-sweep block with a fake s6-svc that records every call."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    log = tmp_path / "calls.log"

    _make_fake_bin(
        bin_dir,
        "s6-svc",
        f'#!/usr/bin/env bash\necho "$1 $(basename "$2")" >> {str(log)!r}\n',
    )
    _make_fake_bin(
        bin_dir,
        "s6-svstat",
        '#!/usr/bin/env bash\necho "down (exited 0)"\n',
    )
    svc_root = tmp_path / "service"
    for name in (
        "gateway-default",
        "gateway-coder",
        "gateway-daoyuan",
        "gateway-finance",
    ):
        (svc_root / name).mkdir(parents=True, exist_ok=True)

    prelude = (
        "\n".join(
            [
                "set -euo pipefail",
                f"S6_SVC={str(bin_dir / 's6-svc')!r}",
                f"GW_SVC_ROOT={str(svc_root)!r}",
                "GW_SWEEP_PASSES=1",
                "GW_SWEEP_INTERVAL=0",
                "GW_SWEEP_WAIT=0",
                f"HERMES_PROFILE={profile!r}",
                f"HERMES_POOL={'1' if pool else '0'}",
                f"HERMES_SKIP_INIT={'1' if skip_init else '0'}",
            ]
        )
        + "\n"
    )
    script = prelude + _extract(SWEEP_START, SWEEP_END)
    r = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        check=False,
        env=os.environ.copy(),
    )
    calls = log.read_text(encoding="utf-8") if log.exists() else ""
    return r, calls


# ── Tests ────────────────────────────────────────────────────────────────────


class TestSkipInitAnchorAndOrdering:
    """The SKIP_INIT anchor must exist and appear before the state block."""

    def test_skip_init_anchor_exists(self) -> None:
        """SKIP_INIT block anchor must be present in the wrapper.

        RED because: the Coding Agent has not yet added the block.
        """
        text = WRAPPER.read_text(encoding="utf-8")
        assert SKIP_INIT_START in text, (
            f"SKIP_INIT anchor not found in wrapper — "
            f"Coding Agent must add: {SKIP_INIT_START!r}"
        )

    def test_skip_init_block_precedes_state_block(self) -> None:
        """SKIP_INIT block must come before the state block.

        If SKIP_INIT exits early (via exec) only code before the state block
        is ever reached when the flag is set.
        RED because: anchor is missing, so index() raises ValueError.
        """
        text = WRAPPER.read_text(encoding="utf-8")
        if SKIP_INIT_START not in text:
            pytest.fail("SKIP_INIT anchor not found — see test_skip_init_anchor_exists")
        skip_pos = text.index(SKIP_INIT_START)
        state_pos = text.index(STATE_START)
        assert skip_pos < state_pos, (
            "SKIP_INIT block must precede the state block so the state block is "
            "never reached when HERMES_SKIP_INIT=1"
        )

    def test_email_deny_stubs_before_skip_init_block(self) -> None:
        """Email deny-stub section must appear before the SKIP_INIT block.

        When SKIP_INIT exits early the stubs must already have been written.
        RED because: SKIP_INIT anchor is missing, so index() raises ValueError.
        """
        text = WRAPPER.read_text(encoding="utf-8")
        if SKIP_INIT_START not in text:
            pytest.fail("SKIP_INIT anchor not found — see test_skip_init_anchor_exists")
        email_pos = text.index(EMAIL_DENY_ANCHOR)
        skip_pos = text.index(SKIP_INIT_START)
        assert email_pos < skip_pos, (
            "Email deny-stub section must precede the SKIP_INIT block so that "
            "stubs are written even when SKIP_INIT causes early exit"
        )


class TestSkipInitStateBlock:
    """When HERMES_SKIP_INIT=1 the state block must be a no-op."""

    def test_state_block_not_run_when_skip_init(self, tmp_path: Path) -> None:
        """State block must not create gateway_state.json under HERMES_SKIP_INIT=1.

        RED because: state block ignores HERMES_SKIP_INIT and calls
        ensure_desired_running(), which writes the state file.
        """
        home = tmp_path / "hermes_home"
        (home / "profiles" / "coder").mkdir(parents=True)
        (home / "profiles" / "coder" / "SOUL.md").write_text("# SOUL\n")
        # No gateway_state.json anywhere — if state block runs it will create one.

        r = _run_state_block(home, profile="", pool=False, skip_init=True)
        assert r.returncode == 0, r.stderr

        assert not (home / "gateway_state.json").exists(), (
            "State block ran under HERMES_SKIP_INIT=1 and created gateway_state.json; "
            "the state block must be guarded to skip when HERMES_SKIP_INIT=1"
        )


class TestSkipInitSweepBlock:
    """When HERMES_SKIP_INIT=1 the gateway sweep must not invoke s6-svc."""

    def test_sweep_block_not_run_when_skip_init(self, tmp_path: Path) -> None:
        """Sweep must not call s6-svc under HERMES_SKIP_INIT=1.

        RED because: the sweep block is guarded by HERMES_POOL but not
        HERMES_SKIP_INIT, so it still calls s6-svc -dk for sibling profiles.
        """
        r, calls = _run_sweep_block(
            tmp_path, profile="coder", pool=False, skip_init=True
        )
        assert r.returncode == 0, r.stderr
        assert calls == "", (
            f"Sweep ran under HERMES_SKIP_INIT=1 and called s6-svc: {calls!r}; "
            "the sweep block must be guarded to skip when HERMES_SKIP_INIT=1 "
            "(analogue of the existing HERMES_POOL guard)"
        )


class TestSkipInitRouting:
    """SKIP_INIT mode must route commands correctly through the hermes CLI."""

    def test_kanban_daemon_routes_to_hermes(self, tmp_path: Path) -> None:
        """'kanban daemon --force --interval 60' must be routed to the hermes binary.

        RED because: SKIP_INIT block anchor is missing.
        """
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        calls_log = tmp_path / "calls.log"

        fake_hermes = _make_fake_bin(
            bin_dir,
            "fake-hermes",
            f'#!/usr/bin/env bash\necho "hermes $*" >> {str(calls_log)!r}\n',
        )
        # Fake s6-setuidgid: drops the user argument and exec's the rest.
        fake_setuidgid = _make_fake_bin(
            bin_dir,
            "fake-setuidgid",
            '#!/usr/bin/env bash\nshift\nexec "$@"\n',
        )
        libexec_root = tmp_path / "libexec"
        libexec_root.mkdir()

        block = _extract_skip_init_block()  # fails if anchor missing → RED
        env_vars = (
            "\n".join(
                [
                    "set -euo pipefail",
                    "HERMES_SKIP_INIT=1",
                    "HERMES_PROFILE='coder'",
                    f"HERMES_SKIP_INIT_HERMES_BIN={str(fake_hermes)!r}",
                    f"HERMES_SKIP_INIT_S6_SETUIDGID={str(fake_setuidgid)!r}",
                    f"HERMES_SKIP_INIT_BIN_ROOT={str(libexec_root)!r}",
                ]
            )
            + "\n"
        )
        script = env_vars + "set -- kanban daemon --force --interval 60\n" + block
        subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            check=False,
        )
        calls = calls_log.read_text() if calls_log.exists() else ""
        assert "hermes kanban daemon --force --interval 60" in calls, (
            f"'kanban daemon --force --interval 60' was not routed to hermes; "
            f"calls log: {calls!r}"
        )

    def test_sleep_infinity_executes_directly(self, tmp_path: Path) -> None:
        """'sleep infinity' must exec sleep directly, NOT via hermes.

        RED because: SKIP_INIT block anchor is missing.
        """
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        calls_log = tmp_path / "calls.log"

        fake_hermes = _make_fake_bin(
            bin_dir,
            "fake-hermes",
            f'#!/usr/bin/env bash\necho "hermes $*" >> {str(calls_log)!r}\n',
        )
        # Fake sleep that records its call.
        _make_fake_bin(
            bin_dir,
            "sleep",
            f'#!/usr/bin/env bash\necho "sleep $*" >> {str(calls_log)!r}\n',
        )
        fake_setuidgid = _make_fake_bin(
            bin_dir,
            "fake-setuidgid",
            '#!/usr/bin/env bash\nshift\nexec "$@"\n',
        )
        libexec_root = tmp_path / "libexec"
        libexec_root.mkdir()

        block = _extract_skip_init_block()
        env_vars = (
            "\n".join(
                [
                    "set -euo pipefail",
                    "HERMES_SKIP_INIT=1",
                    "HERMES_PROFILE='coder'",
                    f"HERMES_SKIP_INIT_HERMES_BIN={str(fake_hermes)!r}",
                    f"HERMES_SKIP_INIT_S6_SETUIDGID={str(fake_setuidgid)!r}",
                    f"HERMES_SKIP_INIT_BIN_ROOT={str(libexec_root)!r}",
                    f"PATH={str(bin_dir)!r}:$PATH",
                ]
            )
            + "\n"
        )
        script = env_vars + "set -- sleep infinity\n" + block
        subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            check=False,
        )
        calls = calls_log.read_text() if calls_log.exists() else ""
        assert (
            "sleep infinity" in calls
        ), f"'sleep infinity' was not exec'd; calls log: {calls!r}"
        assert "hermes sleep" not in calls, (
            "'sleep infinity' must exec sleep directly, not be routed through hermes; "
            f"calls log: {calls!r}"
        )

    def test_dash_prefix_routes_to_hermes_without_command_v_trap(
        self, tmp_path: Path
    ) -> None:
        """A command starting with '-' (e.g. '-p coder kanban list') must route to
        hermes without calling 'command -v -p' (which is an illegal option trap).

        RED because: SKIP_INIT block anchor is missing.
        """
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        calls_log = tmp_path / "calls.log"

        fake_hermes = _make_fake_bin(
            bin_dir,
            "fake-hermes",
            f'#!/usr/bin/env bash\necho "hermes $*" >> {str(calls_log)!r}\n',
        )
        fake_setuidgid = _make_fake_bin(
            bin_dir,
            "fake-setuidgid",
            '#!/usr/bin/env bash\nshift\nexec "$@"\n',
        )
        libexec_root = tmp_path / "libexec"
        libexec_root.mkdir()

        block = _extract_skip_init_block()
        env_vars = (
            "\n".join(
                [
                    "set -euo pipefail",
                    "HERMES_SKIP_INIT=1",
                    "HERMES_PROFILE='coder'",
                    f"HERMES_SKIP_INIT_HERMES_BIN={str(fake_hermes)!r}",
                    f"HERMES_SKIP_INIT_S6_SETUIDGID={str(fake_setuidgid)!r}",
                    f"HERMES_SKIP_INIT_BIN_ROOT={str(libexec_root)!r}",
                ]
            )
            + "\n"
        )
        script = env_vars + "set -- -p coder kanban list\n" + block
        r = subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            check=False,
        )
        assert "illegal option" not in r.stderr, (
            "'command -v -p' was attempted; routing must use a 'case -*)' guard "
            f"instead of 'command -v'; stderr: {r.stderr!r}"
        )
        calls = calls_log.read_text() if calls_log.exists() else ""
        assert (
            "hermes -p coder kanban list" in calls
        ), f"'-p coder kanban list' was not routed to hermes; calls: {calls!r}"


class TestSkipInitHome:
    """HERMES_SKIP_INIT must set HOME to the data root, not /root."""

    def test_home_set_to_data_root(self, tmp_path: Path) -> None:
        """HOME must equal HERMES_DATA_ROOT (or /opt/data) under HERMES_SKIP_INIT=1.

        Uses 'kanban daemon --force --interval 60' (a hermes-routed command)
        instead of 'sleep infinity' so that fake_hermes is actually invoked and
        can record HOME.  sleep is a PATH executable and would be exec'd directly
        (see test_sleep_infinity_executes_directly), which means fake_hermes
        would never be called and the calls_log would stay empty even after a
        correct implementation.

        RED because: SKIP_INIT block anchor is missing.
        """
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        calls_log = tmp_path / "calls.log"
        data_root = tmp_path / "data"
        data_root.mkdir()

        # Fake hermes records the HOME env var visible to the target process.
        fake_hermes = _make_fake_bin(
            bin_dir,
            "fake-hermes",
            f'#!/usr/bin/env bash\necho "HOME=$HOME" >> {str(calls_log)!r}\n',
        )
        fake_setuidgid = _make_fake_bin(
            bin_dir,
            "fake-setuidgid",
            '#!/usr/bin/env bash\nshift\nexec "$@"\n',
        )
        libexec_root = tmp_path / "libexec"
        libexec_root.mkdir()

        block = _extract_skip_init_block()
        env_vars = (
            "\n".join(
                [
                    "set -euo pipefail",
                    "HERMES_SKIP_INIT=1",
                    "HERMES_PROFILE='coder'",
                    f"HERMES_SKIP_INIT_HERMES_BIN={str(fake_hermes)!r}",
                    f"HERMES_SKIP_INIT_S6_SETUIDGID={str(fake_setuidgid)!r}",
                    f"HERMES_SKIP_INIT_BIN_ROOT={str(libexec_root)!r}",
                    f"HERMES_DATA_ROOT={str(data_root)!r}",
                    "HOME=/root",  # start with /root to prove it is overridden
                ]
            )
            + "\n"
        )
        # 'kanban daemon --force --interval 60' is not a PATH executable, so the
        # SKIP_INIT block must prepend the hermes binary and route it through
        # fake_hermes, which records HOME.  This is consistent with the routing
        # contract in test_kanban_daemon_routes_to_hermes.
        script = env_vars + "set -- kanban daemon --force --interval 60\n" + block
        subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        calls = calls_log.read_text() if calls_log.exists() else ""
        assert f"HOME={data_root}" in calls, (
            f"HOME was not set to data root ({data_root}); calls log: {calls!r}; "
            "SKIP_INIT must run 'export HOME=${{HERMES_DATA_ROOT:-/opt/data}}'"
        )


class TestSkipInitUser:
    """HERMES_SKIP_INIT must exec the target as user hermes via s6-setuidgid."""

    def test_target_exec_as_hermes_via_setuidgid(self, tmp_path: Path) -> None:
        """s6-setuidgid must be called with 'hermes' as the target user.

        RED because: SKIP_INIT block anchor is missing.
        """
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        calls_log = tmp_path / "calls.log"

        # Records its full argument list including the user parameter.
        fake_setuidgid = _make_fake_bin(
            bin_dir,
            "fake-setuidgid",
            f'#!/usr/bin/env bash\necho "setuidgid $*" >> {str(calls_log)!r}\n',
        )
        fake_hermes = _make_fake_bin(
            bin_dir,
            "fake-hermes",
            "#!/usr/bin/env bash\nexit 0\n",
        )
        libexec_root = tmp_path / "libexec"
        libexec_root.mkdir()

        block = _extract_skip_init_block()
        env_vars = (
            "\n".join(
                [
                    "set -euo pipefail",
                    "HERMES_SKIP_INIT=1",
                    "HERMES_PROFILE='coder'",
                    f"HERMES_SKIP_INIT_HERMES_BIN={str(fake_hermes)!r}",
                    f"HERMES_SKIP_INIT_S6_SETUIDGID={str(fake_setuidgid)!r}",
                    f"HERMES_SKIP_INIT_BIN_ROOT={str(libexec_root)!r}",
                ]
            )
            + "\n"
        )
        script = env_vars + "set -- sleep infinity\n" + block
        subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            check=False,
        )
        calls = calls_log.read_text() if calls_log.exists() else ""
        assert "setuidgid hermes" in calls, (
            f"s6-setuidgid was not called with 'hermes' as the target user; "
            f"calls log: {calls!r}"
        )


class TestSkipInitLibexecMask:
    """HERMES_SKIP_INIT with HERMES_PROFILE set must mask libexec real binaries."""

    def test_libexec_binaries_masked_to_deny_stubs_when_profile_set(
        self, tmp_path: Path
    ) -> None:
        """himalaya and ortie in HERMES_SKIP_INIT_BIN_ROOT must become exit-126 stubs.

        Phase 1 moved the real binaries to /usr/local/libexec/hermes-real/.
        SKIP_INIT must overwrite them with deny stubs so a restricted profile
        cannot call them even by full path.

        RED because: SKIP_INIT block anchor is missing.
        """
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        calls_log = tmp_path / "calls.log"
        libexec_root = tmp_path / "libexec"
        libexec_root.mkdir()

        # Pre-create libexec binaries that would succeed if NOT replaced.
        for binary in ("himalaya", "ortie"):
            _make_fake_bin(
                libexec_root,
                binary,
                f"#!/usr/bin/env bash\n"
                f'echo "REAL_{binary.upper()} called" >> {str(calls_log)!r}\n'
                f"exit 0\n",
            )

        fake_hermes = _make_fake_bin(
            bin_dir,
            "fake-hermes",
            "#!/usr/bin/env bash\nexit 0\n",
        )
        fake_setuidgid = _make_fake_bin(
            bin_dir,
            "fake-setuidgid",
            '#!/usr/bin/env bash\nshift\nexec "$@"\n',
        )
        # Provide a fake sleep that exits immediately so the test never hangs.
        # After GREEN the SKIP_INIT block will exec `sleep infinity` via
        # setuidgid; without this stub the real `sleep infinity` would run and
        # block the pytest process indefinitely.
        _make_fake_bin(
            bin_dir,
            "sleep",
            "#!/usr/bin/env bash\nexit 0\n",
        )

        block = _extract_skip_init_block()
        env_vars = (
            "\n".join(
                [
                    "set -euo pipefail",
                    "HERMES_SKIP_INIT=1",
                    "HERMES_PROFILE='coder'",
                    f"HERMES_SKIP_INIT_HERMES_BIN={str(fake_hermes)!r}",
                    f"HERMES_SKIP_INIT_S6_SETUIDGID={str(fake_setuidgid)!r}",
                    f"HERMES_SKIP_INIT_BIN_ROOT={str(libexec_root)!r}",
                    f"PATH={str(bin_dir)!r}:$PATH",
                ]
            )
            + "\n"
        )
        script = env_vars + "set -- sleep infinity\n" + block
        subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )

        for binary in ("himalaya", "ortie"):
            stub = libexec_root / binary
            assert (
                stub.exists()
            ), f"deny stub not created for {binary} in libexec root {libexec_root}"
            result = subprocess.run(
                ["bash", str(stub)],
                capture_output=True,
                text=True,
                check=False,
            )
            assert result.returncode == 126, (
                f"{binary} in {libexec_root} is not a deny stub "
                f"(exit code {result.returncode}, expected 126)"
            )


class TestSkipInitS6SetuidgidFallback:
    """SKIP_INIT must fall back to /command/s6-setuidgid when PATH lacks s6-setuidgid.

    Background (Phase 4 regression):
        After Phase 4 cutover hermes-coder, hermes-daoyuan, and hermes-finance
        crash-loop with::

            /opt/hermes/entrypoint-wrapper.sh: line 652: exec: s6-setuidgid: not found

        The binary exists at /command/s6-setuidgid, but HERMES_SKIP_INIT skips
        s6-overlay /init so PATH never gains /command.  The current wrapper
        defaults HERMES_SKIP_INIT_S6_SETUIDGID to the bare name 's6-setuidgid'
        with no fallback, causing the crash-loop.

    Required production behaviour:
        1. When HERMES_SKIP_INIT=1 and HERMES_SKIP_INIT_S6_SETUIDGID is unset,
           and 's6-setuidgid' is not on PATH, the wrapper must try the fallback
           path (default /command/s6-setuidgid) if that path is executable.
        2. The existing HERMES_SKIP_INIT_S6_SETUIDGID override keeps working
           unchanged (existing tests continue to pass).
        3. If neither the PATH helper nor the fallback is executable, the wrapper
           must fail closed (non-zero exit) without exec'ing the target as the
           current user (privilege-bypass prevention).
        4. The target is still invoked with 'hermes' as the first arg to the
           helper: ``helper hermes <target> [<args>...]``.

    Injectable override for host tests:
        ``HERMES_SKIP_INIT_S6_FALLBACK_PATH``  (production default: /command/s6-setuidgid)

        Developer hosts typically lack /command/s6-setuidgid (and creating it
        requires root).  The injectable lets tests point the fallback to a
        temporary directory.

        PRODUCTION CONTRACT: the default MUST remain /command/s6-setuidgid.
        The injectable form is exclusively for host-side test isolation.
    """

    # ------------------------------------------------------------------
    # Static source assertion
    # ------------------------------------------------------------------

    def test_wrapper_source_declares_command_fallback_path(self) -> None:
        """Wrapper source must declare /command/s6-setuidgid as the fallback default.

        The production fix must introduce a line of the form::

            HERMES_SKIP_INIT_S6_FALLBACK_PATH="${HERMES_SKIP_INIT_S6_FALLBACK_PATH:-/command/s6-setuidgid}"

        so that:
        * On a fresh container (no env override) PATH-resolution fails, then
          /command/s6-setuidgid is tried.
        * Host tests can redirect the fallback to a tmp directory by setting
          HERMES_SKIP_INIT_S6_FALLBACK_PATH without touching /command/.

        RED because: the current wrapper has no reference to /command/s6-setuidgid.
        """
        text = WRAPPER.read_text(encoding="utf-8")
        assert "/command/s6-setuidgid" in text, (
            "Wrapper does not reference /command/s6-setuidgid as the fallback path. "
            "The production fix must add: "
            "HERMES_SKIP_INIT_S6_FALLBACK_PATH="
            '"${HERMES_SKIP_INIT_S6_FALLBACK_PATH:-/command/s6-setuidgid}"'
        )

    # ------------------------------------------------------------------
    # Positive behavioural test — RED today
    # ------------------------------------------------------------------

    def test_fallback_binary_called_when_path_lacks_s6_setuidgid(
        self, tmp_path: Path
    ) -> None:
        """When PATH lacks s6-setuidgid and fallback is executable, fallback is called.

        RED today: the wrapper execs bare 's6-setuidgid' (which is absent from
        the trimmed PATH passed here), so exec fails and the fallback binary is
        never invoked.

        GREEN after fix: the wrapper must detect that 's6-setuidgid' is not on
        PATH, check HERMES_SKIP_INIT_S6_FALLBACK_PATH (default /command/s6-setuidgid),
        find it executable, and exec it with 'hermes' as the first argument::

            exec "${fallback_path}" hermes <target> [<args>...]

        PRODUCTION CONTRACT: HERMES_SKIP_INIT_S6_FALLBACK_PATH must default to
        /command/s6-setuidgid.  The override is used only in host-side tests.
        """
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        fallback_dir = tmp_path / "command"
        fallback_dir.mkdir()
        calls_log = tmp_path / "calls.log"

        # Fake fallback helper: records its full argv and exits 0.
        fake_fallback = _make_fake_bin(
            fallback_dir,
            "s6-setuidgid",
            f'#!/usr/bin/env bash\necho "fallback $*" >> {str(calls_log)!r}\n',
        )
        fake_hermes = _make_fake_bin(
            bin_dir,
            "fake-hermes",
            "#!/usr/bin/env bash\nexit 0\n",
        )
        libexec_root = tmp_path / "libexec"
        libexec_root.mkdir()

        block = _extract_skip_init_block()  # fails fast if anchor is missing
        # Intentionally do NOT set HERMES_SKIP_INIT_S6_SETUIDGID so the
        # fallback discovery path is exercised.  The unset command is explicit
        # to guard against an inherited value from the test runner environment.
        env_vars = (
            "\n".join(
                [
                    "set -euo pipefail",
                    "unset HERMES_SKIP_INIT_S6_SETUIDGID",
                    "HERMES_SKIP_INIT=1",
                    "HERMES_PROFILE='coder'",
                    f"HERMES_SKIP_INIT_HERMES_BIN={str(fake_hermes)!r}",
                    # Redirect fallback to our tmp/command/s6-setuidgid.
                    # Production must default this to /command/s6-setuidgid.
                    f"HERMES_SKIP_INIT_S6_FALLBACK_PATH={str(fake_fallback)!r}",
                    f"HERMES_SKIP_INIT_BIN_ROOT={str(libexec_root)!r}",
                    # PATH does NOT include s6-setuidgid.
                    f"PATH={str(bin_dir)!r}:/usr/bin:/bin",
                ]
            )
            + "\n"
        )
        script = env_vars + "set -- sleep infinity\n" + block
        result = subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        calls = calls_log.read_text(encoding="utf-8") if calls_log.exists() else ""
        assert "fallback hermes" in calls, (
            f"Fallback s6-setuidgid was not invoked with 'hermes' as first argument; "
            f"calls log: {calls!r}; stderr: {result.stderr!r}. "
            "RED because current wrapper execs bare 's6-setuidgid' without fallback. "
            "Fix: when PATH lacks s6-setuidgid, check HERMES_SKIP_INIT_S6_FALLBACK_PATH "
            "(production default /command/s6-setuidgid) and exec it if executable."
        )

    # ------------------------------------------------------------------
    # Negative behavioural test — passes today and after fix
    # ------------------------------------------------------------------

    def test_fail_closed_when_no_setuidgid_available(self, tmp_path: Path) -> None:
        """Block must exit non-zero and NOT exec the target when no helper is available.

        With HERMES_SKIP_INIT_S6_SETUIDGID unset, s6-setuidgid absent from PATH,
        and HERMES_SKIP_INIT_S6_FALLBACK_PATH pointing to a non-existent file,
        the wrapper must fail closed: non-zero exit, hermes binary not called.

        Silently exec'ing the target as the current user (without the privilege
        drop) would be a security regression.  This test guards against it.

        This test passes both before and after the fix:
        * Before: 'exec s6-setuidgid' fails (not on PATH) → non-zero, hermes not run.
        * After fix: explicit fail-closed branch → non-zero, hermes not run.
        """
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        calls_log = tmp_path / "calls.log"

        # Fake hermes that records a call if it is ever executed.
        fake_hermes = _make_fake_bin(
            bin_dir,
            "fake-hermes",
            f'#!/usr/bin/env bash\necho "HERMES_CALLED" >> {str(calls_log)!r}\n',
        )
        libexec_root = tmp_path / "libexec"
        libexec_root.mkdir()

        block = _extract_skip_init_block()
        env_vars = (
            "\n".join(
                [
                    "set -euo pipefail",
                    "unset HERMES_SKIP_INIT_S6_SETUIDGID",
                    "HERMES_SKIP_INIT=1",
                    "HERMES_PROFILE='coder'",
                    f"HERMES_SKIP_INIT_HERMES_BIN={str(fake_hermes)!r}",
                    # Fallback path is a non-existent file — no executable helper.
                    f"HERMES_SKIP_INIT_S6_FALLBACK_PATH={str(tmp_path / 'nonexistent')!r}",
                    f"HERMES_SKIP_INIT_BIN_ROOT={str(libexec_root)!r}",
                    # PATH does NOT include s6-setuidgid.
                    f"PATH={str(bin_dir)!r}:/usr/bin:/bin",
                ]
            )
            + "\n"
        )
        # Use a hermes-routed command so fake_hermes would be prepended if the
        # routing ran, letting us detect a privilege-bypass exec of the target.
        script = env_vars + "set -- kanban daemon --force --interval 60\n" + block
        result = subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        assert result.returncode != 0, (
            "Block must exit non-zero when no s6-setuidgid helper is available; "
            "got exit 0 — this implies the target was executed without privilege drop."
        )
        calls = calls_log.read_text(encoding="utf-8") if calls_log.exists() else ""
        assert "HERMES_CALLED" not in calls, (
            "Block executed the hermes binary without a setuidgid privilege drop "
            f"(calls: {calls!r}) — this is a security regression."
        )
