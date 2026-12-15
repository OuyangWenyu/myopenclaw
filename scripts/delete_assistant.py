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
from manage_assistant_git_mcp import (
    container_has_profile,
    docker,
    pool_containers,
    safe_is_dir,
)

ASSISTANT_ID = re.compile(r"[a-f0-9]{8}")
PENDING_PREFIX = ".deleting-"


def _pool_homes(root: Path, assistant_id: str) -> list[Path]:
    """Pool homes under *root* that hold this assistant's profile.

    The filesystem is the fast path; when the home belongs to the container user
    (0700) the host cannot look inside, so the containers are asked instead.
    """
    if safe_is_dir(root / "profiles" / assistant_id):
        return [root]
    found: list[Path] = []
    for child in sorted(path for path in root.iterdir() if safe_is_dir(path)):
        if child.name.startswith("."):
            continue
        if safe_is_dir(child / "profiles" / assistant_id):
            found.append(child)
    if found:
        return found
    for container, owner in pool_containers():
        candidate = root / owner
        if safe_is_dir(candidate) and container_has_profile(container, assistant_id):
            found.append(candidate)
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


def _remove_as_root(home: Path, assistant_id: str) -> None:
    """Delete the profile through a throwaway root container.

    The pool home is owned by the container user, so the host caller cannot even
    rename a directory inside it. Removal is the one step that must not be
    skipped, so it runs where the filesystem is reachable.
    """
    image = load_defaults()["container"]["image"]
    docker(
        "run", "--rm", "--pull=never", "--network", "none", "--user", "0",
        "--mount", f"type=bind,source={home},target=/assistant-data",
        "--entrypoint", "/usr/bin/rm", image, "-rf",
        f"/assistant-data/profiles/{assistant_id}",
        f"/assistant-data/profiles/{PENDING_PREFIX}{assistant_id}",
        timeout=60,
    )


def _remove_home_as_root(home: Path) -> None:
    """Retire a pool home the host cannot traverse."""
    image = load_defaults()["container"]["image"]
    docker(
        "run", "--rm", "--pull=never", "--network", "none", "--user", "0",
        "--mount", f"type=bind,source={home.parent},target=/homes",
        "--entrypoint", "/usr/bin/rm", image, "-rf", f"/homes/{home.name}",
        timeout=60,
    )


def _remaining_profiles(home: Path, container: str | None) -> list[str]:
    """Profiles still served by this pool, asked of the container when needed."""
    try:
        return [
            path.name
            for path in (home / "profiles").iterdir()
            if safe_is_dir(path) and not path.name.startswith(PENDING_PREFIX)
        ]
    except OSError:
        pass
    if not container:
        return []
    try:
        listing = docker("exec", container, "ls", "-1", "/opt/data/profiles", timeout=20)
    except Exception:  # noqa: BLE001 - a dead container serves nothing
        return []
    return [
        name.strip()
        for name in str(listing).splitlines()
        if name.strip() and not name.strip().startswith(PENDING_PREFIX)
    ]


def delete_assistant(root: Path, assistant_id: str) -> None:
    """Delete one profile; retire the pool container when it was the last one."""
    if not ASSISTANT_ID.fullmatch(assistant_id):
        raise ValueError("invalid_assistant_id")
    root = root.resolve(strict=True)
    homes = _pool_homes(root, assistant_id)
    if not homes:
        # Nothing to delete: the profile is already gone. Idempotent on purpose —
        # see the note further down (a retry must be able to clear the DB rows).
        return
    if len(homes) > 1:
        raise ValueError("assistant_profile_ambiguous")
    home = homes[0]
    container = _container_name(_compose_document(home)) or f"hermes-pool-{home.name}"
    profile = home / "profiles" / assistant_id
    pending = home / "profiles" / f"{PENDING_PREFIX}{assistant_id}"
    for path in (profile, pending):
        try:
            if path.is_symlink() or (path.exists() and not path.is_dir()):
                raise ValueError("invalid_assistant_profile")
        except OSError:
            continue  # owned by the container user: the container answers below
    if not (
        safe_is_dir(profile)
        or safe_is_dir(pending)
        or container_has_profile(container, assistant_id)
    ):
        # Idempotent: nothing left on disk means the deletion already happened.
        # Raising here turned "profile removed, DB row left behind" into a
        # permanent 502 on every retry (2026-12-09), because the caller only
        # clears the database records after this script exits 0.
        return

    _park(container, assistant_id)

    try:
        if profile.exists():
            profile.rename(pending)
        if pending.exists():
            _remove_tree(pending)
    except OSError:
        # The host cannot touch this profile (container-owned 0700 directory):
        # hand the removal to a throwaway root container.
        _remove_as_root(home, assistant_id)

    if _remaining_profiles(home, container):
        return

    # Last assistant of this pool: nothing left to serve.
    if container:
        try:
            docker("rm", "-f", container, timeout=35)
        except Exception:  # noqa: BLE001 - already gone is fine
            pass
    compose = home / "compose.yml"
    try:
        if compose.is_file() and not compose.is_symlink():
            compose.unlink()
    except OSError:
        pass
    if home != root:
        try:
            _remove_tree(home)
        except OSError:
            _remove_home_as_root(home)


if __name__ == "__main__":
    try:
        _, root_path, target_id = sys.argv
        delete_assistant(Path(root_path), target_id)
    except Exception as error:
        print(f"delete_assistant.py: {error}", file=sys.stderr)
        sys.exit(1)
