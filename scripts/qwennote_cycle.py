#!/usr/bin/env python3
"""钉钉听记 10 分钟轮询的 wrapper：扫描透传 + commit 后同步事务库。

扫描模式（无参数）：原样运行同目录的 qwennote_autoscan.py，透传 stdout/stderr，
结束后 drain 事务入库失败队列（只写 stderr）。

提交模式：--commit <uuid> [--md <path>]
1. 调 minutes_ingest_hook.py → aisecretary（失败先入重试队列）；
2. 调 qwennote_autoscan.py --commit（记账）；
3. 输出 JSON:{committed, ingested}；
4. hook 失败入重试队列，但 commit 仍算成功（不拖垮听记整理）。

环境变量：HERMES_HOME（默认 /opt/data）、MINUTES_INGEST_*（见 hook）。
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
AUTOSCAN = SCRIPT_DIR / "qwennote_autoscan.py"
HOOK = SCRIPT_DIR / "minutes_ingest_hook.py"
DRAIN_LIMIT = 5
MAX_ATTEMPTS = 288  # 10 分钟一轮 ≈ 48 小时；超过即丢弃，避免队列无限增长
MAX_INPUT_ATTEMPTS = 3  # md 无法定位 / 解析错误：3 次后丢弃


@dataclass(frozen=True)
class RunResult:
    returncode: int
    stdout: str
    stderr: str


def _default_runner(argv: list[str]) -> RunResult:
    completed = subprocess.run(argv, capture_output=True, text=True)
    return RunResult(completed.returncode, completed.stdout, completed.stderr)


def _hook_runner(argv: list[str]) -> RunResult:
    return _default_runner([sys.executable, str(HOOK), *argv])


def _default_state_path() -> Path:
    hermes_home = os.environ.get("HERMES_HOME")
    if hermes_home:
        base = Path(hermes_home) / "state"
    elif Path("/opt/data/state").is_dir():
        base = Path("/opt/data/state")
    else:
        base = Path.home() / ".hermes" / "state"
    return base / "minutes_ingest_retry.json"


def _default_minutes_dir() -> Path:
    hermes_home = os.environ.get("HERMES_HOME")
    if hermes_home:
        return Path(hermes_home) / "会议纪要"
    return Path(os.environ.get("MINUTES_DIR") or "/opt/data/会议纪要")


def _load_queue(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_queue(path: Path, queue: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(queue, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


@contextlib.contextmanager
def _queue_lock(path: Path):
    lock_path = Path(str(path) + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def load_queue(path: Path) -> dict:
    return _load_queue(path)


def enqueue_retry(path: Path, uuid: str, md: str, error: str) -> None:
    with _queue_lock(path):
        queue = _load_queue(path)
        entry = queue.get(uuid) or {"attempts": 0}
        entry.update(
            {
                "md": md,
                "last_error": (error or "hook failed")[:500],
                "ts": datetime.now().astimezone().isoformat(),
                "attempts": int(entry.get("attempts", 0)) + 1,
            }
        )
        queue[uuid] = entry
        _save_queue(path, queue)


def drain_retry(
    path: Path, hook, max_items: int = DRAIN_LIMIT, minutes_dir: Path | None = None
) -> None:
    queue = _load_queue(path)
    if not queue:
        return
    removals: set[str] = set()
    updates: dict[str, dict] = {}
    processed = 0
    for uuid in sorted(
        queue, key=lambda key: (int(queue[key].get("attempts", 0)), key)
    ):
        if processed >= max_items:
            break
        processed += 1
        entry = queue[uuid]
        attempts = int(entry.get("attempts", 0))
        if attempts >= MAX_ATTEMPTS:
            print(f"[minutes] drop {uuid} after {MAX_ATTEMPTS} attempts", file=sys.stderr)
            removals.add(uuid)
            continue

        md = entry.get("md") or ""
        if not md or not Path(md).is_file():
            found = find_md_for_uuid(minutes_dir, uuid) if minutes_dir else None
            md = str(found) if found is not None else ""
            if md:
                entry["md"] = md
        if not md or not Path(md).is_file():
            entry["attempts"] = attempts + 1
            entry["last_error"] = "md not found"
            if entry["attempts"] >= MAX_INPUT_ATTEMPTS:
                print(
                    f"[minutes] drop {uuid} after {MAX_INPUT_ATTEMPTS} md misses",
                    file=sys.stderr,
                )
                removals.add(uuid)
            else:
                updates[uuid] = entry
                print(f"[minutes] retry {uuid} pending: md not found", file=sys.stderr)
            continue

        code, stdout, stderr = hook(uuid, md)
        if code == 0:
            removals.add(uuid)
        elif code == 3:
            # ingest 被 kill switch 关闭：保留队列，恢复后继续
            updates[uuid] = entry
            print(f"[minutes] ingest disabled; keep {uuid} queued", file=sys.stderr)
        else:
            entry["attempts"] = attempts + 1
            entry["last_error"] = (stderr or stdout or "hook failed")[:500]
            if code == 2 and entry["attempts"] >= MAX_INPUT_ATTEMPTS:
                print(
                    f"[minutes] drop {uuid} after {MAX_INPUT_ATTEMPTS} input errors",
                    file=sys.stderr,
                )
                removals.add(uuid)
            elif entry["attempts"] >= MAX_ATTEMPTS:
                print(f"[minutes] drop {uuid} after {MAX_ATTEMPTS} attempts", file=sys.stderr)
                removals.add(uuid)
            else:
                updates[uuid] = entry
                print(
                    f"[minutes] retry {uuid} failed: {entry['last_error']}",
                    file=sys.stderr,
                )
    if removals or updates:
        with _queue_lock(path):
            fresh = _load_queue(path)
            fresh.update(updates)
            for uuid in removals:
                fresh.pop(uuid, None)
            _save_queue(path, fresh)


def find_md_for_uuid(minutes_dir: Path, uuid: str) -> Path | None:
    needle = f"- **听记 taskUuid**：`{uuid}`"
    for path in sorted(Path(minutes_dir).glob("*.md")):
        try:
            if needle in path.read_text(encoding="utf-8", errors="replace"):
                return path
        except OSError:
            continue
    return None


def _parse_hook_json(text: str) -> dict:
    body = (text or "").strip()
    if not body:
        return {}
    try:
        data = json.loads(body)
    except ValueError:
        try:
            data = json.loads(body.splitlines()[-1])
        except (ValueError, IndexError):
            return {}
    return data if isinstance(data, dict) else {}


def _hook_caller(hook_runner):
    def call(uuid: str, md: str):
        result = hook_runner(["--uuid", uuid, "--md", md])
        return result.returncode, result.stdout, result.stderr

    return call


def _run_autoscan(args: list[str], runner) -> RunResult:
    return runner([sys.executable, str(AUTOSCAN), *args])


def _pass_through(result: RunResult) -> None:
    if result.stdout:
        sys.stdout.write(result.stdout)
    if result.stderr:
        sys.stderr.write(result.stderr)


def _commit(
    uuid: str,
    md: str | None,
    *,
    scan_runner,
    hook_runner,
    state_path: Path,
    minutes_dir: Path,
) -> int:
    md_path = Path(md) if md else find_md_for_uuid(minutes_dir, uuid)
    if md_path is None:
        error = "md not found"
        enqueue_retry(state_path, uuid, "", error)
        ingested = {"status": "error", "created": 0, "updated": 0, "errors": 1, "error": error}
    else:
        hook = hook_runner(["--uuid", uuid, "--md", str(md_path)])
        if hook.returncode == 0:
            data = _parse_hook_json(hook.stdout)
            ingested = {
                "status": data.get("status", "ok"),
                "created": len(data.get("created") or []),
                "updated": len(data.get("updated") or []),
                "errors": len(data.get("errors") or []),
                "error": None,
            }
        else:
            error = (hook.stderr or hook.stdout or "hook failed").strip()
            enqueue_retry(state_path, uuid, str(md_path), error)
            ingested = {
                "status": "error",
                "created": 0,
                "updated": 0,
                "errors": 1,
                "error": error[:500],
            }

    scan = _run_autoscan(["--commit", uuid], scan_runner)
    _pass_through(scan)
    if scan.returncode != 0:
        return scan.returncode

    print(
        "JSON:"
        + json.dumps(
            {"committed": [uuid], "ingested": ingested}, ensure_ascii=False
        )
    )
    return 0


def main(
    argv=None,
    *,
    scan_runner=None,
    hook_runner=None,
    state_path=None,
    minutes_dir=None,
) -> int:
    parser = argparse.ArgumentParser(description="钉钉听记轮询 wrapper")
    parser.add_argument("--commit", default=None, help="标记某条听记已处理")
    parser.add_argument("--md", default=None, help="commit 对应的 md 路径（可省略）")
    parser.add_argument("--drain-retry", action="store_true", help="只 drain 重试队列")
    parser.add_argument("--days", type=int, default=None, help="透传给 autoscan")
    args = parser.parse_args(argv)

    scan_runner = scan_runner or _default_runner
    hook_runner = hook_runner or _hook_runner
    state = Path(state_path) if state_path else _default_state_path()
    minutes = Path(minutes_dir) if minutes_dir else _default_minutes_dir()

    if args.commit:
        return _commit(
            args.commit,
            args.md,
            scan_runner=scan_runner,
            hook_runner=hook_runner,
            state_path=state,
            minutes_dir=minutes,
        )
    if args.drain_retry:
        drain_retry(state, _hook_caller(hook_runner), minutes_dir=minutes)
        return 0

    scan_args = ["--days", str(args.days)] if args.days is not None else []
    result = _run_autoscan(scan_args, scan_runner)
    _pass_through(result)
    drain_retry(state, _hook_caller(hook_runner), minutes_dir=minutes)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())