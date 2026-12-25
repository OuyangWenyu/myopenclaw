"""守卫：道元 paper-queue 接线、道元权限收紧、虾酱接线移除。

Run: uv run --with pytest --with pyyaml pytest tests/test_hermes_paper_queue_wiring.py -q
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
COMPOSE = (REPO_ROOT / "docker-compose.yml").read_text()
START_SH = (REPO_ROOT / "scripts" / "start.sh").read_text()
ENV_EXAMPLE = (REPO_ROOT / ".env.example").read_text()
DOC = (REPO_ROOT / "docs" / "paper-queue.md").read_text()
SKILL = (REPO_ROOT / "skills" / "paper-queue" / "SKILL.md").read_text()
DOCKERFILE = (REPO_ROOT / "docker" / "paper-queue-mcp" / "Dockerfile").read_text()


def _service_block(name: str) -> str:
    lines = COMPOSE.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(f"  {name}:"))
    end = next(
        (
            i
            for i in range(start + 1, len(lines))
            if lines[i].startswith("  ") and not lines[i].startswith("    ")
        ),
        len(lines),
    )
    return "\n".join(lines[start:end])


class TestComposeWiring:
    def test_server_gets_the_token_binding(self):
        block = _service_block("paper-queue-mcp")
        assert "PAPER_QUEUE_DAOYUAN_TOKEN=${PAPER_QUEUE_DAOYUAN_TOKEN:-}" in block
        # 真实 Discord ID 只放 .env，不落公开仓库
        assert "PAPER_QUEUE_DAOYUAN_ACTOR_ID=${PAPER_QUEUE_DAOYUAN_ACTOR_ID:-}" in block
        assert (
            "PAPER_QUEUE_DAOYUAN_ACTOR_NAME=${PAPER_QUEUE_DAOYUAN_ACTOR_NAME:-Owen}"
            in block
        )
        # 旧 HMAC 密钥保留在 .env，但默认不注入（避免重新打开任意 actor 写入旁路）
        assert "\n      - PAPER_QUEUE_ACTOR_SECRET=" not in block
        assert "# - PAPER_QUEUE_ACTOR_SECRET=${PAPER_QUEUE_ACTOR_SECRET:-}" in block

    def test_daoyuan_gets_the_mcp_entry_and_token(self):
        block = _service_block("hermes-daoyuan")
        assert (
            "PAPER_QUEUE_MCP_URL=${PAPER_QUEUE_MCP_URL:-http://paper-queue-mcp:8003/mcp}"
            in block
        )
        assert "PAPER_QUEUE_DAOYUAN_TOKEN=${PAPER_QUEUE_DAOYUAN_TOKEN:-}" in block

    def test_daoyuan_mounts_the_shared_skill(self):
        block = _service_block("hermes-daoyuan")
        assert "./skills/paper-queue:/opt/hermes-skills/paper-queue:ro" in block

    def test_daoyuan_cannot_see_the_queue_db(self):
        block = _service_block("hermes-daoyuan")
        assert "myagentdata/paper-queue" not in block

    def test_daoyuan_is_owner_only(self):
        block = _service_block("hermes-daoyuan")
        # 群聊 allowlist = 仅 FEISHU_ALLOWED_USERS（名单内用户）@ 时响应；require_mention 默认 true
        assert "FEISHU_GROUP_POLICY=${DAOYUAN_FEISHU_GROUP_POLICY:-allowlist}" in block
        assert "GATEWAY_ALLOW_ALL_USERS=true" not in block
        assert "FEISHU_ALLOWED_USERS=${DAOYUAN_FEISHU_ALLOWED_USERS:-}" in block

    def test_start_sh_warns_when_the_allowlist_is_empty(self):
        # 留空 = pairing 模式（不是 deny-all）；部署脚本必须先喊一声
        assert "DAOYUAN_FEISHU_ALLOWED_USERS 为空" in START_SH

    def test_server_port_is_loopback_only(self):
        block = _service_block("paper-queue-mcp")
        assert "127.0.0.1:${PAPER_QUEUE_MCP_PORT:-8003}:8003" in block

    def test_mcp_sdk_is_pinned(self):
        # token 通道依赖 1.30.0 的 Context 注入；漂移会让请求静默走回 HMAC
        assert "mcp==1.30.0" in DOCKERFILE


class TestStartShWiring:
    def test_registers_the_hermes_mcp_before_compose_up(self):
        table = (REPO_ROOT / "agents" / "hermes" / "mcp.tsv").read_text(
            encoding="utf-8"
        )
        assert (
            "late\thermes-daoyuan\tDAOYUAN_CONFIG\t"
            "ensure_hermes_paper_queue.py\tDAOYUAN_PAPER_QUEUE_STATUS\tpaper-queue"
        ) in table
        token = START_SH.index("_pq_daoyuan_token")
        late = START_SH.index("apply_hermes_mcp late")
        up = START_SH.index("docker compose up -d ${BUILD_FLAG}")
        assert token < late < up

    def test_generates_the_token_and_url(self):
        assert "PAPER_QUEUE_DAOYUAN_TOKEN" in START_SH
        assert "PAPER_QUEUE_MCP_URL" in START_SH
        assert "secrets.token_hex(32)" in START_SH

    def test_links_the_skill_into_daoyuan_profile(self):
        assert "profiles/daoyuan/skills/paper-queue" in START_SH
        assert "/opt/hermes-skills/paper-queue" in START_SH

    def test_openclaw_paper_queue_install_is_gone(self):
        assert "install_paper_queue" not in START_SH
        assert "ensure_openclaw_paper_queue.py" not in START_SH

    def test_live_openclaw_cleanup_is_wired(self):
        assert "remove_openclaw_paper_queue.py" in START_SH
        assert "paper-queue-actor" in START_SH

    def test_daoyuan_restart_after_mcp_change(self):
        # Phase 3: daoyuan's MCP config is loaded by the hermes multiplex gateway.
        # Restarting hermes-daoyuan does nothing (it only runs sleep infinity).
        # The restart must target hermes instead.
        assert "restart_hermes_for_mcp hermes-daoyuan" not in START_SH, (
            "start.sh must not restart hermes-daoyuan for paper-queue MCP changes; "
            "daoyuan's gateway moved to hermes"
        )
        # The positive assertion is tied to 'written:paper-queue' so that the existing
        # restart_hermes_for_mcp hermes "${DEFAULT_MCP_STATUS}" call cannot satisfy it.
        # The old OR allowed Green to pass by merely keeping DAOYUAN_PAPER_QUEUE_STATUS
        # and the default-profile restart — that loophole is now closed.
        assert 'restart_hermes_for_mcp hermes "written:paper-queue"' in START_SH, (
            "start.sh must call restart_hermes_for_mcp hermes 'written:paper-queue'; "
            "currently it targets hermes-daoyuan — the old OR branch satisfied by "
            "DEFAULT_MCP_STATUS has been removed to close the Green loophole"
        )


class TestOpenClawReferenceCodeIsKept:
    """虾酱不再安装，但代码保留给未来道元多用户身份插件做参考。"""

    def test_plugin_and_ensure_script_exist(self):
        assert (
            REPO_ROOT / "openclaw" / "plugins" / "paper-queue-actor" / "index.ts"
        ).is_file()
        assert (REPO_ROOT / "scripts" / "ensure_openclaw_paper_queue.py").is_file()

    def test_openclaw_example_config_no_longer_registers_it(self):
        example = (
            REPO_ROOT / "openclaw" / "config" / "openclaw.json.example"
        ).read_text()
        data = yaml.safe_load(example)
        servers = (data.get("mcp") or {}).get("servers") or {}
        assert "paper-queue" not in servers


class TestEnvExample:
    def test_documents_placeholders_only(self):
        assert "# PAPER_QUEUE_MCP_URL=" in ENV_EXAMPLE
        assert "# PAPER_QUEUE_DAOYUAN_TOKEN=" in ENV_EXAMPLE
        assert "# DAOYUAN_FEISHU_ALLOWED_USERS=" in ENV_EXAMPLE
        assert not re.search(
            r"^PAPER_QUEUE_DAOYUAN_TOKEN=[0-9a-f]{64}$", ENV_EXAMPLE, re.M
        )
        assert "PAPER_QUEUE_OPENCLAW_ENABLED" not in ENV_EXAMPLE


class TestSkill:
    def test_reuses_one_runtime_neutral_skill(self):
        assert "paper_queue_add" in SKILL
        assert "mcp__paper_queue__paper_queue_add" in SKILL
        assert "mcp__paper_queue__paper_queue_list" in SKILL
        assert "mcp__paper_queue__paper_queue_cancel" in SKILL
        assert "只记不下" in SKILL
        assert "paper-fetch" in SKILL
        assert "不要填" in SKILL
        # 旧的 OpenClaw 副本不应再存在
        assert not (REPO_ROOT / "openclaw" / "skills" / "paper-queue").exists()


class TestDailySync:
    """每日对账：已入库 Zotero 的条目自动撤销（no-agent cron）。"""

    def test_script_exists(self):
        assert (REPO_ROOT / "scripts" / "paper_queue_sync.py").is_file()

    def test_start_sh_installs_the_script_before_compose_up(self):
        up = START_SH.index("docker compose up -d ${BUILD_FLAG}")
        assert START_SH.index("scripts/paper_queue_sync.py") < up
        assert "install_hermes_profile_script" in START_SH

    def test_start_sh_registers_the_daily_job(self):
        assert 'ensure_daoyuan_script_cron "paper-queue-sync" "20 23 * * *"' in START_SH
        assert 'paper_queue_sync.py "${DAOYUAN_DM_CHAT_ID}"' in START_SH
        assert "--no-agent" in START_SH
        # 共用函数必须真的把参数传给 cron create/edit，而不是只收了参数
        assert '--schedule "${schedule}"' in START_SH
        assert '--script "${script}"' in START_SH
        assert '--deliver "feishu:${chat_id}"' in START_SH

    def test_registration_is_gated_on_the_queue_url(self):
        # .env 显式留空 PAPER_QUEUE_MCP_URL = 停用（非空才算配置）
        assert "PAPER_QUEUE_URL_SET" in START_SH
        assert "grep -c '^PAPER_QUEUE_MCP_URL=.'" in START_SH
        assert "跳过 paper-queue-sync 注册" in START_SH

    def test_disabled_queue_removes_the_existing_job(self):
        # 文档承诺的「持久关闭」必须真的停掉已注册的 job，而不是只跳过注册
        assert "remove_daoyuan_script_cron" in START_SH
        assert 'cron remove "${name}"' in START_SH

    def test_doc_describes_the_daily_sync(self):
        assert "paper-queue-sync" in DOC
        assert "paper_queue_sync.py" in DOC
        assert "已入库" in DOC

    def test_skill_warns_that_entries_may_disappear(self):
        assert "自动清理" in SKILL


class TestDocs:
    def test_mentions_the_daoyuan_token_path(self):
        assert "PAPER_QUEUE_DAOYUAN_TOKEN" in DOC
        assert "道元" in DOC
        assert "attribution_source" in DOC
        assert "虾酱" in DOC


# ---------------------------------------------------------------------------
# Phase 3 isolation: hermes (multiplex-owner) service must not expose
# paper-queue/queue.sqlite to daoyuan's context.
#
# After Phase 3 daoyuan chat runs inside the hermes container.  The existing
# broad ${HOME}/.myagentdata:/opt/myagentdata:ro mount makes
# /opt/myagentdata/paper-queue/queue.sqlite visible — the same isolation risk
# that was separately enforced for hermes-daoyuan.
# ---------------------------------------------------------------------------


def _compose_service_volumes(service_name: str) -> list[str]:
    """Return volumes for a compose service as a list of strings.

    Args:
        service_name: Docker Compose service name.

    Returns:
        List of volume mount strings (host:container[:mode] or bare paths).
    """
    data = yaml.safe_load(COMPOSE)
    return [str(v) for v in data["services"][service_name].get("volumes", [])]


def _broad_myagentdata_mount_index(volumes: list[str]) -> int:
    """Return the index of the broad myagentdata parent mount, or -1 if absent.

    Detects mounts whose source contains 'myagentdata' (but not 'paper-queue')
    and whose target is exactly '/opt/myagentdata'.

    Args:
        volumes: Volume mount strings from a compose service.

    Returns:
        Index of the broad mount, or -1 if not found.
    """
    for i, v in enumerate(volumes):
        parts = v.split(":")
        if len(parts) < 2:
            continue
        src, dst = parts[0], parts[1]
        # Strip any trailing mode token that may be attached to dst
        dst_clean = dst.rstrip("/")
        if (
            "myagentdata" in src
            and "paper-queue" not in src
            and dst_clean == "/opt/myagentdata"
        ):
            return i
    return -1


def _has_valid_paper_queue_mask(volumes: list[str], after_index: int) -> bool:
    """Return True if the LAST mount at /opt/myagentdata/paper-queue after
    ``after_index`` is a valid mask (source is not the real host paper-queue path).

    Docker applies volume mounts in order and the last mount at any given
    container path wins.  An earlier valid mask is overwritten by a later
    invalid one, so only the final mount at that path counts.

    Valid sources: named volumes (e.g. ``paper-queue-mask``), anonymous volumes
    (bare container path with no bind source).
    Invalid sources: any source containing ``myagentdata/paper-queue`` (rule 7).

    Args:
        volumes: Volume mount strings from a compose service.
        after_index: Only inspect mounts at indices strictly greater than this.

    Returns:
        True if the last /opt/myagentdata/paper-queue mount after ``after_index``
        is a valid mask, False if no such mount exists or the last mount uses the
        real host path.
    """
    last_mount: str | None = None
    last_is_valid: bool = False

    for v in volumes[after_index + 1 :]:
        parts = v.split(":")
        if len(parts) == 1:
            if parts[0].rstrip("/") == "/opt/myagentdata/paper-queue":
                last_mount = v
                last_is_valid = True  # anonymous volume — always valid
        elif len(parts) >= 2:
            src, dst = parts[0], parts[1]
            if dst.rstrip("/") == "/opt/myagentdata/paper-queue":
                last_mount = v
                last_is_valid = "myagentdata/paper-queue" not in src

    return last_mount is not None and last_is_valid


def _any_volume_binds_host_paper_queue(volumes: list[str]) -> bool:
    """Return True if any volume mount binds the real host paper-queue directory.

    Catches direct narrow binds at any container path, not just the canonical
    /opt/myagentdata/paper-queue.  Also catches a later override that places
    the host path after a valid mask (Docker last-mount-wins: the override would
    re-expose the queue data even though a mask preceded it).

    Source is considered the host paper-queue directory when it contains the
    substring ``myagentdata/paper-queue``.

    Args:
        volumes: Volume mount strings from a compose service.

    Returns:
        True if any source contains ``myagentdata/paper-queue``.
    """
    for v in volumes:
        parts = v.split(":")
        if len(parts) >= 2 and "myagentdata/paper-queue" in parts[0]:
            return True
    return False


def _is_named_volume_source(src: str) -> bool:
    """Return True if ``src`` is a named Docker volume identifier, not a bind path.

    Named volumes do not start with ``/``, ``~``, ``$``, or ``.`` (ruling out
    absolute paths, home-relative paths, shell-variable expansions, and relative
    paths that identify host directories).  An empty string means anonymous volume
    (no source field) and returns False.

    Args:
        src: The source portion of a volume mount string (before the first ``:``)

    Returns:
        True if src is a non-empty named volume name.
    """
    return bool(src) and not (
        src.startswith("/")
        or src.startswith("~")
        or src.startswith("$")
        or src.startswith(".")
    )


def _top_level_volumes(compose_text: str) -> set[str]:
    """Return the set of declared top-level volume names from compose YAML.

    Args:
        compose_text: Raw docker-compose.yml content.

    Returns:
        Set of volume names declared under the top-level ``volumes:`` key.
    """
    data = yaml.safe_load(compose_text)
    return set((data.get("volumes") or {}).keys())


def _last_pq_mount_after(volumes: list[str], after_index: int) -> str | None:
    """Return the last volume mount targeting /opt/myagentdata/paper-queue.

    Scans volumes at indices strictly greater than ``after_index`` and returns
    the string of the last mount whose container path is exactly
    ``/opt/myagentdata/paper-queue``, or ``None`` if no such mount exists.

    Args:
        volumes: Volume mount strings from a compose service.
        after_index: Starting boundary (exclusive).

    Returns:
        Last matching mount string, or None.
    """
    last: str | None = None
    for v in volumes[after_index + 1 :]:
        parts = v.split(":")
        if len(parts) == 1 and parts[0].rstrip("/") == "/opt/myagentdata/paper-queue":
            last = v
        elif len(parts) >= 2 and parts[1].rstrip("/") == "/opt/myagentdata/paper-queue":
            last = v
    return last


class TestHermesPaperQueueIsolation:
    """hermes (default/multiplex-owner) must not expose paper-queue after Phase 3.

    After Phase 3, daoyuan chat runs inside the hermes container.  The broad
    ${HOME}/.myagentdata:/opt/myagentdata:ro mount makes
    /opt/myagentdata/paper-queue/queue.sqlite visible — identical isolation risk
    to what was enforced for hermes-daoyuan by test_daoyuan_cannot_see_the_queue_db.

    Two acceptable production fixes:
      (a) Mask: keep the broad parent mount and add a later anonymous/named-volume
          mount at /opt/myagentdata/paper-queue that does NOT use the real host path.
      (b) Narrow: drop the broad parent mount entirely and add per-subdirectory
          mounts (e.g. ${HOME}/.myagentdata/agentops:/opt/myagentdata/agentops:ro)
          that never include paper-queue.
    """

    def test_hermes_broad_myagentdata_requires_paper_queue_mask(self):
        """Combined guard: hermes must not expose /opt/myagentdata/paper-queue.

        Three sequential rules — all must hold:

        Rule A (hole 1): No hermes volume may bind the real host paper-queue
        directory at any container path, regardless of whether a broad parent
        mount is present.  Covers direct narrow binds such as
        ``${HOME}/.myagentdata/paper-queue:/any/path:ro`` and an override that
        mounts the host path after a valid mask (last-mount-wins).

        Rule B (hole 2): If hermes mounts the broad parent
        ``${HOME}/.myagentdata`` at ``/opt/myagentdata``, the LAST mount
        targeting ``/opt/myagentdata/paper-queue`` after that broad mount must
        be a valid mask (non-host-path source).  Docker last-mount-wins: an
        earlier valid mask overwritten by a later invalid one provides no
        isolation.

        Rule C (hole 3): If the last valid mask is a named volume, that volume
        name must be declared in the top-level ``volumes:`` section of
        docker-compose.yml.  An undeclared named volume cannot be created by
        Docker and would leave paper-queue unmasked at runtime.  Anonymous
        volumes need no declaration.

        Currently RED: hermes has the broad parent mount (Rule B not satisfied —
        no mask at /opt/myagentdata/paper-queue).
        """
        volumes = _compose_service_volumes("hermes")

        # Rule A: no hermes volume may bind the real host paper-queue directory.
        assert not _any_volume_binds_host_paper_queue(volumes), (
            "hermes must not bind ${HOME}/.myagentdata/paper-queue at any "
            "container path.  Even a direct narrow bind exposes queue.sqlite to "
            "daoyuan's context after Phase 3, and a bind appearing after a valid "
            "mask overwrites it (Docker last-mount-wins)."
        )

        # Rule B: broad parent mount requires an effective mask.
        broad_index = _broad_myagentdata_mount_index(volumes)
        if broad_index == -1:
            # No broad mount and Rule A passed → no paper-queue exposure via any
            # hermes volume.  Narrow-mount approach (rule 3) is acceptable.
            return

        assert _has_valid_paper_queue_mask(volumes, broad_index), (
            "hermes mounts ${HOME}/.myagentdata at /opt/myagentdata (broad parent "
            f"mount at volumes[{broad_index}]: {volumes[broad_index]!r}), which "
            "exposes paper-queue/queue.sqlite to daoyuan's context after Phase 3. "
            "The LAST mount targeting /opt/myagentdata/paper-queue after the broad "
            "mount must be a valid mask whose source is NOT the real host "
            "paper-queue directory. "
            "Acceptable fix: add an empty named-volume or anonymous-volume mask "
            "after the broad mount, e.g. '- paper-queue-mask:/opt/myagentdata/paper-queue' "
            "(declare 'paper-queue-mask:' under top-level volumes: as well), "
            "or replace the broad mount with per-subdirectory narrow mounts that "
            "exclude paper-queue."
        )

        # Rule C: a named-volume mask must be declared in top-level volumes:.
        last_mask = _last_pq_mount_after(volumes, broad_index)
        if last_mask is not None:
            parts = last_mask.split(":")
            if len(parts) >= 2:
                src = parts[0]
                if _is_named_volume_source(src):
                    declared = _top_level_volumes(COMPOSE)
                    assert src in declared, (
                        f"Named volume {src!r} is used as the paper-queue mask but "
                        "is not declared in the top-level volumes: section of "
                        "docker-compose.yml.  An undeclared named volume cannot be "
                        "created by Docker and would leave paper-queue unmasked at "
                        "runtime.  Add it as an empty named volume:\n"
                        f"  volumes:\n    {src}:  # paper-queue isolation mask"
                    )

    def test_hermes_agentops_data_remains_accessible(self):
        """hermes must retain a path to /opt/myagentdata/agentops.

        skills/morning-triage-v2/SKILL.md reads /opt/myagentdata/agentops/inbox.md.
        Dropping the broad myagentdata mount entirely without adding a narrow
        agentops mount would break morning triage (rule 4: do not drop the whole
        myagentdata mount without preserving agentops access).
        """
        volumes = _compose_service_volumes("hermes")
        # Broad parent mount implicitly includes agentops.
        has_broad = _broad_myagentdata_mount_index(volumes) != -1
        # Or a specific narrow mount for agentops.
        has_agentops_narrow = any(
            "myagentdata/agentops" in v and "/opt/myagentdata/agentops" in v
            for v in volumes
        )
        assert has_broad or has_agentops_narrow, (
            "hermes must have access to /opt/myagentdata/agentops for morning-triage. "
            "Either keep the broad ${HOME}/.myagentdata:/opt/myagentdata mount "
            "(with a valid paper-queue mask) or add a narrow agentops-specific mount "
            "such as '- ${HOME}/.myagentdata/agentops:/opt/myagentdata/agentops:ro'."
        )

    def test_paper_queue_mcp_still_mounts_queue_at_data(self):
        """paper-queue-mcp must still mount the host paper-queue dir at /data (rule 5).

        The MCP server is the only authorised writer of queue.sqlite; removing its
        mount would break all paper-queue operations.
        """
        volumes = _compose_service_volumes("paper-queue-mcp")
        assert any("myagentdata/paper-queue:/data" in v for v in volumes), (
            "paper-queue-mcp must mount ${HOME}/.myagentdata/paper-queue at /data; "
            "that mount is missing or the target path has changed."
        )

    def test_hermes_daoyuan_still_cannot_see_queue_db(self):
        """hermes-daoyuan must still not mount the queue DB directly (rule 6).

        This test mirrors the existing test_daoyuan_cannot_see_the_queue_db but
        is kept here to ensure the hermes-daoyuan isolation guard is not removed
        when the new hermes-level guard is added.
        """
        block = _service_block("hermes-daoyuan")
        assert "myagentdata/paper-queue" not in block, (
            "hermes-daoyuan must not mount paper-queue — it must access the queue "
            "exclusively via the MCP server."
        )

    # -- Helper-logic verification (rule 7) -----------------------------------
    # These tests exercise _has_valid_paper_queue_mask directly with synthetic
    # volume lists to document and lock in which inputs are accepted or rejected.

    def test_real_host_path_does_not_satisfy_mask(self):
        """A bind-mount from the real host paper-queue path must NOT satisfy the mask.

        Rule 7: mounting the same host directory at the container path still exposes
        the queue data — it is not a true mask.
        """
        fake_vols = [
            "${HOME}/.myagentdata:/opt/myagentdata:ro",
            "${HOME}/.myagentdata/paper-queue:/opt/myagentdata/paper-queue:ro",
        ]
        broad_idx = _broad_myagentdata_mount_index(fake_vols)
        assert broad_idx != -1, "Setup error: broad mount not detected"
        assert not _has_valid_paper_queue_mask(fake_vols, broad_idx), (
            "A bind-mount from ${HOME}/.myagentdata/paper-queue must NOT satisfy "
            "the mask requirement (rule 7): it exposes the same queue data."
        )

    def test_anonymous_volume_mask_is_accepted(self):
        """An anonymous volume at /opt/myagentdata/paper-queue is a valid mask."""
        fake_vols = [
            "${HOME}/.myagentdata:/opt/myagentdata:ro",
            "/opt/myagentdata/paper-queue",  # anonymous volume (bare container path)
        ]
        broad_idx = _broad_myagentdata_mount_index(fake_vols)
        assert broad_idx != -1, "Setup error"
        assert _has_valid_paper_queue_mask(fake_vols, broad_idx), (
            "An anonymous volume (bare container path) at /opt/myagentdata/paper-queue "
            "must satisfy the mask requirement."
        )

    def test_named_volume_mask_is_accepted(self):
        """A named-volume mount at /opt/myagentdata/paper-queue is a valid mask."""
        fake_vols = [
            "${HOME}/.myagentdata:/opt/myagentdata:ro",
            "paper-queue-mask:/opt/myagentdata/paper-queue",
        ]
        broad_idx = _broad_myagentdata_mount_index(fake_vols)
        assert broad_idx != -1, "Setup error"
        assert _has_valid_paper_queue_mask(fake_vols, broad_idx), (
            "A named-volume mask (paper-queue-mask:/opt/myagentdata/paper-queue) "
            "must satisfy the mask requirement."
        )

    def test_mask_before_broad_mount_is_not_accepted(self):
        """A mask that appears BEFORE the broad mount does not hide paper-queue.

        In Docker Compose, later mounts overwrite earlier ones for the same path.
        A 'mask' that precedes the broad parent mount is overwritten by the broad
        mount and does not provide isolation.
        """
        fake_vols = [
            "paper-queue-mask:/opt/myagentdata/paper-queue",  # mask is FIRST
            "${HOME}/.myagentdata:/opt/myagentdata:ro",  # broad mount overwrites mask
        ]
        broad_idx = _broad_myagentdata_mount_index(fake_vols)
        assert broad_idx != -1, "Setup error"
        # _has_valid_paper_queue_mask only inspects volumes AFTER broad_idx.
        assert not _has_valid_paper_queue_mask(fake_vols, broad_idx), (
            "A mask that appears before the broad parent mount must NOT satisfy "
            "the requirement — Docker applies mounts in order, so the broad mount "
            "overwrites the earlier mask."
        )

    # -- Hole 1: narrow direct bind without broad mount ----------------------

    def test_narrow_direct_bind_without_broad_mount_is_detected(self):
        """A narrow bind of the host paper-queue dir must be detected even without
        a broad parent mount.

        Hole 1: the previous implementation returned early success when
        ``_broad_myagentdata_mount_index`` returned -1, so a direct narrow bind
        ``${HOME}/.myagentdata/paper-queue:/any/path:ro`` was silently missed.
        Rule A (``_any_volume_binds_host_paper_queue``) catches it independently.
        """
        fake_vols = [
            "${HOME}/.hermes:/opt/data",
            # No broad myagentdata parent mount — but a direct narrow bind:
            "${HOME}/.myagentdata/paper-queue:/opt/myagentdata/paper-queue:ro",
        ]
        assert (
            _broad_myagentdata_mount_index(fake_vols) == -1
        ), "Setup error: broad mount should not be present in this fixture."
        assert _any_volume_binds_host_paper_queue(fake_vols), (
            "_any_volume_binds_host_paper_queue must return True for a direct "
            "narrow bind of the host paper-queue directory even when no broad "
            "parent mount is present."
        )

    def test_narrow_bind_at_different_container_path_is_detected(self):
        """A narrow bind of the host paper-queue dir at a non-canonical path is
        also detected by Rule A.

        The check is source-based, not target-based, so mounting the host
        paper-queue dir at e.g. /opt/pq also fails.
        """
        fake_vols = [
            "${HOME}/.myagentdata/paper-queue:/opt/pq:ro",
        ]
        assert _any_volume_binds_host_paper_queue(fake_vols), (
            "_any_volume_binds_host_paper_queue must catch a host paper-queue bind "
            "even when the container target is not /opt/myagentdata/paper-queue."
        )

    # -- Hole 2: last-mount-wins (broad → valid mask → real host path) -------

    def test_last_mount_wins_mask_then_real_path_fails(self):
        """broad mount → valid mask → real host path must fail.

        Hole 2: the previous implementation returned True at the first valid
        mask and ignored all subsequent mounts.  A real-host-path bind appearing
        after the mask overwrites it (Docker last-mount-wins) and re-exposes the
        queue.  Both Rule A and the updated ``_has_valid_paper_queue_mask``
        must catch this sequence.
        """
        fake_vols = [
            "${HOME}/.myagentdata:/opt/myagentdata:ro",
            "paper-queue-mask:/opt/myagentdata/paper-queue",  # valid mask
            # This bind appears last and overwrites the mask:
            "${HOME}/.myagentdata/paper-queue:/opt/myagentdata/paper-queue:ro",
        ]
        broad_idx = _broad_myagentdata_mount_index(fake_vols)
        assert broad_idx != -1, "Setup error: broad mount not detected."
        # Rule A: the real host path is present in the volume list at all.
        assert _any_volume_binds_host_paper_queue(fake_vols), (
            "_any_volume_binds_host_paper_queue must return True when the real "
            "host paper-queue path appears in any volume, even after a valid mask."
        )
        # Rule B (last-mount-wins): the final mount at the container path is invalid.
        assert not _has_valid_paper_queue_mask(fake_vols, broad_idx), (
            "_has_valid_paper_queue_mask must return False when the LAST mount at "
            "/opt/myagentdata/paper-queue is the real host path, even if an "
            "earlier valid mask exists (Docker last-mount-wins)."
        )

    # -- Hole 3: named volume declaration ------------------------------------

    def test_undeclared_named_volume_mask_is_rejected(self):
        """A named volume used as mask but absent from top-level volumes: is rejected.

        Hole 3: an undeclared named volume cannot be created by Docker at runtime,
        leaving the paper-queue directory unmasked.  ``_is_named_volume_source``
        must identify the mask source as a named volume, and
        ``_top_level_volumes`` must confirm it is absent from declarations.
        """
        compose_snippet = """\
services:
  hermes:
    volumes:
      - ${HOME}/.myagentdata:/opt/myagentdata:ro
      - paper-queue-mask:/opt/myagentdata/paper-queue
volumes: {}
"""
        declared = _top_level_volumes(compose_snippet)
        assert "paper-queue-mask" not in declared, (
            "Setup error: 'paper-queue-mask' should not appear in an empty "
            "top-level volumes: section."
        )
        # Confirm the helper correctly identifies it as a named volume.
        assert _is_named_volume_source("paper-queue-mask"), (
            "_is_named_volume_source must return True for 'paper-queue-mask': "
            "it does not start with /, ~, $, or . and is therefore a named volume."
        )

    def test_declared_named_volume_mask_is_accepted(self):
        """A named volume declared in top-level volumes: satisfies Rule C."""
        compose_snippet = """\
services:
  hermes:
    volumes:
      - ${HOME}/.myagentdata:/opt/myagentdata:ro
      - paper-queue-mask:/opt/myagentdata/paper-queue
volumes:
  paper-queue-mask:
"""
        declared = _top_level_volumes(compose_snippet)
        assert "paper-queue-mask" in declared, (
            "_top_level_volumes must return a set containing 'paper-queue-mask' "
            "when it is declared under the top-level volumes: key."
        )

    def test_anonymous_volume_needs_no_declaration(self):
        """An anonymous volume (bare container path) is not a named volume and
        needs no top-level declaration.

        ``_is_named_volume_source`` must return False for an empty string
        (anonymous volumes have no source field, hence src == '').
        """
        assert not _is_named_volume_source(""), (
            "_is_named_volume_source must return False for an empty source "
            "string — anonymous volumes have no source and need no declaration."
        )

    def test_bind_path_source_is_not_named_volume(self):
        """A host bind path is not a named volume, even if it looks like a name.

        Paths starting with ${, /, ~, or . must not be treated as named volumes
        so that Rule C does not mistakenly require them to be declared top-level.
        """
        for bind_src in [
            "${HOME}/.myagentdata/paper-queue",
            "/absolute/path",
            "~/relative-home",
            "./relative-local",
        ]:
            assert not _is_named_volume_source(
                bind_src
            ), f"_is_named_volume_source must return False for bind path {bind_src!r}."
