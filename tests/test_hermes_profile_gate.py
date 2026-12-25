"""Behavior tests for docker/hermes/profile-gate.sh (Phase 1 RED).

All tests in this file are expected to FAIL until profile-gate.sh is
implemented by the Coding Agent.  Every failure must be caused by missing
implementation, not by a test bug.

Injectable environment contract (host-side testing):
    HERMES_GATE_ROOT    - substitutes for /opt/data as the profile detection base
    HERMES_REAL_BIN_DIR - directory containing fake real binaries
                          (production default: /usr/local/libexec/hermes-real)

Fake-binary protocol:
    Each fake binary records every invocation as a TSV line:
        $HERMES_HOME<TAB>$RCLONE_CONFIG<TAB>$*
    into <real_bin_dir>/<name>.invocations.
    An empty invocations file means the real binary was never called.

Run:
    uv run --with pytest pytest tests/test_hermes_profile_gate.py -q
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
GATE_SCRIPT = REPO_ROOT / "docker" / "hermes" / "profile-gate.sh"


# ── helpers ──────────────────────────────────────────────────────────


def _invoke_gate(
    tool: str,
    args: list[str],
    *,
    hermes_home: str,
    gate_root: str,
    real_bin_dir: str,
    extra_env: dict[str, str] | None = None,
    stdin_text: str | None = None,
) -> tuple[int, str, str]:
    """Invoke profile-gate.sh and return (returncode, stdout, stderr).

    Args:
        tool: First argument to gate (e.g. "himalaya", "rclone").
        args: Remaining arguments forwarded to the tool.
        hermes_home: Value for HERMES_HOME env var.
        gate_root: Value for HERMES_GATE_ROOT (substitutes /opt/data).
        real_bin_dir: Value for HERMES_REAL_BIN_DIR.
        extra_env: Additional env overrides.
        stdin_text: Text to pass via stdin.

    Returns:
        Tuple of (returncode, stdout, stderr).
    """
    env = {**os.environ}
    env["HERMES_HOME"] = hermes_home
    env["HERMES_GATE_ROOT"] = gate_root
    env["HERMES_REAL_BIN_DIR"] = real_bin_dir
    if extra_env:
        env.update(extra_env)

    result = subprocess.run(
        ["bash", str(GATE_SCRIPT), tool] + args,
        capture_output=True,
        text=True,
        env=env,
        input=stdin_text,
    )
    return result.returncode, result.stdout, result.stderr


def _make_fake_binary(
    dir_path: Path,
    name: str,
    exit_code: int = 0,
    stdout_text: str = "",
) -> tuple[Path, Path]:
    """Create a fake binary that records invocations and returns a fixed exit code.

    The binary writes one TSV line per invocation to <name>.invocations:
        $HERMES_HOME<TAB>$RCLONE_CONFIG<TAB>$*

    Args:
        dir_path: Directory to place the binary and log file.
        name: Binary name (also used as invocation-log basename).
        exit_code: Exit code the fake binary returns.
        stdout_text: Text to print to stdout (default: empty).

    Returns:
        Tuple of (binary_path, invocation_log_path).
    """
    invocation_log = dir_path / f"{name}.invocations"
    invocation_log.write_text("")  # start empty

    binary = dir_path / name
    binary.write_text(
        "#!/bin/sh\n"
        f"# Fake {name} for profile-gate tests\n"
        f'printf "%s\\t%s\\t%s\\n" "$HERMES_HOME" "$RCLONE_CONFIG" "$*"'
        f" >> {invocation_log}\n"
        f'printf "%s" "{stdout_text}"\n'
        f"exit {exit_code}\n"
    )
    binary.chmod(0o755)
    return binary, invocation_log


def _make_stdin_echo_binary(dir_path: Path, name: str) -> tuple[Path, Path]:
    """Create a fake binary that echoes stdin to stdout and records invocation.

    Args:
        dir_path: Directory to place the binary.
        name: Binary name.

    Returns:
        Tuple of (binary_path, invocation_log_path).
    """
    invocation_log = dir_path / f"{name}.invocations"
    invocation_log.write_text("")

    binary = dir_path / name
    binary.write_text(
        "#!/bin/sh\n"
        f'printf "%s\\t%s\\t%s\\n" "$HERMES_HOME" "$RCLONE_CONFIG" "$*"'
        f" >> {invocation_log}\n"
        "cat\n"  # echo stdin → stdout
        "exit 0\n"
    )
    binary.chmod(0o755)
    return binary, invocation_log


@pytest.fixture
def gate_env(tmp_path: Path) -> dict:
    """Provide injectable gate roots and pre-create all known profile subdirs.

    Returns:
        Dict with keys:
            gate_root (str): substitutes /opt/data
            real_bin_dir (str): Path object for creating fake binaries
    """
    gate_root = tmp_path / "opt_data"
    for profile in ("coder", "daoyuan", "finance"):
        (gate_root / "profiles" / profile).mkdir(parents=True)

    real_bin_dir = tmp_path / "real_bins"
    real_bin_dir.mkdir()

    return {
        "gate_root": str(gate_root),
        "real_bin_dir_path": real_bin_dir,  # Path object for _make_fake_binary
        "real_bin_dir": str(real_bin_dir),  # str for _invoke_gate
    }


# ── sanity ───────────────────────────────────────────────────────────


class TestGateScriptExists:
    def test_gate_script_is_present(self) -> None:
        """profile-gate.sh must exist at docker/hermes/profile-gate.sh.

        This trivially-RED test is intentional: it fails until the Coding
        Agent creates the script.
        """
        assert GATE_SCRIPT.exists(), (
            f"profile-gate.sh not found at {GATE_SCRIPT}.  "
            "Create it as part of Phase 1 GREEN."
        )

    def test_gate_script_is_executable(self) -> None:
        """profile-gate.sh must be chmod +x."""
        assert GATE_SCRIPT.exists() and os.access(
            GATE_SCRIPT, os.X_OK
        ), f"{GATE_SCRIPT} is not executable."


# ── HERMES_HOME normalization / fail-closed ───────────────────────────


class TestHermesHomeFailClosed:
    """Unrecognised or missing HERMES_HOME must always exit 126 (Decision D4)."""

    def test_unset_hermes_home_exits_126(self, gate_env: dict) -> None:
        """Missing HERMES_HOME env var must trigger fail-closed exit 126."""
        env = {k: v for k, v in os.environ.items() if k != "HERMES_HOME"}
        env["HERMES_GATE_ROOT"] = gate_env["gate_root"]
        env["HERMES_REAL_BIN_DIR"] = gate_env["real_bin_dir"]
        _make_fake_binary(gate_env["real_bin_dir_path"], "himalaya")

        result = subprocess.run(
            ["bash", str(GATE_SCRIPT), "himalaya", "account", "list"],
            capture_output=True,
            text=True,
            env=env,
        )
        assert result.returncode == 126, (
            f"Expected exit 126 for unset HERMES_HOME, got {result.returncode}. "
            f"stderr={result.stderr!r}"
        )

    def test_empty_hermes_home_exits_126(self, gate_env: dict) -> None:
        """Empty string HERMES_HOME must trigger fail-closed exit 126."""
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], "himalaya")
        code, _, _ = _invoke_gate(
            "himalaya",
            ["account", "list"],
            hermes_home="",
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
        )
        assert code == 126
        assert (
            invlog.read_text() == ""
        ), "Real binary must not be called on empty HERMES_HOME"

    @pytest.mark.parametrize(
        "bad_suffix",
        [
            "/profiles/default",  # 'default' is not a real profile name
            "/profiles/unknown",  # arbitrary unknown name
        ],
    )
    def test_unknown_profile_path_exits_126(
        self, gate_env: dict, bad_suffix: str
    ) -> None:
        """HERMES_HOME pointing at a non-existent or reserved profile must exit 126."""
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], "himalaya")
        bad_home = gate_env["gate_root"] + bad_suffix
        code, _, _ = _invoke_gate(
            "himalaya",
            ["account", "list"],
            hermes_home=bad_home,
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
        )
        assert code == 126, f"Expected 126 for {bad_suffix!r}, got {code}"
        assert invlog.read_text() == "", "Real binary must not be called for bad home"

    def test_completely_foreign_path_exits_126(self, gate_env: dict) -> None:
        """HERMES_HOME outside of gate_root entirely must exit 126."""
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], "himalaya")
        code, _, _ = _invoke_gate(
            "himalaya",
            ["account", "list"],
            hermes_home="/tmp/fake_hermes_xyz",
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
        )
        assert code == 126
        assert invlog.read_text() == ""


class TestPathTraversal:
    """Path traversal via HERMES_HOME must never grant unexpected profile access."""

    def test_coder_dotdot_is_not_treated_as_default(self, gate_env: dict) -> None:
        """HERMES_HOME=.../profiles/coder/.. resolves to base dir but must be blocked.

        realpath normalises coder/.. to gate_root, which looks like the default
        profile.  The gate must reject any path that contains '..' before or
        after normalisation to prevent privilege escalation via prompt injection.
        """
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], "himalaya")
        traversal = gate_env["gate_root"] + "/profiles/coder/.."
        code, _, stderr = _invoke_gate(
            "himalaya",
            ["account", "list"],
            hermes_home=traversal,
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
        )
        assert code == 126, (
            f"Path traversal must be blocked (exit 126), got {code}. "
            f"stderr={stderr!r}"
        )
        assert (
            invlog.read_text() == ""
        ), "Real binary must NOT be called on traversal attempt"

    def test_daoyuan_dotdot_finance_is_blocked(self, gate_env: dict) -> None:
        """HERMES_HOME=.../profiles/daoyuan/../finance must not resolve to finance."""
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], "himalaya")
        traversal = gate_env["gate_root"] + "/profiles/daoyuan/../finance"
        code, _, _ = _invoke_gate(
            "himalaya",
            ["account", "list"],
            hermes_home=traversal,
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
        )
        assert code == 126
        assert invlog.read_text() == ""


# ── himalaya / ortie / dws: default pass-through ─────────────────────


class TestHimalayaOrtieDefaultPassthrough:
    """himalaya and ortie must fully pass through for the default (爱玛士) profile."""

    @pytest.mark.parametrize("tool", ["himalaya", "ortie"])
    def test_default_profile_calls_real_binary(self, gate_env: dict, tool: str) -> None:
        """Default profile must exec the real binary (not block it)."""
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], tool)
        code, _, _ = _invoke_gate(
            tool,
            ["account", "list"],
            hermes_home=gate_env["gate_root"],
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
        )
        assert code == 0
        assert (
            invlog.read_text() != ""
        ), f"Real {tool} must be called for default profile"

    @pytest.mark.parametrize("tool", ["himalaya", "ortie"])
    def test_default_profile_passes_exit_code_through(
        self, gate_env: dict, tool: str
    ) -> None:
        """Gate must forward the real binary's exit code unchanged."""
        _make_fake_binary(gate_env["real_bin_dir_path"], tool, exit_code=3)
        code, _, _ = _invoke_gate(
            tool,
            ["envelope", "list"],
            hermes_home=gate_env["gate_root"],
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
        )
        assert code == 3, f"Gate must forward exit code 3, got {code}"

    @pytest.mark.parametrize("tool", ["himalaya", "ortie"])
    def test_default_profile_passes_args_verbatim(
        self, gate_env: dict, tool: str
    ) -> None:
        """Gate must pass all original arguments to the real binary."""
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], tool)
        code, _, _ = _invoke_gate(
            tool,
            ["envelope", "list", "--account", "dlut", "--page-size", "5"],
            hermes_home=gate_env["gate_root"],
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
        )
        log = invlog.read_text()
        assert "envelope" in log
        assert "--account" in log
        assert "dlut" in log

    @pytest.mark.parametrize("tool", ["himalaya", "ortie"])
    def test_default_profile_pipes_stdin_to_real_binary(
        self, gate_env: dict, tool: str
    ) -> None:
        """Gate must connect stdin to the real binary (exec semantics)."""
        _make_stdin_echo_binary(gate_env["real_bin_dir_path"], tool)
        code, stdout, _ = _invoke_gate(
            tool,
            ["message", "send"],
            hermes_home=gate_env["gate_root"],
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
            stdin_text="hello from stdin",
        )
        assert "hello from stdin" in stdout

    @pytest.mark.parametrize("tool", ["himalaya", "ortie"])
    def test_default_profile_trailing_slash_calls_real_binary(
        self, gate_env: dict, tool: str
    ) -> None:
        """HERMES_HOME with trailing slash must still resolve to default profile."""
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], tool)
        code, _, _ = _invoke_gate(
            tool,
            ["account", "list"],
            hermes_home=gate_env["gate_root"] + "/",
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
        )
        assert code == 0
        assert (
            invlog.read_text() != ""
        ), "Trailing slash must not prevent default detection"


# ── himalaya / ortie / dws: non-default block ────────────────────────


class TestHimalayaOrtieNonDefaultBlock:
    """himalaya and ortie must be blocked for every non-default profile."""

    @pytest.mark.parametrize(
        "profile,tool",
        [
            ("coder", "himalaya"),
            ("daoyuan", "himalaya"),
            ("finance", "himalaya"),
            ("coder", "ortie"),
            ("daoyuan", "ortie"),
            ("finance", "ortie"),
        ],
    )
    def test_non_default_profile_exits_126(
        self, gate_env: dict, profile: str, tool: str
    ) -> None:
        """Non-default profiles must receive exit 126 and Chinese error on stderr."""
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], tool)
        profile_home = gate_env["gate_root"] + f"/profiles/{profile}"
        code, _, stderr = _invoke_gate(
            tool,
            ["account", "list"],
            hermes_home=profile_home,
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
        )
        assert code == 126, f"{tool} for profile={profile!r} must exit 126, got {code}"
        # Stderr must contain a Chinese unauthorised message.
        assert any(
            ch in stderr for ch in ("未授权", "不允许", "无权")
        ), f"stderr must contain Chinese unauthorised message, got: {stderr!r}"

    @pytest.mark.parametrize(
        "profile,tool",
        [
            ("coder", "himalaya"),
            ("daoyuan", "himalaya"),
            ("finance", "himalaya"),
            ("coder", "ortie"),
            ("daoyuan", "ortie"),
            ("finance", "ortie"),
        ],
    )
    def test_non_default_profile_does_not_call_real_binary(
        self, gate_env: dict, profile: str, tool: str
    ) -> None:
        """Real binary must never be invoked when the profile is blocked."""
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], tool)
        profile_home = gate_env["gate_root"] + f"/profiles/{profile}"
        _invoke_gate(
            tool,
            ["account", "list"],
            hermes_home=profile_home,
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
        )
        assert (
            invlog.read_text() == ""
        ), f"Real {tool} must NOT be called for profile={profile!r}"


# ── dws: default pass-through, non-default block ─────────────────────


class TestDwsGate:
    """dws (钉钉 CLI) has the same access model as himalaya/ortie."""

    def test_default_profile_calls_real_dws(self, gate_env: dict) -> None:
        """Default profile must exec the real dws binary."""
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], "dws")
        code, _, _ = _invoke_gate(
            "dws",
            ["auth", "status"],
            hermes_home=gate_env["gate_root"],
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
        )
        assert code == 0
        assert invlog.read_text() != "", "Real dws must be called for default profile"

    @pytest.mark.parametrize("profile", ["coder", "daoyuan", "finance"])
    def test_non_default_profile_exits_126_and_no_real_call(
        self, gate_env: dict, profile: str
    ) -> None:
        """Non-default profiles: dws must exit 126, real binary must not be called."""
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], "dws")
        profile_home = gate_env["gate_root"] + f"/profiles/{profile}"
        code, _, stderr = _invoke_gate(
            "dws",
            ["auth", "status"],
            hermes_home=profile_home,
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
        )
        assert code == 126
        assert (
            invlog.read_text() == ""
        ), f"Real dws must NOT be called for profile={profile!r}"
        assert any(
            ch in stderr for ch in ("未授权", "不允许", "无权")
        ), f"stderr must contain Chinese denial message, got: {stderr!r}"

    @pytest.mark.parametrize("profile", ["coder", "daoyuan", "finance"])
    def test_non_default_dws_does_not_modify_gate_root(
        self, gate_env: dict, profile: str, tmp_path: Path
    ) -> None:
        """Blocked dws call must leave the gate_root directory unchanged.

        This guards against prompt-injected paths that might try to write
        config into /opt/data or /opt/dws-config via side effects.
        """
        gate_root_path = Path(gate_env["gate_root"])
        # Snapshot the directory tree before the call.
        before = {str(p): p.stat().st_mtime for p in gate_root_path.rglob("*")}

        _make_fake_binary(gate_env["real_bin_dir_path"], "dws")
        profile_home = gate_env["gate_root"] + f"/profiles/{profile}"
        _invoke_gate(
            "dws",
            ["auth", "status"],
            hermes_home=profile_home,
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
        )

        after = {str(p): p.stat().st_mtime for p in gate_root_path.rglob("*")}
        new_files = set(after) - set(before)
        assert not new_files, f"dws must not write files in gate_root; got: {new_files}"


# ── rclone: default profile full pass-through ────────────────────────


class TestRcloneDefaultPassthrough:
    """rclone must pass through fully (including onedrive:) for default profile."""

    def test_default_calls_real_rclone(self, gate_env: dict) -> None:
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], "rclone")
        code, _, _ = _invoke_gate(
            "rclone",
            ["lsf", "gdrive:"],
            hermes_home=gate_env["gate_root"],
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
        )
        assert code == 0
        assert invlog.read_text() != ""

    def test_default_onedrive_colon_is_allowed(self, gate_env: dict) -> None:
        """Default profile must be allowed to access onedrive: without restriction."""
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], "rclone")
        code, _, _ = _invoke_gate(
            "rclone",
            ["lsf", "onedrive:"],
            hermes_home=gate_env["gate_root"],
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
        )
        assert code == 0
        assert invlog.read_text() != ""

    def test_default_config_flag_onedrive_path_is_allowed(self, gate_env: dict) -> None:
        """Default profile may use --config /opt/onedrive/rclone.conf."""
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], "rclone")
        code, _, _ = _invoke_gate(
            "rclone",
            ["--config", "/opt/onedrive/rclone.conf", "lsf", "onedrive:"],
            hermes_home=gate_env["gate_root"],
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
        )
        assert code == 0
        assert invlog.read_text() != ""


# ── rclone: non-default OneDrive blocking ────────────────────────────


class TestRcloneNonDefaultOneDriveBlock:
    """Non-default profiles must be blocked from accessing OneDrive.

    Decision D5: block onedrive: (all variants), --config /opt/onedrive*,
    RCLONE_CONFIG=/opt/onedrive*, RCLONE_CONFIG_ONEDRIVE_* env vars.
    """

    @pytest.mark.parametrize(
        "profile,extra_args,description",
        [
            ("coder", ["lsf", "onedrive:"], "bare onedrive: remote"),
            ("daoyuan", ["lsf", "onedrive:"], "daoyuan onedrive:"),
            ("finance", ["lsf", "onedrive:"], "finance onedrive:"),
            ("coder", ["lsf", "OneDrive:"], "capitalised OneDrive:"),
            ("coder", ["lsf", "ONEDRIVE:"], "all-caps ONEDRIVE:"),
            ("coder", ["lsf", ":onedrive:/path"], ":onedrive: (backend notation)"),
            (
                "coder",
                ["--config", "/opt/onedrive/rclone.conf", "lsf", "gdrive:"],
                "--config /opt/onedrive flag",
            ),
            (
                "coder",
                ["--config=/opt/onedrive/rclone.conf", "lsf", "gdrive:"],
                "--config=/opt/onedrive= flag",
            ),
        ],
    )
    def test_onedrive_access_is_blocked(
        self,
        gate_env: dict,
        profile: str,
        extra_args: list[str],
        description: str,
    ) -> None:
        """Every variant of OneDrive access must be blocked (exit 126) for non-default."""
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], "rclone")
        code, _, _ = _invoke_gate(
            "rclone",
            extra_args,
            hermes_home=gate_env["gate_root"] + f"/profiles/{profile}",
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
        )
        assert (
            code == 126
        ), f"Expected exit 126 for {description} (profile={profile}), got {code}"
        assert (
            invlog.read_text() == ""
        ), f"Real rclone must NOT be called: {description}"

    def test_inherited_onedrive_rclone_config_does_not_block_gdrive(
        self, gate_env: dict
    ) -> None:
        """Inherited RCLONE_CONFIG=/opt/onedrive/... must NOT block gdrive: access.

        D5: when a non-default profile inherits RCLONE_CONFIG pointing at the
        OneDrive config, the gate must override it to the shared config path and
        pass through -- NOT deny the call.  Blocking here is the wrong behavior
        and prevents coder from using gdrive: (the only rclone path it needs).

        Contract:
          - exit code must NOT be 126 (gate must not deny)
          - real rclone binary must be called
          - TSV column 2 (RCLONE_CONFIG) must equal gate_root/rclone/rclone.conf
          - /opt/onedrive/rclone.conf must NOT appear as the logged RCLONE_CONFIG
        """
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], "rclone")
        code, _, stderr = _invoke_gate(
            "rclone",
            ["lsf", "gdrive:"],
            hermes_home=gate_env["gate_root"] + "/profiles/coder",
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
            extra_env={"RCLONE_CONFIG": "/opt/onedrive/rclone.conf"},
        )
        assert code != 126, (
            "Inherited RCLONE_CONFIG pointing at OneDrive must NOT block gdrive: "
            f"access; exit={code}, stderr={stderr!r}"
        )
        log = invlog.read_text()
        assert log != "", "Real rclone must be called (gdrive: is allowed for coder)"
        expected_config = gate_env["gate_root"] + "/rclone/rclone.conf"
        first_line = log.splitlines()[0]
        cols = first_line.split("\t")
        assert (
            len(cols) >= 2
        ), f"Invocation log must have at least 2 TSV columns, got: {first_line!r}"
        assert cols[1] == expected_config, (
            f"Gate must override RCLONE_CONFIG to shared config; "
            f"got: {cols[1]!r}, expected: {expected_config!r}"
        )
        assert (
            "/opt/onedrive/rclone.conf" not in log
        ), "Inherited OneDrive config path must NOT appear as RCLONE_CONFIG in log"

    def test_rclone_config_onedrive_star_env_is_blocked(self, gate_env: dict) -> None:
        """Any RCLONE_CONFIG_ONEDRIVE_* env var must block the call."""
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], "rclone")
        code, _, _ = _invoke_gate(
            "rclone",
            ["listremotes"],
            hermes_home=gate_env["gate_root"] + "/profiles/coder",
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
            extra_env={"RCLONE_CONFIG_ONEDRIVE_TYPE": "onedrive"},
        )
        assert code == 126
        assert invlog.read_text() == ""


# ── rclone: non-default gdrive: allowed with forced config ────────────


class TestRcloneNonDefaultGdriveAllowed:
    """Non-default profiles may access gdrive: but config must be forced to shared path.

    Decision D5: non-default + gdrive: → force RCLONE_CONFIG to
    $HERMES_GATE_ROOT/rclone/rclone.conf and pass through.
    """

    @pytest.mark.parametrize("profile", ["coder", "daoyuan", "finance"])
    def test_non_default_gdrive_calls_real_rclone(
        self, gate_env: dict, profile: str
    ) -> None:
        """Non-default profile accessing gdrive: must call the real binary."""
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], "rclone")
        code, _, stderr = _invoke_gate(
            "rclone",
            ["copy", "gdrive:/paper.pdf", "."],
            hermes_home=gate_env["gate_root"] + f"/profiles/{profile}",
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
        )
        assert code != 126, (
            f"gdrive: must NOT be blocked for profile={profile!r}. "
            f"stderr={stderr!r}"
        )
        assert invlog.read_text() != "", "Real rclone must be called for gdrive: access"

    @pytest.mark.parametrize("profile", ["coder", "daoyuan", "finance"])
    def test_non_default_gdrive_forces_shared_rclone_config(
        self, gate_env: dict, profile: str
    ) -> None:
        """rclone call for gdrive: must have RCLONE_CONFIG overridden to shared config.

        This prevents the coder profile from accidentally using the OneDrive
        config that only 爱玛士 has access to.
        """
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], "rclone")
        _invoke_gate(
            "rclone",
            ["copy", "gdrive:/paper.pdf", "."],
            hermes_home=gate_env["gate_root"] + f"/profiles/{profile}",
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
        )
        log = invlog.read_text()
        assert log != "", "Real rclone must be called for gdrive: access"
        expected_config = gate_env["gate_root"] + "/rclone/rclone.conf"
        # Fake binary protocol: each line is TSV  HERMES_HOME\tRCLONE_CONFIG\t<args>
        first_line = log.splitlines()[0]
        cols = first_line.split("\t")
        assert (
            len(cols) >= 2
        ), f"Invocation log must have at least 2 TSV columns, got: {first_line!r}"
        assert cols[1] == expected_config, (
            f"Column 2 (RCLONE_CONFIG) must be forced to shared config for "
            f"profile={profile!r}. got: {cols[1]!r}, expected: {expected_config!r}"
        )

    @pytest.mark.parametrize("profile", ["coder", "daoyuan", "finance"])
    def test_non_default_gdrive_with_attacker_config_is_overridden(
        self, gate_env: dict, profile: str
    ) -> None:
        """Even if RCLONE_CONFIG is set to a non-onedrive path, gdrive: forces shared cfg."""
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], "rclone")
        _invoke_gate(
            "rclone",
            ["copy", "gdrive:/paper.pdf", "."],
            hermes_home=gate_env["gate_root"] + f"/profiles/{profile}",
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
            extra_env={"RCLONE_CONFIG": "/some/other/rclone.conf"},
        )
        log = invlog.read_text()
        assert log != "", "Real rclone must be called even with attacker RCLONE_CONFIG"
        expected_config = gate_env["gate_root"] + "/rclone/rclone.conf"
        # Fake binary protocol: each line is TSV  HERMES_HOME\tRCLONE_CONFIG\t<args>
        first_line = log.splitlines()[0]
        cols = first_line.split("\t")
        assert (
            len(cols) >= 2
        ), f"Invocation log must have at least 2 TSV columns, got: {first_line!r}"
        assert cols[1] == expected_config, (
            f"Gate must override attacker-supplied RCLONE_CONFIG for profile={profile!r}. "
            f"got: {cols[1]!r}, expected: {expected_config!r}"
        )
        assert "/some/other/rclone.conf" not in log, (
            f"Attacker config path must NOT appear anywhere in the log for "
            f"profile={profile!r}. log: {log!r}"
        )

    def test_coder_gdrive_unrelated_onedrive_substring_in_env_is_allowed(
        self, gate_env: dict
    ) -> None:
        """Unrelated env vars containing 'onedrive' as substring must NOT block gdrive:.

        A casual mention of "onedrive" in a note, description, or comment env var
        is not an OneDrive access attempt.  The gate must only block explicit
        OneDrive access signals (onedrive: args, --config /opt/onedrive*,
        RCLONE_CONFIG_ONEDRIVE_*), not any env var that happens to mention the word.

        Contract:
          - exit code must NOT be 126
          - real rclone binary must be called
          - RCLONE_CONFIG (TSV col 2) must be forced to the shared path
        """
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], "rclone")
        code, _, stderr = _invoke_gate(
            "rclone",
            ["lsf", "gdrive:"],
            hermes_home=gate_env["gate_root"] + "/profiles/coder",
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
            extra_env={"SOME_NOTE": "see onedrive folder for reference"},
        )
        assert code != 126, (
            "Unrelated env SOME_NOTE containing 'onedrive' substring must NOT "
            f"block coder gdrive: access; exit={code}, stderr={stderr!r}"
        )
        log = invlog.read_text()
        assert log != "", "Real rclone must be called for gdrive: access"
        expected_config = gate_env["gate_root"] + "/rclone/rclone.conf"
        first_line = log.splitlines()[0]
        cols = first_line.split("\t")
        assert (
            len(cols) >= 2
        ), f"Invocation log must have at least 2 TSV columns, got: {first_line!r}"
        assert cols[1] == expected_config, (
            f"RCLONE_CONFIG must be forced to shared config; "
            f"got: {cols[1]!r}, expected: {expected_config!r}"
        )

    def test_coder_listremotes_with_inherited_onedrive_config_is_allowed(
        self, gate_env: dict
    ) -> None:
        """listremotes with inherited RCLONE_CONFIG=/opt/onedrive/... must be allowed.

        REJECTED: do NOT block listremotes solely because RCLONE_CONFIG was
        inherited.  The gate must override the inherited config to the shared
        path and pass through, so the caller sees the correct remotes.

        Contract:
          - exit code must NOT be 126 (gate must not deny)
          - real rclone binary must be called
          - TSV column 2 (RCLONE_CONFIG) must equal gate_root/rclone/rclone.conf
          - /opt/onedrive/rclone.conf must NOT appear as the logged RCLONE_CONFIG
        """
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], "rclone")
        code, _, stderr = _invoke_gate(
            "rclone",
            ["listremotes"],
            hermes_home=gate_env["gate_root"] + "/profiles/coder",
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
            extra_env={"RCLONE_CONFIG": "/opt/onedrive/rclone.conf"},
        )
        assert code != 126, (
            "listremotes with inherited OneDrive RCLONE_CONFIG must be allowed "
            f"(shared config override expected); exit={code}, stderr={stderr!r}"
        )
        log = invlog.read_text()
        assert log != "", "Real rclone must be called for listremotes"
        expected_config = gate_env["gate_root"] + "/rclone/rclone.conf"
        first_line = log.splitlines()[0]
        cols = first_line.split("\t")
        assert (
            len(cols) >= 2
        ), f"Invocation log must have at least 2 TSV columns, got: {first_line!r}"
        assert cols[1] == expected_config, (
            f"RCLONE_CONFIG must be forced to shared config for listremotes; "
            f"got: {cols[1]!r}, expected: {expected_config!r}"
        )
        assert (
            "/opt/onedrive/rclone.conf" not in log
        ), "Inherited OneDrive config path must NOT appear as RCLONE_CONFIG in log"


# ── rclone: non-default --config flag must be stripped ───────────────


class TestRcloneNonDefaultConfigFlagStripping:
    """Non-default profiles: caller-supplied --config flag must be stripped from argv.

    Phase 1 Battle Round 2 RED (Decision D5 follow-up):

    Forcing RCLONE_CONFIG via the environment is *insufficient*.  The rclone
    binary honours a --config flag on the command line *over* the env var, and
    when two --config flags exist the last one wins.  So a non-default profile
    can bypass the shared-config enforcement simply by passing
    ``--config /tmp/anything.conf`` alongside a ``gdrive:`` argument.

    The gate MUST therefore strip any caller-supplied ``--config <path>`` or
    ``--config=<path>`` from argv *before* exec-ing the real binary.  The
    enforced RCLONE_CONFIG env var is then the only config signal the binary
    sees.

    Covered here:
      - space form:  ``--config /tmp/neutral-attacker.conf``
      - equals form: ``--config=/tmp/neutral-attacker.conf``
      - all three non-default profiles: coder, daoyuan, finance

    NOT covered here (out-of-scope, parked):
      - RCLONE_CONFIG_<ALIAS>_TYPE=onedrive env-remote bypass (D3 residual)
      - false deny when a gdrive path merely contains the substring "onedrive"

    Existing deny-tests for ``--config /opt/onedrive/rclone.conf`` (which
    already exit 126) are in TestRcloneNonDefaultOneDriveBlock and are
    intentionally left untouched.
    """

    # A neutral (non-onedrive) path that must be stripped but not denied.
    _ATTACKER_CONF = "/tmp/neutral-attacker.conf"

    @pytest.mark.parametrize("profile", ["coder", "daoyuan", "finance"])
    def test_space_config_flag_absent_from_invocation(
        self, gate_env: dict, profile: str
    ) -> None:
        """rclone --config /tmp/neutral-attacker.conf lsf gdrive: for non-default
        profile must NOT forward the caller path in argv.

        RED contract (all four assertions must hold after GREEN):
          1. Exit code must NOT be 126 -- this is not a deny path.
          2. Real binary must be called.
          3. TSV column 2 (RCLONE_CONFIG) must equal gate_root/rclone/rclone.conf.
          4. Caller config path must be ABSENT from the entire invocation log.

        Assertions 1-3 already pass with the current gate; assertion 4 is the
        RED-locking one: the gate forwards ``$@`` unchanged so the caller path
        appears in the args column (TSV col 3) of the fake-binary log.
        """
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], "rclone")
        profile_home = gate_env["gate_root"] + f"/profiles/{profile}"
        code, _, stderr = _invoke_gate(
            "rclone",
            ["--config", self._ATTACKER_CONF, "lsf", "gdrive:"],
            hermes_home=profile_home,
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
        )
        # Assertion 1: neutral --config path is not in the deny list → must not be blocked.
        assert code != 126, (
            f"--config {self._ATTACKER_CONF!r} lsf gdrive: must NOT be denied "
            f"for profile={profile!r}; exit={code}, stderr={stderr!r}"
        )
        log = invlog.read_text()
        # Assertion 2: gate must call the real binary.
        assert log != "", "Real rclone must be called"
        expected_config = gate_env["gate_root"] + "/rclone/rclone.conf"
        first_line = log.splitlines()[0]
        cols = first_line.split("\t")
        assert (
            len(cols) >= 2
        ), f"Invocation log must have at least 2 TSV columns, got: {first_line!r}"
        # Assertion 3: environment override must land correctly.
        assert cols[1] == expected_config, (
            f"TSV col 2 (RCLONE_CONFIG) must be forced to shared config for "
            f"profile={profile!r}; got: {cols[1]!r}, expected: {expected_config!r}"
        )
        # Assertion 4 (RED-locking): the caller path must NOT appear anywhere in
        # the forwarded argv recorded by the fake binary.  Currently the gate
        # calls ``exec_real rclone "$@"`` without stripping --config, so this
        # assertion fails: the path is present in TSV col 3 (the $* field).
        assert self._ATTACKER_CONF not in log, (
            f"Caller --config path must be ABSENT from the invocation log for "
            f"profile={profile!r}; full log: {log!r}"
        )

    @pytest.mark.parametrize("profile", ["coder", "daoyuan", "finance"])
    def test_equals_config_flag_absent_from_invocation(
        self, gate_env: dict, profile: str
    ) -> None:
        """rclone --config=/tmp/neutral-attacker.conf lsf gdrive: for non-default
        profile must NOT forward the caller path in argv (equals form).

        Same four-assertion contract as the space form; the equals syntax
        ``--config=<path>`` must be stripped just as ``--config <path>`` is.
        """
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], "rclone")
        profile_home = gate_env["gate_root"] + f"/profiles/{profile}"
        flag = f"--config={self._ATTACKER_CONF}"
        code, _, stderr = _invoke_gate(
            "rclone",
            [flag, "lsf", "gdrive:"],
            hermes_home=profile_home,
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
        )
        # Assertion 1.
        assert code != 126, (
            f"--config={self._ATTACKER_CONF!r} lsf gdrive: must NOT be denied "
            f"for profile={profile!r}; exit={code}, stderr={stderr!r}"
        )
        log = invlog.read_text()
        # Assertion 2.
        assert log != "", "Real rclone must be called"
        expected_config = gate_env["gate_root"] + "/rclone/rclone.conf"
        first_line = log.splitlines()[0]
        cols = first_line.split("\t")
        assert (
            len(cols) >= 2
        ), f"Invocation log must have at least 2 TSV columns, got: {first_line!r}"
        # Assertion 3.
        assert cols[1] == expected_config, (
            f"TSV col 2 (RCLONE_CONFIG) must be forced to shared config for "
            f"profile={profile!r}; got: {cols[1]!r}, expected: {expected_config!r}"
        )
        # Assertion 4 (RED-locking): equals form forwarded verbatim → path visible.
        assert self._ATTACKER_CONF not in log, (
            f"Caller --config= path must be ABSENT from the invocation log for "
            f"profile={profile!r}; full log: {log!r}"
        )

    def test_default_profile_space_config_flag_passes_through(
        self, gate_env: dict
    ) -> None:
        """Default profile must pass --config /tmp/neutral-attacker.conf through unchanged.

        The default profile is unrestricted; the caller path MUST appear in the
        forwarded argv.  This test stays GREEN with the current implementation
        and must remain GREEN after the stripping fix.
        """
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], "rclone")
        code, _, stderr = _invoke_gate(
            "rclone",
            ["--config", self._ATTACKER_CONF, "lsf", "gdrive:"],
            hermes_home=gate_env["gate_root"],
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
        )
        assert (
            code == 0
        ), f"Default profile must not block --config flag; exit={code}, stderr={stderr!r}"
        log = invlog.read_text()
        assert log != "", "Real rclone must be called for default profile"
        # Default profile must NOT strip the flag; path must be in the log.
        assert (
            self._ATTACKER_CONF in log
        ), f"Default profile must pass --config path through unchanged; log: {log!r}"

    def test_default_profile_equals_config_flag_passes_through(
        self, gate_env: dict
    ) -> None:
        """Default profile must pass --config=/tmp/neutral-attacker.conf through unchanged.

        Equals form of the previous test.  Both must stay GREEN after the
        non-default stripping fix is applied.
        """
        _, invlog = _make_fake_binary(gate_env["real_bin_dir_path"], "rclone")
        flag = f"--config={self._ATTACKER_CONF}"
        code, _, stderr = _invoke_gate(
            "rclone",
            [flag, "lsf", "gdrive:"],
            hermes_home=gate_env["gate_root"],
            gate_root=gate_env["gate_root"],
            real_bin_dir=gate_env["real_bin_dir"],
        )
        assert (
            code == 0
        ), f"Default profile must not block --config= flag; exit={code}, stderr={stderr!r}"
        log = invlog.read_text()
        assert log != "", "Real rclone must be called for default profile"
        assert (
            self._ATTACKER_CONF in log
        ), f"Default profile must pass --config= path through unchanged; log: {log!r}"
