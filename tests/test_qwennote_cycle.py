"""守卫：qwennote_cycle.py 的扫描透传、commit 衔接与重试队列。

Run: uv run --group dev pytest tests/test_qwennote_cycle.py -q
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from qwennote_cycle import (  # noqa: E402
    MAX_ATTEMPTS,
    RunResult,
    drain_retry,
    enqueue_retry,
    find_md_for_uuid,
    load_queue,
    main,
)


class TestRetryQueue:
    def test_enqueue_and_drain_success(self, tmp_path):
        state = tmp_path / "retry.json"
        md = tmp_path / "u-1.md"
        md.write_text("# x\n", encoding="utf-8")
        enqueue_retry(state, "u-1", str(md), "boom")
        assert "u-1" in load_queue(state)

        calls = []

        def hook(uuid, path):
            calls.append((uuid, path))
            return 0, '{"status":"ok"}', ""

        drain_retry(state, hook)

        assert calls == [("u-1", str(md))]
        assert load_queue(state) == {}

    def test_drain_failure_keeps_entry_and_increments_attempts(self, tmp_path):
        state = tmp_path / "retry.json"
        md = tmp_path / "u-1.md"
        md.write_text("# x\n", encoding="utf-8")
        enqueue_retry(state, "u-1", str(md), "boom")

        drain_retry(state, lambda uuid, path: (1, "", "still down"))

        queue = load_queue(state)
        assert "u-1" in queue
        assert queue["u-1"]["attempts"] == 2
        assert "still down" in queue["u-1"]["last_error"]

    def test_drain_drops_entry_after_max_attempts(self, tmp_path):
        state = tmp_path / "retry.json"
        state.write_text(
            json.dumps(
                {"u-1": {"md": "/minutes/u-1.md", "attempts": MAX_ATTEMPTS}}
            ),
            encoding="utf-8",
        )
        called = []

        drain_retry(state, lambda uuid, md: called.append(uuid) or (1, "", "down"))

        assert called == []
        assert load_queue(state) == {}

    def test_drain_resolves_missing_md_by_uuid(self, tmp_path):
        state = tmp_path / "retry.json"
        enqueue_retry(state, "u-1", "", "md not found")
        minutes = tmp_path / "会议纪要"
        minutes.mkdir()
        md = minutes / "meeting.md"
        md.write_text("# 会议\n\n- **听记 taskUuid**：`u-1`\n", encoding="utf-8")
        calls = []

        drain_retry(
            state,
            lambda uuid, path: calls.append(path) or (0, '{"status":"ok"}', ""),
            minutes_dir=minutes,
        )

        assert calls == [str(md)]
        assert load_queue(state) == {}

    def test_drain_drops_unresolvable_md_after_three_attempts(self, tmp_path):
        state = tmp_path / "retry.json"
        state.write_text(
            json.dumps({"u-1": {"md": "", "attempts": 2}}), encoding="utf-8"
        )
        called = []

        drain_retry(
            state,
            lambda uuid, md: called.append(uuid) or (0, "", ""),
            minutes_dir=tmp_path,
        )

        assert called == []
        assert load_queue(state) == {}

    def test_drain_drops_input_error_after_three_attempts(self, tmp_path):
        state = tmp_path / "retry.json"
        md = tmp_path / "u-1.md"
        md.write_text("# x\n", encoding="utf-8")
        state.write_text(
            json.dumps({"u-1": {"md": str(md), "attempts": 2}}),
            encoding="utf-8",
        )

        drain_retry(state, lambda uuid, path: (2, "", "parse failed"))

        assert load_queue(state) == {}

    def test_drain_keeps_entry_when_disabled(self, tmp_path):
        state = tmp_path / "retry.json"
        md = tmp_path / "u-1.md"
        md.write_text("# x\n", encoding="utf-8")
        enqueue_retry(state, "u-1", str(md), "boom")

        drain_retry(state, lambda uuid, path: (3, '{"status":"disabled"}', ""))

        queue = load_queue(state)
        assert "u-1" in queue
        assert queue["u-1"]["attempts"] == 1

    def test_drain_processes_later_entries_when_first_fails(self, tmp_path):
        state = tmp_path / "retry.json"
        queue = {}
        for i in range(1, 7):
            md = tmp_path / f"u-{i}.md"
            md.write_text("# x\n", encoding="utf-8")
            queue[f"u-{i}"] = {
                "md": str(md),
                "attempts": 5 if i < 6 else 0,
            }
        state.write_text(json.dumps(queue), encoding="utf-8")
        called = []

        drain_retry(
            state,
            lambda uuid, path: called.append(uuid) or (0, '{"status":"ok"}', ""),
            max_items=1,
        )

        assert called == ["u-6"]


class TestFindMd:
    def test_finds_md_containing_uuid(self, tmp_path):
        minutes = tmp_path / "会议纪要"
        minutes.mkdir()
        target = minutes / "2026-11-30_1735_会议.md"
        target.write_text(
            "# 会议\n\n- **听记 taskUuid**：`u-123`\n", encoding="utf-8"
        )
        (minutes / "other.md").write_text("# 其他\n", encoding="utf-8")

        assert find_md_for_uuid(minutes, "u-123") == target

    def test_returns_none_when_missing(self, tmp_path):
        assert find_md_for_uuid(tmp_path, "u-404") is None

    def test_ignores_prose_mentions_without_header_marker(self, tmp_path):
        minutes = tmp_path / "会议纪要"
        minutes.mkdir()
        (minutes / "noise.md").write_text(
            "# 别场会议\n\n引用 `u-123` 但不是本场\n", encoding="utf-8"
        )

        assert find_md_for_uuid(minutes, "u-123") is None


class TestMain:
    def test_commit_merges_ingest_result(self, tmp_path, capsys):
        state = tmp_path / "retry.json"

        def scan_runner(argv):
            assert "--commit" in argv
            return RunResult(0, 'JSON:{"committed":["u-1"]}\n', "")

        def hook_runner(argv):
            assert "u-1" in argv
            return RunResult(
                0,
                '{"status":"ok","created":[{"id":"t1","title":"x"}],"updated":[]}',
                "",
            )

        code = main(
            ["--commit", "u-1", "--md", "/minutes/u-1.md"],
            scan_runner=scan_runner,
            hook_runner=hook_runner,
            state_path=state,
        )

        assert code == 0
        out = capsys.readouterr().out
        assert '"ingested"' in out
        assert '"created": 1' in out
        assert load_queue(state) == {}

    def test_commit_hook_failure_enqueues_retry_but_still_commits(self, tmp_path, capsys):
        state = tmp_path / "retry.json"

        code = main(
            ["--commit", "u-1", "--md", "/minutes/u-1.md"],
            scan_runner=lambda argv: RunResult(0, 'JSON:{"committed":["u-1"]}\n', ""),
            hook_runner=lambda argv: RunResult(1, "", "connection refused"),
            state_path=state,
        )

        assert code == 0
        out = capsys.readouterr().out
        assert '"status": "error"' in out or '"status":"error"' in out
        queue = load_queue(state)
        assert queue["u-1"]["md"] == "/minutes/u-1.md"
        assert "connection refused" in queue["u-1"]["last_error"]

    def test_scan_passes_through_stdout_and_drains_retry(self, tmp_path, capsys):
        state = tmp_path / "retry.json"
        md = tmp_path / "u-1.md"
        md.write_text("# x\n", encoding="utf-8")
        enqueue_retry(state, "u-1", str(md), "boom")
        hook_calls = []

        def hook_runner(argv):
            hook_calls.append(argv)
            return RunResult(0, '{"status":"ok"}', "")

        code = main(
            [],
            scan_runner=lambda argv: RunResult(
                0, 'scanned=0 new=0\nJSON:{"new":[],"pending":[],"reconciled":[]}\n', ""
            ),
            hook_runner=hook_runner,
            state_path=state,
        )

        assert code == 0
        out = capsys.readouterr().out
        assert out.startswith('scanned=0 new=0')
        assert '"new":[]' in out
        assert hook_calls
        assert "u-1" in hook_calls[0]
        assert str(md) in hook_calls[0]
        assert load_queue(state) == {}

    def test_scan_propagates_child_exit_code(self, tmp_path):
        code = main(
            [],
            scan_runner=lambda argv: RunResult(3, "", "boom"),
            hook_runner=lambda argv: RunResult(0, "", ""),
            state_path=tmp_path / "retry.json",
        )

        assert code == 3

    def test_commit_without_md_finds_md_by_uuid(self, tmp_path, capsys):
        minutes = tmp_path / "会议纪要"
        minutes.mkdir()
        md = minutes / "meeting.md"
        md.write_text("# 会议\n\n- **听记 taskUuid**：`u-9`\n", encoding="utf-8")
        hooked = []

        code = main(
            ["--commit", "u-9"],
            scan_runner=lambda argv: RunResult(0, 'JSON:{"committed":["u-9"]}\n', ""),
            hook_runner=lambda argv: hooked.append(argv) or RunResult(0, '{"status":"ok"}', ""),
            state_path=tmp_path / "retry.json",
            minutes_dir=minutes,
        )

        assert code == 0
        assert hooked and str(md) in hooked[0]

    def test_commit_reports_md_missing_as_error_count(self, tmp_path, capsys):
        state = tmp_path / "retry.json"

        code = main(
            ["--commit", "u-9"],
            scan_runner=lambda argv: RunResult(0, 'JSON:{"committed":["u-9"]}\n', ""),
            hook_runner=lambda argv: RunResult(0, '{"status":"ok"}', ""),
            state_path=state,
            minutes_dir=tmp_path / "empty",
        )

        assert code == 0
        out = capsys.readouterr().out
        assert '"errors": 1' in out
        assert "u-9" in load_queue(state)

    def test_commit_reports_hook_failure_as_error_count(self, tmp_path, capsys):
        state = tmp_path / "retry.json"
        md = tmp_path / "u-1.md"
        md.write_text("# x\n", encoding="utf-8")

        code = main(
            ["--commit", "u-1", "--md", str(md)],
            scan_runner=lambda argv: RunResult(0, 'JSON:{"committed":["u-1"]}\n', ""),
            hook_runner=lambda argv: RunResult(1, "", "down"),
            state_path=state,
        )

        assert code == 0
        out = capsys.readouterr().out
        assert '"errors": 1' in out

    def test_commit_runs_hook_before_autoscan_commit(self, tmp_path):
        state = tmp_path / "retry.json"
        md = tmp_path / "u-1.md"
        md.write_text("# x\n", encoding="utf-8")
        events = []

        def scan_runner(argv):
            events.append("scan")
            return RunResult(0, 'JSON:{"committed":["u-1"]}\n', "")

        def hook_runner(argv):
            events.append("hook")
            return RunResult(0, '{"status":"ok","created":[],"updated":[]}', "")

        main(
            ["--commit", "u-1", "--md", str(md)],
            scan_runner=scan_runner,
            hook_runner=hook_runner,
            state_path=state,
        )

        assert events == ["hook", "scan"]