#!/usr/bin/env python3
"""Remove one managed Hermes assistant from its Docker host."""

import json
import re
import shutil
import stat
import sys
from pathlib import Path

import yaml

from bind_agent import load_defaults, shared_compose_lock, write_shared_compose
from manage_assistant_git_mcp import docker, mount_path


def _read_binding_record(binding_dir: Path) -> dict | None:
    """Read ``bind.json`` from the host, or through a root container when the home is protected.

    A rootless assistant home ends up owned by the container's Hermes user, so the
    host caller cannot traverse the directory even though ``bind.json`` itself may
    still be owned by it. Falling back to a throwaway root container keeps the
    ownership check available without widening any permission bit.

    Args:
        binding_dir: Home (or half-renamed pending directory) to read from.

    Returns:
        The parsed record, or ``None`` when the file is absent.

    Raises:
        ValueError: The record would be a symlink.
    """
    record = binding_dir / "bind.json"
    try:
        info = record.lstat()
    except FileNotFoundError:
        return None
    except OSError:
        return _read_binding_in_container(binding_dir)
    if stat.S_ISLNK(info.st_mode):
        raise ValueError("invalid_assistant_record")
    try:
        return json.loads(record.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except OSError:
        return _read_binding_in_container(binding_dir)


def _read_binding_in_container(binding_dir: Path) -> dict:
    """Read ``bind.json`` as root inside a temporary container.

    The target container is not used: it may already be stopped or removed by the
    time deletion runs, so a throwaway container over the same bind mount is the
    only reader that always exists.

    Args:
        binding_dir: Directory to mount read-only at ``/assistant-data``.

    Returns:
        The parsed record.

    Raises:
        ValueError: The record exceeds the size cap.
    """
    image = load_defaults()["container"]["image"]
    payload = docker(
        "run", "--rm", "--pull=never", "--network", "none", "--user", "0",
        "--mount", f"type=bind,source={binding_dir},target=/assistant-data,readonly",
        "--entrypoint", "/bin/cat", image, "/assistant-data/bind.json",
        timeout=35,
    )
    if len(payload) > 16384:
        raise ValueError("invalid_assistant_record")
    return json.loads(payload)


def _read_shared_compose(root: Path, container_name: str) -> dict:
    compose = root / "compose.yml"
    if compose.is_symlink():
        raise ValueError("invalid_compose_path")
    document = yaml.safe_load(compose.read_text(encoding="utf-8")) if compose.exists() else {}
    service = document.get("services", {}).get(container_name)
    if service is not None and service.get("container_name") != container_name:
        raise ValueError("invalid_compose_service")
    return document


def _clear_data(pending: Path) -> None:
    for entry in pending.iterdir():
        if entry.name == "bind.json":
            continue
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()


def _finish_cleanup(pending: Path) -> None:
    try:
        _clear_data(pending)
    except PermissionError:
        # A rootless container's Hermes UID can own directories the host caller cannot traverse.
        image = load_defaults()["container"]["image"]
        docker(
            "run", "--rm", "--pull=never", "--network", "none", "--user", "0",
            "--mount", f"type=bind,source={pending},target=/assistant-data",
            "--entrypoint", "/usr/bin/find", image,
            "/assistant-data", "-type", "d", "-exec", "chown", "0:0", "--", "{}", "+",
            "-exec", "chmod", "u+rwx", "--", "{}", "+",
            timeout=35,
        )
        _clear_data(pending)
    (pending / "bind.json").unlink(missing_ok=True)
    pending.rmdir()


def delete_assistant(root: Path, assistant_id: str) -> None:
    if not re.fullmatch(r"[a-f0-9]{8}", assistant_id):
        raise ValueError("invalid_assistant_id")
    root = root.resolve(strict=True)
    home = root / assistant_id
    pending = root / f".deleting-{assistant_id}"
    name = f"hermes-bind-{assistant_id}"
    for path in (home, pending):
        if path.resolve() != path or path.is_symlink() or (path.exists() and not path.is_dir()):
            raise ValueError("invalid_assistant_directory")
    project = None
    if home.exists() and pending.exists():
        raise ValueError("invalid_assistant_record")
    binding_dir = home if home.exists() else pending
    record = binding_dir / "bind.json"
    empty_pending = (
        binding_dir == pending and pending.exists() and not record.exists()
        and not any(pending.iterdir())
    )
    if binding_dir.exists() and not empty_pending:
        binding = _read_binding_record(binding_dir)
        if not binding:
            raise ValueError("invalid_assistant_record")
        if binding.get("agent_id") != assistant_id or binding.get("container_name") != name:
            raise ValueError("invalid_assistant_record")
        if creation_id := binding.get("creation_id"):
            if not re.fullmatch(r"[a-f0-9]{32}", creation_id) or creation_id[:8] != assistant_id:
                raise ValueError("invalid_managed_creation_id")
            project = f"hermes-bind-{creation_id}"

    if not project:
        _read_shared_compose(root, name)

    container_id = docker("container", "ls", "-aq", "--no-trunc", "--filter", f"name=^/{name}$")
    if container_id:
        if not home.is_dir() or not re.fullmatch(r"[a-f0-9]{64}", container_id):
            raise ValueError("invalid_container")
        container_name, data = docker(
            "inspect", "--format", "{{.Name}}|{{json .Mounts}}", container_id,
        ).split("|", 1)
        [mount] = [item for item in json.loads(data) if item["Destination"] == "/opt/data"]
        if container_name != f"/{name}" or mount["Type"] != "bind" or mount_path(mount["Source"]) != home:
            raise ValueError("invalid_container_mount")
        if project and docker(
            "inspect", "--format", '{{index .Config.Labels "com.docker.compose.project"}}',
            container_id,
        ) != project:
            raise ValueError("invalid_managed_container")
        docker("rm", "-f", container_id, timeout=35)

    if project:
        volumes = docker(
            "volume", "ls", "-q", "--filter", f"label=com.docker.compose.project={project}"
        ).splitlines()
        for volume in volumes:
            if not re.fullmatch(rf"{project}_[a-zA-Z0-9_-]+", volume):
                raise ValueError("invalid_managed_volume")
            docker("volume", "rm", volume, timeout=20)

    if not project:
        with shared_compose_lock(root):
            document = _read_shared_compose(root, name)
            services = document.get("services", {})
            if name in services:
                del services[name]
                write_shared_compose(root, yaml.safe_dump(document, sort_keys=False))
            if home.exists():
                home.rename(pending)
    elif home.exists():
        home.rename(pending)
    if pending.exists():
        _finish_cleanup(pending)


if __name__ == "__main__":
    try:
        _, root_path, target_id = sys.argv
        delete_assistant(Path(root_path), target_id)
    except Exception as error:
        print(f"delete_assistant.py: {error}", file=sys.stderr)
        sys.exit(1)
