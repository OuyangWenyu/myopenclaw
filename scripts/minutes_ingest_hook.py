#!/usr/bin/env python3
"""把一份会议纪要 md 送入 aisecretary 抽取成事务（听记链路的 commit 后置钩子）。

输入是 qwennote_autoscan.py 生成的 md（含 AI 摘要与「## 四、自动整理」），
输出是 aisecretary `/api/minutes/ingest` 的 JSON 结果。

用法：
  python3 minutes_ingest_hook.py --uuid <uuid> --md <path> [--dry-run] [--force]

退出码：0 成功（含 disabled）/ 1 发送失败 / 2 输入或解析错误。
环境变量：MINUTES_INGEST_URL（默认 http://aisecretary:8000）、
MINUTES_DEFAULT_OWNER、MINUTES_INGEST_ENABLED（0/false/no 关闭）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))
DEFAULT_URL = "http://aisecretary:8000"
HTTP_TIMEOUT = 300

_TITLE_RE = re.compile(r"^#\s+(.+)$", re.MULTILINE)
_TIME_RE = re.compile(r"-\s*\*\*时间\*\*：(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
_UUID_RE = re.compile(r"-\s*\*\*听记 taskUuid\*\*：`([^`]+)`")
_SHARE_RE = re.compile(r"-\s*\*\*分享链接\*\*：(\S+)")


class MinutesMarkdownError(ValueError):
    pass


def _section(text: str, header: str, *, to_end: bool = False) -> str:
    """取 `## <header>` 到下一个 `## ` 或 `---` 之间的正文；to_end 取到文件末尾。"""
    marker = f"## {header}"
    start = text.find(marker)
    if start < 0:
        return ""
    start = text.find("\n", start)
    if start < 0:
        return ""
    rest = text[start + 1 :]
    if to_end:
        return rest.strip()
    end = len(rest)
    for pattern in ("\n## ", "\n---"):
        idx = rest.find(pattern)
        if idx >= 0:
            end = min(end, idx)
    return rest[:end].strip()


def parse_minutes_markdown(text: str, *, expected_uuid: str) -> dict:
    title_match = _TITLE_RE.search(text)
    time_match = _TIME_RE.search(text)
    uuid_match = _UUID_RE.search(text)
    if not title_match:
        raise MinutesMarkdownError("缺少标题行（# ...）")
    if not time_match:
        raise MinutesMarkdownError("缺少「- **时间**：...」字段")
    if not uuid_match:
        raise MinutesMarkdownError("缺少「- **听记 taskUuid**」字段")

    uuid = uuid_match.group(1).strip()
    if uuid != expected_uuid:
        raise MinutesMarkdownError(
            f"md 内 uuid（{uuid}）与 --uuid（{expected_uuid}）不一致"
        )

    start = datetime.strptime(time_match.group(1), "%Y-%m-%d %H:%M:%S").replace(
        tzinfo=CST
    )
    share_match = _SHARE_RE.search(text)
    return {
        "uuid": uuid,
        "title": title_match.group(1).strip(),
        "start_time": start.isoformat(),
        "share_url": share_match.group(1).strip() if share_match else "",
        "summary": _section(text, "一、AI 摘要"),
        "digest": _section(text, "四、自动整理", to_end=True),
    }


def build_material(
    parsed: dict, *, default_owner: str | None = None, force: bool = False
) -> dict:
    return {
        "uuid": parsed["uuid"],
        "provider": "qwennote",
        "title": parsed["title"],
        "start_time": parsed["start_time"],
        "share_url": parsed.get("share_url") or None,
        "summary": parsed.get("summary", ""),
        "digest": parsed.get("digest", ""),
        "todos": [],
        "participants": [],
        "default_owner": default_owner or None,
        "force": force,
    }


def _http_send(url: str, payload: dict) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:
        return json.loads(response.read().decode("utf-8"))


def send_material(material: dict, *, url: str | None = None, sender=None) -> dict:
    base = (url or os.environ.get("MINUTES_INGEST_URL") or DEFAULT_URL).rstrip("/")
    return (sender or _http_send)(f"{base}/api/minutes/ingest", material)


def _ingest_enabled() -> bool:
    value = (os.environ.get("MINUTES_INGEST_ENABLED") or "1").strip().lower()
    return value not in {"0", "false", "no", "off"}


def main(argv=None, sender=None) -> int:
    parser = argparse.ArgumentParser(description="会议纪要 md → aisecretary 事务")
    parser.add_argument("--uuid", required=True)
    parser.add_argument("--md", required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--url", default=None)
    args = parser.parse_args(argv)

    path = os.path.expanduser(args.md)
    if not os.path.isfile(path):
        print(f"md 文件不存在: {path}", file=sys.stderr)
        return 2
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        parsed = parse_minutes_markdown(text, expected_uuid=args.uuid)
    except (OSError, UnicodeDecodeError, ValueError, MinutesMarkdownError) as exc:
        print(f"解析失败: {exc}", file=sys.stderr)
        return 2

    material = build_material(
        parsed,
        default_owner=(os.environ.get("MINUTES_DEFAULT_OWNER") or "").strip() or None,
        force=args.force,
    )
    if args.dry_run:
        print(json.dumps(material, ensure_ascii=False, indent=2))
        return 0
    if not _ingest_enabled():
        print(json.dumps({"status": "disabled"}, ensure_ascii=False))
        return 3

    try:
        result = send_material(material, url=args.url, sender=sender)
    except Exception as exc:  # noqa: BLE001 - 明确告警，由 wrapper 入重试队列
        print(f"发送失败: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    if isinstance(result, dict):
        if result.get("status") == "skipped" and result.get("reason") == "in_progress":
            return 1  # 另一轮正在处理：保留重试队列，等 claim 过期后重试
        if result.get("errors"):
            return 1  # 逐条失败：入重试队列（aisecretary 侧按来源去重，重跑不会重复）
    return 0


if __name__ == "__main__":
    raise SystemExit(main())