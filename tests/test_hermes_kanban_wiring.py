"""Guard: kanban dispatcher is the hermes root gateway (D3 revised, 2026-12-24).

Two distinct roles — do not conflate them:

- **Orchestrator** ``default`` (Hermes): creates cards, assigns work, reviews results.
  This authority is independent of which container runs the dispatch loop.
- **Dispatcher** ("foreman"): a 60-second mechanical loop — reclaim timed-out claims,
  promote todo→ready, atomic claim, spawn worker OS process.  No judgment involved.

D3 revised decision (2026-12-24): the dispatcher moves from hermes-coder back to the
hermes root multiplex gateway.  Worker processes are spawned inside hermes, which now
carries all required mounts (gitcode, myagentdata, paper-queue, repo-issue-intake, etc.)
thanks to the Phase 3 multiplex build.  hermes-coder, hermes-daoyuan, and hermes-finance
all set HERMES_KANBAN_DISPATCH_IN_GATEWAY=0 to avoid competing for the global dispatch lock.
hermes-coder switches from ``kanban daemon`` to ``sleep infinity``; it no longer needs to
run any long-lived process of its own.

This file pins: exactly one container has dispatch enabled, it is hermes (the root
gateway), and hermes-coder/daoyuan/finance explicitly disable it.
Static assertions only: no network, no real .env, no container start.

Run: uv run --with pytest --with pyyaml pytest tests/test_hermes_kanban_wiring.py -q
"""

from __future__ import annotations

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
COMPOSE_PATH = REPO_ROOT / "docker-compose.yml"
COMPOSE = yaml.safe_load(COMPOSE_PATH.read_text(encoding="utf-8"))
CLAUDE_MD = (REPO_ROOT / "CLAUDE.md").read_text(encoding="utf-8")
DOCS_INDEX = (REPO_ROOT / "docs" / "index.md").read_text(encoding="utf-8")
KANBAN_DOC_PATH = REPO_ROOT / "docs" / "kanban.md"

GATE = "HERMES_KANBAN_DISPATCH_IN_GATEWAY"

# Four containers that run Hermes gateway logic (hermes-dashboard only runs
# `dashboard --host …`, no dispatch loop).
GATEWAY_SERVICES = ("hermes", "hermes-coder", "hermes-finance", "hermes-daoyuan")
# D3 revised (2026-12-24): dispatcher moves to the hermes root gateway.
DISPATCH_HOST = "hermes"  # root multiplex gateway; orchestrator is default (Hermes)
NON_DISPATCHERS = tuple(s for s in GATEWAY_SERVICES if s != DISPATCH_HOST)


def _env(service: str) -> list[str]:
    return [str(item) for item in COMPOSE["services"][service].get("environment", [])]


def _gate(service: str) -> str | None:
    for item in _env(service):
        key, _, value = item.partition("=")
        if key == GATE:
            return value
    return None


class TestSingleDispatchHost:
    def test_non_dispatchers_explicitly_opt_out(self):
        """hermes-coder, hermes-daoyuan, and hermes-finance must all set GATE=0.

        Without this every container competes for the single global dispatch lock,
        and workers would land in a container that lacks the right credentials.
        """
        for service in NON_DISPATCHERS:
            assert _gate(service) == "0", (
                f"{service} must set {GATE}=0 — otherwise it races {DISPATCH_HOST} "
                f"for the global dispatch lock and workers may land in the wrong container"
            )

    def test_only_one_service_keeps_dispatch_on(self):
        """Exactly one compose service may run the dispatch loop."""
        enabled = [
            s for s in GATEWAY_SERVICES if _gate(s) in (None, "1", "true", "True")
        ]
        assert enabled == [DISPATCH_HOST], (
            f"Exactly one compose service must run the dispatcher; got enabled={enabled}. "
            f"D3 revised: the dispatcher belongs in {DISPATCH_HOST} (hermes root gateway)."
        )

    def test_dispatch_host_does_not_set_disable_flag(self):
        """hermes (the root gateway) must NOT set HERMES_KANBAN_DISPATCH_IN_GATEWAY=0.

        The disable value must be absent so Hermes's built-in default (dispatch on)
        applies.  Setting it to 0 would silence the dispatcher even though hermes is
        the designated host.
        """
        val = _gate(DISPATCH_HOST)
        assert val not in ("0", "false", "False", "no", "off"), (
            f"{DISPATCH_HOST} must not set {GATE} to a disable value; "
            f"got {val!r}.  Remove the kanban-off bundle from default.yaml."
        )

    def test_dispatch_host_command_starts_with_gateway_run(self):
        """hermes (D3 revised dispatcher) must still run the gateway, not a daemon.

        The dispatcher loop is built into the gateway process; there is no separate
        'kanban daemon' command needed once dispatch is on and the gateway is running.
        """
        command = str(COMPOSE["services"][DISPATCH_HOST].get("command", ""))
        assert command.startswith("gateway run"), (
            f"{DISPATCH_HOST} must run 'gateway run …', got: {command!r}. "
            "After D3 revised the hermes root gateway is both the multiplex hub "
            "and the sole kanban dispatcher."
        )

    def test_dispatch_host_command_has_no_profile_flag(self):
        """hermes is the root (unprofiled) gateway; its command must not carry --profile."""
        command = str(COMPOSE["services"][DISPATCH_HOST].get("command", ""))
        assert "--profile" not in command, (
            f"The hermes root gateway command must not have a --profile flag; "
            f"got: {command!r}"
        )

    def test_non_dispatcher_coder_runs_sleep_infinity(self):
        """hermes-coder must run 'sleep infinity' — it no longer runs a kanban daemon.

        D3 revised moves dispatch to the hermes root gateway.  hermes-coder becomes
        a standby container (like daoyuan/finance): it stays up for exec/debug but
        runs no gateway and no daemon.
        """
        command = str(COMPOSE["services"]["hermes-coder"].get("command", ""))
        assert command == "sleep infinity", (
            f"hermes-coder must run 'sleep infinity' under D3 revised; "
            f"got: {command!r}.  Remove the 'kanban daemon' command from coder.yaml."
        )

    def test_non_dispatcher_coder_keeps_skip_init(self):
        """hermes-coder must keep HERMES_SKIP_INIT=1 so entrypoint skips s6 init."""
        env_list = _env("hermes-coder")
        assert any(e == "HERMES_SKIP_INIT=1" for e in env_list), (
            "hermes-coder must keep HERMES_SKIP_INIT=1 — the container runs "
            "sleep infinity and must not attempt full Hermes s6 initialisation"
        )

    def test_no_service_runs_kanban_daemon(self):
        """No compose service command may start with 'kanban daemon'.

        Under D3 revised the dispatcher is built into the hermes root gateway
        process.  A standalone 'kanban daemon' invocation is no longer correct
        for any service.
        """
        for service in GATEWAY_SERVICES:
            command = str(COMPOSE["services"][service].get("command", ""))
            assert not command.startswith("kanban daemon"), (
                f"{service} still runs 'kanban daemon'; remove it. "
                "D3 revised: dispatch is handled by the hermes gateway loop."
            )

    def test_dashboard_is_not_a_gateway(self):
        """hermes-dashboard only runs 'dashboard --host …' and has no dispatch loop."""
        assert str(
            COMPOSE["services"]["hermes-dashboard"].get("command", "")
        ).startswith("dashboard")


class TestDocs:
    def test_kanban_doc_exists_and_covers_the_basics(self):
        assert KANBAN_DOC_PATH.is_file(), "docs/kanban.md missing"
        doc = KANBAN_DOC_PATH.read_text(encoding="utf-8")
        for needle in ("assignee", "dispatcher", "scratch", "排障", "/kanban create"):
            assert needle in doc, f"docs/kanban.md missing required content: {needle}"

    def test_dispatcher_decision_is_documented(self):
        """docs/kanban.md must document the D3 revised decision: hermes is the dispatcher.

        The guard note in kanban.md must reference the new dispatcher host (hermes),
        not hermes-coder.  RED: kanban.md still names hermes-coder in its guard note.
        GREEN: once kanban.md is updated to reflect D3 revised.
        """
        doc = KANBAN_DOC_PATH.read_text(encoding="utf-8")
        assert GATE in doc, f"docs/kanban.md must mention the dispatch env var {GATE}"
        assert (
            DISPATCH_HOST in doc
        ), f"docs/kanban.md must name the new dispatcher host ({DISPATCH_HOST!r})"
        # The guard note referencing test_hermes_kanban_wiring.py must name
        # the new host (hermes), not the old one (hermes-coder).
        # RED: kanban.md still says "且是 `hermes-coder`" in the guard note.
        guard_lines = [
            line for line in doc.splitlines() if "test_hermes_kanban_wiring.py" in line
        ]
        assert (
            guard_lines
        ), "docs/kanban.md must contain a reference to tests/test_hermes_kanban_wiring.py"
        assert all("hermes-coder" not in line for line in guard_lines), (
            "docs/kanban.md guard note still names hermes-coder as the dispatcher; "
            "update to reflect D3 revised: the hermes root gateway now holds the dispatch lock"
        )

    def test_claude_md_links_the_doc(self):
        """CLAUDE.md must reference kanban.md and reflect the new dispatcher host.

        RED: CLAUDE.md guard note for kanban wiring still names hermes-coder.
        GREEN: once CLAUDE.md is updated for D3 revised.
        """
        assert "docs/kanban.md" in CLAUDE_MD
        assert (
            GATE in CLAUDE_MD
        ), "CLAUDE.md must mention the dispatch env var to prevent future misconfiguration"
        # The guard note in CLAUDE.md that references test_hermes_kanban_wiring.py
        # must name hermes (new host), not hermes-coder (old host).
        kanban_guard_lines = [
            line
            for line in CLAUDE_MD.splitlines()
            if "test_hermes_kanban_wiring.py" in line
        ]
        assert (
            kanban_guard_lines
        ), "CLAUDE.md must contain a reference to tests/test_hermes_kanban_wiring.py"
        assert all("hermes-coder" not in line for line in kanban_guard_lines), (
            "CLAUDE.md guard note still names hermes-coder as the unique dispatcher; "
            "update to reflect D3 revised (dispatcher moves to the hermes root gateway)"
        )

    def test_docs_index_links_the_doc(self):
        assert "kanban.md" in DOCS_INDEX

    def test_topology_doc_explains_env_precedence(self):
        """hermes-topology.md must document .env precedence rules.

        This was confirmed from code after half a day in 2026-11-12; it must stay
        in docs so 'I changed compose but it had no effect' does not recur.
        """
        topology = REPO_ROOT / "docs" / "hermes-topology.md"
        assert topology.is_file(), "docs/hermes-topology.md missing"
        doc = topology.read_text(encoding="utf-8")
        for needle in ("override=True", "profiles/<name>/.env", "docker compose"):
            assert (
                needle in doc
            ), f"hermes-topology.md missing required content: {needle}"
        assert "hermes-topology.md" in DOCS_INDEX
        assert "docs/hermes-topology.md" in CLAUDE_MD
