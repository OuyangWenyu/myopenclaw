"""Opt-in, disposable integration test. Use a local prebuilt mylibrary-read:1 image."""

import json
import os
import secrets
import subprocess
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


@pytest.mark.skipif(
    not os.getenv("MYLIBRARY_TEST_DIR"),
    reason="requires pinned checkout and local sample image",
)
def test_daoyuan_overlay_and_separate_confirmation(tmp_path, monkeypatch):
    home = tmp_path.resolve()
    source = Path(os.environ["MYLIBRARY_TEST_DIR"]).resolve()
    for key in (*ml.CONFIG_NAMES, "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG"):
        monkeypatch.delenv(key, raising=False)
    (home / ".env").write_text(f"MYLIBRARY_DIR={source}\n")
    client = ml.Integration(home, home)
    client.validate_source()
    env = dict(
        client.env,
        COMPOSE_DISABLE_ENV_FILE="1",
        LIBRARY_UID=str(os.getuid()),
        LIBRARY_GID=str(os.getgid()),
        LIBRARY_HOME=str(client.base),
        DAOYUAN_FEISHU_ALLOWED_USERS="sample-owner",
    )
    subprocess.run(
        [
            sys.executable,
            "-E",
            "-s",
            "-B",
            "-c",
            "from scripts.library_service import HOME, provision, preflight, prepare_publisher; "
            "provision(HOME); prepare_publisher(HOME, preflight(HOME))",
        ],
        cwd=source,
        env=env,
        check=True,
        timeout=30,
    )
    name = "ml-p4-" + secrets.token_hex(6)

    def compose(project, files, *args, check=True, payload=None):
        command = ["docker", "compose", "-p", project]
        for file in files:
            command.extend(["-f", str(file)])
        return subprocess.run(
            [*command, *args],
            cwd=home,
            env=env,
            check=check,
            input=payload,
            capture_output=True,
            timeout=120,
        )

    def service(*args):
        return compose(
            name,
            [
                source / "docker/compose.library.yml",
                source / "docker/compose.library-publish.yml",
            ],
            *args,
        )

    # Only the gateway and Feishu events are stand-ins. Exercise the actual
    # wrapper with a different uid, MyLibrary client, TLS API and publisher.
    stub = home / "wrapper.sh"
    stub.write_text("#!/bin/sh\nexec sleep 300\n")
    stub.chmod(0o755)
    (home / "scripts").symlink_to(ROOT / "scripts")
    fixture = home / "gateway.yml"
    base = {
        "image": "mylibrary-read:1",
        "pull_policy": "never",
        "user": "0:0",
        "volumes": ["${HOME}/.hermes:/opt/data:ro"],
    }
    fixture.write_text(
        yaml.safe_dump(
            {
                "services": {
                    "other": dict(base, command=["sleep", "300"]),
                    "hermes-daoyuan": dict(
                        base,
                        environment={"HERMES_PROFILE": "daoyuan"},
                        volumes=[
                            *base["volumes"],
                            "./wrapper.sh:/opt/hermes/entrypoint-wrapper.sh:ro",
                        ],
                    ),
                }
            }
        )
    )
    sandbox = home / "temporary.yml"
    sandbox.write_text(
        yaml.safe_dump(
            {
                "networks": {"library_access": {"name": name + "_access"}},
                "services": {
                    "hermes-daoyuan": {
                        "entrypoint": [
                            "/bin/bash",
                            "-ec",
                            "id hermes >/dev/null 2>&1 || useradd -u 13021 hermes; exec /bin/bash /run/mylibrary-entrypoint.sh",
                        ]
                    }
                },
            }
        )
    )

    def gateway(*args, **kw):
        return compose(
            name + "-gateway",
            [fixture, ROOT / "docker-compose.mylibrary.yml", sandbox],
            *args,
            **kw,
        )

    def dm(tool, message, body=None, user="sample-owner", chat="dm", error=None):
        result = gateway(
            "exec",
            "-T",
            "-u",
            "hermes",
            "-e",
            "HERMES_SESSION_PROFILE=daoyuan",
            "-e",
            "HERMES_HOME=/opt/data/profiles/daoyuan",
            "-e",
            "HERMES_SESSION_PLATFORM=feishu",
            "-e",
            "HERMES_SESSION_CHAT_ID=sample",
            "-e",
            "HERMES_SESSION_CHAT_TYPE=" + chat,
            "-e",
            "HERMES_SESSION_MESSAGE_ID=" + message,
            "-e",
            "HERMES_SESSION_USER_ID=" + user,
            "hermes-daoyuan",
            "python",
            "-I",
            "-S",
            "/opt/mylibrary/daoyuan_library.py",
            tool,
            check=False,
            payload=json.dumps(body or {}).encode(),
        )
        assert result.returncode == (2 if error else 0), (result.stdout, result.stderr)
        data = json.loads(result.stdout)
        assert data.get("error") == error
        return data

    def ready():
        gateway(
            "exec",
            "-T",
            "hermes-daoyuan",
            "sh",
            "-ec",
            "for i in $(seq 1 50); do test ! -f /opt/mylibrary/client.json || exit 0; sleep 0.1; done; exit 1",
        )

    try:
        service("up", "--wait", "--no-build", "mylibrary")
        client.expose("publish")
        # An existing profile tree is already accessible to Hermes. Keep
        # the separately mounted host export private to the host uid.
        for folder in (
            home / ".hermes",
            home / ".hermes/profiles",
            client.profile,
            client.skills,
        ):
            folder.chmod(0o755)
        gateway("up", "--wait", "--no-build")
        ready()
        skill = "/opt/data/profiles/daoyuan/skills/mylibrary-archive/SKILL.md"
        gateway(
            "exec",
            "-T",
            "other",
            "sh",
            "-ec",
            f"test ! -e /opt/mylibrary && test ! -e {skill}",
        )
        gateway("exec", "-T", "-u", "hermes", "hermes-daoyuan", "test", "-r", skill)
        assert dm("list_topics", "start")["total"] == 2
        dm("list_topics", "group", chat="group", error="OWNER_DM_REQUIRED")
        dm("list_topics", "other", user="someone", error="OWNER_DM_REQUIRED")
        draft = dm(
            "preview_change",
            "proposal",
            {
                "new_topic": {
                    "slug": "delta",
                    "title": "三角洲",
                    "goal": "了解案例",
                    "steps": ["阅读资料"],
                },
                "link": {"url": "https://example.org/demo"},
            },
        )
        approval = {key: draft[key] for key in ("job", "confirmation")}
        dm("commit_change", "proposal", approval, error="CONFIRMATION_REQUIRED")
        saved = dm("commit_change", "approve", approval)
        assert saved["status"] == "saved"
        # Exercise recovery against the real stopped publisher in our own
        # randomly named project. Do not substitute an actual user binding.
        with monkeypatch.context() as sample:
            sample.setattr(ml, "LIBRARY", name)
            client.mode = "publish"
            containers = client.containers(name, verify=False)
            assert set(containers) == {"mylibrary", "publisher"}
            client.save(**{name: {key: cid for key, (cid, _) in containers.items()}})
            service("stop", "--timeout", "1", "publisher")
            assert client.restart_original()
            assert client.containers(name) == containers
        gateway("restart", "--timeout", "1", "hermes-daoyuan")
        ready()
        assert dm("get_receipt", "check", {"job": draft["job"]}) == saved
        assert dm("list_topics", "after")["total"] == 3
    finally:
        try:
            gateway("down", "--timeout", "1", "--volumes")
        finally:
            service("down", "--timeout", "1", "--volumes")
