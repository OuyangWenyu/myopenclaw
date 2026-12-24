#!/usr/bin/env python3
"""Host-side lifecycle for the optional, separately versioned MyLibrary services."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REVISION = "a2b480675f353cd77d06cdf6765e3d8fe012ffbc"
MODELS = ("DASHSCOPE_API_KEY", "DEEPSEEK_API_KEY")
OWNER = "DAOYUAN_FEISHU_ALLOWED_USERS"
CONFIG_NAMES = ("MYLIBRARY_MODE", "MYLIBRARY_DIR", OWNER, *MODELS)
MODES = ("off", "read", "publish", "video")
LIBRARY = "mylibrary-read"
MINI = "mylibrary-mini"
ARCHIVE = "mylibrary-archive"
LEGACY = (
    "mylibrary-video",
    "mylibrary-topic-manage",
    "mylibrary-topics",
    "mylibrary-phone",
)
CLIENT = ("-m", "scripts.library_service")
WORKER = ("scripts/daoyuan_service.py",)
STATE = ".local/share/myopenclaw-mylibrary"


MOUNT_DISK = (
    "from pathlib import Path; "
    "from scripts.daoyuan_service import mount_disk,volume; "
    "home=Path.home()/'.local/share/mylibrary-mini'; "
    "(home/'volume-id').read_text(); mount_disk(home); volume(home)"
)
CONTAINER_FORMAT = '{{.ID}} {{.State}} {{.Label "com.docker.compose.service"}} {{.Label "ai.myopenclaw.owner"}}'
FILTER = "label=com.docker.compose.project="
GATEWAY = ("up", "-d", "--no-deps", "--no-build", "hermes-daoyuan")
GATEWAY_FILES = ("-f", "docker-compose.yml")
OVERLAY = ("-f", "docker-compose.mylibrary.yml")


def docker_command(command):
    """Validate even the Docker calls assembled from a saved deployment."""
    if command in {
        ("context", "inspect", "--format", "{{.Endpoints.docker.Host}}"),
        ("info", "--format", "{{.ServerVersion}}"),
        ("compose", *GATEWAY_FILES, *GATEWAY),
        ("compose", *GATEWAY_FILES, *OVERLAY, *GATEWAY),
        *(
            ("ps", "--all", "--quiet", "--filter", FILTER + name)
            for name in (LIBRARY, MINI)
        ),
    }:
        return True
    if command[:1] == ("start",):
        return 2 <= len(command) <= 5 and all(
            re.fullmatch("[0-9a-f]{64}", cid) for cid in command[1:]
        )
    return (
        len(command) == 7
        and command[:4] == ("ps", "--all", "--no-trunc", "--filter")
        and re.fullmatch(
            re.escape(FILTER) + r"mylibrary-(read|mini)-[0-9a-f]{24}", command[4]
        )
        and command[5:] == ("--format", CONTAINER_FORMAT)
    )


PYTHON_COMMANDS = {
    ("-c", MOUNT_DISK),
    (*CLIENT, "check"),
    (*CLIENT, "stop"),
    (*WORKER, "stop"),
    (*WORKER, "status"),
    *(
        (*tool, "up", *flags, *build)
        for tool, flags in (
            (CLIENT, ()),
            (CLIENT, ("--publish",)),
            (CLIENT, ("--publish", "--worker")),
            (WORKER, ()),
        )
        for build in ((), ("--no-build",))
    ),
}


class Error(Exception):
    """Only fixed, non-sensitive codes may be printed by the launcher."""


def execute(args, *, env, cwd, timeout):
    # No child stderr, argv, environment dump or compose config in the startup log.
    # All commands are constructed here on the host. No shell, chat text,
    # user-defined command names or expanded .env fields enter the argv.
    options = dict(
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        text=True,
        shell=False,
    )
    program, command = args[0], tuple(args[1:])
    if program == "git" and command in {
        ("status", "--porcelain", "--untracked-files=all"),
        ("rev-parse", "HEAD"),
    }:
        process = subprocess.Popen(["git", *command], **options)
    elif program == "docker" and docker_command(command):
        process = subprocess.Popen(["docker", *command], **options)
    elif (
        program == sys.executable
        and command[:3] == ("-E", "-s", "-B")
        and command[3:] in PYTHON_COMMANDS
    ):
        # Invoke exactly the selected Python interpreter, even if the
        # interactive user's first python3 is older than the required one.
        process = subprocess.Popen(
            ["python3", "-E", "-s", "-B", *command[3:]],
            executable=sys.executable,
            **options,
        )
    else:
        raise Error("UNSUPPORTED_COMMAND")
    with process as child:
        try:
            output, _ = child.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait()
            raise Error("SERVICE_TIMEOUT") from None
        if child.returncode:
            raise Error("SERVICE_FAILED")
        return output.strip()


def selected(path, names):
    """Read only literal values from a fixed list. Do not source shell code."""
    values = {}
    if path.exists():
        for raw in path.read_text(encoding="utf-8-sig").splitlines():
            key, sep, value = raw.strip().removeprefix("export ").partition("=")
            key = key.strip()
            if key not in names:
                continue
            value = value.strip()
            if not sep or key in values:
                raise Error("INVALID_CONFIG")
            if value.startswith(("'", '"')):
                if len(value) < 2 or value[-1] != value[0] or value[0] in value[1:-1]:
                    raise Error("INVALID_CONFIG")
                value = value[1:-1]
            else:
                value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
            values[key] = value
    return values


def read_json(path):
    if path.is_symlink() or not path.is_file():
        raise Error("INVALID_STATE")
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise Error("INVALID_STATE")
    return value


def atomic_write(path, raw):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        out.write(raw)
    os.replace(out.name, path)


def private_dir(path):
    if path.resolve() != path:
        raise Error("UNSAFE_DIRECTORY")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise Error("PRIVATE_DIRECTORY_REQUIRED")


def journal_clear(folder, *, legacy=False):
    for path in folder.glob("*.json"):
        if not re.fullmatch(r"[0-9a-f]{20}", path.stem):
            continue
        job = read_json(path)
        if "writes" in job:
            raise Error("PENDING_PUBLICATION")
        if legacy:
            result = job.get("result", {})
            if (
                "cleanup_origin" in job
                or not isinstance(result, dict)
                or result.get("cleanup_pending")
                or not (job.get("cancelled") or job.get("released") or "result" in job)
            ):
                raise Error("PENDING_LEGACY_JOB")


@contextmanager
def writer_lock(folder):
    """Take the same writer lock as MyLibrary, including before a writes record exists."""
    if not folder.exists():
        yield
        return
    path = folder / "lock"
    if path.resolve() != path:
        raise Error("UNSAFE_DIRECTORY")
    with closing(sqlite3.connect(path, timeout=1)) as db:
        try:
            db.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            raise Error("WRITER_BUSY") from None
        yield


@contextmanager
def idle_worker(home):
    """Use the Worker's own BEGIN IMMEDIATE protocol until both services stop."""
    db = home / ".local/share/mylibrary-mini/disk/jobs/jobs.sqlite"
    if not db.exists():
        yield
        return
    if db.resolve() != db:
        raise Error("UNSAFE_DIRECTORY")
    with closing(
        sqlite3.connect(db.as_uri() + "?mode=rw", uri=True, timeout=1)
    ) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute(
                "SELECT 1 FROM jobs WHERE pinned=1 OR status IN "
                "('running','queued','stopping','awaiting_upload') LIMIT 1"
            ).fetchone():
                raise Error("WORKER_BUSY")
        except sqlite3.OperationalError:
            raise Error("WORKER_BUSY") from None
        yield


class Integration:
    def __init__(self, project, home, *, run=execute):
        self.project, self.home, self.run = project, home, run
        self.state = home / STATE
        self.record = self.state / "managed.json"
        self.profile = home / ".hermes/profiles/daoyuan"
        self.skills = self.profile / "skills"
        self.zipapp = self.profile / "mylibrary-video/app.zip"
        self.base = home / ".local/share/mylibrary-read"
        self.backup = self.state / "legacy"
        values = selected(project / ".env", CONFIG_NAMES)
        values.update({k: os.environ[k] for k in CONFIG_NAMES if k in os.environ})
        self.mode = values.get("MYLIBRARY_MODE", "off")
        if self.mode not in MODES:
            raise Error("INVALID_MODE")
        self.source = Path(values.get("MYLIBRARY_DIR") or home / "code/mylibrary")
        self.owner = values.get(OWNER, "")
        self.models = {k: values[k] for k in MODELS if values.get(k)}
        self.env = {
            k: os.environ[k]
            for k in (
                "PATH",
                "LANG",
                "LC_ALL",
                "TMPDIR",
                "DOCKER_CONFIG",
                "DOCKER_HOST",
                "DOCKER_CONTEXT",
                "BUILDX_BUILDER",
                "BUILDKIT_HOST",
            )
            if k in os.environ
        }
        self.env["HOME"] = str(home)
        self.managed = read_json(self.record) if self.record.exists() else {}
        if self.managed.get("active") and (
            self.managed.get("source") != str(self.source)
            or self.managed.get("revision") != REVISION
        ):
            raise Error("MANAGED_VERSION_CHANGED")

        self.instance = self.managed.get("instance") or secrets.token_hex(12)
        self.owner_tag = self.managed.get("owner_tag") or secrets.token_hex(16)
        if not re.fullmatch("[0-9a-f]{32}", self.owner_tag) or not re.fullmatch(
            "[0-9a-f]{24}", self.instance
        ):
            raise Error("INVALID_STATE")
        self.network = f"{LIBRARY}-{self.instance}_access"

    def call(self, *args, worker=False, timeout=15, scoped=False):
        env = self.env.copy()
        if scoped:
            # Only the pinned subprocess sees the project-name adapter.
            docker = shutil.which("docker")
            if not docker or not Path(docker).is_absolute():
                raise Error("DOCKER_UNAVAILABLE")
            adapter = ROOT / "scripts/lib/mylibrary-compose/docker"
            scoped_path = str(adapter.parent) + os.pathsep + env["PATH"]
            if (
                not adapter.is_file()
                or adapter.resolve() != adapter
                or shutil.which("docker", path=scoped_path) != str(adapter)
                or adapter.samefile(docker)
            ):
                raise Error("DOCKER_ADAPTER_REQUIRED")
            env.update(
                MYOPENCLAW_ML_INSTANCE=self.instance,
                MYOPENCLAW_ML_OWNER=self.owner_tag,
                MYOPENCLAW_ML_DOCKER=docker,
                PATH=scoped_path,
            )
        if worker:
            env.update(self.models)
        return self.run(list(args), env=env, cwd=self.source, timeout=timeout)

    def launcher(self, tool, command, *args, build=False):
        return self.call(
            sys.executable,
            "-E",
            "-s",
            "-B",
            *tool,
            command,
            *args,
            scoped=True,
            worker=tool == WORKER and command == "up",
            timeout=1200 if build else 180,
        )

    def validate_source(self):
        if sys.version_info < (3, 12):
            raise Error("PYTHON_312_REQUIRED")
        if not self.source.is_absolute() or not self.source.is_dir():
            raise Error("SOURCE_MISSING")
        if self.call("git", "rev-parse", "HEAD") != REVISION or self.call(
            "git", "status", "--porcelain", "--untracked-files=all"
        ):
            raise Error("VERSION_MISMATCH")
        # Match the MyLibrary launchers. Never inspect or start a remote Docker project.
        endpoint = self.env.get("DOCKER_HOST")
        if not endpoint or "DOCKER_CONTEXT" in self.env:
            endpoint = self.call(
                "docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"
            )
        if endpoint not in {
            "unix:///var/run/docker.sock",
            f"unix://{self.home}/.docker/run/docker.sock",
            f"unix://{self.home}/.docker/desktop/docker.sock",
        }:
            raise Error("LOCAL_DOCKER_REQUIRED")
        self.env.pop("DOCKER_CONTEXT", None)
        self.env["DOCKER_HOST"] = endpoint

    def validate_owner(self):
        settings = read_json(self.base / "server/settings.json")
        if (
            not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", self.owner)
            or settings.get("owner") != self.owner
        ):
            raise Error("OWNER_MISMATCH")
        # Either dotenv file can override values injected by Compose.
        identity = {
            "FEISHU_ALLOWED_USERS": self.owner,
            "HYDROLITAGENT_CAPTURE_OWNER": "feishu:" + self.owner,
        }
        for directory in (self.home / ".hermes", self.profile):
            configured = selected(directory / ".env", identity)
            if any(identity[key] != value for key, value in configured.items()):
                raise Error("OWNER_MISMATCH")
        if settings.get("vault") == "sample" or not settings.get("remote"):
            raise Error("REAL_BINDING_REQUIRED")

    def check_skills(self):
        if self.skills.resolve() != self.skills:
            raise Error("UNSAFE_DIRECTORY")
        for name in (LIBRARY, ARCHIVE):
            path = self.skills / name
            if path.is_symlink():
                if os.readlink(path) != "/opt/mylibrary/skills/" + name:
                    raise Error("SKILL_CONFLICT")
            elif path.exists():
                raise Error("SKILL_CONFLICT")
        if self.mode in ("publish", "video"):
            journal_clear(self.profile / "mylibrary-video/state", legacy=True)
            if os.path.lexists(self.zipapp) or any(
                os.path.lexists(self.skills / name) for name in LEGACY
            ):
                raise Error("LEGACY_WRITER_PRESENT")

    def expose(self, mode):
        """Only profile-local links point into the Daoyuan-only container mount."""
        names = (
            ()
            if mode == "off"
            else ((LIBRARY,) if mode == "read" else (LIBRARY, ARCHIVE))
        )
        if names:
            self.skills.mkdir(parents=True, exist_ok=True)
            private_dir(self.state / "skills")
        for name in (LIBRARY, ARCHIVE):
            target = "/opt/mylibrary/skills/" + name
            link = self.skills / name
            copy = self.state / "skills" / (name + ".md")
            if name in names:
                source = self.source / "integrations/daoyuan" / name / "SKILL.md"
                atomic_write(copy, source.read_bytes())
                if not link.is_symlink():
                    link.symlink_to(target)
            else:
                if link.is_symlink() and os.readlink(link) == target:
                    link.unlink()
                copy.unlink(missing_ok=True)

    def migrate(self, restore):
        if self.zipapp.parent.resolve() != self.zipapp.parent:
            raise Error("UNSAFE_DIRECTORY")
        with writer_lock(self.profile / "mylibrary-video/state"):
            self._move_skills(restore)

    def _move_skills(self, restore):
        if self.managed.get("active") or (restore and self.mode != "off"):
            raise Error("STOP_INTEGRATION_FIRST")
        journal_clear(self.profile / "mylibrary-video/state", legacy=True)
        if self.skills.resolve() != self.skills:
            raise Error("UNSAFE_DIRECTORY")
        private_dir(self.state)
        private_dir(self.backup)
        # Move the actual command first. Cached chats and the old vision
        # plugin use this path independently of skill discovery. Restore it last.
        pairs = [(self.zipapp, self.backup / "app.zip")]
        pairs.extend((self.skills / name, self.backup / name) for name in LEGACY)
        if restore:
            pairs = [(dest, path) for path, dest in reversed(pairs)]
        paths = [(path, dest) for path, dest in pairs if os.path.lexists(path)]
        if any(os.path.lexists(dest) for _, dest in paths):
            raise Error("SKILL_CONFLICT")
        moved = []
        try:
            for path, dest in paths:
                path.rename(dest)
                moved.append((path, dest))
        except OSError:
            for path, dest in reversed(moved):
                if not os.path.lexists(path):
                    dest.rename(path)
            raise

    def retire(self):
        self.migrate(False)

    def restore(self):
        self.migrate(True)

    def save(self, **changes):
        private_dir(self.state)
        self.managed.update(
            revision=REVISION,
            source=str(self.source),
            instance=self.instance,
            owner_tag=self.owner_tag,
            **changes,
        )
        atomic_write(self.record, json.dumps(self.managed).encode())

    def containers(self, project, *, verify=True):
        """Compose project names may be reused. Trust only recorded container IDs."""
        output = self.call(
            "docker",
            "ps",
            "--all",
            "--no-trunc",
            "--filter",
            FILTER + project + "-" + self.instance,
            "--format",
            CONTAINER_FORMAT,
        )
        allowed = (
            {"mylibrary", "publisher"} if project == LIBRARY else {"api", "runner"}
        )
        result = {}
        for line in output.splitlines():
            fields = line.split()
            if (
                len(fields) != 4
                or fields[3] != self.owner_tag
                or not re.fullmatch("[0-9a-f]{64}", fields[0])
            ):
                raise Error("UNMANAGED_SERVICE")
            cid, state, name, _ = fields
            if (
                name not in allowed
                or name in result
                or (verify and self.managed.get(project, {}).get(name) != cid)
            ):
                raise Error("UNMANAGED_SERVICE")
            result[name] = (cid, state)
        return result

    def start_project(self, project, flags, build):
        tool = WORKER if project == MINI else CLIENT
        self.containers(project)
        # Persist the private namespace before Compose can create anything.
        self.save(active=True, starting=project)
        try:
            self.launcher(tool, "up", *flags, build=build)
        finally:
            # Even a failed health check may leave a partially launched project.
            self.finish_start()

    def finish_start(self):
        """Reconcile a host interruption only in this installation's namespace."""
        project = self.managed.get("starting")
        if project is None:
            return
        if project not in (LIBRARY, MINI):
            raise Error("INVALID_STATE")
        instances = self.containers(project, verify=False)
        changes = {project: {name: cid for name, (cid, _) in instances.items()}}
        if project == MINI:
            changes["worker_active"] = bool(instances)
        self.save(starting=None, **changes)

    def guard(self, *, starting=False):
        self.finish_start()
        if starting:
            # Refuse independently managed services sharing the same data.
            for project in (LIBRARY, MINI) if self.mode == "video" else (LIBRARY,):
                if self.call(
                    "docker",
                    "ps",
                    "--all",
                    "--quiet",
                    "--filter",
                    FILTER + project,
                ):
                    raise Error("UNMANAGED_SERVICE")
        self.containers(LIBRARY)
        if self.managed.get("worker_active") or (starting and self.mode == "video"):
            self.containers(MINI)
        # Docker Desktop can start before the APFS volume is mounted. Check
        # the original disk before consulting its queue, even after a reboot.
        if self.managed.get("worker_active") and not os.path.ismount(
            self.home / ".local/share/mylibrary-mini/disk"
        ):
            self.call(
                sys.executable,
                "-E",
                "-s",
                "-B",
                "-c",
                MOUNT_DISK,
                timeout=60,
            )

    def restart_original(self):
        """Resume only the original containers. Never replay a publication."""
        projects = []
        if self.mode == "video":
            projects.append((MINI, ("api", "runner")))
        projects.append((LIBRARY, ("publisher", "mylibrary")))
        stopped = []
        for project, names in projects:
            instances = self.containers(project)
            for name in names:
                if name not in instances:
                    raise Error("RECOVERY_REQUIRED")
                cid, state = instances[name]
                if state in ("created", "exited"):
                    stopped.append(cid)
                elif state != "running":
                    raise Error("RECOVERY_REQUIRED")
        if stopped:
            self.call("docker", "start", *stopped, timeout=90)
        return bool(stopped)

    def recover_busy(self):
        stopped = self.restart_original()
        # Probe after starting, without passing changed model credentials or
        # issuing a Compose up that could recreate a busy service.
        for attempt in range(3 if stopped else 1):
            if attempt:
                time.sleep(3)
            try:
                health = self.status()
                if health["query"] and (
                    self.mode != "video" or health["worker"].get("status") == "online"
                ):
                    return self.mode
            except Error:
                pass
        raise Error("RECOVERY_REQUIRED")

    def worker_lock(self):
        if self.managed.get("worker_active"):
            return idle_worker(self.home)
        return nullcontext()

    def prepare(self, *, build=False):
        if self.mode == "off":
            self.stop()
            return "off"
        self.validate_source()
        self.validate_owner()
        self.guard(starting=True)
        self.check_skills()
        same = self.managed.get("mode") == self.mode and not build
        with writer_lock(self.base / "journal/state"):
            if self.mode != "video" and self.managed.get("worker_active"):
                # Reject new submissions throughout a downgrade, including
                # while the publishing side is still being reconfigured.
                journal_clear(self.base / "journal/state")
                with self.worker_lock():
                    return self._start(build)
            try:
                journal_clear(self.base / "journal/state")
                # A normal Worker up needs the queue for its health checks.
                with self.worker_lock():
                    pass
            except Error as error:
                if not same or str(error) not in ("WORKER_BUSY", "PENDING_PUBLICATION"):
                    raise
                return self.recover_busy()
            return self._start(build)

    def stop_worker(self):
        if self.managed.get("worker_active"):
            self.containers(MINI)
            self.launcher(WORKER, "stop")
            self.save(worker_active=False)

    def _start(self, build):
        actual = self.mode
        existing_worker = self.managed.get("worker_active")
        if actual == "video":
            rebuild = build or not self.managed.get("worker_built")
            try:
                self.start_project(MINI, [] if rebuild else ["--no-build"], rebuild)
                self.save(worker_built=True)
            except Error as exc:
                if str(exc) not in ("SERVICE_FAILED", "SERVICE_TIMEOUT"):
                    raise
                # A failed probe may leave a running, credentialed Worker.
                with self.worker_lock():
                    self.stop_worker()
                actual = "read"
                print("MyLibrary: WORKER_UNAVAILABLE, read only", file=sys.stderr)
        flags = []
        if actual in ("publish", "video"):
            flags.append("--publish")
        if actual == "video":
            flags.append("--worker")
        rebuild = build or not self.managed.get("built")
        if not rebuild:
            flags.append("--no-build")
        try:
            self.start_project(LIBRARY, flags, rebuild)
        except Error:
            if actual == "video" and not existing_worker:
                with self.worker_lock():
                    self.stop_worker()
            raise
        if actual != "video":
            self.stop_worker()
        self.expose(actual)
        self.save(mode=actual, built=True)
        return actual

    def stop(self):
        if not self.managed.get("active"):
            return
        self.validate_source()
        self.guard()
        with writer_lock(self.base / "journal/state"), self.worker_lock():
            journal_clear(self.base / "journal/state")
            self._stop()

    def _stop(self):
        if self.managed.get(LIBRARY):
            self.launcher(CLIENT, "stop")
        self.stop_worker()
        self.expose("off")
        self.save(active=False, mode="off", worker_active=False)

    def status(self):
        if not self.managed.get("active"):
            return {"mode": "off"}
        self.validate_source()
        self.validate_owner()
        self.containers(LIBRARY)
        if self.managed.get("worker_active"):
            self.containers(MINI)
        check = json.loads(self.launcher(CLIENT, "check"))
        result = {
            "mode": self.managed.get("mode", "unknown"),
            "query": check.get("ok") is True,
            "topics": check.get("total"),
            "live_feishu_verified": False,
        }
        if result["mode"] == "video":
            try:
                health = json.loads(self.launcher(WORKER, "status"))
                result["worker"] = {
                    k: health.get(k)
                    for k in ("status", "version", "video_configured", "reason")
                }
            except (Error, ValueError):
                result["worker"] = {"status": "unavailable"}
        elif self.mode == "video":
            result["worker"] = {"status": "unavailable"}
        return result

    def stamp(self):
        # Compose does not notice a changed bind source. An opaque label forces
        # just this gateway to recopy the changed client and skills into RAM.
        digest = hashlib.sha256()
        for path in [
            self.project / "scripts/mylibrary-entrypoint.sh",
            *sorted((self.state / "skills").glob("*.md")),
            *sorted((self.base / "daoyuan").iterdir()),
        ]:
            if path.is_file() and not path.is_symlink():
                digest.update(path.name.encode())
                digest.update(hashlib.sha256(path.read_bytes()).digest())
        return digest.hexdigest()

    def resume(self):
        """Login hook. Never bootstrap an unprovisioned or explicitly stopped stack."""
        if not self.managed.get("active"):
            return "off"
        self.validate_source()
        for _ in range(30):
            try:
                self.call("docker", "info", "--format", "{{.ServerVersion}}", timeout=4)
                break
            except Error:
                time.sleep(4)
        else:
            raise Error("DOCKER_UNAVAILABLE")
        # Restore APFS and the private network before reconnecting the existing gateway.
        mode = self.prepare()
        env = self.env.copy()
        env.update(HOST_UID=str(os.getuid()), HOST_GID=str(os.getgid()))
        command = ["docker", "compose", *GATEWAY_FILES]
        if mode != "off":
            env["MYLIBRARY_ACCESS_NETWORK"] = self.network
            env["MYLIBRARY_CLIENT_STAMP"] = self.stamp()
            env[OWNER] = self.owner
            command.extend(OVERLAY)
        self.run(
            [*command, *GATEWAY],
            cwd=self.project,
            env=env,
            timeout=150,
        )
        return mode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=(
            "prepare",
            "status",
            "stop",
            "resume",
            "retire-legacy",
            "restore-legacy",
        ),
    )
    parser.add_argument("--build", action="store_true")
    parser.add_argument("--stack-fd", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.build and args.action != "prepare":
        parser.error("--build is only valid with prepare")
    home = Path.home().resolve()
    state = home / STATE
    if not state.exists() and args.action in ("prepare", "resume", "status", "stop"):
        if (
            os.environ.get(
                "MYLIBRARY_MODE",
                selected(ROOT / ".env", ["MYLIBRARY_MODE"]).get(
                    "MYLIBRARY_MODE", "off"
                ),
            )
            == "off"
        ):
            print("off" if args.action == "prepare" else '{"mode":"off"}')
            return
    if (
        any(k.startswith("HERMES_") for k in os.environ)
        or Path("/opt/data/profiles/daoyuan").exists()
    ):
        raise Error("RUN_ON_HOST")
    private_dir(state)
    # flock is associated with the open file description. When called by
    # start/stop, the parent shell keeps the descriptor through Compose.
    path = state / "lock"
    if args.stack_fd is not None:
        if (
            args.action not in ("prepare", "stop")
            or args.stack_fd < 3
            or not os.path.samestat(path.stat(), os.fstat(args.stack_fd))
        ):
            raise Error("INVALID_LOCK")
        handle = os.fdopen(args.stack_fd, "a")
    else:
        handle = path.open("a")
    with handle as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Error("INTEGRATION_BUSY") from None
        obj = Integration(ROOT, home)
        if args.action == "prepare":
            mode = obj.prepare(build=args.build)
            print(obj.stamp() + " " + obj.network if mode != "off" else "off")
        elif args.action == "resume":
            print(obj.resume())
        elif args.action == "status":
            print(json.dumps(obj.status()))
        elif args.action == "stop":
            obj.stop()
        elif args.action == "retire-legacy":
            obj.retire()
        else:
            obj.restore()


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except Error as exc:
        print(f"MyLibrary: {exc}", file=sys.stderr)
        busy = {
            "WRITER_BUSY",
            "WORKER_BUSY",
            "PENDING_PUBLICATION",
            "RECOVERY_REQUIRED",
        }
        if str(exc) == "INTEGRATION_BUSY":
            sys.exit(4)
        sys.exit(3 if str(exc) in busy else 2)
    except (OSError, ValueError, KeyError, sqlite3.Error):
        print("MyLibrary: CHECK_LOCAL_CONFIG", file=sys.stderr)
        sys.exit(2)
