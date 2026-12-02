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
    assert feishu["callbacks"] == []

    env_keys = set(defaults["container"]["env_keys"])
    assert env_keys.isdisjoint(FORBIDDEN_ENV_KEYS)
    assert "DEEPSEEK_API_KEY" in env_keys
    assert "GLM_API_KEY" in env_keys
    assert "FEISHU_APP_SECRET" in env_keys
    assert defaults["container"]["memory"] == "2G"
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


def test_materialize_writes_builtin_memory_and_hides_the_secret(tmp_path: Path) -> None:
    """The agent home keeps built-in memory, and the secret stays out of bind.json."""
    bind_agent = _load()
    result = bind_agent.materialize(
        tmp_path,
        _credential(),
        model_env={"DEEPSEEK_API_KEY": "sk-test", "GLM_API_KEY": "glm-test"},
    )

    config = yaml.safe_load(
        (result.home / "profiles" / "owner" / "config.yaml").read_text(encoding="utf-8")
    )
    assert config["memory"]["provider"] == "builtin"
    assert config["memory"]["memory_enabled"] is True
    assert config["model"]["default"] == "deepseek-flash"
    # v0.23 要求 per-profile 网关显式 opt-in，配置版本也要带上（见 #96）
    assert config["gateway"]["standalone"] is True
    assert config["_config_version"] == 52

    # New agents are born with the DeepSeek voice capability.
    assert config["tts"]["provider"] == "deepseek"
    assert config["stt"]["provider"] == "deepseek"
    assert config["voice"]["auto_tts"] is True
    assert config["tts"]["providers"]["deepseek"]["env_passthrough"] == ["DEEPSEEK_API_KEY"]
    assert config["stt"]["providers"]["deepseek"]["env_passthrough"] == ["DEEPSEEK_API_KEY"]

    # 平台凭据落在 profile 级 .env：容器级 env 会被 root 网关读到并抢同一条连接
    root_env_path = result.home / ".env"
    root_env_text = root_env_path.read_text(encoding="utf-8")
    assert "FEISHU_APP_SECRET" not in root_env_text
    assert "DEEPSEEK_API_KEY=sk-test" in root_env_text
    assert stat.S_IMODE(root_env_path.stat().st_mode) == 0o600

    profile_env_path = result.home / "profiles" / "owner" / ".env"
    profile_env_text = profile_env_path.read_text(encoding="utf-8")
    assert "FEISHU_APP_SECRET=secret-value" in profile_env_text
    assert "FEISHU_ALLOWED_USERS=ou_scanner" in profile_env_text
    assert stat.S_IMODE(profile_env_path.stat().st_mode) == 0o600

    bind_text = (result.home / "bind.json").read_text(encoding="utf-8")
    assert "secret-value" not in bind_text
    assert "cli_test" in bind_text
    assert result.home.name != ".hermes"


def test_materialize_refuses_a_missing_open_id(tmp_path: Path) -> None:
    """No open_id means no directory. Pairing mode is not a fallback."""
    bind_agent = _load()
    with pytest.raises(bind_agent.BindError):
        bind_agent.materialize(
            tmp_path,
            _credential(open_id=""),
            model_env={"DEEPSEEK_API_KEY": "sk-test", "GLM_API_KEY": "glm-test"},
        )
    assert list(tmp_path.iterdir()) == []


def test_materialize_refuses_when_the_model_key_is_missing(tmp_path: Path) -> None:
    """An agent without the primary model key would connect and then fail every turn."""
    bind_agent = _load()
    with pytest.raises(bind_agent.BindError):
        bind_agent.materialize(
            tmp_path,
            _credential(),
            model_env={"GLM_API_KEY": "glm-test"},
        )
    assert not (tmp_path / "compose.yml").exists()
    assert [path for path in tmp_path.iterdir() if path.is_dir()] == []


def test_rescan_of_an_existing_app_needs_no_model_key(tmp_path: Path) -> None:
    """The home already holds the key; re-scanning the same app must still work."""
    bind_agent = _load()
    first = bind_agent.materialize(
        tmp_path,
        _credential(),
        model_env={"DEEPSEEK_API_KEY": "sk-test", "GLM_API_KEY": "glm-test"},
    )
    again = bind_agent.materialize(tmp_path, _credential(), model_env={})
    assert again.created is False
    assert again.home == first.home


def test_managed_tasks_materialize_in_parallel_without_rewriting_shared_compose(tmp_path):
    bind_agent = _load()
    root = tmp_path / "agents"
    root.mkdir()
    shared = root / "compose.yml"
    shared.write_text("services: {}\n", encoding="utf-8")
    job_ids = ("1" * 32, "2" * 32)

    def materialize(job_id):
        env_file = tmp_path / f"{job_id}.env"
        model_key = f"model-{job_id}"
        env_file.write_text(f"DEEPSEEK_API_KEY={model_key}\n", encoding="utf-8")
        payload = {
            "client_id": f"cli_{job_id}",
            "client_secret": f"app-secret-{job_id}",
            "open_id": f"ou_{job_id}",
        }
        return bind_agent.materialize_stdin(root, payload, env_file, creation_id=job_id)

    with ThreadPoolExecutor(max_workers=2) as executor:
        records = list(executor.map(materialize, job_ids))

    assert shared.read_text(encoding="utf-8") == "services: {}\n"
    for job_id, other_id, record in zip(job_ids, reversed(job_ids), records, strict=True):
        assistant_id = job_id[:8]
        name = f"hermes-bind-{assistant_id}"
        project = f"hermes-bind-{job_id}"
        home = root / assistant_id
        compose = home / "compose.yml"
        document = yaml.safe_load(compose.read_text(encoding="utf-8"))
        assert record["agent_id"] == assistant_id
        assert record["compose_project"] == project
        assert record["up_command"][3:6] == [str(compose), "-p", project]
        assert document["name"] == project
        assert list(document["services"]) == [name]
        service = document["services"][name]
        assert service["labels"]["com.myopenclaw.creation-id"] == job_id
        assert service["env_file"] == [str(home / ".env")]
        assert service["volumes"][0] == f"{home}:/opt/data"
        assert "ports" not in service
        private_env = (home / ".env").read_text(encoding="utf-8")
        assert f"DEEPSEEK_API_KEY=model-{job_id}" in private_env
        assert other_id not in private_env
        with pytest.raises(bind_agent.BindError):
            materialize(job_id)
        with pytest.raises(bind_agent.BindError, match="directory already exists"):
            materialize(assistant_id + "f" * 24)

        rescanned = bind_agent.materialize(
            root, _credential(client_id=f"cli_{job_id}"), model_env={}
        )
        assert not rescanned.created
        assert bind_agent.launch_record(root, rescanned)["compose_project"] == project

    bind_agent.materialize(root, _credential(), model_env={"DEEPSEEK_API_KEY": "legacy-key"})
    legacy = yaml.safe_load(shared.read_text(encoding="utf-8"))
    assert len(legacy["services"]) == 1
    assert not any(f"hermes-bind-{job_id[:8]}" in legacy["services"] for job_id in job_ids)


def test_managed_tasks_cannot_bind_the_same_app_twice(tmp_path):
    bind_agent = _load()
    credential = _credential()
    barrier = Barrier(2)

    def create(job_id):
        barrier.wait(timeout=5)
        try:
            return bind_agent.materialize(
                tmp_path, credential, {"DEEPSEEK_API_KEY": "test"}, creation_id=job_id,
            ).created
        except bind_agent.BindError as error:
            assert str(error) == "Feishu app already belongs to an assistant"
            return False

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(create, ("1" * 32, "2" * 32))) == [False, True]
    assert len(list(tmp_path.glob("*/bind.json"))) == 1


@pytest.mark.parametrize("scenario", ["duplicate", "different-app", "stopped", "wrong-mount", "wrong-record", "timeout"])
def test_protected_binding_uses_only_its_verified_container(tmp_path, monkeypatch, scenario):
    bind_agent = _load()
    credential = _credential()
    existing = bind_agent.materialize(
        tmp_path, credential, {"DEEPSEEK_API_KEY": "test"}, creation_id="1" * 32,
    )
    binding_path = existing.home / "bind.json"
    original_read = Path.read_text
    record = json.loads(original_read(binding_path, encoding="utf-8"))
    name = record["container_name"]
    if scenario == "wrong-record":
        record["agent_id"] = "22222222"
    container_id = "a" * 64
    calls = []

    def simulated_read(path, *args, **kwargs):
        if path == binding_path:
            raise PermissionError()
        return original_read(path, *args, **kwargs)

    def simulated_docker(args, **kwargs):
        calls.append(args)
        assert args[0] == "docker"
        if args[1:3] == ["container", "inspect"]:
            assert args[-1] == name
            source = existing.home.resolve()
            if scenario == "wrong-mount":
                source = tmp_path
            mounts = [{"Type": "bind", "Source": str(source), "Destination": "/opt/data"}]
            running = "false" if scenario == "stopped" else "true"
            output = "\n".join([container_id, f"/{name}", running, json.dumps(mounts)])
        else:
            assert args[1:7] == ["exec", "--user", "0", "--workdir", "/", container_id]
            assert "/opt/data/bind.json" in args[-1]
            if scenario == "timeout":
                raise subprocess.TimeoutExpired(args, kwargs["timeout"])
            output = json.dumps(record)
        return subprocess.CompletedProcess(args, 0, output, "")

    monkeypatch.setattr(Path, "read_text", simulated_read)
    monkeypatch.setattr(bind_agent.subprocess, "run", simulated_docker)
    if scenario == "different-app":
        result = bind_agent.materialize(
            tmp_path, _credential(client_id="cli_other"),
            {"DEEPSEEK_API_KEY": "test"}, creation_id="2" * 32,
        )
        assert result.created
    elif scenario == "duplicate":
        with pytest.raises(bind_agent.BindError, match="Feishu app already belongs"):
            bind_agent.materialize(tmp_path, credential, creation_id="2" * 32)
    else:
        with pytest.raises(bind_agent.BindError, match="could not verify"):
            bind_agent.materialize(
                tmp_path, _credential(client_id="cli_other"),
                {"DEEPSEEK_API_KEY": "test"}, creation_id="2" * 32,
            )
    assert len(calls) == (1 if scenario in {"stopped", "wrong-mount"} else 2)
    assert (tmp_path / "22222222").exists() == (scenario == "different-app")


def test_cli_reports_a_missing_model_key_without_a_traceback(tmp_path: Path) -> None:
    """The scan wrapper prints stderr verbatim; a traceback would bury the reason."""
    env_file = tmp_path / "model.env"
    env_file.write_text("GLM_API_KEY=glm-test\n", encoding="utf-8")
    completed = subprocess.run(
        [
            sys.executable,
            "scripts/bind_agent.py",
            "--materialize-stdin",
            "--root",
            str(tmp_path / "agents"),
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


def test_materialize_does_not_create_a_second_home_for_the_same_app(
    tmp_path: Path,
) -> None:
    """One Feishu app id maps to one agent directory."""
    bind_agent = _load()
    model_env = {"DEEPSEEK_API_KEY": "sk-test", "GLM_API_KEY": "glm-test"}
    first = bind_agent.materialize(tmp_path, _credential(), model_env=model_env)
    second = bind_agent.materialize(tmp_path, _credential(), model_env=model_env)
    homes = [path for path in tmp_path.iterdir() if path.is_dir()]
    assert homes == [first.home]
    assert second.home == first.home
    assert second.created is False


def test_compose_mounts_only_the_agent_home_and_publishes_no_port(
    tmp_path: Path,
) -> None:
    """The generated file cannot attach the personal Hermes home or a host port."""
    bind_agent = _load()
    result = bind_agent.materialize(
        tmp_path,
        _credential(),
        model_env={"DEEPSEEK_API_KEY": "sk-test", "GLM_API_KEY": "glm-test"},
    )
    document = yaml.safe_load(result.compose_text)
    assert document["name"] == "hermes-bind"
    service = document["services"][f"hermes-bind-{result.agent_id}"]
    assert "ports" not in service
    assert "ports" not in document
    assert service["deploy"]["resources"]["limits"]["memory"] == "2G"
    assert service["volumes"] == [
        f"{result.home}:/opt/data",
        "email-config-none:/opt/data/.config/himalaya",
        "email-tokens-none:/opt/data/.config/ortie",
    ]
    assert "secret-value" not in result.compose_text
    assert ".hermes:" not in result.compose_text
    assert document["networks"]["myopenclaw-net"]["external"] is True
    assert document["networks"]["myopenclaw-net"]["name"] == "myopenclaw_myopenclaw-net"
    assert (tmp_path / "compose.yml").read_text(encoding="utf-8") == result.compose_text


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
    assert options["addons"]["callbacks"]["items"] == []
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


def test_apply_credential_plans_compose_up_without_starting_it(tmp_path: Path) -> None:
    """A scanned credential becomes a home and a compose command. Docker stays idle."""
    env_file = tmp_path / "model.env"
    env_file.write_text(
        "DEEPSEEK_API_KEY=sk-test\nGLM_API_KEY=glm-test\nGH_TOKEN=do-not-copy\n",
        encoding="utf-8",
    )
    root = tmp_path / "agents"
    credential = {
        "client_id": "cli_test",
        "client_secret": "secret-value",
        "open_id": "ou_scanner",
        "tenant_brand": "feishu",
    }
    completed = _apply_credential(root, env_file, credential)
    assert completed.returncode == 0, completed.stderr
    assert "secret-value" not in completed.stdout + completed.stderr
    record = json.loads(completed.stdout)
    home = root / record["agent_id"]
    config = yaml.safe_load(
        (home / "profiles" / "owner" / "config.yaml").read_text(encoding="utf-8")
    )
    assert config["memory"]["provider"] == "builtin"
    assert config["gateway"]["standalone"] is True
    root_env_path = home / ".env"
    assert stat.S_IMODE(root_env_path.stat().st_mode) == 0o600
    root_env_text = root_env_path.read_text(encoding="utf-8")
    assert "FEISHU_APP_SECRET" not in root_env_text
    assert "GH_TOKEN" not in root_env_text

    profile_env_path = home / "profiles" / "owner" / ".env"
    assert stat.S_IMODE(profile_env_path.stat().st_mode) == 0o600
    assert "FEISHU_APP_SECRET=secret-value" in profile_env_path.read_text(encoding="utf-8")
    assert record["container_name"] == f"hermes-bind-{record['agent_id']}"
    assert record["up_command"] == [
        "docker",
        "compose",
        "-f",
        str(root / "compose.yml"),
        "-p",
        "hermes-bind",
        "up",
        "-d",
        record["container_name"],
    ]

    again = _apply_credential(root, env_file, credential)
    assert again.returncode == 0, again.stderr
    assert json.loads(again.stdout)["agent_id"] == record["agent_id"]
    assert [path for path in root.iterdir() if path.is_dir()] == [home]

    ready = subprocess.run(
        ["node", "scripts/feishu_register_app.mjs", "--render-ready"],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert ready.returncode == 0, ready.stderr
    assert "已连上，可以私聊" in ready.stdout
    assert "client_secret" not in ready.stdout
    assert "secret-value" not in ready.stdout


def _apply_credential(
    root: Path, env_file: Path, credential: dict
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
            "--dry-run",
        ],
        cwd=REPO_ROOT,
        input=json.dumps(credential),
        capture_output=True,
        text=True,
        check=False,
    )


# ── Layout C: one container, one home, many profiles, one multiplex gateway ──


def test_pool_profile_keeps_everything_under_profiles(tmp_path: Path) -> None:
    """One assistant = one profile; nothing of it lands in the home root."""
    bind_agent = _load()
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
    with pytest.raises(bind_agent.BindError, match="invalid assistant id"):
        bind_agent.materialize_profile(tmp_path, _credential(), profile_id="owner")
    with pytest.raises(bind_agent.BindError, match="pool home is missing"):
        bind_agent.materialize_profile(
            tmp_path / "absent", _credential(), profile_id="aabbccdd"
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
    assert service["volumes"][0] == f"{tmp_path}:/opt/data"
    assert service["deploy"]["resources"]["limits"]["memory"] == "4g"
    assert service["logging"]["driver"] == "local"
    assert service["labels"]["com.myopenclaw.pool-owner"] == owner_id


def test_layout_c_template_has_no_standalone_optin() -> None:
    """Layout A keeps standalone; layout C must not, it is served by the host."""
    bind_agent = _load()
    assert "standalone: true" in bind_agent.PROFILE_CONFIG
    assert "standalone" not in bind_agent.PROFILE_CONFIG_POOL

