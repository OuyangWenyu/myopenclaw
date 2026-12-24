"""P4 host orchestration. All state, credentials and Docker commands are doubles."""

import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    import mylibrary as ml
finally:
    sys.path.pop(0)

OWNER = "ou_owner"


@pytest.fixture
def host(tmp_path, monkeypatch):
    home = tmp_path.resolve()
    project = home / "myopenclaw"
    project.mkdir()
    source = home / "code/mylibrary"
    for name in ("mylibrary-read", "mylibrary-archive"):
        path = source / "integrations/daoyuan" / name
        path.mkdir(parents=True)
        (path / "SKILL.md").write_text(name)
    base = home / ".local/share/mylibrary-read"
    (base / "server").mkdir(parents=True)
    (base / "daoyuan").mkdir()
    (base / "server/settings.json").write_text(
        json.dumps(
            {
                "owner": OWNER,
                "vault": "research",
                "marker": "marker-id",
                "remote": "gdrive:Documents/Papers/Obsidian",
            }
        )
    )
    (base / "server/settings.json").chmod(0o600)
    profile = home / ".hermes/profiles/daoyuan"
    (profile / "skills").mkdir(parents=True)
    for key in (*ml.CONFIG_NAMES, "DOCKER_CONTEXT", "DOCKER_HOST"):
        monkeypatch.delenv(key, raising=False)

    class Fixture:
        def __init__(self):
            self.project, self.home, self.source = project, home, source
            self.base, self.profile = base, profile
            self.calls = []
            self.projects = set()
            self.containers = {ml.LIBRARY: {}, ml.MINI: {}}
            self.stopped = set()
            self.fail = None
            self.revision = ml.REVISION

        def deploy(self, mode="video", extra="", **kw):
            (project / ".env").write_text(
                f"MYLIBRARY_MODE={mode}\nDAOYUAN_FEISHU_ALLOWED_USERS={OWNER}\n"
                "DASHSCOPE_API_KEY=test-asr\nDEEPSEEK_API_KEY=test-text\n"
                "SOMETHING_ELSE=unrelated\n" + extra
            )
            return ml.Integration(project, home, run=self.run, **kw)

        def run(self, args, *, env, cwd, timeout):
            args = list(map(str, args))
            self.calls.append((args, env))
            assert "unrelated" not in str(env)
            assert "test-asr" not in str(args) and "test-text" not in str(args)
            assert 0 < timeout <= 1200
            if args[0] == "git":
                return self.revision if "rev-parse" in args else ""
            if args[:2] == ["docker", "context"]:
                return "unix:///var/run/docker.sock"
            if args[:2] == ["docker", "ps"]:
                project = next(v.split("=")[-1] for v in args if v.startswith("label="))
                if project in self.projects:
                    return "a" * 64 + " running unrelated"
                return "\n".join(
                    f"{cid} {'exited' if cid in self.stopped else 'running'} {name}"
                    for name, cid in self.containers[project].items()
                )
            if args[:2] == ["docker", "start"]:
                self.stopped.difference_update(args[2:])
            if self.fail and self.fail in " ".join(args):
                raise ml.Error("SERVICE_FAILED")
            if "up" in args and args[0] != "docker":
                if "scripts.library_service" in args:
                    self.containers[ml.LIBRARY]["mylibrary"] = "1" * 64
                    if "--publish" in args:
                        self.containers[ml.LIBRARY]["publisher"] = "2" * 64
                else:
                    self.containers[ml.MINI].update(api="3" * 64, runner="4" * 64)
            if "scripts/daoyuan_service.py" in args and "status" in args:
                return '{"status":"online"}'
            if "scripts.library_service" in args:
                return '{"ok":true,"vault":"research"}'
            return ""

        def launches(self):
            return [(a, e) for a, e in self.calls if "up" in a or "stop" in a]

    return Fixture()


def test_default_off_never_requires_checkout_or_docker(tmp_path):
    (tmp_path / ".env").write_text("OTHER=whatever\n")

    def denied(*args, **kw):
        pytest.fail("disabled by default")

    integration = ml.Integration(tmp_path, tmp_path, run=denied)
    assert integration.prepare() == "off"
    integration.stop()
    assert not (tmp_path / ".local").exists()


@pytest.mark.parametrize(
    "mode,expected",
    [("read", []), ("publish", ["--publish"]), ("video", ["--publish", "--worker"])],
)
def test_modes_pin_code_and_pass_keys_only_to_runner(host, mode, expected, monkeypatch):
    monkeypatch.setenv("UNRELATED", "unrelated")
    monkeypatch.setenv("COMPOSE_FILE", "/unrelated")
    integration = host.deploy(mode)
    assert integration.prepare(build=True) == mode
    launches = host.launches()
    assert len(launches) == 1 + int(mode == "video")
    cmd, env = launches[-1]
    assert "scripts.library_service" in cmd
    assert cmd[cmd.index("up") + 1 :] == expected
    assert "DEEPSEEK_API_KEY" not in env and "DASHSCOPE_API_KEY" not in env
    if mode == "video":
        args, model_env = launches[0]
        assert "scripts/daoyuan_service.py" in args
        assert model_env["DEEPSEEK_API_KEY"] == "test-text"
        assert model_env["DASHSCOPE_API_KEY"] == "test-asr"
    links = host.profile / "skills"
    assert (links / "mylibrary-read").is_symlink()
    assert (links / "mylibrary-archive").is_symlink() == (mode != "read")
    assert not (host.home / ".hermes/skills").exists()
    assert not list((host.home / ".hermes").rglob("client.json"))
    assert integration.prepare() == mode
    assert "--no-build" in host.launches()[-1][0]


@pytest.mark.parametrize("value", ["", "ou_me,ou_someone", "ou_someone", "*"])
def test_gateway_owner_must_equal_service_owner(host, value, monkeypatch):
    monkeypatch.setenv("DAOYUAN_FEISHU_ALLOWED_USERS", value)
    with pytest.raises(ml.Error):
        host.deploy().prepare()
    assert not host.launches()


def test_wrong_version_or_local_edits_stop_before_launch(host):
    host.revision = "0" * 40
    with pytest.raises(ml.Error, match="VERSION"):
        host.deploy().prepare()
    assert not host.launches()


def test_no_adoption_of_an_independent_project(host):
    host.projects.add("mylibrary-read")
    obj = host.deploy()
    with pytest.raises(ml.Error, match="UNMANAGED"):
        obj.prepare()
    obj.stop()
    assert not host.launches()


def test_worker_failure_degrades_to_read_only_without_exposing_archive(host):
    host.fail = "scripts/daoyuan_service.py up"
    assert host.deploy().prepare() == "read"
    assert "--publish" not in host.launches()[-1][0]
    assert not (host.profile / "skills/mylibrary-archive").is_symlink()


def test_operator_edits_and_old_writer_are_preserved(host):
    link = host.profile / "skills/mylibrary-archive"
    link.mkdir()
    (link / "SKILL.md").write_text("local note")
    with pytest.raises(ml.Error, match="SKILL_CONFLICT"):
        host.deploy().prepare()
    assert (link / "SKILL.md").read_text() == "local note"
    assert not host.launches()


def test_explicit_retirement_and_restore_never_touch_default_or_journal(host):
    original = host.profile / "skills/mylibrary-video"
    original.mkdir()
    (original / "SKILL.md").write_text("custom")
    journal = host.profile / "mylibrary-video/state"
    journal.mkdir(parents=True)
    task = journal / ("1" * 20 + ".json")
    task.write_text('{"writes":{"abc":"pending"}}')
    obj = host.deploy()
    with pytest.raises(ml.Error):
        obj.retire()
    assert original.is_dir()
    task.write_text('{"result":{"topic":"saved"}}')
    with pytest.raises(ml.Error, match="LEGACY"):
        obj.prepare()
    obj.retire()
    assert not original.exists()
    obj.prepare()
    with pytest.raises(ml.Error):
        obj.restore()
    obj.stop()
    host.deploy("off").restore()
    assert (original / "SKILL.md").read_text() == "custom" and task.exists()


def test_incomplete_publication_blocks_stop_and_downgrade(host):
    obj = host.deploy()
    obj.prepare()
    journal = host.base / "journal/state"
    journal.mkdir(parents=True)
    (journal / ("1" * 20 + ".json")).write_text('{"writes":{"abc":"pending"}}')
    count = len(host.launches())
    for action in (obj.stop, host.deploy("read").prepare):
        with pytest.raises(ml.Error, match="PENDING"):
            action()
    assert len(host.launches()) == count


def test_no_shutdown_of_busy_worker_and_only_managed_projects_stop(host):
    obj = host.deploy()
    obj.prepare()
    disk = host.home / ".local/share/mylibrary-mini/disk/jobs"
    disk.mkdir(parents=True)
    with sqlite3.connect(disk / "jobs.sqlite") as jobs:
        jobs.execute("CREATE TABLE jobs(status TEXT,pinned INTEGER)")
        jobs.execute("INSERT INTO jobs VALUES('running',0)")
    with pytest.raises(ml.Error, match="BUSY"):
        obj.stop()
    with sqlite3.connect(disk / "jobs.sqlite") as jobs:
        jobs.execute("UPDATE jobs SET status='ready'")
    obj.stop()
    obj.stop()
    stopped = [args for args, _ in host.launches() if "stop" in args]
    assert len(stopped) == 2 and "scripts.library_service" in stopped[0]
    assert not (host.profile / "skills/mylibrary-read").is_symlink()


def test_compose_scope_and_generated_sources():
    spec = yaml.safe_load((ROOT / "docker-compose.mylibrary.yml").read_text())
    assert set(spec["services"]) == {"hermes-daoyuan"}
    service = spec["services"]["hermes-daoyuan"]
    assert not service.keys() & {"ports", "depends_on", "privileged", "build"}
    assert all(
        v["read_only"] and not v["bind"]["create_host_path"] for v in service["volumes"]
    )
    assert all(
        key not in str(spec)
        for key in (
            "worker.json",
            "docker.sock",
            "publish.conf",
            "/server",
            "API_KEY",
            "mylibrary-mini_access",
        )
    )
    assert [v["name"] for v in spec["networks"].values()] == ["mylibrary-read_access"]
    assert all(v["external"] for v in spec["networks"].values())


def test_stopped_containers_can_resume_after_off(host):
    host.deploy().prepare()
    assert host.containers[ml.MINI] and host.containers[ml.LIBRARY]
    host.deploy("off").prepare()
    count = len(host.launches())
    host.deploy("off").stop()
    assert len(host.launches()) == count
    host.deploy("read").prepare()
    assert host.deploy("video").prepare() == "video"


def test_profile_mismatch_and_local_only_docker(host, monkeypatch):
    (host.profile / ".env").write_text("FEISHU_ALLOWED_USERS=ou_somebody\n")
    with pytest.raises(ml.Error, match="OWNER_MISMATCH"):
        host.deploy().prepare()
    monkeypatch.setenv("DOCKER_HOST", "tcp://other:2376")
    monkeypatch.delenv("DOCKER_CONTEXT", raising=False)
    with pytest.raises(ml.Error, match="LOCAL_DOCKER_REQUIRED"):
        host.deploy().prepare()
    assert not host.launches()


def test_integration_is_optional_and_status_does_not_start_service(host):
    assert host.deploy("off").status()["mode"] == "off"
    host.deploy("read").prepare()
    before = len(host.launches())
    assert host.deploy("read").status()["mode"] == "read"
    assert len(host.launches()) == before


def test_overlay_and_optional_login_restore_wiring():
    start = (ROOT / "scripts/start.sh").read_text()
    stop = (ROOT / "scripts/stop.sh").read_text()
    assert "mylibrary.py" in start and "docker-compose.mylibrary.yml" in start
    assert "mylibrary.py" in stop and "docker-compose.mylibrary.yml" in stop
    assert (ROOT / "scripts/launchd/install-mylibrary.sh").is_file()
    assert "MYLIBRARY_MODE=off" in (ROOT / ".env.example").read_text()


def test_same_mode_restart_does_not_run_worker_up_while_busy(host, monkeypatch):
    obj = host.deploy()
    obj.prepare()
    disk = host.home / ".local/share/mylibrary-mini/disk/jobs"
    disk.mkdir(parents=True)
    with sqlite3.connect(disk / "jobs.sqlite") as jobs:
        jobs.execute("CREATE TABLE jobs(status TEXT,pinned INTEGER)")
        jobs.execute("INSERT INTO jobs VALUES('running',0)")
    count = len(host.launches())
    monkeypatch.setenv("DASHSCOPE_API_KEY", "rotated")
    assert host.deploy().prepare() == "video"
    assert len(host.launches()) == count


def test_api_publication_lock_blocks_stop(host):
    obj = host.deploy("publish")
    obj.prepare()
    state = host.base / "journal/state"
    state.mkdir(parents=True)
    with sqlite3.connect(state / "lock") as conn:
        conn.execute("BEGIN IMMEDIATE")
        with pytest.raises(ml.Error):
            obj.stop()


def test_legacy_writer_lock_blocks_retire(host):
    obj = host.deploy("publish")
    path = host.profile / "skills/mylibrary-video"
    path.mkdir()
    state = host.profile / "mylibrary-video/state"
    state.mkdir(parents=True)
    with sqlite3.connect(state / "lock") as conn:
        conn.execute("BEGIN IMMEDIATE")
        with pytest.raises(ml.Error):
            obj.retire()


def test_refusing_unmanaged_worker_leaves_library_unowned(host):
    host.projects.add("mylibrary-mini")
    obj = host.deploy("video")
    with pytest.raises(ml.Error, match="UNMANAGED"):
        obj.prepare()
    assert not host.launches()
    host.projects.add("mylibrary-read")
    obj.stop()
    assert not host.launches()


def test_same_mode_no_launch_with_pending_publication(host):
    obj = host.deploy("publish")
    obj.prepare()
    state = host.base / "journal/state"
    state.mkdir(parents=True)
    (state / ("1" * 20 + ".json")).write_text('{"writes":{"x":"pending"}}')
    count = len(host.launches())
    assert host.deploy("publish").prepare() == "publish"
    assert len(host.launches()) == count


def test_gateway_stamp_changes_on_capability_and_export_changes(host):
    obj = host.deploy("read")
    obj.prepare()
    read = obj.stamp()
    obj.prepare()
    assert read == obj.stamp()
    obj = host.deploy("publish")
    obj.prepare()
    publish = obj.stamp()
    assert publish != read
    (host.base / "daoyuan/client.json").write_text("dummy")
    assert obj.stamp() != publish and "dummy" not in obj.stamp()


def test_failed_runner_status_does_not_hide_query_health(host):
    host.fail = "scripts/daoyuan_service.py up"
    obj = host.deploy()
    obj.prepare()
    host.fail = "scripts/daoyuan_service.py status"
    assert obj.status()["query"] and obj.status()["mode"] == "read"


def test_login_does_not_adopt_stopped_project_or_start_other_agents(host):
    obj = host.deploy("read")
    assert obj.resume() == "off"
    obj.prepare()
    obj.resume()
    args, env = host.calls[-1]
    assert args[-1] == "hermes-daoyuan" and "--no-deps" in args
    assert env["MYLIBRARY_CLIENT_STAMP"] == obj.stamp()
    obj.stop()
    assert obj.resume() == "off"


def test_resume_when_disabled_detaches_gateway_without_overlay(host):
    host.deploy("video").prepare()
    off = host.deploy("off")
    assert off.resume() == "off"
    args, env = host.calls[-1]
    assert args[-1] == "hermes-daoyuan" and "docker-compose.mylibrary.yml" not in args
    assert "MYLIBRARY_CLIENT_STAMP" not in env
    assert len([a for a, _ in host.launches() if "stop" in a]) == 2


def test_login_plist_is_secret_free_and_runs_once(tmp_path):
    import plistlib
    import subprocess

    path = ROOT / "scripts/launchd/install-mylibrary.sh"
    env = dict(os.environ, HOME=str(tmp_path), DASHSCOPE_API_KEY="do-not-print")
    result = subprocess.run(
        ["bash", str(path), "--print"], capture_output=True, env=env, check=True
    )
    config = plistlib.loads(result.stdout)
    assert config["RunAtLoad"] and not config.get("KeepAlive")
    assert config["ProgramArguments"][-1] == "resume"
    assert b"do-not-print" not in result.stdout


def test_stale_zipapp_cannot_continue_writing_after_retirement(host):
    app = host.profile / "mylibrary-video/app.zip"
    app.parent.mkdir()
    app.write_bytes(b"original")
    obj = host.deploy()
    with pytest.raises(ml.Error, match="LEGACY"):
        obj.prepare()
    obj.retire()
    assert not app.exists()
    app.write_bytes(b"edited")
    with pytest.raises(ml.Error, match="LEGACY"):
        obj.prepare()
    with pytest.raises(ml.Error, match="CONFLICT"):
        host.deploy("off").restore()
    assert app.read_bytes() == b"edited"
    app.unlink()
    host.deploy("off").restore()
    assert app.read_bytes() == b"original"


def test_status_does_not_leak_keys(host):
    obj = host.deploy()
    obj.prepare()
    assert "test-" not in str(obj.status())
    assert "ou_owner" not in json.dumps(obj.managed)


def test_unavailable_source_on_real_preparation_does_not_install_sample(host):
    settings = host.base / "server/settings.json"
    settings.write_text(json.dumps({"owner": OWNER, "vault": "sample"}))
    with pytest.raises(ml.Error, match="REAL_BINDING"):
        host.deploy().prepare()
    assert not host.launches()


@pytest.mark.parametrize("action", ["stop", "prepare", "status", "resume"])
def test_disabled_helper_is_noop_even_with_host_gateway_variables(
    tmp_path, monkeypatch, action
):
    monkeypatch.setattr(ml, "ROOT", tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_DAOYUAN_PORT", "8645")
    monkeypatch.setenv("MYLIBRARY_MODE", "off")
    monkeypatch.setattr(sys, "argv", ["mylibrary.py", action])
    ml.main()
    assert not (tmp_path / ml.STATE).exists()


def test_resume_does_not_probe_remote_docker(host, monkeypatch):
    host.deploy("read").prepare()
    host.calls.clear()
    monkeypatch.setenv("DOCKER_HOST", "tcp://other:2376")
    monkeypatch.delenv("DOCKER_CONTEXT", raising=False)
    with pytest.raises(ml.Error, match="LOCAL_DOCKER_REQUIRED"):
        host.deploy("read").resume()
    assert all(args[:2] != ["docker", "info"] for args, _ in host.calls)


@pytest.mark.parametrize(
    "record",
    [
        {"result": {"cleanup_pending": True}},
        {"released": True, "cleanup_origin": "task"},
    ],
)
def test_unreleased_legacy_worker_keeps_release_command(host, record):
    obj = host.deploy("publish")
    state = host.profile / "mylibrary-video/state"
    state.mkdir(parents=True)
    obj.zipapp.write_bytes(b"example")
    (state / ("a" * 20 + ".json")).write_text(json.dumps(record))
    with pytest.raises(ml.Error, match="PENDING_LEGACY_JOB"):
        obj.retire()
    assert obj.zipapp.exists()


@pytest.mark.parametrize("action", ["stop", "switch", "resume", "after_off"])
def test_replacement_with_same_project_name_is_never_adopted(host, action):
    obj = host.deploy("video")
    obj.prepare()
    if action == "after_off":
        obj.stop()
    host.containers[ml.MINI]["runner"] = "5" * 64
    host.calls.clear()
    with pytest.raises(ml.Error, match="UNMANAGED"):
        if action == "stop":
            obj.stop()
        elif action == "resume":
            obj.resume()
        else:
            host.deploy("read" if action == "switch" else "video").prepare()
    assert not host.launches()


@pytest.mark.parametrize(
    "mode,service", [("publish", "publisher"), ("video", "runner")]
)
def test_login_restores_existing_stopped_containers_without_rebuild_or_replay(
    host, mode, service
):
    obj = host.deploy(mode)
    obj.prepare()
    if mode == "publish":
        state = host.base / "journal/state"
        state.mkdir(parents=True)
        job = state / ("b" * 20 + ".json")
        job.write_text('{"writes":{"x":"pending"}}')
        stopped = host.containers[ml.LIBRARY][service]
    else:
        disk = host.home / ".local/share/mylibrary-mini/disk/jobs"
        disk.mkdir(parents=True)
        with sqlite3.connect(disk / "jobs.sqlite") as db:
            db.execute("CREATE TABLE jobs(status TEXT,pinned INTEGER)")
            db.execute("INSERT INTO jobs VALUES('queued',0)")
        stopped = host.containers[ml.MINI][service]
    host.stopped.add(stopped)
    host.calls.clear()
    assert host.deploy(mode).resume() == mode
    assert [args for args, _ in host.calls if "start" in args] == [
        ["docker", "start", stopped]
    ]
    assert all(
        "up" not in args or args[-1] == "hermes-daoyuan" for args, _ in host.calls
    )
    if mode == "publish":
        assert job.read_text() == '{"writes":{"x":"pending"}}'
    else:
        assert any("mount_disk" in str(args) for args, _ in host.calls)


def test_busy_host_does_not_stop_gateway_or_recreate_it(tmp_path):
    import subprocess

    code = (ROOT / "scripts/start.sh").read_text()
    startup = code[
        code.index("_mylibrary_ready=false") : code.index(
            'echo "✅ 服务已启动"', code.index("_mylibrary_ready=false")
        )
    ]
    fake = """set -eu
SCRIPT_DIR=/unused
BUILD_FLAG=""
docker() { echo "FAKE_DOCKER $*"; }
python3() { return 3; }
"""
    result = subprocess.run(
        ["bash", "-c", fake + startup], text=True, capture_output=True, check=True
    )
    assert "--no-recreate" in result.stdout
    stop = (ROOT / "scripts/stop.sh").read_text()
    record = tmp_path / ml.STATE / "managed.json"
    record.parent.mkdir(parents=True)
    record.write_text("{}")
    result = subprocess.run(
        ["bash", "-c", fake + stop, "scripts/stop.sh"],
        env=dict(os.environ, HOME=str(tmp_path)),
        cwd=ROOT,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0 and "FAKE_DOCKER" not in result.stdout


@pytest.mark.parametrize("rotated", ["true", "false"])
def test_defer_daoyuan_config_restarts_when_writer_is_busy(rotated, tmp_path):
    import subprocess

    script = (ROOT / "scripts/start.sh").read_text()
    first = script.index("_mylibrary_ready=false")
    block = script[first : script.index("# mcp.servers / plugins.load", first)]
    shell = """
set -eu
SCRIPT_DIR=/unused BUILD_FLAG=""
_hermes_auth_changed="$1"
_tianyi_key_changed=false _daoyuan_started_before=old
DAOYUAN_CRON_STATUS=written DAOYUAN_PAPER_QUEUE_STATUS=written
DEFAULT_MCP_STATUS=unchanged CODER_MCP_STATUS=unchanged PQ_SKILL_CHANGED=false
_hermes_started_before=old _coder_started_before=old
docker() {
    if [[ "$1" == inspect ]]; then
        echo old
    else
        echo "$*" >> "$log"
    fi
}
python3() { return 3; }
"""
    log = tmp_path / "docker.log"
    subprocess.run(
        ["bash", "-c", shell + block, "script", rotated],
        check=True,
        env=dict(os.environ, log=str(log)),
    )
    assert not any(
        "restart" in cmd and "hermes-daoyuan" in cmd
        for cmd in log.read_text().splitlines()
    )
