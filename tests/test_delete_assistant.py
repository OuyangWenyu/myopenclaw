"""Concurrency checks for deletion of legacy and isolated assistants."""

import importlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import yaml


def load_manager(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return importlib.import_module("delete_assistant")


def binding(root, assistant_id, *, creation_id=None):
    home = root / assistant_id
    home.mkdir()
    name = f"hermes-bind-{assistant_id}"
    data = {"agent_id": assistant_id, "container_name": name}
    if creation_id:
        data["creation_id"] = creation_id
    (home / "bind.json").write_text(json.dumps(data), encoding="utf-8")
    return name


def test_concurrent_legacy_deletions_keep_both_compose_updates(tmp_path, monkeypatch):
    manager = load_manager(monkeypatch)
    first, second = ("1" * 8, "2" * 8)
    names = [binding(tmp_path, assistant_id) for assistant_id in (first, second, "3" * 8)]
    compose = tmp_path / "compose.yml"
    services = {name: {"container_name": name} for name in names}
    compose.write_text(yaml.safe_dump({"services": services}), encoding="utf-8")
    both_started = Barrier(2)

    def docker(*args, **_kwargs):
        assert args[:2] == ("container", "ls")
        both_started.wait(5)
        return ""

    monkeypatch.setattr(manager, "docker", docker)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda assistant_id: manager.delete_assistant(tmp_path, assistant_id),
                      (first, second)))

    assert yaml.safe_load(compose.read_text(encoding="utf-8"))["services"] == {
        names[-1]: services[names[-1]],
    }
    assert [path.name for path in tmp_path.iterdir() if path.is_dir()] == ["3" * 8]


def test_isolated_deletion_does_not_read_legacy_compose(tmp_path, monkeypatch):
    manager = load_manager(monkeypatch)
    task_id = "a" * 32
    binding(tmp_path, task_id[:8], creation_id=task_id)
    compose = tmp_path / "compose.yml"
    compose.write_text("malformed: [", encoding="utf-8")
    monkeypatch.setattr(manager, "docker", lambda *a, **kw: "")

    manager.delete_assistant(tmp_path, task_id[:8])

    assert not (tmp_path / task_id[:8]).exists()
    assert compose.read_text(encoding="utf-8") == "malformed: ["



def test_permission_recovery_keeps_binding_until_cleanup(tmp_path, monkeypatch):
    manager = load_manager(monkeypatch)
    assistant_id = "c" * 8
    binding(tmp_path, assistant_id)
    home = tmp_path / assistant_id
    (home / "protected").mkdir()
    pending = tmp_path / f".deleting-{assistant_id}"
    native_remove = manager.shutil.rmtree
    repaired = False

    def remove(path):
        if not repaired:
            raise PermissionError("rootless directory")
        native_remove(path)

    def docker(*args, **kwargs):
        nonlocal repaired
        if args[:2] == ("container", "ls"):
            return ""
        assert args[:2] == ("run", "--rm")
        assert f"type=bind,source={pending},target=/assistant-data" in args
        assert (pending / "bind.json").is_file()
        repaired = True
        return ""

    monkeypatch.setattr(manager.shutil, "rmtree", remove)
    monkeypatch.setattr(manager, "docker", docker)
    monkeypatch.setattr(manager, "load_defaults", lambda: {"container": {"image": "hermes-test"}}, raising=False)

    manager.delete_assistant(tmp_path, assistant_id)

    assert repaired and not pending.exists()


def test_protected_home_is_read_through_a_root_container(tmp_path, monkeypatch):
    manager = load_manager(monkeypatch)
    assistant_id = "d" * 8
    name = binding(tmp_path, assistant_id)
    home = tmp_path / assistant_id
    protected = home / "bind.json"
    native_lstat = Path.lstat

    def lstat(self):
        if self == protected:
            raise PermissionError("rootless hermes home")
        return native_lstat(self)

    payload = json.dumps({"agent_id": assistant_id, "container_name": name})
    calls = []

    def docker(*args, **_kwargs):
        calls.append(args)
        if args[:2] == ("container", "ls"):
            return ""
        assert args[:2] == ("run", "--rm")
        assert f"type=bind,source={home},target=/assistant-data,readonly" in args
        assert args[-1] == "/assistant-data/bind.json"
        return payload

    monkeypatch.setattr(Path, "lstat", lstat)
    monkeypatch.setattr(manager, "docker", docker)
    monkeypatch.setattr(manager, "load_defaults", lambda: {"container": {"image": "hermes-test"}}, raising=False)

    manager.delete_assistant(tmp_path, assistant_id)

    assert [args[:2] for args in calls] == [("run", "--rm"), ("container", "ls")]
    assert not home.exists()
