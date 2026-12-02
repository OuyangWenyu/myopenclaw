#!/usr/bin/env python3
"""Remove one Hermes assistant (a profile) from its pool container.

Layout: one container per owner serves every assistant as
``profiles/<8hex>/``. Deleting an assistant therefore means: park its profile,
remove that profile directory, and — only when it was the last one — retire the
pool container and its compose file.

``root`` is the assistants root (``<root>/<owner>/profiles/<id>``) or the pool
home itself; the profile is looked up in both shapes.
"""

import re
import shutil
import sys
from pathlib import Path

import yaml

from bind_agent import load_defaults
from manage_assistant_git_mcp import docker

ASSISTANT_ID = re.compile(r"[a-f0-9]{8}")
PENDING_PREFIX = ".deleting-"


def _pool_homes(root: Path, assistant_id: str) -> list[Path]:
    """Pool homes under ``root`` that hold this assistant's profile."""
    if (root / "profiles" / assistant_id).is_dir():
        return [root]
    found: list[Path] = []
    for child in sorted(path for path in root.iterdir() if path.is_dir()):
        if child.name.startswith("."):
            continue
        if (child / "profiles" / assistant_id).is_dir():
            found.append(child)
    return found


def _compose_document(home: Path) -> dict:
    compose = home / "compose.yml"
    if compose.is_symlink() or not compose.is_file():
        return {}
    try:
        return yaml.safe_load(compose.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as error:
        raise ValueError("invalid_compose_document") from error


def _container_name(document: dict) -> str | None:
    for name, service in (document.get("services") or {}).items():
        if isinstance(service, dict) and service.get("container_name"):
            return str(service["container_name"])
        return name
    return None


def _park(container: str | None, assistant_id: str) -> None:
    """Ask the pool gateway to stop serving this profile. Best effort."""
    if not container:
        return
    try:
        docker(
            "exec", container, "hermes", "-p", assistant_id, "gateway", "stop", timeout=30
        )
    except Exception:  # noqa: BLE001 - a stopped pool must not block deletion
        return


def _clear_data(path: Path) -> None:
    for entry in path.iterdir():
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()


def _remove_tree(path: Path) -> None:
    try:
        _clear_data(path)
    except PermissionError:
        # A rootless container's Hermes UID can own directories the host caller
        # cannot traverse; hand the cleanup to a throwaway container as root.
        image = load_defaults()["container"]["image"]
        docker(
            "run", "--rm", "--pull=never", "--network", "none", "--user", "0",
            "--mount", f"type=bind,source={path},target=/assistant-data",
            "--entrypoint", "/usr/bin/find", image,
            "/assistant-data", "-type", "d", "-exec", "chown", "0:0", "--", "{}", "+",
            "-exec", "chmod", "u+rwx", "--", "{}", "+",
            timeout=35,
        )
        _clear_data(path)
    path.rmdir()


def delete_assistant(root: Path, assistant_id: str) -> None:
    """Delete one profile; retire the pool container when it was the last one."""
    if not ASSISTANT_ID.fullmatch(assistant_id):
        raise ValueError("invalid_assistant_id")
    root = root.resolve(strict=True)
    homes = _pool_homes(root, assistant_id)
    if not homes:
        raise ValueError("assistant_profile_not_found")
    if len(homes) > 1:
        raise ValueError("assistant_profile_ambiguous")
    home = homes[0]
    container = _container_name(_compose_document(home))
    profile = home / "profiles" / assistant_id
    pending = home / "profiles" / f"{PENDING_PREFIX}{assistant_id}"
    for path in (profile, pending):
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            raise ValueError("invalid_assistant_profile")
    if not profile.exists() and not pending.exists():
        raise ValueError("assistant_profile_not_found")

    _park(container, assistant_id)

    if profile.exists():
        profile.rename(pending)
    _remove_tree(pending)

    remaining = [
        path
        for path in (home / "profiles").iterdir()
        if path.is_dir() and not path.name.startswith(PENDING_PREFIX)
    ]
    if remaining:
        return

    # Last assistant of this pool: nothing left to serve.
    if container:
        try:
            docker("rm", "-f", container, timeout=35)
        except Exception:  # noqa: BLE001 - already gone is fine
            pass
    compose = home / "compose.yml"
    if compose.is_file() and not compose.is_symlink():
        compose.unlink()
    if home != root:
        _remove_tree(home)


if __name__ == "__main__":
    try:
        _, root_path, target_id = sys.argv
        delete_assistant(Path(root_path), target_id)
    except Exception as error:
        print(f"delete_assistant.py: {error}", file=sys.stderr)
        sys.exit(1)
