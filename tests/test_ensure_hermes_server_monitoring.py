"""守卫：Hermes profile（爱玛士 default / 爱码士 coder）的 server-monitoring MCP 注册。

`scripts/ensure_hermes_server_monitoring.py` 用手术式 YAML 编辑把
`mcp_servers.server-monitoring` 写进指定 profile 的配置。这里只测纯函数与
CLI 行为，不连网、不读真实 .env、不打印真实 token/域名。

Run: uv run --with pytest --with pyyaml pytest tests/test_ensure_hermes_server_monitoring.py -q
"""

from __future__ import annotations

import importlib.util
import stat
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "ensure_hermes_server_monitoring.py"


def _load_script():
    spec = importlib.util.spec_from_file_location(
        "ensure_hermes_server_monitoring_under_test", SCRIPT_PATH
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ensure = _load_script()

BASE = """\
model:
  default: deepseek-flash
  provider: deepseek

platforms:
  feishu:
    enabled: true
"""

URL = "https://mcp.example.test:8765/mcp"
TOKEN = "dummy-token"


def _server_entry(config_text: str) -> dict:
    data = yaml.safe_load(config_text)
    return data["mcp_servers"]["server-monitoring"]


class TestEnsureServerMonitoring:
    def test_appends_when_missing(self):
        text, status = ensure.ensure_server_monitoring(BASE, enabled=True)
        assert status.startswith("written")
        entry = _server_entry(text)
        assert entry["url"] == "${SERVER_MONITORING_MCP_URL}"
        assert entry["headers"]["Authorization"] == "Bearer ${SERVER_MONITORING_MCP_TOKEN}"
        assert entry["enabled"] is True
        assert entry["managed_by"] == "server-monitoring"
        # 原有内容必须保留
        data = yaml.safe_load(text)
        assert data["model"]["default"] == "deepseek-flash"
        assert data["platforms"]["feishu"]["enabled"] is True

    def test_idempotent(self):
        once, first = ensure.ensure_server_monitoring(BASE, enabled=True)
        twice, second = ensure.ensure_server_monitoring(once, enabled=True)
        assert first.startswith("written")
        assert second.startswith("unchanged")
        assert twice == once

    def test_inserts_into_existing_mcp_servers_block(self):
        text = BASE + "\nmcp_servers:\n  zotero:\n    url: http://zotero-mcp:8002/mcp\n"
        out, status = ensure.ensure_server_monitoring(text, enabled=True)
        assert status.startswith("written")
        data = yaml.safe_load(out)
        assert set(data["mcp_servers"]) == {"zotero", "server-monitoring"}
        assert data["mcp_servers"]["zotero"]["url"] == "http://zotero-mcp:8002/mcp"

    def test_unmanaged_entry_is_a_conflict(self):
        text = BASE + (
            "\nmcp_servers:\n"
            "  server-monitoring:\n"
            "    url: http://custom.example/mcp\n"
        )
        out, status = ensure.ensure_server_monitoring(text, enabled=True)
        assert status.startswith("conflict")
        assert out == text

    def test_disable_removes_managed_entry_and_empty_block(self):
        once, _ = ensure.ensure_server_monitoring(BASE, enabled=True)
        out, status = ensure.ensure_server_monitoring(once, enabled=False)
        assert status.startswith("removed")
        assert "server-monitoring:" not in out
        assert "mcp_servers:" not in out
        data = yaml.safe_load(out)
        assert data["model"]["default"] == "deepseek-flash"

    def test_disable_keeps_sibling_entries(self):
        text = BASE + "\nmcp_servers:\n  zotero:\n    url: http://zotero-mcp:8002/mcp\n"
        once, _ = ensure.ensure_server_monitoring(text, enabled=True)
        out, status = ensure.ensure_server_monitoring(once, enabled=False)
        assert status.startswith("removed")
        data = yaml.safe_load(out)
        assert set(data["mcp_servers"]) == {"zotero"}

    def test_disable_without_entry_is_unchanged(self):
        out, status = ensure.ensure_server_monitoring(BASE, enabled=False)
        assert status.startswith("unchanged")
        assert out == BASE

    def test_replaces_stale_managed_block(self):
        stale = BASE + (
            "\nmcp_servers:\n"
            "  server-monitoring:\n"
            "    url: ${SERVER_MONITORING_MCP_URL}\n"
            "    managed_by: server-monitoring\n"
        )
        out, status = ensure.ensure_server_monitoring(stale, enabled=True)
        assert status.startswith("written")
        entry = _server_entry(out)
        assert entry["headers"]["Authorization"] == "Bearer ${SERVER_MONITORING_MCP_TOKEN}"

    def test_no_real_identifiers_or_tokens(self):
        out, _ = ensure.ensure_server_monitoring(BASE, enabled=True)
        # 配置里只允许 ${VAR} 占位符，不允许出现真实 endpoint/token。
        assert "https://" not in out
        assert "10.48." not in out
        assert "Bearer ey" not in out


class TestCli:
    def test_dry_run_does_not_write(self, tmp_path):
        cfg = tmp_path / "config.yaml"
        cfg.write_text(BASE, encoding="utf-8")
        rc = ensure.main(
            [
                str(cfg),
                "--url",
                "https://<MCP_DOMAIN>:8765/mcp",
                "--token",
                "dummy-token",
                "--dry-run",
            ]
        )
        assert rc == 0
        assert cfg.read_text(encoding="utf-8") == BASE

    def test_write_then_disable(self, tmp_path):
        cfg = tmp_path / "config.yaml"
        cfg.write_text(BASE, encoding="utf-8")
        assert (
            ensure.main(
                [
                    str(cfg),
                    "--url",
                    "https://<MCP_DOMAIN>:8765/mcp",
                    "--token",
                    "dummy-token",
                ]
            )
            == 0
        )
        assert "server-monitoring" in cfg.read_text(encoding="utf-8")
        assert ensure.main([str(cfg), "--disable"]) == 0
        assert "server-monitoring" not in cfg.read_text(encoding="utf-8")

    def test_empty_url_disables_existing_entry(self, tmp_path):
        cfg = tmp_path / "config.yaml"
        cfg.write_text(BASE, encoding="utf-8")
        ensure.main(
            [
                str(cfg),
                "--url",
                "https://<MCP_DOMAIN>:8765/mcp",
                "--token",
                "dummy-token",
            ]
        )
        assert ensure.main([str(cfg), "--url", "", "--token", ""]) == 0
        assert "server-monitoring" not in cfg.read_text(encoding="utf-8")

    def test_unmanaged_entry_exits_nonzero(self, tmp_path):
        cfg = tmp_path / "config.yaml"
        cfg.write_text(
            BASE
            + "\nmcp_servers:\n  server-monitoring:\n    url: http://custom.example/mcp\n",
            encoding="utf-8",
        )
        rc = ensure.main(
            [
                str(cfg),
                "--url",
                "https://<MCP_DOMAIN>:8765/mcp",
                "--token",
                "dummy-token",
            ]
        )
        assert rc == 1
        assert "custom.example" in cfg.read_text(encoding="utf-8")


class TestFormatEnvValue:
    def test_bare_value_is_unquoted(self):
        assert ensure.format_env_value(URL) == URL
        assert ensure.format_env_value("a-b_c.d/e:f+g@h=i") == "a-b_c.d/e:f+g@h=i"

    def test_special_characters_are_quoted_and_escaped(self):
        assert ensure.format_env_value("a b") == '"a b"'
        assert ensure.format_env_value('a"b\\c') == '"a\\"b\\\\c"'

    @pytest.mark.parametrize("value", ["line\nbreak", "carriage\rreturn", "nul\x00byte"])
    def test_rejects_newlines_and_nul(self, value):
        with pytest.raises(ValueError):
            ensure.format_env_value(value)


class TestUpdateEnvText:
    def test_replaces_key_and_preserves_other_lines(self):
        text = (
            "# comment\nOTHER=1\nSERVER_MONITORING_MCP_URL=old\n"
            "  # indented note\nKEEP=yes\n"
        )
        out = ensure.update_env_text(text, {"SERVER_MONITORING_MCP_URL": URL})
        assert out == (
            "# comment\nOTHER=1\n"
            f"SERVER_MONITORING_MCP_URL={URL}\n"
            "  # indented note\nKEEP=yes\n"
        )

    def test_export_prefix_and_leading_whitespace_are_recognized(self):
        text = (
            "export SERVER_MONITORING_MCP_TOKEN=old\n"
            "  SERVER_MONITORING_MCP_URL=old\n"
        )
        out = ensure.update_env_text(
            text,
            {
                "SERVER_MONITORING_MCP_TOKEN": TOKEN,
                "SERVER_MONITORING_MCP_URL": URL,
            },
        )
        assert out == (
            f"SERVER_MONITORING_MCP_TOKEN={TOKEN}\n"
            f"SERVER_MONITORING_MCP_URL={URL}\n"
        )

    def test_comments_mentioning_key_are_untouched(self):
        text = "# SERVER_MONITORING_MCP_URL=https://commented\n"
        out = ensure.update_env_text(text, {"SERVER_MONITORING_MCP_URL": URL})
        assert out.startswith("# SERVER_MONITORING_MCP_URL=https://commented\n")
        assert out.endswith(f"SERVER_MONITORING_MCP_URL={URL}\n")

    def test_appends_missing_keys_and_adds_trailing_newline(self):
        out = ensure.update_env_text(
            "A=1",
            {"SERVER_MONITORING_MCP_URL": URL, "SERVER_MONITORING_MCP_TOKEN": TOKEN},
        )
        assert out == (
            f"A=1\nSERVER_MONITORING_MCP_URL={URL}\n"
            f"SERVER_MONITORING_MCP_TOKEN={TOKEN}\n"
        )

    def test_removes_key_with_none(self):
        text = f"A=1\nSERVER_MONITORING_MCP_TOKEN={TOKEN}\nB=2\n"
        out = ensure.update_env_text(text, {"SERVER_MONITORING_MCP_TOKEN": None})
        assert out == "A=1\nB=2\n"

    def test_duplicate_key_lines_collapse_to_one(self):
        text = (
            "SERVER_MONITORING_MCP_TOKEN=one\nA=1\n"
            "SERVER_MONITORING_MCP_TOKEN=two\n"
        )
        out = ensure.update_env_text(text, {"SERVER_MONITORING_MCP_TOKEN": TOKEN})
        assert out == f"SERVER_MONITORING_MCP_TOKEN={TOKEN}\nA=1\n"

    def test_missing_key_removal_leaves_text_unchanged(self):
        text = "# c\nA=1\n"
        assert ensure.update_env_text(text, {"SERVER_MONITORING_MCP_TOKEN": None}) == text


class TestSyncProfileEnv:
    def test_enabled_writes_both_keys_and_keeps_other_content(self, tmp_path):
        cfg = tmp_path / "config.yaml"
        cfg.write_text(BASE, encoding="utf-8")
        env = tmp_path / ".env"
        env.write_text("# profile keys\nOTHER=keep\n", encoding="utf-8")
        status = ensure.sync_profile_env(cfg, url=URL, token=TOKEN, enabled=True)
        assert status == "env-written"
        assert env.read_text(encoding="utf-8") == (
            "# profile keys\nOTHER=keep\n"
            f"SERVER_MONITORING_MCP_URL={URL}\n"
            f"SERVER_MONITORING_MCP_TOKEN={TOKEN}\n"
        )

    def test_second_sync_is_unchanged(self, tmp_path):
        cfg = tmp_path / "config.yaml"
        cfg.write_text(BASE, encoding="utf-8")
        assert ensure.sync_profile_env(cfg, url=URL, token=TOKEN, enabled=True) == "env-written"
        assert ensure.sync_profile_env(cfg, url=URL, token=TOKEN, enabled=True) == "env-unchanged"

    def test_disable_removes_both_keys(self, tmp_path):
        cfg = tmp_path / "config.yaml"
        cfg.write_text(BASE, encoding="utf-8")
        env = tmp_path / ".env"
        env.write_text(
            f"KEEP=1\nSERVER_MONITORING_MCP_URL={URL}\n"
            f"SERVER_MONITORING_MCP_TOKEN={TOKEN}\n",
            encoding="utf-8",
        )
        status = ensure.sync_profile_env(cfg, url="", token="", enabled=False)
        assert status == "env-removed"
        assert env.read_text(encoding="utf-8") == "KEEP=1\n"

    def test_disable_without_env_file_is_unchanged(self, tmp_path):
        cfg = tmp_path / "config.yaml"
        cfg.write_text(BASE, encoding="utf-8")
        status = ensure.sync_profile_env(cfg, url="", token="", enabled=False)
        assert status == "env-unchanged"
        assert not (tmp_path / ".env").exists()

    def test_dry_run_enabled_does_not_write(self, tmp_path):
        cfg = tmp_path / "config.yaml"
        cfg.write_text(BASE, encoding="utf-8")
        status = ensure.sync_profile_env(
            cfg, url=URL, token=TOKEN, enabled=True, dry_run=True
        )
        assert status == "env-would-write"
        assert not (tmp_path / ".env").exists()

    def test_dry_run_disable_reports_would_remove(self, tmp_path):
        cfg = tmp_path / "config.yaml"
        cfg.write_text(BASE, encoding="utf-8")
        env = tmp_path / ".env"
        original = f"SERVER_MONITORING_MCP_TOKEN={TOKEN}\n"
        env.write_text(original, encoding="utf-8")
        status = ensure.sync_profile_env(
            cfg, url="", token="", enabled=False, dry_run=True
        )
        assert status == "env-would-remove"
        assert env.read_text(encoding="utf-8") == original

    def test_new_env_file_is_0600(self, tmp_path):
        cfg = tmp_path / "config.yaml"
        cfg.write_text(BASE, encoding="utf-8")
        ensure.sync_profile_env(cfg, url=URL, token=TOKEN, enabled=True)
        assert stat.S_IMODE((tmp_path / ".env").stat().st_mode) == 0o600

    def test_existing_env_file_keeps_its_mode(self, tmp_path):
        cfg = tmp_path / "config.yaml"
        cfg.write_text(BASE, encoding="utf-8")
        env = tmp_path / ".env"
        env.write_text("OTHER=keep\n", encoding="utf-8")
        env.chmod(0o640)
        ensure.sync_profile_env(cfg, url=URL, token=TOKEN, enabled=True)
        assert stat.S_IMODE(env.stat().st_mode) == 0o640


class TestCliProfileEnv:
    def test_cli_syncs_values_from_env_file(self, tmp_path, monkeypatch, capsys):
        monkeypatch.delenv("SERVER_MONITORING_MCP_URL", raising=False)
        monkeypatch.delenv("SERVER_MONITORING_MCP_TOKEN", raising=False)
        env_file = tmp_path / "root.env"
        env_file.write_text(
            f"SERVER_MONITORING_MCP_URL={URL}\n"
            f"SERVER_MONITORING_MCP_TOKEN={TOKEN}\n",
            encoding="utf-8",
        )
        cfg = tmp_path / "config.yaml"
        cfg.write_text(BASE, encoding="utf-8")
        rc = ensure.main([str(cfg), "--env-file", str(env_file)])
        assert rc == 0
        out = capsys.readouterr().out
        assert URL not in out
        assert TOKEN not in out
        profile_env = (tmp_path / ".env").read_text(encoding="utf-8")
        assert f"SERVER_MONITORING_MCP_URL={URL}" in profile_env
        assert f"SERVER_MONITORING_MCP_TOKEN={TOKEN}" in profile_env

    def test_cli_second_run_reports_env_unchanged(self, tmp_path, capsys):
        cfg = tmp_path / "config.yaml"
        cfg.write_text(BASE, encoding="utf-8")
        args = [str(cfg), "--url", URL, "--token", TOKEN]
        assert ensure.main(args) == 0
        capsys.readouterr()
        assert ensure.main(args) == 0
        out = capsys.readouterr().out
        assert "unchanged:server-monitoring" in out
        assert "env-unchanged" in out

    def test_cli_disable_removes_config_and_env_keys(self, tmp_path):
        cfg = tmp_path / "config.yaml"
        cfg.write_text(BASE, encoding="utf-8")
        env = tmp_path / ".env"
        env.write_text("KEEP=1\n", encoding="utf-8")
        assert ensure.main([str(cfg), "--url", URL, "--token", TOKEN]) == 0
        assert "server-monitoring" in cfg.read_text(encoding="utf-8")
        assert ensure.main([str(cfg), "--disable"]) == 0
        assert "server-monitoring" not in cfg.read_text(encoding="utf-8")
        env_text = env.read_text(encoding="utf-8")
        assert "SERVER_MONITORING_MCP_URL" not in env_text
        assert "SERVER_MONITORING_MCP_TOKEN" not in env_text
        assert "KEEP=1" in env_text

    def test_cli_empty_url_removes_env_keys(self, tmp_path):
        cfg = tmp_path / "config.yaml"
        cfg.write_text(BASE, encoding="utf-8")
        assert ensure.main([str(cfg), "--url", URL, "--token", TOKEN]) == 0
        assert ensure.main([str(cfg), "--url", "", "--token", ""]) == 0
        env_text = (tmp_path / ".env").read_text(encoding="utf-8")
        assert "SERVER_MONITORING_MCP_URL" not in env_text
        assert "SERVER_MONITORING_MCP_TOKEN" not in env_text

    def test_cli_dry_run_does_not_write_env(self, tmp_path, capsys):
        cfg = tmp_path / "config.yaml"
        cfg.write_text(BASE, encoding="utf-8")
        rc = ensure.main([str(cfg), "--url", URL, "--token", TOKEN, "--dry-run"])
        assert rc == 0
        assert not (tmp_path / ".env").exists()
        out = capsys.readouterr().out
        assert "env-would-write" in out
        assert TOKEN not in out

    def test_cli_unmanaged_conflict_leaves_env_untouched(self, tmp_path):
        cfg = tmp_path / "config.yaml"
        cfg.write_text(
            BASE + "\nmcp_servers:\n  server-monitoring:\n    url: http://custom.example/mcp\n",
            encoding="utf-8",
        )
        env = tmp_path / ".env"
        original = "KEEP=1\n"
        env.write_text(original, encoding="utf-8")
        rc = ensure.main([str(cfg), "--url", URL, "--token", TOKEN])
        assert rc == 1
        assert env.read_text(encoding="utf-8") == original

    def test_cli_output_does_not_contain_values(self, tmp_path, capsys):
        cfg = tmp_path / "config.yaml"
        cfg.write_text(BASE, encoding="utf-8")
        assert ensure.main([str(cfg), "--url", URL, "--token", TOKEN]) == 0
        captured = capsys.readouterr()
        assert URL not in captured.out
        assert TOKEN not in captured.out
        assert TOKEN not in captured.err

    def test_cli_env_sync_failure_reports_error(self, tmp_path, capsys):
        cfg = tmp_path / "config.yaml"
        cfg.write_text(BASE, encoding="utf-8")
        (tmp_path / ".env").mkdir()
        rc = ensure.main([str(cfg), "--url", URL, "--token", TOKEN])
        assert rc == 1
        captured = capsys.readouterr()
        assert "env-sync-failed" in captured.err
        assert TOKEN not in captured.err
