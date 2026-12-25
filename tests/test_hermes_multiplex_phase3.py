"""Phase 3 + D3-revised RED tests: agents/hermes/*.yaml manifests, render_agents.py
command rendering, rendered docker-compose.yml, and scripts/start.sh multiplex wiring.

Every test here is expected to FAIL (RED) on the current production tree.
Failures indicate missing Phase 3 / D3-revised behaviour, not test-infrastructure
problems.

Phase 3 contract (with D3 revised, 2026-12-24):
  default.yaml: HERMES_MULTIPLEX_OWNER="1" in env; gitcode, paper-queue,
    repo-issue-intake in mounts; no HERMES_SKIP_INIT; no GH_CONFIG_DIR.
  coder.yaml: HERMES_SKIP_INIT="1" in env; command exactly "sleep infinity"
    (D3 revised: kanban dispatch moves to hermes root gateway, coder becomes a
    standby container); keep email-mask, dws-off, no onedrive, no dws mount;
    keep gitcode/myagentdata/zotero-data/team-skills.
  daoyuan.yaml: HERMES_SKIP_INIT="1" in env; command "sleep infinity";
    keep email-mask, dws-off, no onedrive.
  finance.yaml: HERMES_SKIP_INIT="1" in env; command "sleep infinity";
    still no gitcode bundle/mount; no GH_CONFIG_DIR.
  Rendered docker-compose.yml reflects the above after regeneration.
  scripts/render_agents.py: a command that starts with "kanban daemon" must
    not have "--profile <name>" spliced in by the renderer (kept as a renderer
    unit test even though production no longer uses kanban daemon).
  scripts/start.sh:
    - auth-change restart does NOT include hermes-daoyuan or hermes-finance.
    - coder MCP restart targets hermes, not hermes-coder.
    - daoyuan cron.wrap_response restart targets hermes, not hermes-daoyuan.
    - daoyuan paper-queue MCP restart targets hermes, not hermes-daoyuan.
    - server-monitoring-digest cron list/create for coder uses hermes, not hermes-coder.
    - daoyuan cron remove/create/edit target hermes, not hermes-daoyuan.
    - daoyuan readiness check targets hermes, not hermes-daoyuan.

Run:
    uv run --with pytest --with pyyaml pytest tests/test_hermes_multiplex_phase3.py -v
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
AGENTS_DIR = REPO_ROOT / "agents" / "hermes"
COMPOSE_PATH = REPO_ROOT / "docker-compose.yml"
START_SH = (REPO_ROOT / "scripts" / "start.sh").read_text(encoding="utf-8")


def _load_render_agents():
    """Load render_agents module by path so it is importable without install."""
    spec = importlib.util.spec_from_file_location(
        "render_agents_phase3",
        REPO_ROOT / "scripts" / "render_agents.py",
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


render_agents = _load_render_agents()


def _load_manifest(name: str) -> dict:
    """Load one agent YAML file."""
    return yaml.safe_load((AGENTS_DIR / f"{name}.yaml").read_text(encoding="utf-8"))


def _compose_env(service: str) -> list[str]:
    """Return the environment list for a compose service as strings."""
    compose = yaml.safe_load(COMPOSE_PATH.read_text(encoding="utf-8"))
    return [str(item) for item in compose["services"][service].get("environment", [])]


def _compose_command(service: str) -> str:
    """Return the command string for a compose service."""
    compose = yaml.safe_load(COMPOSE_PATH.read_text(encoding="utf-8"))
    return str(compose["services"][service].get("command", ""))


def _compose_volumes(service: str) -> list[str]:
    """Return the volume list for a compose service."""
    compose = yaml.safe_load(COMPOSE_PATH.read_text(encoding="utf-8"))
    return [str(v) for v in compose["services"][service].get("volumes", [])]


# ── Source manifest tests ────────────────────────────────────────────────────


class TestDefaultManifest:
    """agents/hermes/default.yaml must have Phase 3 multiplex-owner values."""

    def test_has_multiplex_owner_env(self):
        """HERMES_MULTIPLEX_OWNER must be set so entrypoint-wrapper enters multiplex mode."""
        agent = _load_manifest("default")
        env = agent.get("env") or {}
        assert (
            "HERMES_MULTIPLEX_OWNER" in env
        ), "default.yaml must set HERMES_MULTIPLEX_OWNER: '1' in env"
        assert (
            env["HERMES_MULTIPLEX_OWNER"] == "1"
        ), f"expected '1', got {env['HERMES_MULTIPLEX_OWNER']!r}"

    def test_has_gitcode_mount(self):
        """hermes (default) must mount gitcode so the multiplex gateway can serve coder/daoyuan."""
        agent = _load_manifest("default")
        mounts = agent.get("mounts") or []
        assert "gitcode" in mounts, (
            "default.yaml mounts must include 'gitcode' — required by the multiplex gateway "
            "to manage coder and daoyuan profiles that use gitcode"
        )

    def test_has_paper_queue_mount(self):
        """hermes (default) must mount paper-queue skill for the multiplex gateway."""
        agent = _load_manifest("default")
        mounts = agent.get("mounts") or []
        assert "paper-queue" in mounts, (
            "default.yaml mounts must include 'paper-queue' — the skill is served to daoyuan "
            "through the multiplex gateway running in hermes"
        )

    def test_has_repo_issue_intake_mount(self):
        """hermes (default) must mount repo-issue-intake for the multiplex gateway."""
        agent = _load_manifest("default")
        mounts = agent.get("mounts") or []
        assert "repo-issue-intake" in mounts, (
            "default.yaml mounts must include 'repo-issue-intake' — daoyuan's issue filing "
            "skill is served by the multiplex gateway"
        )

    def test_does_not_set_hermes_skip_init(self):
        """default is the multiplex owner; it must NOT skip init."""
        agent = _load_manifest("default")
        env = agent.get("env") or {}
        assert "HERMES_SKIP_INIT" not in env, (
            "default.yaml must not set HERMES_SKIP_INIT — the multiplex owner runs the "
            "full entrypoint with s6 and gateway initialisation"
        )

    def test_does_not_set_gh_config_dir(self):
        """GH_CONFIG_DIR stays on daoyuan only; default must not set it."""
        agent = _load_manifest("default")
        env = agent.get("env") or {}
        assert "GH_CONFIG_DIR" not in env, (
            "GH_CONFIG_DIR must not appear in default.yaml env — it is daoyuan-only "
            "and must not grant the default profile full gh write access"
        )


class TestCoderManifest:
    """agents/hermes/coder.yaml must have D3-revised standby values."""

    def test_has_skip_init_env(self):
        """hermes-coder runs sleep infinity; it must skip s6 init."""
        agent = _load_manifest("coder")
        env = agent.get("env") or {}
        assert "HERMES_SKIP_INIT" in env, (
            "coder.yaml must set HERMES_SKIP_INIT: '1' in env so entrypoint-wrapper "
            "skips s6 init for sleep infinity mode"
        )
        assert (
            env["HERMES_SKIP_INIT"] == "1"
        ), f"expected '1', got {env['HERMES_SKIP_INIT']!r}"

    def test_command_is_sleep_infinity(self):
        """hermes-coder must run 'sleep infinity' under D3 revised.

        D3 revised (2026-12-24): kanban dispatch moves to the hermes root gateway.
        hermes-coder becomes a standby container like daoyuan/finance: it stays up
        for exec/debug but runs no gateway and no daemon.
        """
        agent = _load_manifest("coder")
        cmd = agent.get("command", "")
        assert cmd == "sleep infinity", (
            f"coder.yaml command must be 'sleep infinity' (D3 revised), "
            f"got {cmd!r}.  Remove the 'kanban daemon' command from coder.yaml."
        )

    def test_command_is_not_gateway_run(self):
        """hermes-coder runs sleep infinity, not the Hermes gateway."""
        agent = _load_manifest("coder")
        cmd = agent.get("command", "gateway run")
        assert not cmd.startswith(
            "gateway"
        ), f"coder.yaml command must not start with 'gateway': {cmd!r}"

    def test_keeps_email_mask(self):
        """Email credentials are default-only; coder must keep the email-mask mount."""
        agent = _load_manifest("coder")
        mounts = agent.get("mounts") or []
        assert "email-mask" in mounts, "coder.yaml must keep email-mask mount"

    def test_keeps_dws_off_bundle(self):
        """DWS token is default-only; coder must keep the dws-off bundle."""
        agent = _load_manifest("coder")
        bundles = agent.get("bundles") or []
        assert "dws-off" in bundles, "coder.yaml must keep dws-off bundle"

    def test_has_no_onedrive_in_mounts(self):
        """OneDrive is default-only; coder must NOT mount it."""
        agent = _load_manifest("coder")
        mounts = agent.get("mounts") or []
        assert "onedrive" not in mounts, "coder.yaml must not list 'onedrive' in mounts"

    def test_keeps_gitcode_mount(self):
        """coder workers need gitcode; the mount must be present."""
        agent = _load_manifest("coder")
        mounts = agent.get("mounts") or []
        assert "gitcode" in mounts, "coder.yaml must keep 'gitcode' in mounts"

    def test_keeps_myagentdata_mount(self):
        agent = _load_manifest("coder")
        mounts = agent.get("mounts") or []
        assert "myagentdata" in mounts, "coder.yaml must keep 'myagentdata' in mounts"

    def test_keeps_team_skills_mount(self):
        agent = _load_manifest("coder")
        mounts = agent.get("mounts") or []
        assert "team-skills" in mounts, "coder.yaml must keep 'team-skills' in mounts"


class TestDaoyuanManifest:
    """agents/hermes/daoyuan.yaml must have Phase 3 standby values."""

    def test_has_skip_init_env(self):
        """daoyuan no longer runs its own gateway; entrypoint must skip s6 init."""
        agent = _load_manifest("daoyuan")
        env = agent.get("env") or {}
        assert (
            "HERMES_SKIP_INIT" in env
        ), "daoyuan.yaml must set HERMES_SKIP_INIT: '1' in env"
        assert (
            env["HERMES_SKIP_INIT"] == "1"
        ), f"expected '1', got {env['HERMES_SKIP_INIT']!r}"

    def test_command_is_sleep_infinity(self):
        """daoyuan container stays up for exec/debug but runs no gateway."""
        agent = _load_manifest("daoyuan")
        cmd = agent.get("command", "")
        assert (
            cmd == "sleep infinity"
        ), f"daoyuan.yaml command must be 'sleep infinity', got {cmd!r}"

    def test_command_is_not_gateway_run(self):
        """daoyuan's gateway is now served by the hermes multiplex container."""
        agent = _load_manifest("daoyuan")
        cmd = agent.get("command", "gateway run")
        assert not cmd.startswith(
            "gateway"
        ), f"daoyuan.yaml command must not start with 'gateway': {cmd!r}"

    def test_keeps_email_mask(self):
        agent = _load_manifest("daoyuan")
        mounts = agent.get("mounts") or []
        assert "email-mask" in mounts, "daoyuan.yaml must keep email-mask"

    def test_has_no_onedrive_in_mounts(self):
        agent = _load_manifest("daoyuan")
        mounts = agent.get("mounts") or []
        assert "onedrive" not in mounts, "daoyuan.yaml must not mount onedrive"


class TestFinanceManifest:
    """agents/hermes/finance.yaml must have Phase 3 standby values."""

    def test_has_skip_init_env(self):
        """finance no longer runs its own gateway; entrypoint must skip s6 init."""
        agent = _load_manifest("finance")
        env = agent.get("env") or {}
        assert (
            "HERMES_SKIP_INIT" in env
        ), "finance.yaml must set HERMES_SKIP_INIT: '1' in env"
        assert (
            env["HERMES_SKIP_INIT"] == "1"
        ), f"expected '1', got {env['HERMES_SKIP_INIT']!r}"

    def test_command_is_sleep_infinity(self):
        """finance container stays up for exec/debug but runs no gateway."""
        agent = _load_manifest("finance")
        cmd = agent.get("command", "")
        assert (
            cmd == "sleep infinity"
        ), f"finance.yaml command must be 'sleep infinity', got {cmd!r}"

    def test_command_is_not_gateway_run(self):
        """finance's gateway is now served by the hermes multiplex container."""
        agent = _load_manifest("finance")
        cmd = agent.get("command", "gateway run")
        assert not cmd.startswith(
            "gateway"
        ), f"finance.yaml command must not start with 'gateway': {cmd!r}"

    def test_has_no_gitcode_bundle(self):
        """finance must not get gitcode credentials — isolation requirement."""
        agent = _load_manifest("finance")
        bundles = agent.get("bundles") or []
        assert (
            "gitcode" not in bundles
        ), "finance.yaml must not include 'gitcode' bundle"

    def test_has_no_gitcode_mount(self):
        """finance must not mount the gitcode config directory."""
        agent = _load_manifest("finance")
        mounts = agent.get("mounts") or []
        assert "gitcode" not in mounts, "finance.yaml must not list 'gitcode' in mounts"

    def test_has_no_gh_config_dir(self):
        """GH_CONFIG_DIR must not appear in finance — daoyuan-only capability."""
        agent = _load_manifest("finance")
        env = agent.get("env") or {}
        assert "GH_CONFIG_DIR" not in env, "finance.yaml must not set GH_CONFIG_DIR"

    def test_keeps_email_mask(self):
        agent = _load_manifest("finance")
        mounts = agent.get("mounts") or []
        assert "email-mask" in mounts, "finance.yaml must keep email-mask"

    def test_has_no_onedrive_in_mounts(self):
        agent = _load_manifest("finance")
        mounts = agent.get("mounts") or []
        assert "onedrive" not in mounts, "finance.yaml must not mount onedrive"


# ── Rendered docker-compose.yml tests ───────────────────────────────────────


class TestRenderedCompose:
    """docker-compose.yml must reflect Phase 3 values after render_agents.py regenerates it.

    These tests fail in RED because the compose has not been regenerated yet.
    """

    def test_hermes_has_multiplex_owner_env(self):
        """hermes service must carry HERMES_MULTIPLEX_OWNER=1 after regeneration."""
        env = _compose_env("hermes")
        assert (
            "HERMES_MULTIPLEX_OWNER=1" in env
        ), "Generated compose: hermes environment must include HERMES_MULTIPLEX_OWNER=1"

    def test_hermes_coder_has_skip_init_env(self):
        """hermes-coder service must carry HERMES_SKIP_INIT=1 after regeneration."""
        env = _compose_env("hermes-coder")
        assert (
            "HERMES_SKIP_INIT=1" in env
        ), "Generated compose: hermes-coder environment must include HERMES_SKIP_INIT=1"

    def test_hermes_coder_command_is_sleep_infinity(self):
        """hermes-coder service must run 'sleep infinity' (D3 revised, not kanban daemon)."""
        cmd = _compose_command("hermes-coder")
        assert cmd == "sleep infinity", (
            f"Generated compose: hermes-coder command must be 'sleep infinity' "
            f"(D3 revised — dispatcher moves to hermes root gateway), got {cmd!r}"
        )

    def test_hermes_coder_command_has_no_profile_flag(self):
        """render_agents.py must not splice --profile coder into the coder command."""
        cmd = _compose_command("hermes-coder")
        assert "--profile coder" not in cmd, (
            f"The hermes-coder command must not contain '--profile coder'; "
            f"HERMES_PROFILE=coder in the environment is sufficient. Got: {cmd!r}"
        )

    def test_hermes_daoyuan_has_skip_init_env(self):
        """hermes-daoyuan service must carry HERMES_SKIP_INIT=1 after regeneration."""
        env = _compose_env("hermes-daoyuan")
        assert (
            "HERMES_SKIP_INIT=1" in env
        ), "Generated compose: hermes-daoyuan environment must include HERMES_SKIP_INIT=1"

    def test_hermes_daoyuan_command_is_sleep_infinity(self):
        """hermes-daoyuan must run sleep infinity, not a gateway."""
        cmd = _compose_command("hermes-daoyuan")
        assert cmd == "sleep infinity", (
            f"Generated compose: hermes-daoyuan command must be 'sleep infinity', "
            f"got {cmd!r}"
        )

    def test_hermes_finance_has_skip_init_env(self):
        """hermes-finance service must carry HERMES_SKIP_INIT=1 after regeneration."""
        env = _compose_env("hermes-finance")
        assert (
            "HERMES_SKIP_INIT=1" in env
        ), "Generated compose: hermes-finance environment must include HERMES_SKIP_INIT=1"

    def test_hermes_finance_command_is_sleep_infinity(self):
        """hermes-finance must run sleep infinity, not a gateway."""
        cmd = _compose_command("hermes-finance")
        assert cmd == "sleep infinity", (
            f"Generated compose: hermes-finance command must be 'sleep infinity', "
            f"got {cmd!r}"
        )

    def test_hermes_mounts_gitcode(self):
        """hermes (default) must mount gitcode after regeneration."""
        volumes = _compose_volumes("hermes")
        assert any(
            "/.gitcode:/opt/gitcode-config" in v for v in volumes
        ), "Generated compose: hermes volumes must include the gitcode mount"

    def test_hermes_mounts_paper_queue_skill(self):
        """hermes (default) must mount the paper-queue skill after regeneration."""
        volumes = _compose_volumes("hermes")
        assert any(
            "./skills/paper-queue:/opt/hermes-skills/paper-queue:ro" in v
            for v in volumes
        ), "Generated compose: hermes volumes must include the paper-queue skill mount"

    def test_hermes_mounts_repo_issue_intake_skill(self):
        """hermes (default) must mount the repo-issue-intake skill after regeneration."""
        volumes = _compose_volumes("hermes")
        assert any(
            "./skills/repo-issue-intake:/opt/hermes-skills/repo-issue-intake:ro" in v
            for v in volumes
        ), "Generated compose: hermes volumes must include the repo-issue-intake skill mount"

    def test_hermes_finance_has_no_gitcode_env(self):
        """finance must still not receive GITCODE_TOKEN — isolation must hold."""
        env = _compose_env("hermes-finance")
        assert not any(
            e.startswith("GITCODE_TOKEN=") for e in env
        ), "Generated compose: hermes-finance must not get GITCODE_TOKEN"

    def test_hermes_finance_has_no_gh_config_dir(self):
        """finance must not receive GH_CONFIG_DIR in the generated compose."""
        env = _compose_env("hermes-finance")
        assert not any(
            e.startswith("GH_CONFIG_DIR=") for e in env
        ), "Generated compose: hermes-finance must not get GH_CONFIG_DIR"

    def test_hermes_does_not_set_skip_init(self):
        """hermes (the multiplex owner) must not have HERMES_SKIP_INIT."""
        env = _compose_env("hermes")
        assert not any(e.startswith("HERMES_SKIP_INIT=") for e in env), (
            "Generated compose: hermes must not set HERMES_SKIP_INIT; "
            "it is the multiplex owner and runs the full init"
        )

    def test_hermes_does_not_get_gh_config_dir(self):
        """GH_CONFIG_DIR belongs to daoyuan only; default must not receive it."""
        env = _compose_env("hermes")
        assert not any(
            e.startswith("GH_CONFIG_DIR=") for e in env
        ), "Generated compose: hermes (default) must not get GH_CONFIG_DIR"


# ── render_agents.py behaviour test ─────────────────────────────────────────


class TestRendererCommandInjection:
    """render_agents.py must NOT splice --profile <name> into a kanban daemon command.

    Currently the renderer always appends '--profile <name>' when profile is set.
    This is correct for gateway commands but wrong for 'kanban daemon …'.
    The fix requires either an 'append_profile: false' manifest field or a
    command-prefix check in the renderer.
    """

    def _write(self, directory: Path, name: str, body: str) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        (directory / name).write_text(body, encoding="utf-8")

    def test_kanban_daemon_command_not_augmented_with_profile(self, tmp_path: Path):
        """A manifest with 'command: kanban daemon …' and profile: coder must render
        without '--profile coder' appended.
        """
        base = """\
order: [coder-worker]
service_defaults:
  image: img
  restart: unless-stopped
  shm_size: 1g
  memory: 4G
  cpus: "2.0"
  network: net
env:
  SHARED: shared
bundles: {}
mounts:
  data: /data:/data
"""
        agent = """\
service: hermes-coder
profile: coder
feishu_env_prefix: CODER_FEISHU
port: "8643:8642"
command: "kanban daemon --force --interval 60 --verbose"
mounts: [data]
env: {}
"""
        self._write(tmp_path, "base.yaml", base)
        self._write(tmp_path, "coder-worker.yaml", agent)
        base_data, agents = render_agents.load(tmp_path)
        _, agent_data = agents[0]
        rendered = render_agents.render_service(base_data, agent_data)
        # The desired Phase 3 command: profile flag must NOT be injected.
        assert (
            "command: kanban daemon --force --interval 60 --verbose" in rendered
        ), "render_agents.py must produce the exact daemon command without --profile appended"
        assert "--profile coder" not in rendered, (
            "render_agents.py must not append '--profile coder' to a kanban daemon command; "
            "current renderer unconditionally appends it when profile is set"
        )

    def test_sleep_infinity_command_not_augmented_with_profile(self, tmp_path: Path):
        """A manifest with 'command: sleep infinity' and profile: daoyuan must render
        command: sleep infinity and must not contain --profile daoyuan.

        The current renderer always appends '--profile <name>' when profile is set,
        producing 'sleep infinity --profile daoyuan' — wrong.  Symmetric to the
        kanban-daemon test; covers daoyuan/finance standby containers.
        """
        base = """\
order: [daoyuan-standby]
service_defaults:
  image: img
  restart: unless-stopped
  shm_size: 1g
  memory: 4G
  cpus: "2.0"
  network: net
env:
  SHARED: shared
bundles: {}
mounts:
  data: /data:/data
"""
        agent = """\
service: hermes-daoyuan
profile: daoyuan
feishu_env_prefix: DAOYUAN_FEISHU
port: "8645:8642"
command: "sleep infinity"
mounts: [data]
env: {}
"""
        self._write(tmp_path, "base.yaml", base)
        self._write(tmp_path, "daoyuan-standby.yaml", agent)
        base_data, agents = render_agents.load(tmp_path)
        _, agent_data = agents[0]
        rendered = render_agents.render_service(base_data, agent_data)
        # The desired Phase 3 command: profile flag must NOT be injected.
        assert (
            "command: sleep infinity" in rendered
        ), "render_agents.py must produce 'command: sleep infinity' without modification"
        assert "--profile daoyuan" not in rendered, (
            "render_agents.py must not append '--profile daoyuan' to a sleep infinity "
            "command; current renderer unconditionally appends it when profile is set"
        )

    def test_gateway_command_still_gets_profile(self, tmp_path: Path):
        """Standard gateway run commands must still receive the --profile flag.

        This guards against over-correcting the fix so it removes --profile from
        gateway commands as well.
        """
        base = """\
order: [gw]
service_defaults:
  image: img
  restart: unless-stopped
  shm_size: 1g
  memory: 4G
  cpus: "2.0"
  network: net
env:
  SHARED: shared
bundles: {}
mounts:
  data: /data:/data
"""
        agent_no_cmd = """\
service: hermes-gw
profile: daoyuan
feishu_env_prefix: DAOYUAN_FEISHU
port: "8645:8642"
mounts: [data]
env: {}
"""
        self._write(tmp_path, "base.yaml", base)
        self._write(tmp_path, "gw.yaml", agent_no_cmd)
        base_data, agents = render_agents.load(tmp_path)
        _, agent_data = agents[0]
        rendered = render_agents.render_service(base_data, agent_data)
        # Gateway (default command) must still get --profile.
        assert (
            "command: gateway run --profile daoyuan" in rendered
        ), "render_agents.py must still append --profile to gateway run commands"


# ── scripts/start.sh tests ───────────────────────────────────────────────────


class TestStartShAuthRestart:
    """The auth-change restart must not include hermes-daoyuan or hermes-finance.

    After Phase 3 those containers run 'sleep infinity' and have no gateway to
    reload.  Restarting them merely for an auth-change is pointless and defeats
    the zero-gateway-conflict goal.
    """

    def test_auth_restart_does_not_include_daoyuan_and_finance(self):
        """The four-container auth restart must be replaced by a focused restart."""
        assert (
            "restart hermes hermes-coder hermes-finance hermes-daoyuan" not in START_SH
        ), (
            "start.sh auth-change restart must not include hermes-daoyuan or hermes-finance; "
            "those containers have no gateway after Phase 3"
        )

    def test_auth_restart_error_message_does_not_include_daoyuan_and_finance(self):
        """The error message for the auth restart must also not list the standby containers."""
        assert (
            "重启失败，请手动: docker compose restart hermes hermes-coder hermes-finance hermes-daoyuan"
            not in START_SH
        ), "start.sh auth-change restart error message must not list hermes-daoyuan/finance"

    def test_auth_restart_includes_hermes(self):
        """The auth-change restart must target hermes as a whole service name.

        The loose substring 'docker compose restart hermes' matches inside the
        old four-container command, so we use a regex that only matches when
        hermes is followed by optional hermes-coder then >/dev/null — and NOT
        by -finance or -daoyuan.  Plan D3: 重启目标聚焦 hermes，必要时含
        hermes-coder.
        """
        assert (
            "_hermes_auth_changed" in START_SH
        ), "auth-change guard variable must exist"
        # Pattern requires: restart hermes [ hermes-coder ] >/dev/null.
        # Fails today because the full four-container command has hermes-finance
        # and hermes-daoyuan between hermes-coder and >/dev/null.
        assert re.search(
            r"docker compose restart hermes(?:\s+hermes-coder)?\s*>/dev/null",
            START_SH,
        ), (
            "start.sh auth-change block must restart hermes (optionally also "
            "hermes-coder) as a focused service list; got the old four-container "
            "command which still includes hermes-finance and hermes-daoyuan"
        )


class TestStartShCoderMcpRestart:
    """coder's MCP config is loaded by the hermes multiplex gateway.

    After Phase 3, restart_hermes_for_mcp for coder must target hermes, not
    hermes-coder (which only runs the kanban daemon and reads no MCP config at
    startup).
    """

    def test_coder_mcp_restart_does_not_target_hermes_coder(self):
        """restart_hermes_for_mcp hermes-coder must be removed from start.sh."""
        assert "restart_hermes_for_mcp hermes-coder " not in START_SH, (
            "start.sh must not call restart_hermes_for_mcp hermes-coder; "
            "coder's MCP config is loaded by hermes multiplex after Phase 3"
        )

    def test_coder_mcp_status_still_checked(self):
        """CODER_MCP_STATUS must remain so the apply logic still fires."""
        assert (
            "CODER_MCP_STATUS" in START_SH
        ), "CODER_MCP_STATUS variable must remain in start.sh to track coder MCP state"

    def test_coder_mcp_restart_targets_hermes(self):
        """restart_hermes_for_mcp must call hermes with CODER_MCP_STATUS, not hermes-coder.

        The existing restart_hermes_for_mcp hermes "${DEFAULT_MCP_STATUS}" call must
        NOT satisfy this assertion — we require the CODER_MCP_STATUS-specific call.
        """
        assert 'restart_hermes_for_mcp hermes "${CODER_MCP_STATUS}"' in START_SH, (
            "start.sh must call restart_hermes_for_mcp hermes with CODER_MCP_STATUS; "
            "currently it targets hermes-coder which only runs the kanban daemon "
            "after Phase 3 and reads no MCP config at startup"
        )


class TestStartShDaoyuanCronWrapRestart:
    """daoyuan cron.wrap_response restart must target hermes, not hermes-daoyuan."""

    def test_cron_wrap_restart_does_not_target_hermes_daoyuan(self):
        """The cron.wrap_response restart must be replaced with hermes."""
        assert "docker compose restart hermes-daoyuan" not in START_SH, (
            "start.sh must not restart hermes-daoyuan for cron.wrap_response; "
            "daoyuan's gateway runs in hermes after Phase 3"
        )

    def test_cron_wrap_restart_error_does_not_name_hermes_daoyuan(self):
        """The error message for cron.wrap_response restart must name hermes."""
        assert (
            "hermes-daoyuan 重启失败，请手动执行: docker compose restart hermes-daoyuan"
            not in START_SH
        ), (
            "The error/status messages in the cron.wrap_response restart block must "
            "not refer to hermes-daoyuan"
        )

    def test_cron_wrap_restart_targets_hermes(self):
        """The cron.wrap_response restart must echo that hermes (not hermes-daoyuan) is restarted.

        The phrase '重启 hermes 使其生效' only appears in the DAOYUAN_CRON_STATUS block.
        '重启 hermes-daoyuan 使其生效' does NOT contain it as a substring, so a simple
        'in' check is sufficient and unambiguous.  This is an additional assertion;
        see the two scoped tests below for the authoritative positive checks.
        """
        assert "重启 hermes 使其生效" in START_SH, (
            "start.sh cron.wrap_response block must restart hermes, not hermes-daoyuan; "
            "the echo message must contain '重启 hermes 使其生效' after Phase 3"
        )

    def test_cron_wrap_actual_restart_targets_hermes_in_block(self):
        """The actual 'docker compose restart hermes' command must appear inside the
        DAOYUAN_CRON_STATUS cron.wrap_response block.

        The block is scoped from the last occurrence of 'DAOYUAN_CRON_STATUS' before
        the paper-queue section ('_daoyuan_pq_changed=false') to that marker.  This
        prevents any later 'docker compose restart hermes' call (e.g. in auth-change
        or morning-cron wait) from satisfying the assertion.
        'hermes(?![-\\w])' rejects hermes-daoyuan / hermes-coder / hermes-finance.
        """
        pq_start = START_SH.find("_daoyuan_pq_changed=false")
        assert (
            pq_start != -1
        ), "_daoyuan_pq_changed=false landmark not found in start.sh"
        wrap_start = START_SH.rfind("DAOYUAN_CRON_STATUS", 0, pq_start)
        assert (
            wrap_start != -1
        ), "DAOYUAN_CRON_STATUS landmark not found before _daoyuan_pq_changed"
        block = START_SH[wrap_start:pq_start]
        assert re.search(
            r"docker compose restart hermes(?![-\w])",
            block,
        ), (
            "start.sh DAOYUAN_CRON_STATUS block must contain "
            "'docker compose restart hermes' (whole service, not hermes-daoyuan); "
            "currently the block restarts hermes-daoyuan which is a sleep-infinity "
            "container after Phase 3"
        )

    def test_cron_wrap_hint_names_hermes_in_block(self):
        """The manual-failure hint in the cron.wrap_response block must name hermes.

        Scoped to the same DAOYUAN_CRON_STATUS block as the actual restart test.
        After Phase 3 the hint must say '... docker compose restart hermes',
        not '... docker compose restart hermes-daoyuan'.
        'hermes(?![-\\w])' ensures hermes-daoyuan does not satisfy the assertion.
        """
        pq_start = START_SH.find("_daoyuan_pq_changed=false")
        assert (
            pq_start != -1
        ), "_daoyuan_pq_changed=false landmark not found in start.sh"
        wrap_start = START_SH.rfind("DAOYUAN_CRON_STATUS", 0, pq_start)
        assert (
            wrap_start != -1
        ), "DAOYUAN_CRON_STATUS landmark not found before _daoyuan_pq_changed"
        block = START_SH[wrap_start:pq_start]
        assert re.search(
            r"手动.*docker compose restart hermes(?![-\w])",
            block,
        ), (
            "start.sh DAOYUAN_CRON_STATUS block manual-failure hint must name "
            "'docker compose restart hermes' (not hermes-daoyuan) after Phase 3"
        )


class TestStartShDaoyuanPaperQueueRestart:
    """daoyuan paper-queue MCP restart must target hermes, not hermes-daoyuan."""

    def test_paper_queue_restart_does_not_target_hermes_daoyuan(self):
        """restart_hermes_for_mcp hermes-daoyuan must be removed from start.sh."""
        assert "restart_hermes_for_mcp hermes-daoyuan" not in START_SH, (
            "start.sh must not call restart_hermes_for_mcp hermes-daoyuan; "
            "daoyuan's MCP config is loaded by the hermes multiplex gateway after Phase 3"
        )

    def test_paper_queue_restart_targets_hermes(self):
        """restart_hermes_for_mcp must call hermes with 'written:paper-queue'.

        Tied to the 'written:paper-queue' marker so the existing
        restart_hermes_for_mcp hermes "${DEFAULT_MCP_STATUS}" call cannot
        satisfy this assertion — we require the paper-queue-specific call.
        """
        assert 'restart_hermes_for_mcp hermes "written:paper-queue"' in START_SH, (
            "start.sh must call restart_hermes_for_mcp hermes 'written:paper-queue'; "
            "currently it targets hermes-daoyuan which only runs sleep infinity "
            "after Phase 3"
        )


class TestStartShCoderCronTarget:
    """server-monitoring-digest cron list/create for coder profile must exec into hermes."""

    def test_coder_cron_list_targets_hermes(self):
        """Coder cron list must exec into hermes, not hermes-coder."""
        assert (
            'docker compose exec -T hermes "${HERMES_BIN}" -p coder cron list'
            in START_SH
        ), (
            "start.sh must exec hermes (not hermes-coder) for coder cron list; "
            "hermes runs the multiplex gateway that holds all profile crons"
        )

    def test_coder_cron_list_does_not_target_hermes_coder(self):
        """The old hermes-coder cron list invocation must be removed."""
        assert (
            'docker compose exec -T hermes-coder "${HERMES_BIN}" -p coder cron list'
            not in START_SH
        ), (
            "start.sh still execs hermes-coder for coder cron list; "
            "this must change to hermes after Phase 3"
        )

    def test_coder_cron_create_targets_hermes(self):
        """Coder cron create must exec into hermes, not hermes-coder."""
        assert (
            'docker compose exec -T hermes "${HERMES_BIN}" -p coder cron create'
            in START_SH
        ), "start.sh must exec hermes (not hermes-coder) for coder cron create"

    def test_coder_cron_create_does_not_target_hermes_coder(self):
        """The old hermes-coder cron create invocation must be removed."""
        assert (
            'docker compose exec -T hermes-coder "${HERMES_BIN}" -p coder cron create'
            not in START_SH
        ), (
            "start.sh still execs hermes-coder for coder cron create; "
            "this must change to hermes after Phase 3"
        )


class TestStartShDaoyuanCronTarget:
    """daoyuan cron remove/create/edit must exec into hermes, not hermes-daoyuan."""

    def test_daoyuan_cron_remove_targets_hermes(self):
        """daoyuan cron remove must use hermes, not hermes-daoyuan."""
        assert (
            'docker compose exec -T hermes "${HERMES_BIN}" -p daoyuan cron remove'
            in START_SH
        ), (
            "start.sh must exec hermes for daoyuan cron remove; "
            "daoyuan's cron scheduler lives in the hermes multiplex container"
        )

    def test_daoyuan_cron_remove_does_not_target_hermes_daoyuan(self):
        assert (
            'docker compose exec -T hermes-daoyuan "${HERMES_BIN}" -p daoyuan cron remove'
            not in START_SH
        ), (
            "start.sh still execs hermes-daoyuan for daoyuan cron remove — "
            "must change to hermes"
        )

    def test_daoyuan_cron_create_targets_hermes(self):
        assert (
            'docker compose exec -T hermes "${HERMES_BIN}" -p daoyuan cron create'
            in START_SH
        ), "start.sh must exec hermes for daoyuan cron create"

    def test_daoyuan_cron_create_does_not_target_hermes_daoyuan(self):
        assert (
            'docker compose exec -T hermes-daoyuan "${HERMES_BIN}" -p daoyuan cron create'
            not in START_SH
        ), "start.sh still execs hermes-daoyuan for daoyuan cron create"

    def test_daoyuan_cron_edit_targets_hermes(self):
        assert (
            'docker compose exec -T hermes "${HERMES_BIN}" -p daoyuan cron edit'
            in START_SH
        ), "start.sh must exec hermes for daoyuan cron edit"

    def test_daoyuan_cron_edit_does_not_target_hermes_daoyuan(self):
        assert (
            'docker compose exec -T hermes-daoyuan "${HERMES_BIN}" -p daoyuan cron edit'
            not in START_SH
        ), "start.sh still execs hermes-daoyuan for daoyuan cron edit"


class TestStartShDaoyuanReadiness:
    """daoyuan cron registration readiness check must wait for hermes, not hermes-daoyuan."""

    def test_readiness_check_does_not_poll_hermes_daoyuan(self):
        """The 15-iteration readiness loop must check hermes, not hermes-daoyuan."""
        assert (
            "docker compose ps hermes-daoyuan 2>/dev/null | grep -q 'Up'"
            not in START_SH
        ), (
            "start.sh readiness check still polls hermes-daoyuan; "
            "after Phase 3 daoyuan cron execs into hermes, so we must wait for hermes"
        )

    def test_readiness_error_does_not_name_hermes_daoyuan(self):
        """The 'not ready' error message must not reference hermes-daoyuan."""
        assert "hermes-daoyuan 未就绪，跳过道元 cron job 注册" not in START_SH, (
            "start.sh readiness error message still names hermes-daoyuan; "
            "must be updated to hermes"
        )

    def test_readiness_check_polls_hermes(self):
        """The readiness loop must check 'docker compose ps hermes', not hermes-daoyuan.

        Uses a regex anchored to DAOYUAN_READY=false so the morning-cron wait
        for hermes (elsewhere in start.sh on lines ~1054-1057) cannot satisfy
        this assertion.  'hermes(?!-)' rejects hermes-daoyuan/coder/finance.
        """
        assert re.search(
            r"DAOYUAN_READY=false\n(?:[^\n]*\n){0,3}[^\n]*docker compose ps hermes(?!-)",
            START_SH,
        ), (
            "start.sh daoyuan cron readiness loop must check 'docker compose ps hermes' "
            "(whole service); currently it checks hermes-daoyuan which only runs "
            "sleep infinity after Phase 3.  The morning-cron hermes wait must not "
            "satisfy this assertion."
        )

    def test_readiness_not_ready_names_hermes(self):
        """The 'not ready' message must name hermes after Phase 3.

        'hermes 未就绪' cannot be a substring of 'hermes-daoyuan 未就绪' because
        the former has a space before 未 while the latter has a hyphen.
        """
        assert "hermes 未就绪，跳过道元 cron job 注册" in START_SH, (
            "start.sh must say 'hermes 未就绪，跳过道元 cron job 注册'; "
            "currently it names hermes-daoyuan which only runs sleep infinity "
            "after Phase 3"
        )
