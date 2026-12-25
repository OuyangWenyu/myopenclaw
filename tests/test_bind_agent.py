"""Behavior tests for a Feishu-scanned Hermes agent.

The tests talk to the public functions in ``scripts/bind_agent.py`` and to
the committed defaults file. They do not start a Hermes container.
"""

from __future__ import annotations

import importlib.util
import json
import os
import stat
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from threading import Barrier

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULTS_PATH = REPO_ROOT / "agents" / "hermes-bind" / "defaults.yaml"

FORBIDDEN_ENV_KEYS = frozenset(
    {
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "MCP_YUQUE_MCP_API_KEY",
        "LARK_CLI_APP_SECRET",
        "MEMORY_TENCENTDB_GATEWAY_HOST",
        "MEMORY_TENCENTDB_GATEWAY_PORT",
    }
)

CHAT_SCOPES = [
    "im:message.p2p_msg:readonly",
    "im:message.group_at_msg:readonly",
    "im:message:readonly",
    "im:message:send_as_bot",
    "im:message.reactions:write_only",
    "im:resource",
    "im:chat:readonly",
]


def test_bind_defaults_keep_chat_scopes_and_drop_personal_keys() -> None:
    """A scanned bot may chat and call the shared model, and nothing else."""
    defaults = yaml.safe_load(DEFAULTS_PATH.read_text(encoding="utf-8"))
    feishu = defaults["feishu"]
    assert feishu["create_only"] is True
    assert feishu["preset"] is False
    assert feishu["scopes"] == CHAT_SCOPES
    assert feishu["events"] == ["im.message.receive_v1"]
    assert feishu["user_scopes"] == []
    assert feishu["callbacks"] == ["card.action.trigger"]

    env_keys = set(defaults["container"]["env_keys"])
    assert env_keys.isdisjoint(FORBIDDEN_ENV_KEYS)
    assert "DEEPSEEK_API_KEY" in env_keys
    assert "GLM_API_KEY" in env_keys
    assert "FEISHU_APP_SECRET" in env_keys
    assert defaults["container"]["memory"] == "4G"
    assert defaults["container"]["cpus"] == "1.0"


def _load():
    """Load the bind module by path, matching the rest of this test suite."""
    spec = importlib.util.spec_from_file_location(
        "bind_agent_under_test",
        REPO_ROOT / "scripts" / "bind_agent.py",
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _credential(**overrides: str):
    bind_agent = _load()
    values = {
        "client_id": "cli_test",
        "client_secret": "secret-value",
        "open_id": "ou_scanner",
        "tenant_brand": "feishu",
    }
    values.update(overrides)
    return bind_agent.Credential(**values)


def test_cli_reports_a_missing_model_key_without_a_traceback(tmp_path: Path) -> None:
    """The scan wrapper prints stderr verbatim; a traceback would bury the reason."""
    env_file = tmp_path / "model.env"
    env_file.write_text("GLM_API_KEY=glm-test\n", encoding="utf-8")
    completed = subprocess.run(
        [
            sys.executable,
            "scripts/bind_agent.py",
            "--materialize-profile",
            "--root",
            str(tmp_path / "pool"),
            "--profile-id",
            "aabbccdd",
            "--env-file",
            str(env_file),
        ],
        cwd=REPO_ROOT,
        input=json.dumps(
            {
                "client_id": "cli_test",
                "client_secret": "secret-value",
                "open_id": "ou_scanner",
            }
        ),
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 1
    assert "DEEPSEEK_API_KEY" in completed.stderr
    assert "Traceback" not in completed.stderr
    assert "secret-value" not in completed.stdout + completed.stderr


def test_register_app_options_are_create_only_and_chat_only() -> None:
    """The printed options are what registerApp would receive. No SDK call."""
    completed = subprocess.run(
        ["node", "scripts/feishu_register_app.mjs", "--print-options"],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    options = json.loads(completed.stdout)
    assert options["createOnly"] is True
    assert options["addons"]["preset"] is False
    assert options["addons"]["scopes"]["tenant"] == CHAT_SCOPES
    assert options["addons"]["scopes"]["user"] == []
    assert options["addons"]["events"]["items"]["tenant"] == ["im.message.receive_v1"]
    assert options["addons"]["callbacks"]["items"] == ["card.action.trigger"]
    rendered = completed.stdout + completed.stderr
    for forbidden in ("docx", "drive", "contact", "client_secret"):
        assert forbidden not in rendered

    package = json.loads(
        (REPO_ROOT / "services" / "agent-bind" / "package.json").read_text(
            encoding="utf-8"
        )
    )
    assert package["dependencies"]["@larksuiteoapi/node-sdk"] == "1.72.0"


def test_bind_tool_lockfile_pins_the_sdk_and_qr_library() -> None:
    """npm ci from this lockfile is the bind tool's environment."""
    package_root = REPO_ROOT / "services" / "agent-bind"
    package = json.loads((package_root / "package.json").read_text(encoding="utf-8"))
    assert package["dependencies"] == {
        "@larksuiteoapi/node-sdk": "1.72.0",
        "qrcode": "1.5.4",
    }
    lock = json.loads((package_root / "package-lock.json").read_text(encoding="utf-8"))
    packages = lock["packages"]
    assert packages["node_modules/@larksuiteoapi/node-sdk"]["version"] == "1.72.0"
    assert packages["node_modules/qrcode"]["version"] == "1.5.4"


def test_bind_page_renders_a_qr_without_the_secret() -> None:
    """The loopback page shows the verification URL as a QR code and nothing else."""
    url = "https://accounts.feishu.cn/oauth/v1/verify?code=abc&x=<script>"
    rendered = subprocess.run(
        ["node", "scripts/feishu_register_app.mjs", "--render-page", url],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert rendered.returncode == 0, rendered.stderr
    html = rendered.stdout
    assert '<svg width="280" height="280" ' in html
    assert "client_secret" not in html + rendered.stderr
    assert "<script>" not in html
    assert (
        "https://accounts.feishu.cn/oauth/v1/verify?code=abc&amp;x=&lt;script&gt;"
        in html
    )

    refused = subprocess.run(
        [
            "node",
            "scripts/feishu_register_app.mjs",
            "--host",
            "0.0.0.0",
            "--render-page",
            url,
        ],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert refused.returncode != 0
    assert "<svg" not in refused.stdout
    assert "client_secret" not in refused.stdout + refused.stderr

    served = subprocess.run(
        ["node", "scripts/feishu_register_app.mjs", "--serve-check", url],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert served.returncode == 0, served.stderr
    assert "<svg" in served.stdout
    assert "client_secret" not in served.stdout + served.stderr


def test_bind_page_refuses_to_listen_on_every_interface() -> None:
    """A public bind page could attach the shared model key to someone else's app."""
    bind_agent = _load()
    with pytest.raises(bind_agent.BindError):
        bind_agent.serve("0.0.0.0")
    assert "client_secret" not in bind_agent.page_html()


def test_hermes_backup_keeps_bound_agents_and_drops_env(tmp_path: Path) -> None:
    """A missing personal ~/.hermes must not skip the scanned-agent snapshot."""
    home = tmp_path / "home"
    agent = home / ".hermes-agents" / "aabbccdd"
    config = agent / "profiles" / "owner" / "config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("memory:\n  provider: local\n", encoding="utf-8")
    (agent / ".env").write_text(
        "FEISHU_APP_SECRET=super-secret-value\n",
        encoding="utf-8",
    )
    secret_file = agent / "secrets" / "deepseek-api-key"
    secret_file.parent.mkdir()
    secret_file.write_text("sk-live-model-key", encoding="utf-8")
    (agent / "bind.json").write_text('{"client_id": "cli_test"}\n', encoding="utf-8")
    backup_root = tmp_path / "backups"
    env = os.environ.copy()
    env["HOME"] = str(home)
    env["BACKUP_ROOT"] = str(backup_root)
    env["BACKUP_KEEP_DAYS"] = "30"
    env["BACKUP_SKIP_PRUNE"] = "1"
    completed = subprocess.run(
        ["bash", "hermes/scripts/backup.sh", "2026-11-13_151500"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr + completed.stdout
    snapshot = backup_root / "hermes-agents" / "2026-11-13_151500" / "aabbccdd"
    assert (snapshot / "profiles" / "owner" / "config.yaml").is_file()
    assert (snapshot / "bind.json").is_file()
    assert not (snapshot / ".env").exists()
    copied = "\n".join(
        path.read_text(encoding="utf-8", errors="ignore")
        for path in snapshot.rglob("*")
        if path.is_file()
    )
    assert "super-secret-value" not in copied
    assert not (snapshot / "secrets" / "deepseek-api-key").exists()
    assert "sk-live-model-key" not in copied

    old = backup_root / "hermes-agents" / "2020-01-01_000000" / "gone"
    old.parent.mkdir(parents=True)
    old.write_text("stale", encoding="utf-8")
    kept_day = (date.today() - timedelta(days=1)).strftime("%Y-%m-%d")
    kept = backup_root / "hermes-agents" / f"{kept_day}_100000" / "kept"
    kept.parent.mkdir(parents=True)
    kept.write_text("recent", encoding="utf-8")
    env.pop("BACKUP_SKIP_PRUNE", None)
    pruned = subprocess.run(
        ["bash", "hermes/scripts/backup.sh", "2026-11-13_151501"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert pruned.returncode == 0, pruned.stderr + pruned.stdout
    assert not old.parent.exists()
    assert kept.is_file()
    assert (
        backup_root / "hermes-agents" / "2026-11-13_151501" / "aabbccdd" / "bind.json"
    ).is_file()

    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    mount = "${HOME}/.hermes-agents:/root/.hermes-agents:ro"
    assert compose.count(mount) == 1
    assert compose.index(mount) > compose.index("\n  backup-cron:")


def _apply_credential(
    root: Path, env_file: Path, credential: dict, *, profile_id: str, owner_id: str
) -> subprocess.CompletedProcess[str]:
    """Run the public dry-run entry. It must not execute docker compose."""
    return subprocess.run(
        [
            "node",
            "scripts/feishu_register_app.mjs",
            "--apply-credential",
            "--root",
            str(root),
            "--env-file",
            str(env_file),
            "--owner-id",
            owner_id,
            "--profile-id",
            profile_id,
            "--dry-run",
        ],
        cwd=REPO_ROOT,
        input=json.dumps(credential),
        capture_output=True,
        text=True,
        check=False,
        # runBinder 默认用 `uv run ... python3`；Windows 上没有 python3.exe，
        # 指到当前解释器（同时保证 PyYAML 已在环境里）。
        env={**os.environ, "AGENT_BIND_PYTHON": sys.executable},
    )


def test_apply_credential_creates_one_pool_profile(tmp_path: Path) -> None:
    """The scan wrapper lands the assistant as a profile of the owner's pool."""
    env_file = tmp_path / "model.env"
    env_file.write_text("DEEPSEEK_API_KEY=sk-test\n", encoding="utf-8")
    completed = _apply_credential(
        tmp_path / "agents",
        env_file,
        {
            "client_id": "cli_test",
            "client_secret": "secret-value",
            "open_id": "ou_scanner",
            "tenant_brand": "feishu",
        },
        profile_id="aabbccdd",
        owner_id="owner1",
    )
    assert completed.returncode == 0, completed.stderr
    assert "secret-value" not in completed.stdout + completed.stderr
    record = json.loads(completed.stdout)
    assert record["profile"] == "aabbccdd"
    assert record["container_name"] == "hermes-pool-owner1"
    profile = tmp_path / "agents" / "owner1" / "profiles" / "aabbccdd"
    assert (profile / "config.yaml").is_file()
    assert (profile / ".env").is_file()
    assert (profile / "SOUL.md").is_file()


# ── Layout C: one container, one home, many profiles, one multiplex gateway ──


def test_pool_profile_keeps_everything_under_profiles(tmp_path: Path, monkeypatch) -> None:
    """One assistant = one profile; nothing of it lands in the home root."""
    bind_agent = _load()
    # 不跑真实 docker chown（_share_pool_home 会把 .env 加 g+rw，模式还取决于本机镜像）
    monkeypatch.setattr(bind_agent, "_share_pool_home", lambda home: None)
    record = bind_agent.materialize_profile(
        tmp_path,
        _credential(),
        model_env={"DEEPSEEK_API_KEY": "sk-test", "GLM_API_KEY": "glm-test"},
        profile_id="aabbccdd",
        create_home=True,
    )

    profile = tmp_path / "profiles" / "aabbccdd"
    assert record["profile"] == "aabbccdd"
    assert record["profile_dir"] == str(profile)
    for name in (".env", "SOUL.md", "config.yaml", "gateway_state.json"):
        assert (profile / name).is_file(), name

    # 容器级文件对所有 profile 可见，助手自己的东西一个都不许落在根上
    assert not (tmp_path / ".env").exists()
    assert not (tmp_path / "config.yaml").exists()
    assert not (tmp_path / "bind.json").exists()

    config = yaml.safe_load((profile / "config.yaml").read_text(encoding="utf-8"))
    # 池里由 host 的多路复用网关服务，profile 自己不许 standalone（那是 #96 的冲突源）
    assert "gateway" not in config
    assert config["_config_version"] == 52
    assert config["memory"]["provider"] == "builtin"
    assert config["platforms"]["api_server"]["enabled"] is False

    env_path = profile / ".env"
    env_text = env_path.read_text(encoding="utf-8")
    assert "FEISHU_APP_ID=cli_test" in env_text
    assert "FEISHU_APP_SECRET=secret-value" in env_text
    assert "DEEPSEEK_API_KEY=sk-test" in env_text
    # defaults.yaml 里写的是 owner（布局 A），池里必须跟着 profile 名走
    assert "HERMES_PROFILE=aabbccdd" in env_text
    if os.name != "nt":
        # Windows 的 chmod 只切只读位，POSIX 权限只能在类 Unix 上验证
        assert stat.S_IMODE(env_path.stat().st_mode) == 0o600

    state = json.loads((profile / "gateway_state.json").read_text(encoding="utf-8"))
    # container_boot 只 fold desired_state=running 的 profile
    assert state["desired_state"] == "running"
    assert (profile / "SOUL.md").read_text(encoding="utf-8").strip()


def test_pool_profile_refuses_duplicates_and_one_app_twice(tmp_path: Path) -> None:
    """Two profiles may not share an id, nor poll the same Feishu app."""
    bind_agent = _load()
    model_env = {"DEEPSEEK_API_KEY": "sk-test"}
    bind_agent.materialize_profile(
        tmp_path, _credential(), model_env=model_env, profile_id="aabbccdd", create_home=True
    )

    with pytest.raises(bind_agent.BindError, match="already exists"):
        bind_agent.materialize_profile(
            tmp_path, _credential(client_id="cli_other"), model_env=model_env, profile_id="aabbccdd"
        )
    with pytest.raises(bind_agent.BindError, match="Feishu app already belongs"):
        bind_agent.materialize_profile(
            tmp_path, _credential(), model_env=model_env, profile_id="11223344"
        )

    profiles = [path.name for path in (tmp_path / "profiles").iterdir() if path.is_dir()]
    assert profiles == ["aabbccdd"]


def test_pool_profile_rejects_a_bad_id_and_a_missing_home(tmp_path: Path) -> None:
    """Ids are 8 hex chars; a pool home must exist before a profile is added."""
    bind_agent = _load()
    model_env = {"DEEPSEEK_API_KEY": "sk-test"}
    with pytest.raises(bind_agent.BindError, match="invalid assistant id"):
        bind_agent.materialize_profile(
            tmp_path, _credential(), model_env, profile_id="owner"
        )
    with pytest.raises(bind_agent.BindError, match="pool home is missing"):
        bind_agent.materialize_profile(
            tmp_path / "absent", _credential(), model_env, profile_id="aabbccdd"
        )


def test_pool_compose_runs_one_multiplex_gateway(tmp_path: Path) -> None:
    """One service, one root gateway, no container-level credentials."""
    bind_agent = _load()
    owner_id = "0" * 32
    document = yaml.safe_load(
        bind_agent.pool_compose_document(
            tmp_path, bind_agent.load_defaults(), owner_id=owner_id, memory="4g"
        )
    )

    assert document["name"] == f"hermes-pool-{owner_id}"
    (service,) = document["services"].values()
    # --replace：重启后根网关接管整个 home，把它服务的所有 bot 一起连回来
    assert service["command"] == "gateway run --replace"
    # 凭据按 profile 放；容器级 env_file 会让 root 网关抢走某个助手 app_id
    assert "env_file" not in service
    assert "HERMES_PROFILE" not in service["environment"]
    # wrapper 靠它保留整池 desired_state、跳过「只留本 profile」的清扫
    assert service["environment"]["HERMES_POOL"] == "1"
    assert service["volumes"][0] == f"{tmp_path}:/opt/data"
    assert service["deploy"]["resources"]["limits"]["memory"] == "4g"
    assert service["logging"]["driver"] == "local"
    assert service["labels"]["com.myopenclaw.pool-owner"] == owner_id
