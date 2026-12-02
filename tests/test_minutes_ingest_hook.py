"""守卫：minutes_ingest_hook.py 的 md 解析与发送契约。

Run: uv run --group dev pytest tests/test_minutes_ingest_hook.py -q
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from minutes_ingest_hook import (  # noqa: E402
    MinutesMarkdownError,
    build_material,
    main,
    parse_minutes_markdown,
    send_material,
)

SAMPLE_MD = """\
# 11-30 用户系统并发测试与论文评审

- **时间**：2026-11-30 17:35:18（北京时间）
- **时长**：164.9 分钟
- **逐句段数**：100
- **听记 taskUuid**：`u-123`
- **分享链接**：https://example.com/u-123

> 由钉钉 AI 听记自动同步生成。

---

## 一、AI 摘要（听记自带，未经人工校订）

摘要正文
第二行摘要

---

## 二、逐句原文

```text
[00:00:01] 发言人 1: 略
```

---

## 三、待人工补的

- [ ] 人名核对

## 四、自动整理（要点 / 待办 / 待核）

**要推进的**

1. 明确并发的具体实现代码
2. 陪标清单整理
"""


class TestParseMarkdown:
    def test_extracts_header_and_sections(self):
        material = parse_minutes_markdown(SAMPLE_MD, expected_uuid="u-123")

        assert material["uuid"] == "u-123"
        assert material["title"] == "11-30 用户系统并发测试与论文评审"
        assert material["start_time"] == "2026-11-30T17:35:18+08:00"
        assert material["share_url"] == "https://example.com/u-123"
        assert "摘要正文" in material["summary"]
        assert "第二行摘要" in material["summary"]
        assert "明确并发的具体实现代码" in material["digest"]
        assert "陪标清单整理" in material["digest"]

    def test_missing_section_four_yields_empty_digest(self):
        text = SAMPLE_MD.split("## 四、自动整理")[0]

        material = parse_minutes_markdown(text, expected_uuid="u-123")

        assert material["digest"] == ""
        assert "摘要正文" in material["summary"]

    def test_digest_keeps_internal_rules_and_headings(self):
        text = SAMPLE_MD.split("## 四、自动整理")[0] + (
            "## 四、自动整理（要点 / 待办 / 待核）\n\n"
            "**要点**\n\n1. 第一段\n\n---\n\n"
            "## 子标题\n\n要推进的：明确并发实现\n"
        )

        material = parse_minutes_markdown(text, expected_uuid="u-123")

        assert "第一段" in material["digest"]
        assert "子标题" in material["digest"]
        assert "要推进的：明确并发实现" in material["digest"]

    def test_uuid_mismatch_is_rejected(self):
        with pytest.raises(MinutesMarkdownError):
            parse_minutes_markdown(SAMPLE_MD, expected_uuid="other")

    def test_missing_required_header_is_rejected(self):
        text = SAMPLE_MD.replace(
            "- **听记 taskUuid**：`u-123`\n", ""
        )
        with pytest.raises(MinutesMarkdownError):
            parse_minutes_markdown(text, expected_uuid="u-123")


class TestBuildAndSend:
    def test_build_material_uses_default_owner(self):
        material = build_material(
            parse_minutes_markdown(SAMPLE_MD, expected_uuid="u-123"),
            default_owner="欧阳文宇",
        )

        assert material["default_owner"] == "欧阳文宇"
        assert material["provider"] == "qwennote"
        assert material["force"] is False

    def test_send_material_posts_to_ingest_endpoint(self):
        calls = []

        def fake_sender(url, payload):
            calls.append((url, payload))
            return {"status": "ok", "created": [{"id": "1", "title": "x"}], "updated": []}

        material = build_material(
            parse_minutes_markdown(SAMPLE_MD, expected_uuid="u-123")
        )
        result = send_material(
            material,
            url="http://aisecretary:8000",
            sender=fake_sender,
        )

        assert result["status"] == "ok"
        assert calls[0][0] == "http://aisecretary:8000/api/minutes/ingest"
        assert calls[0][1]["uuid"] == "u-123"


class TestMain:
    def test_dry_run_prints_material_without_sending(self, tmp_path, capsys):
        md = tmp_path / "meeting.md"
        md.write_text(SAMPLE_MD, encoding="utf-8")
        sent = []

        exit_code = main(
            ["--uuid", "u-123", "--md", str(md), "--dry-run"],
            sender=lambda url, payload: sent.append((url, payload)) or {},
        )

        assert exit_code == 0
        assert sent == []
        out = capsys.readouterr().out
        assert '"uuid": "u-123"' in out
        assert "自动整理" in out or "明确并发的具体实现代码" in out

    def test_missing_file_returns_config_error(self, tmp_path, capsys):
        exit_code = main(
            ["--uuid", "u-123", "--md", str(tmp_path / "nope.md")],
            sender=lambda url, payload: {},
        )

        assert exit_code == 2
        assert "不存在" in capsys.readouterr().err

    def test_in_progress_skip_returns_retry_exit_code(self, tmp_path, capsys):
        md = tmp_path / "meeting.md"
        md.write_text(SAMPLE_MD, encoding="utf-8")

        exit_code = main(
            ["--uuid", "u-123", "--md", str(md)],
            sender=lambda url, payload: {"status": "skipped", "reason": "in_progress"},
        )

        assert exit_code == 1

    def test_already_ok_skip_returns_success(self, tmp_path, capsys):
        md = tmp_path / "meeting.md"
        md.write_text(SAMPLE_MD, encoding="utf-8")

        exit_code = main(
            ["--uuid", "u-123", "--md", str(md)],
            sender=lambda url, payload: {"status": "skipped", "reason": "already_ok"},
        )

        assert exit_code == 0

    def test_disabled_skips_sending(self, tmp_path, capsys, monkeypatch):
        monkeypatch.setenv("MINUTES_INGEST_ENABLED", "0")
        md = tmp_path / "meeting.md"
        md.write_text(SAMPLE_MD, encoding="utf-8")
        sent = []

        exit_code = main(
            ["--uuid", "u-123", "--md", str(md)],
            sender=lambda url, payload: sent.append(url) or {},
        )

        assert exit_code == 3
        assert sent == []
        assert '"status": "disabled"' in capsys.readouterr().out

    def test_item_errors_return_retry_exit_code(self, tmp_path):
        md = tmp_path / "meeting.md"
        md.write_text(SAMPLE_MD, encoding="utf-8")

        exit_code = main(
            ["--uuid", "u-123", "--md", str(md)],
            sender=lambda url, payload: {
                "status": "error",
                "errors": ["bad item"],
                "created": [],
                "updated": [],
            },
        )

        assert exit_code == 1

    def test_invalid_timestamp_returns_input_error(self, tmp_path, capsys):
        md = tmp_path / "meeting.md"
        md.write_text(
            SAMPLE_MD.replace("2026-11-30 17:35:18", "2026-13-40 99:99:99"),
            encoding="utf-8",
        )

        exit_code = main(
            ["--uuid", "u-123", "--md", str(md)],
            sender=lambda url, payload: {},
        )

        assert exit_code == 2
        assert "解析失败" in capsys.readouterr().err

    def test_invalid_utf8_returns_input_error(self, tmp_path, capsys):
        md = tmp_path / "meeting.md"
        md.write_bytes(b"# \xff\xfe\n")

        exit_code = main(
            ["--uuid", "u-123", "--md", str(md)],
            sender=lambda url, payload: {},
        )

        assert exit_code == 2
        assert "解析失败" in capsys.readouterr().err