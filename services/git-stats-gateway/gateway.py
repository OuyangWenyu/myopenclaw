#!/usr/bin/env python3
"""myopenclaw MCP gateway for git-contribution-stats (stage 2 / A).

External clients (WorkBuddy, own agents, pooled assistants) keep using their
existing URL and their own per-user MCP key:

    https://jupyterhub.waterism.com:8767/mcp  (or http://10.48.0.81:8767/mcp)
    Authorization: Bearer <per-user key>

The gateway resolves ``key -> label`` from the published auth_keys.json,
computes that label's scope from the myopenclaw-owned policy file, then calls
git-stats on its loopback-only port with a single service token plus the
effective scope.  Client-supplied ``X-MyOpenClaw-*`` headers are always
stripped; the gateway computes them itself.

Upstream contract (git-stats gateway mode):
  Authorization: Bearer <service token>
  X-MyOpenClaw-Scope: base64url(JSON, unpadded) {"v":1,"include_public":true,
                                                   "private_grants":["*"]}
  X-MyOpenClaw-Label: <label>   (audit only)
"""

from __future__ import annotations

import argparse
import base64
import json
import logging
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

import httpx
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

logger = logging.getLogger("git_stats_gateway")

SCOPE_HEADER = "x-myopenclaw-scope"
LABEL_HEADER = "x-myopenclaw-label"

# RFC 7230 hop-by-hop headers and headers we let httpx recompute.
_SKIP_REQUEST_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "content-length",
        "accept-encoding",
        "authorization",
    }
)
_SKIP_RESPONSE_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "content-length",
        "content-encoding",
    }
)


@dataclass(frozen=True)
class Settings:
    auth_keys_file: Path
    policy_file: Path
    service_token_file: Path
    upstream: str = "http://127.0.0.1:18767"
    # Test-only: forward the caller's user Authorization to a stage-1 upstream
    # (no service token / scope).  NEVER enable this in production.
    legacy_passthrough: bool = False


def load_settings(environ: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if environ is None else environ
    return Settings(
        auth_keys_file=Path(
            env.get("GATEWAY_AUTH_KEYS_FILE", "/run/secrets/auth_keys.json")
        ),
        policy_file=Path(
            env.get("GATEWAY_POLICY_FILE", "/etc/git-stats-gateway/repo_acl.json")
        ),
        service_token_file=Path(
            env.get(
                "GATEWAY_SERVICE_TOKEN_FILE",
                "/run/secrets/git_stats_service_token",
            )
        ),
        upstream=env.get("GATEWAY_UPSTREAM", "http://127.0.0.1:18767").rstrip("/"),
        legacy_passthrough=env.get("GATEWAY_TEST_ONLY_LEGACY_AUTH", "") == "1",
    )


def read_key_user_map(path: str | Path) -> dict[str, str]:
    """Read the published key -> label map (same file as git-stats used)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not data:
        raise ValueError("auth key map must be a non-empty object")
    out: dict[str, str] = {}
    for key, label in data.items():
        if not isinstance(key, str) or not key:
            raise ValueError("invalid auth key")
        if not isinstance(label, str) or not label.strip():
            raise ValueError("invalid auth label")
        out[key] = label
    return out


def read_private_grants(path: str | Path) -> dict[str, tuple[str, ...]]:
    """Read the myopenclaw-owned policy file (same shape as stage-1 ACL)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("unsupported policy document")
    grants = data.get("private_grants")
    if not isinstance(grants, dict):
        raise ValueError("private_grants must be an object")
    out: dict[str, tuple[str, ...]] = {}
    for label, patterns in grants.items():
        if not isinstance(label, str) or not label.strip():
            raise ValueError("invalid policy label")
        if not isinstance(patterns, list) or any(
            not isinstance(p, str) for p in patterns
        ):
            raise ValueError("invalid policy pattern list")
        out[label] = tuple(p.strip() for p in patterns if p.strip())
    return out


def scope_for_label(grants: Mapping[str, Sequence[str]], label: str) -> dict[str, Any]:
    """The effective scope sent to git-stats for this label (public + grants)."""
    return {
        "v": 1,
        "include_public": True,
        "private_grants": list(grants.get(label, ())),
    }


def encode_scope(scope: Mapping[str, Any]) -> str:
    raw = json.dumps(scope, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def decode_scope(value: str) -> dict[str, Any]:
    """Inverse of encode_scope (used by tests / diagnostics)."""
    padded = value + "=" * (-len(value) % 4)
    return json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))


def extract_bearer(authorization_values: Sequence[str]) -> str | None:
    if len(authorization_values) != 1:
        return None
    value = authorization_values[0]
    if not value.startswith("Bearer "):
        return None
    token = value[len("Bearer ") :]
    return token or None


def build_upstream_headers(
    incoming: Sequence[tuple[str, str]],
    *,
    label: str,
    scope: Mapping[str, Any],
    service_token: str,
    legacy_passthrough: bool = False,
) -> list[tuple[str, str]]:
    """Strip client credentials/scope headers, add gateway credentials + scope."""
    out: list[tuple[str, str]] = []
    for key, value in incoming:
        low = key.lower()
        if low in _SKIP_REQUEST_HEADERS or low.startswith("x-myopenclaw-"):
            continue
        out.append((key, value))
    if legacy_passthrough:
        # test-only: forward the caller's user key to a stage-1 upstream
        for key, value in incoming:
            if key.lower() == "authorization":
                out.append(("authorization", value))
                break
        return out
    out.append(("authorization", f"Bearer {service_token}"))
    out.append((SCOPE_HEADER, encode_scope(scope)))
    out.append((LABEL_HEADER, label))
    return out


def _load_service_token(settings: Settings) -> str:
    token = settings.service_token_file.read_text(encoding="utf-8").strip()
    if not token or any(ch.isspace() for ch in token):
        raise ValueError("service token file must contain one non-empty token")
    return token


def create_app(
    settings: Settings | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Starlette:
    settings = settings or load_settings()
    state: dict[str, Any] = {}

    @asynccontextmanager
    async def lifespan(app: Starlette):
        timeout = httpx.Timeout(connect=10.0, read=None, write=120.0, pool=10.0)
        kwargs: dict[str, Any] = {"timeout": timeout, "follow_redirects": False}
        if transport is not None:
            kwargs["transport"] = transport
        async with httpx.AsyncClient(**kwargs) as client:
            state["client"] = client
            yield

    async def health(_: Request):
        return JSONResponse({"status": "ok"})

    async def proxy(request: Request):
        auth_values = request.headers.getlist("authorization")
        supplied = extract_bearer(auth_values)
        if supplied is None:
            return JSONResponse(
                {"error": "unauthorized"},
                status_code=401,
                headers={"Cache-Control": "no-store", "WWW-Authenticate": "Bearer"},
            )

        try:
            key_user_map = read_key_user_map(settings.auth_keys_file)
        except Exception:  # noqa: BLE001 - auth file unreadable -> unavailable
            logger.exception("auth key map unavailable: %s", settings.auth_keys_file)
            return JSONResponse(
                {"error": "authentication_unavailable"},
                status_code=503,
                headers={"Cache-Control": "no-store"},
            )

        label = key_user_map.get(supplied)
        if label is None:
            return JSONResponse(
                {"error": "unauthorized"},
                status_code=401,
                headers={"Cache-Control": "no-store", "WWW-Authenticate": "Bearer"},
            )

        try:
            grants = read_private_grants(settings.policy_file)
        except Exception:  # noqa: BLE001 - fail closed to public-only, like stage 1
            logger.warning(
                "policy unavailable (%s); private grants disabled (public only)",
                settings.policy_file,
            )
            grants = {}
        scope = scope_for_label(grants, label)

        if settings.legacy_passthrough:
            logger.warning("LEGACY PASSTHROUGH AUTH IS ON (test only)")
            service_token = ""
        else:
            try:
                service_token = _load_service_token(settings)
            except Exception:  # noqa: BLE001
                logger.exception("service token unavailable: %s", settings.service_token_file)
                return JSONResponse(
                    {"error": "gateway_configuration_unavailable"},
                    status_code=503,
                )

        headers = build_upstream_headers(
            request.headers.items(),
            label=label,
            scope=scope,
            service_token=service_token,
            legacy_passthrough=settings.legacy_passthrough,
        )

        url = settings.upstream + request.url.path
        if request.url.query:
            url += "?" + request.url.query

        body = await request.body()
        client: httpx.AsyncClient = state["client"]
        try:
            upstream_request = client.build_request(
                request.method, url, headers=headers, content=body
            )
            upstream_response = await client.send(upstream_request, stream=True)
        except httpx.HTTPError:
            logger.exception("upstream request failed: %s", url)
            return JSONResponse(
                {"error": "gateway_upstream_unavailable"}, status_code=502
            )

        logger.info(
            "mcp label=%s %s %s scope_private=%d",
            label,
            request.method,
            request.url.path,
            len(scope["private_grants"]),
        )
        response_headers = {
            key: value
            for key, value in upstream_response.headers.multi_items()
            if key.lower() not in _SKIP_RESPONSE_HEADERS
        }
        return StreamingResponse(
            upstream_response.aiter_bytes(),
            status_code=upstream_response.status_code,
            headers=response_headers,
            background=BackgroundTask(upstream_response.aclose),
        )

    app = Starlette(
        routes=[
            Route("/health", health, methods=["GET"]),
            Route(
                "/{path:path}",
                proxy,
                methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
            ),
        ],
        lifespan=lifespan,
    )
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--host", default=os.environ.get("GATEWAY_BIND_HOST", "0.0.0.0")
    )
    parser.add_argument(
        "--port", type=int, default=int(os.environ.get("GATEWAY_BIND_PORT", "8767"))
    )
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    import uvicorn

    uvicorn.run(create_app(), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
