"""Behavior tests for migrating layout-A scanned agents into a pool home."""

from __future__ import annotations

import importlib.util
import json
import stat
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_migrate():
    spec = importlib.util.spec_from_file_location(
        "migrate_bind_to_pool_under_test",
        REPO_ROOT / "scripts" / "migrate_bind_to_pool.py",
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    # Never invoke Docker in unit tests: the pool home sharing step is a
    # docker-run chown that requires the built image.
    module.bind_agent._share_pool_home = lambda home: None
    return module


def _write_legacy_home(
    root: Path,
    agent_id: str = "aabbccdd",
    *,
    app_id: str = "cli_legacy_app",
    secret: str = "legacy-app-secret-value",
    open_id: str = "ou_scanner",
    allowed_users: str | None = None,
    model: dict | None = None,
    drop_secret: bool = False,
) -> Path:
    home = root / agent_id
    profile = home / "profiles" / "owner"
    profile.mkdir(parents=True)
    (home / "bind.json").write_text(
        json.dumps(
            {
                "agent_id": agent_id,
                "client_id": app_id,
                "open_id": open_id,
                "tenant_brand": "feishu",
                "container_name": f"hermes-bind-{agent_id}",
                "created_at": "2026-11-13T09:47:11Z",
                "status": "ready",
            }
        ),
        encoding="utf-8",
    )
    env_lines = [
        "DEEPSEEK_API_KEY=sk-legacy-deepseek",
        "GLM_API_KEY=glm-legacy",
        f"FEISHU_APP_ID={app_id}",
        f"FEISHU_APP_SECRET={'' if drop_secret else secret}",
        "FEISHU_DOMAIN=feishu",
        "FEISHU_CONNECTION_MODE=websocket",
        "FEISHU_GROUP_POLICY=allowlist",
        f"FEISHU_ALLOWED_USERS={allowed_users if allowed_users is not None else open_id}",
        "FEISHU_MARKDOWN_CARD=1",
        "FEISHU_LATEX_IMAGE=1",
        "FEISHU_LATEX_INLINE_IMAGE=0",
        "HERMES_PROFILE=owner",
        "HERMES_KANBAN_DISPATCH_IN_GATEWAY=0",
        "TZ=Asia/Shanghai",
        "API_SERVER_KEY=legacy-api-key",
    ]
    (home / ".env").write_text("\n".join(env_lines) + "\n", encoding="utf-8")

    config = {
        "model": model
        or {
            "default": "deepseek-flash",
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com",
        },
        "fallback_providers": ["zai"],
        "fallback_model": {"provider": "zai", "model": "glm-5.3-flash"},
        "agent": {"reasoning_overrides": {"glm-5.3-flash": "low"}},
        "memory": {"memory_enabled": True, "provider": "local"},
        "onboarding": {"seen": {"profile_build_offered": True}},
        "_config_version": 44,
        "platforms": {
            "feishu": {
                "enabled": True,
                "home_channel": {"platform": "feishu", "chat_id": "oc_test"},
            }
        },
        "tts": {
            "provider": "deepseek",
            "providers": {
                "deepseek": {
                    "type": "command",
                    "command": (
                        "python3 /opt/hermes-voice/ds_voice.py tts --text-file {input_path} "
                        "--out {output_path} --format {format} --voice {voice}"
                    ),
                    "output_format": "wav",
                }
            },
        },
    }
    (profile / "config.yaml").write_text(
        yaml.safe_dump(config, sort_keys=False, allow_unicode=True), encoding="utf-8"
    )
    (profile / "SOUL.md").write_text("# SOUL\n\ncustom legacy soul\n", encoding="utf-8")
    (profile / "sessions").mkdir()
    (profile / "sessions" / "s1.json").write_text("{}", encoding="utf-8")
    (profile / "memories").mkdir()
    (profile / "memories" / "USER.md").write_text("user memory\n", encoding="utf-8")
    (profile / "cron").mkdir()
    (profile / "cron" / "jobs.json").write_text("[]", encoding="utf-8")
    (profile / "state.db").write_text("sqlite-placeholder", encoding="utf-8")
    (profile / "gateway.pid").write_text("123", encoding="utf-8")
    (profile / "gateway.lock").write_text("", encoding="utf-8")
    (profile / "gateway.sock").write_text("stale socket placeholder", encoding="utf-8")
    (profile / "gateway_state.json").write_text("{}", encoding="utf-8")
    (profile / "config.yaml.bak.voice-1").write_text("old backup", encoding="utf-8")
    return home


def _parse_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.strip().startswith("#"):
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip()
    return values


def test_migrate_profile_preserves_data_and_rewrites_for_pool(tmp_path: Path) -> None:
    migrate = _load_migrate()
    legacy = _write_legacy_home(tmp_path)
    secret = "legacy-app-secret-value"

    records = migrate.migrate(tmp_path, owner_id="local", env_file=tmp_path / "repo.env", check_running=False)

    assert len(records) == 1
    profile = tmp_path / "local" / "profiles" / "aabbccdd"
    assert records[0]["profile_dir"] == str(profile)
    assert records[0]["container_name"] == "hermes-pool-local"
    assert secret not in json.dumps(records, ensure_ascii=False)

    config = yaml.safe_load((profile / "config.yaml").read_text(encoding="utf-8"))
    assert config["_config_version"] == migrate._target_config_version() == 52
    assert config["memory"]["provider"] == "builtin"
    assert config["memory"]["memory_enabled"] is True
    assert config["platforms"]["api_server"]["enabled"] is False
    assert config["platforms"]["feishu"]["home_channel"]["chat_id"] == "oc_test"
    assert config["model"]["default"] == "deepseek-flash"
    assert config["fallback_model"]["model"] == "glm-5.3-flash"
    assert "gateway" not in config or "standalone" not in config.get("gateway", {})
    assert config["tts"]["provider"] == "deepseek"
    assert config["tts"]["providers"]["deepseek"]["command"].endswith("--voice {voice}"), (
        "长 command 必须保持单行，不能被 YAML 折行或行编辑器写坏"
    )

    env = _parse_env(profile / ".env")
    assert env["HERMES_PROFILE"] == "aabbccdd"
    assert env["FEISHU_APP_ID"] == "cli_legacy_app"
    assert env["FEISHU_APP_SECRET"] == secret
    assert env["FEISHU_ALLOWED_USERS"] == "ou_scanner"
    assert env["DEEPSEEK_API_KEY"] == "sk-legacy-deepseek"
    assert env["GLM_API_KEY"] == "glm-legacy"
    assert "API_SERVER_KEY" not in env
    assert stat.S_IMODE((profile / ".env").stat().st_mode) == 0o600

    assert (profile / "sessions" / "s1.json").is_file()
    assert (profile / "memories" / "USER.md").read_text(encoding="utf-8") == "user memory\n"
    assert (profile / "cron" / "jobs.json").is_file()
    assert (profile / "state.db").read_text(encoding="utf-8") == "sqlite-placeholder"
    assert (profile / "config.yaml.bak.voice-1").is_file()
    assert (profile / "SOUL.md").read_text(encoding="utf-8").startswith("# SOUL")
    assert "custom legacy soul" in (profile / "SOUL.md").read_text(encoding="utf-8")
    for stale in ("gateway.pid", "gateway.lock", "gateway.sock"):
        assert not (profile / stale).exists(), f"stale runtime file copied: {stale}"
    state = json.loads((profile / "gateway_state.json").read_text(encoding="utf-8"))
    assert state == {"desired_state": "running", "gateway_state": "running"}

    compose = yaml.safe_load((tmp_path / "local" / "compose.yml").read_text(encoding="utf-8"))
    service = compose["services"]["hermes-pool-local"]
    assert service["command"] == "gateway run --replace"
    assert service["environment"]["HERMES_POOL"] == "1"
    assert service["labels"]["com.myopenclaw.pool-owner"] == "local"
    assert "env_file" not in service


def test_refuses_running_legacy_container_unless_stop_legacy(tmp_path: Path, monkeypatch) -> None:
    migrate = _load_migrate()
    legacy = _write_legacy_home(tmp_path)
    monkeypatch.setattr(migrate, "_container_running", lambda name: True)
    stopped: list[str] = []
    monkeypatch.setattr(
        migrate, "_stop_container", lambda name: stopped.append(name) or True
    )

    with pytest.raises(migrate.MigrationError, match="still running"):
        migrate.migrate_legacy_agent(legacy, tmp_path, owner_id="local", check_running=True)
    assert stopped == []

    record = migrate.migrate_legacy_agent(
        legacy, tmp_path, owner_id="local", stop_legacy=True, check_running=True
    )
    assert record["assistant_id"] == "aabbccdd"
    assert stopped == ["hermes-bind-aabbccdd"]


def test_refuses_duplicate_profile_and_duplicate_feishu_app(tmp_path: Path) -> None:
    migrate = _load_migrate()
    first = _write_legacy_home(tmp_path, "aabbccdd", app_id="cli_one")
    migrate.migrate(tmp_path, owner_id="local", legacy_homes=[first], check_running=False)

    with pytest.raises(migrate.MigrationError, match="already exists"):
        migrate.migrate_legacy_agent(first, tmp_path, owner_id="local", check_running=False)

    second = _write_legacy_home(tmp_path, "bbccddee", app_id="cli_one", open_id="ou_other")
    with pytest.raises(migrate.MigrationError, match="already belongs"):
        migrate.migrate_legacy_agent(second, tmp_path, owner_id="local", check_running=False)


def test_preserves_multiple_allowed_users_and_repo_model_key_fallback(tmp_path: Path) -> None:
    migrate = _load_migrate()
    legacy = _write_legacy_home(
        tmp_path,
        allowed_users="ou_scanner,ou_second",
        model={
            "default": "deepseek-v4.1-flash-1017",
            "provider": "alibaba-cn",
            "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        },
    )
    env_file = tmp_path / "repo.env"
    env_file.write_text("DASHSCOPE_API_KEY=sk-repo-dashscope\n", encoding="utf-8")

    migrate.migrate_legacy_agent(
        legacy, tmp_path, owner_id="local", env_file=env_file, check_running=False
    )
    profile = tmp_path / "local" / "profiles" / "aabbccdd"
    env = _parse_env(profile / ".env")
    assert env["FEISHU_ALLOWED_USERS"] == "ou_scanner,ou_second"
    assert env["DASHSCOPE_API_KEY"] == "sk-repo-dashscope"
    config = yaml.safe_load((profile / "config.yaml").read_text(encoding="utf-8"))
    assert config["model"]["default"] == "deepseek-v4.1-flash-1017"
    assert config["model"]["provider"] == "alibaba-cn"


def test_refuses_missing_credentials_and_bad_home(tmp_path: Path) -> None:
    migrate = _load_migrate()
    legacy = _write_legacy_home(tmp_path, drop_secret=True)
    with pytest.raises(migrate.MigrationError, match="FEISHU_APP_SECRET"):
        migrate.migrate_legacy_agent(legacy, tmp_path, owner_id="local", check_running=False)

    not_legacy = tmp_path / "ccdd1122"
    not_legacy.mkdir()
    with pytest.raises(migrate.MigrationError, match="not a layout-A home"):
        migrate.migrate_legacy_agent(not_legacy, tmp_path, owner_id="local", check_running=False)


def test_discover_ignores_pool_and_non_hex_directories(tmp_path: Path) -> None:
    migrate = _load_migrate()
    _write_legacy_home(tmp_path, "aabbccdd")
    pool = tmp_path / "local"
    (pool / "profiles" / "11223344").mkdir(parents=True)
    (pool / "compose.yml").write_text("services: {}\n", encoding="utf-8")
    (tmp_path / "not-hex").mkdir()
    (tmp_path / "not-hex" / "bind.json").write_text("{}", encoding="utf-8")

    homes = migrate.discover_legacy_homes(tmp_path)
    assert [h.name for h in homes] == ["aabbccdd"]
