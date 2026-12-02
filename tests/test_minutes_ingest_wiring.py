"""守卫：听记 → 事务库链路的接线（compose / start.sh / live cron）。

Run: uv run --group dev pytest tests/test_minutes_ingest_wiring.py -q
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
COMPOSE = REPO_ROOT / "docker-compose.yml"
ENV_EXAMPLE = REPO_ROOT / ".env.example"
START_SH = REPO_ROOT / "scripts" / "start.sh"

JOB_ID = "9fc439218c5b"
JOB_SCRIPT = "qwennote_cycle.py"
PROMPT_MARKER = "已入事务库"


def test_aisecretary_service_gets_minutes_env():
    services = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]
    env = services["aisecretary"].get("environment") or []
    joined = "\n".join(env)
    assert "MINUTES_LLM_API_KEY=${DEEPSEEK_API_KEY:-}" in joined
    assert "MINUTES_LLM_MODEL=${MINUTES_LLM_MODEL:-deepseek-flash}" in joined
    assert "MINUTES_DEFAULT_OWNER=${MINUTES_DEFAULT_OWNER:-}" in joined


def test_default_hermes_forwards_minutes_hook_env():
    services = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]
    joined = "\n".join(services["hermes"].get("environment") or [])
    assert "MINUTES_INGEST_ENABLED=${MINUTES_INGEST_ENABLED:-1}" in joined
    assert "MINUTES_INGEST_URL=${MINUTES_INGEST_URL:-http://aisecretary:8000}" in joined
    assert "MINUTES_DEFAULT_OWNER=${MINUTES_DEFAULT_OWNER:-}" in joined


def test_aisecretary_port_is_loopback_only():
    services = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]
    ports = services["aisecretary"].get("ports") or []
    assert ports
    assert all(str(port).startswith("127.0.0.1:") for port in ports)


def test_env_example_documents_minutes_keys():
    text = ENV_EXAMPLE.read_text(encoding="utf-8")
    for key in (
        "MINUTES_INGEST_ENABLED=",
        "MINUTES_INGEST_URL=",
        "MINUTES_DEFAULT_OWNER=",
        "MINUTES_LLM_MODEL=",
    ):
        assert key in text, key


def test_start_sh_installs_cycle_and_hook():
    text = START_SH.read_text(encoding="utf-8")
    assert re.search(r"(?m)^\s*install -m 644 .*qwennote_cycle\.py", text)
    assert re.search(r"(?m)^\s*install -m 644 .*minutes_ingest_hook\.py", text)
    assert ".hermes/scripts" in text


def test_live_cron_job_uses_cycle_wrapper():
    jobs_path = Path(os.path.expanduser("~/.hermes/cron/jobs.json"))
    if not jobs_path.exists():
        pytest.skip("live Hermes cron jobs.json not present")
    data = json.loads(jobs_path.read_text(encoding="utf-8"))
    job = next((j for j in data.get("jobs", []) if j.get("id") == JOB_ID), None)
    if job is None:
        pytest.skip("minutes autoscan job not present on this machine")
    assert job.get("script") == JOB_SCRIPT, job.get("script")
    prompt = job.get("prompt") or ""
    assert "--commit" in prompt and "--md" in prompt
    assert PROMPT_MARKER in prompt