"""Tests for the myopenclaw MCP gateway (stage 2)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
GATEWAY_DIR = ROOT / "services" / "git-stats-gateway"
if str(GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(GATEWAY_DIR))

import gateway  # noqa: E402


def _settings(tmp_path, *, legacy=False, policy=("alice", ["*"])):
    auth = tmp_path / "auth_keys.json"
    auth.write_text(
        json.dumps({"key-alice": "alice", "key-bob": "bob"}), encoding="utf-8"
    )
    policy_path = tmp_path / "policy.json"
    label, patterns = policy
    policy_path.write_text(
        json.dumps(
            {"version": 1, "private_grants": {label: patterns}}
        ),
        encoding="utf-8",
    )
    token = tmp_path / "service_token"
    token.write_text("service-token-xyz\n", encoding="utf-8")
    return gateway.Settings(
        auth_keys_file=auth,
        policy_file=policy_path,
        service_token_file=token,
        upstream="http://upstream.test",
        legacy_passthrough=legacy,
    )


def test_scope_for_label_and_encoding():
    grants = {"alice": ("*",), "bob": ("gitcode/dlut-water/zhixun-*",)}
    scope = gateway.scope_for_label(grants, "alice")
    assert scope == {"v": 1, "include_public": True, "private_grants": ["*"]}
    assert gateway.decode_scope(gateway.encode_scope(scope)) == scope
    # unknown label -> public only (empty grants)
    assert gateway.scope_for_label(grants, "nobody")["private_grants"] == []
    # the encoding is header-safe and unpadded
    enc = gateway.encode_scope(scope)
    assert "=" not in enc and "\n" not in enc and enc.isascii()


def test_extract_bearer():
    assert gateway.extract_bearer(["Bearer abc"]) == "abc"
    assert gateway.extract_bearer(["Basic abc"]) is None
    assert gateway.extract_bearer([]) is None
    assert gateway.extract_bearer(["Bearer ", "Bearer abc"]) is None
    assert gateway.extract_bearer(["Bearer "]) is None


def test_upstream_headers_replace_auth_and_scope():
    incoming = [
        ("host", "jupyterhub.waterism.com:8767"),
        ("authorization", "Bearer key-alice"),
        ("x-myopenclaw-scope", "forged"),
        ("x-myopenclaw-label", "forged"),
        ("accept", "application/json, text/event-stream"),
        ("content-type", "application/json"),
        ("content-length", "2"),
        ("connection", "keep-alive"),
    ]
    scope = {"v": 1, "include_public": True, "private_grants": ["*"]}
    out = gateway.build_upstream_headers(
        incoming, label="alice", scope=scope, service_token="svc"
    )
    d = {k.lower(): v for k, v in out}
    assert d["authorization"] == "Bearer svc"
    assert gateway.decode_scope(d["x-myopenclaw-scope"]) == scope
    assert d["x-myopenclaw-label"] == "alice"
    assert d["host"] == "jupyterhub.waterism.com:8767"
    assert "content-length" not in d and "connection" not in d
    assert sum(1 for k, _ in out if k.lower() == "x-myopenclaw-scope") == 1


def _mock_transport(captured):
    def handler(request: httpx.Request) -> httpx.Response:
        captured["request"] = request
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": 1, "result": {"ok": True}},
            headers={"mcp-session-id": "sid-123"},
        )

    return httpx.MockTransport(handler)


def test_proxy_uses_service_token_scope_and_returns_upstream_object(tmp_path):
    from starlette.testclient import TestClient

    settings = _settings(tmp_path)
    captured = {}
    app = gateway.create_app(settings, transport=_mock_transport(captured))
    with TestClient(app) as client:
        r = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
            headers={
                "Authorization": "Bearer key-alice",
                "X-MyOpenClaw-Scope": "forged",
                "X-MyOpenClaw-Label": "forged",
            },
        )
    assert r.status_code == 200
    assert r.json()["result"] == {"ok": True}
    assert r.headers.get("mcp-session-id") == "sid-123"

    up = captured["request"]
    assert up.url == "http://upstream.test/mcp"
    assert up.headers["authorization"] == "Bearer service-token-xyz"
    assert gateway.decode_scope(up.headers["x-myopenclaw-scope"]) == {
        "v": 1,
        "include_public": True,
        "private_grants": ["*"],
    }
    assert up.headers["x-myopenclaw-label"] == "alice"


def test_unauthorized_and_unknown_key(tmp_path):
    from starlette.testclient import TestClient

    settings = _settings(tmp_path)
    app = gateway.create_app(settings, transport=_mock_transport({}))
    with TestClient(app) as client:
        assert client.post("/mcp", json={}).status_code == 401
        assert (
            client.post(
                "/mcp", json={}, headers={"Authorization": "Bearer nope"}
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/mcp", json={}, headers={"Authorization": "Bearer key-bob"}
            ).status_code
            == 200
        )  # bob is a valid key, just public-only


def test_policy_missing_fails_closed_to_public_only(tmp_path):
    from starlette.testclient import TestClient

    settings = _settings(tmp_path)
    settings = gateway.Settings(
        auth_keys_file=settings.auth_keys_file,
        policy_file=tmp_path / "missing-policy.json",
        service_token_file=settings.service_token_file,
        upstream=settings.upstream,
    )
    captured = {}
    app = gateway.create_app(settings, transport=_mock_transport(captured))
    with TestClient(app) as client:
        r = client.post(
            "/mcp", json={}, headers={"Authorization": "Bearer key-alice"}
        )
    assert r.status_code == 200
    assert gateway.decode_scope(captured["request"].headers["x-myopenclaw-scope"]) == {
        "v": 1,
        "include_public": True,
        "private_grants": [],
    }


def test_health(tmp_path):
    from starlette.testclient import TestClient

    app = gateway.create_app(_settings(tmp_path), transport=_mock_transport({}))
    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok"}
