"""Deletion of one pool profile — and of the pool itself when it was the last.

``docker`` is monkeypatched, so these tests never touch a daemon; they only
check the decisions: which profile directory goes, whether siblings survive,
and when the container/compose/home are retired.
"""

import importlib
from pathlib import Path

import yaml


def load_manager(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return importlib.import_module("delete_assistant")


def make_pool(tmp_path: Path, owner: str = "owner1", profiles=("11111111",)) -> Path:
    home = tmp_path / owner
    (home / "profiles").mkdir(parents=True)
    for profile_id in profiles:
        profile = home / "profiles" / profile_id
        profile.mkdir()
        (profile / "config.yaml").write_text("memory: {}\n", encoding="utf-8")
        (profile / "gateway_state.json").write_text("{}", encoding="utf-8")
    (home / "compose.yml").write_text(
        yaml.safe_dump(
            {"services": {f"hermes-pool-{owner}": {"container_name": f"hermes-pool-{owner}"}}}
        ),
        encoding="utf-8",
    )
    return home


def names(home: Path) -> list[str]:
    return sorted(path.name for path in (home / "profiles").iterdir())


def test_deletes_one_profile_and_keeps_the_pool(tmp_path, monkeypatch):
    manager = load_manager(monkeypatch)
    home = make_pool(tmp_path, profiles=("11111111", "22222222"))
    calls = []
    monkeypatch.setattr(manager, "docker", lambda *args, **kw: calls.append(args) or "")

    manager.delete_assistant(tmp_path, "11111111")

    # 先 park 再删：hermes -p <id> gateway stop
    assert calls[0][:3] == ("exec", "hermes-pool-owner1", "hermes")
    assert calls[0][3:6] == ("-p", "11111111", "gateway")
    assert names(home) == ["22222222"]
    assert (home / "compose.yml").exists()
    assert not any(call[0] == "rm" for call in calls)


def test_last_profile_retires_the_pool(tmp_path, monkeypatch):
    manager = load_manager(monkeypatch)
    home = make_pool(tmp_path)
    calls = []
    monkeypatch.setattr(manager, "docker", lambda *args, **kw: calls.append(args) or "")

    manager.delete_assistant(tmp_path, "11111111")

    assert ("rm", "-f", "hermes-pool-owner1") in calls
    assert not home.exists()


def test_accepts_the_pool_home_as_root(tmp_path, monkeypatch):
    manager = load_manager(monkeypatch)
    home = make_pool(tmp_path, profiles=("11111111", "22222222"))
    monkeypatch.setattr(manager, "docker", lambda *args, **kw: "")

    manager.delete_assistant(home, "11111111")

    assert names(home) == ["22222222"]


def test_last_profile_keeps_a_caller_owned_root(tmp_path, monkeypatch):
    """When ``root`` *is* the pool home the caller owns it; do not delete it."""
    manager = load_manager(monkeypatch)
    home = make_pool(tmp_path)
    monkeypatch.setattr(manager, "docker", lambda *args, **kw: "")

    manager.delete_assistant(home, "11111111")

    assert home.is_dir()
    assert (home / "profiles").is_dir()
    assert not (home / "compose.yml").exists()


def test_a_stopped_pool_does_not_block_deletion(tmp_path, monkeypatch):
    manager = load_manager(monkeypatch)
    home = make_pool(tmp_path, profiles=("11111111", "22222222"))

    def failing(*args, **kw):
        raise RuntimeError("container is not running")

    monkeypatch.setattr(manager, "docker", failing)
    manager.delete_assistant(tmp_path, "11111111")
    assert names(home) == ["22222222"]


def test_already_deleted_profile_is_idempotent(tmp_path, monkeypatch):
    """A profile already gone must be a success, not a permanent 502.

    2026-12-09: an interrupted delete removed the profile but left the database
    row, after which every retry failed with ``assistant_profile_not_found`` and
    the caller never reached ``forget_assistant``.
    """
    manager = load_manager(monkeypatch)
    make_pool(tmp_path)
    monkeypatch.setattr(manager, "docker", lambda *args, **kw: "")
    monkeypatch.setattr(manager, "pool_containers", lambda: [])

    manager.delete_assistant(tmp_path, "99999999")  # must not raise
    assert names(tmp_path / "owner1") == ["11111111"]


def test_invalid_id_is_rejected(tmp_path, monkeypatch):
    manager = load_manager(monkeypatch)
    make_pool(tmp_path)
    monkeypatch.setattr(manager, "docker", lambda *args, **kw: "")

    try:
        manager.delete_assistant(tmp_path, "OWNER")
    except ValueError as error:
        assert str(error) == "invalid_assistant_id"
    else:
        raise AssertionError("expected ValueError")


def test_falls_back_to_a_root_container_when_the_home_is_unreadable(tmp_path, monkeypatch):
    """A pool home owned by the container user cannot be edited from the host."""
    manager = load_manager(monkeypatch)
    home = make_pool(tmp_path, profiles=("22222222",))
    calls = []
    removed = []

    def fake_docker(*args, **kwargs):
        calls.append(args)
        return ""

    def denied(path):
        return False if path.name in {"profiles", "22222222"} else True

    monkeypatch.setattr(manager, "docker", fake_docker)
    monkeypatch.setattr(manager, "safe_is_dir", denied)
    monkeypatch.setattr(manager, "pool_containers", lambda: [("hermes-pool-owner1", "owner1")])
    monkeypatch.setattr(
        manager,
        "container_has_profile",
        lambda container, pid: container == "hermes-pool-owner1" and pid == "22222222",
    )
    monkeypatch.setattr(
        manager, "_remove_tree", lambda path: (_ for _ in ()).throw(PermissionError())
    )
    monkeypatch.setattr(manager, "_remove_as_root", lambda home_, pid: removed.append(pid))
    monkeypatch.setattr(manager, "_remove_home_as_root", lambda home_: removed.append("home"))
    monkeypatch.setattr(manager, "_remaining_profiles", lambda home_, container: [])

    manager.delete_assistant(tmp_path, "22222222")

    assert removed == ["22222222", "home"]
    assert ("rm", "-f", "hermes-pool-owner1") in [call[:3] for call in calls]
    assert not (home / "compose.yml").exists()
