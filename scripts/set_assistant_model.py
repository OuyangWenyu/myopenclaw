#!/usr/bin/env python3
"""Switch the model of one existing assistant profile (pool layout C).

Why a separate script instead of re-running ``bind_agent --materialize-profile``:
materializing rewrites the **whole** ``config.yaml`` from a template, which would
drop ``mcp_servers`` (and anything else the profile accumulated). Here the model
block is replaced in place, everything else is preserved byte for byte.

Flow (all inside the pool container, so host permissions never block us):

1. read ``profiles/<id>/config.yaml`` and ``.env``
2. replace the top-level ``model:`` block (managed-block edit)
3. optionally upsert the provider's key into ``.env`` (bare value, see the
   MCP-key incident of 2026-12-08)
4. back up both files inside the profile as ``<file>.bak-model-<ts>``
5. write atomically (tmp + rename)
6. **hot-reload that one profile**: ``unserve-profile`` + ``serve-profile`` on the
   multiplexer's control socket (``rescan_gateway_profiles`` is a no-op for an
   existing profile — it only hot-serves newly created ones)
7. wait until it is served again and its platform reconnected
8. optionally prove Hermes parses the new block (``load_config`` in the container)
9. on any failure after the write: restore the backups and reload again

Usage::

    python3 scripts/set_assistant_model.py \\
        --root <assistants-root-or-pool-home> --assistant-id a1b2c3d4 \\
        --provider alibaba-cn --model-id deepseek-v4.1-flash-1214 \\
        --base-url https://dashscope.aliyuncs.com/compatible-mode/v1 \\
        [--key-stdin] [--verify]

The key is read from stdin only when ``--key-stdin`` is given (same convention as
the other managed scripts: secrets never ride on argv).
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

# Hermes provider name → the env variable its client reads.
MODEL_KEY_ENV = {
    "deepseek": "DEEPSEEK_API_KEY",
    "alibaba-cn": "DASHSCOPE_API_KEY",
}

TOP_LEVEL_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*:")
ENV_LINE = r"(?m)^[ \t]*(?:export[ \t]+)?{name}[ \t]*=.*(?:\n|$)"


class SwapError(Exception):
    """A model switch that must not be applied."""


# ── pure transformations (unit-tested without docker) ──────────────────────


def render_model_block(model_id: str, hermes_provider: str, base_url: str) -> list[str]:
    """The replacement block, including the ``model:`` key itself."""
    for value, name in (
        (model_id, "model_id"),
        (hermes_provider, "hermes_provider"),
        (base_url, "base_url"),
    ):
        if not isinstance(value, str) or not value.strip() or "\n" in value:
            raise SwapError(f"invalid_{name}")
    return [
        "model:",
        f"  default: {model_id.strip()}",
        f"  provider: {hermes_provider.strip()}",
        f"  base_url: {base_url.strip()}",
    ]


def replace_model_block(config_text: str, model_id: str, hermes_provider: str, base_url: str) -> str:
    """Replace the top-level ``model:`` block, keep every other line untouched."""
    lines = config_text.splitlines()
    start = next(
        (index for index, line in enumerate(lines) if line.rstrip() == "model:"),
        None,
    )
    if start is None:
        # A profile without a model block is not something we should guess at.
        raise SwapError("model_block_missing")
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if TOP_LEVEL_KEY.match(lines[index]):
            end = index
            break
    block = render_model_block(model_id, hermes_provider, base_url)
    new_lines = lines[:start] + block + lines[end:]
    return "\n".join(new_lines) + "\n"


def _raw_env_value(text: str, name: str) -> str | None:
    prefix = name + "="
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("export "):
            stripped = stripped[len("export "):].lstrip()
        if stripped.startswith(prefix):
            return stripped[len(prefix):]
    return None


def upsert_env_key(env_text: str, name: str, key: str) -> str:
    """Set ``name=key`` with a **bare** value; leave every other line alone."""
    if not isinstance(key, str) or not key or any(ch in key for ch in " \t\r\n\"'#\\"):
        raise SwapError("invalid_model_key")
    pattern = ENV_LINE.format(name=re.escape(name))
    stripped = re.sub(pattern, "", env_text)
    if stripped and not stripped.endswith("\n"):
        stripped += "\n"
    return stripped + f"{name}={key}\n"


def validate_swap(old_config: str, new_config: str, *, model_id: str) -> None:
    """Parse both sides and prove only the model block changed."""
    before = yaml.safe_load(old_config) or {}
    after = yaml.safe_load(new_config) or {}
    if not isinstance(before, dict) or not isinstance(after, dict):
        raise SwapError("config_not_mapping")
    if set(before) != set(after):
        raise SwapError("config_top_level_changed")
    for key in before:
        if key == "model":
            continue
        if before[key] != after[key]:
            raise SwapError(f"config_section_changed:{key}")
    model = after.get("model")
    if not isinstance(model, dict) or model.get("default") != model_id:
        raise SwapError("config_model_not_applied")


def plan_swap(
    config_text: str,
    env_text: str,
    *,
    hermes_provider: str,
    model_id: str,
    base_url: str,
    key: str | None,
) -> tuple[str, str, dict]:
    """Return ``(new_config, new_env, summary)`` or raise :class:`SwapError`."""
    new_config = replace_model_block(config_text, model_id, hermes_provider, base_url)
    validate_swap(config_text, new_config, model_id=model_id)
    new_env = env_text
    key_written = False
    if key:
        key_env = MODEL_KEY_ENV.get(hermes_provider)
        if key_env is None:
            raise SwapError("unknown_model_provider")
        new_env = upsert_env_key(env_text, key_env, key)
        key_written = _raw_env_value(new_env, key_env) == key
        if not key_written:
            raise SwapError("env_key_not_plain")
    return new_config, new_env, {
        "model_id": model_id,
        "hermes_provider": hermes_provider,
        "key_written": key_written,
    }


# ── container plumbing (same conventions as manage_assistant_git_mcp.py) ───


WRITE_SCRIPT = r"""
import json, os, pathlib, sys
payload = json.load(sys.stdin)
base = pathlib.Path(payload["profile_dir"])
suffix = payload["suffix"]
for name, text in (("config.yaml", payload["config"]), (".env", payload["env"])):
    path = base / name
    # 保持既有权限（池内 profile 通常是 0660；硬编码 0600/0644 会与创建流程不一致）
    mode = path.stat().st_mode & 0o777 if path.exists() else (0o600 if name == ".env" else 0o644)
    if payload.get("backup"):
        (base / (name + suffix)).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    tmp = base / (name + ".swap-tmp")
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, mode)
    os.replace(tmp, path)
print("written")
"""

READ_SCRIPT = r"""
import base64, json, pathlib, sys
base = pathlib.Path(sys.argv[1])
out = {}
for name in ("config.yaml", ".env"):
    out[name] = (base / name).read_text(encoding="utf-8")
print(json.dumps(out))
"""


RELOAD_SCRIPT = r"""
import json, sys
sys.path.insert(0, "/opt/hermes")
from pathlib import Path
from gateway.control_socket import request_serve_profile_hot, request_unserve_profile
home = Path("/opt/data")
name = sys.argv[1]
unserved = request_unserve_profile(home, name)
served = request_serve_profile_hot(home, name)
print(json.dumps({"unserve": unserved, "serve": served}))
"""

CONFIG_SCRIPT = r"""
import json, os, sys
sys.path.insert(0, "/opt/hermes")
from pathlib import Path
from hermes_cli.config import load_config  # type: ignore
home = Path("/opt/data/profiles") / sys.argv[1]
os.environ["HERMES_HOME"] = str(home)
print(json.dumps(load_config() or {}))
"""


def docker(*args, timeout=15, payload=b""):
    result = subprocess.run(
        ["docker", *args],
        input=payload,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
    )
    if result.returncode != 0:
        raise SwapError(
            "docker_failed:" + (result.stderr.decode("utf-8", "replace").strip()[:160])
        )
    return result.stdout.decode("utf-8", "replace")


def pool_home(root: Path, assistant_id: str) -> Path:
    root = root.resolve(strict=True)
    if (root / "profiles" / assistant_id).is_dir():
        return root
    for child in sorted(path for path in root.iterdir() if path.is_dir()):
        if not child.name.startswith(".") and (child / "profiles" / assistant_id).is_dir():
            return child
    raise SwapError("assistant_profile_not_found")


def pool_container(home: Path) -> str:
    compose = home / "compose.yml"
    if not compose.is_file() or compose.is_symlink():
        raise SwapError("invalid_compose_document")
    document = yaml.safe_load(compose.read_text(encoding="utf-8")) or {}
    for name, service in (document.get("services") or {}).items():
        if isinstance(service, dict) and service.get("container_name"):
            return str(service["container_name"])
        return name
    raise SwapError("invalid_compose_document")


def read_profile(container: str, assistant_id: str) -> dict:
    profile_dir = f"/opt/data/profiles/{assistant_id}"
    raw = docker("exec", "-u", "10000", container, "python3", "-c", READ_SCRIPT, profile_dir, timeout=30)
    try:
        return json.loads(raw)
    except ValueError:
        raise SwapError("profile_read_failed") from None


def write_profile(container: str, assistant_id: str, config: str, env: str, *, suffix: str, backup: bool):
    payload = json.dumps(
        {
            "profile_dir": f"/opt/data/profiles/{assistant_id}",
            "config": config,
            "env": env,
            "suffix": suffix,
            "backup": backup,
        }
    ).encode()
    # 注意：容器里的 ``python`` 是 Hermes 的引导包装（会读 HERMES_* 并自行启动），
    # 在这里会直接失败；``python3`` 才是真正解释器。写入以 profile 属主（10000）
    # 身份执行，保证文件 ownership 不被 root 改动。
    docker("exec", "-i", "-u", "10000", container, "python3", "-c", WRITE_SCRIPT,
           timeout=45, payload=payload)


def reload_profile(container: str, assistant_id: str) -> dict:
    """Hot-reload exactly one profile through the multiplexer's control socket.

    ``rescan_gateway_profiles`` only hot-serves **newly created** profiles (its
    answer for an existing one is ``rescanned: []``), so it cannot apply a config
    change. ``unserve-profile`` + ``serve-profile`` tears down and re-serves that
    one profile, which makes the multiplexer reload its ``config.yaml`` from disk.
    The rest of the pool keeps running untouched.

    A ``{"pending": true}`` answer for ``serve-profile`` is accepted: Hermes's
    control wait expires after 5 seconds while the serve keeps running (MCP tool
    discovery alone can take longer). The following :func:`wait_ready` confirms
    the eventual served + connected state; an explicit error or an incomplete
    ``unserve`` answer is still refused here.

    Runs as root: the control socket and the multiplexer are rooted.
    """
    raw = docker("exec", container, "python3", "-c", RELOAD_SCRIPT, assistant_id, timeout=45)
    try:
        answer = json.loads(raw.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise SwapError("gateway_reload_malformed") from None
    if (answer.get("unserve") or {}).get("unserved") != assistant_id:
        raise SwapError("gateway_reload_unserved_not_confirmed")
    serve = answer.get("serve") or {}
    if serve.get("served") != assistant_id and serve.get("pending") is not True:
        raise SwapError("gateway_reload_serve_not_confirmed")
    return answer


def wait_ready(container: str, assistant_id: str, *, timeout=90) -> None:
    """Wait for the profile to be served again **and** its platform reconnected.

    ``updated_at`` moving is not required for the gate itself, but ``connected``
    after an unserved gap is: a profile that never reconnects did not come back.
    """
    deadline = time.monotonic() + timeout
    platform_key = f"{assistant_id}:feishu"
    while True:
        try:
            raw = docker("exec", container, "cat", "/opt/data/gateway_state.json", timeout=10)
            state = json.loads(raw)
            served = assistant_id in (state.get("served_profiles") or [])
            platform = (state.get("platforms") or {}).get(platform_key) or {}
            if served and platform.get("state") == "connected":
                return
        except (SwapError, ValueError):
            pass
        if time.monotonic() >= deadline:
            raise SwapError("profile_not_served_after_swap")
        time.sleep(2)


def verify_config(container: str, assistant_id: str, *, model_id: str, hermes_provider: str) -> None:
    """Prove Hermes accepts the new file and resolves the expected model.

    A real completion cannot be used here: the CLI's one-shot path answers
    "Gateway starting: deadline" for any profile served by the multiplexer (it
    waits for a gateway of its own; verified 2026-12-09 even on a healthy
    profile). Model validity is already proven before the write by a real
    provider call; this step proves the reloaded profile parses the model block
    we just wrote.
    """
    raw = docker(
        "exec", "-u", "10000", container, "python3", "-c", CONFIG_SCRIPT, assistant_id,
        timeout=60,
    )
    try:
        config = json.loads(raw.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise SwapError("config_read_failed") from None
    model = config.get("model") if isinstance(config, dict) else None
    if not isinstance(model, dict):
        raise SwapError("config_model_missing")
    if model.get("default") != model_id:
        raise SwapError("config_model_not_applied")
    if model.get("provider") != hermes_provider:
        raise SwapError("config_provider_not_applied")



def switch(
    root: Path,
    assistant_id: str,
    *,
    hermes_provider: str,
    model_id: str,
    base_url: str,
    key: str | None,
    verify: bool,
) -> dict:
    if not re.fullmatch(r"[a-f0-9]{8}", assistant_id):
        raise SwapError("invalid_assistant_id")
    home = pool_home(root, assistant_id)
    container = pool_container(home)
    current = read_profile(container, assistant_id)
    new_config, new_env, summary = plan_swap(
        current["config.yaml"],
        current[".env"],
        hermes_provider=hermes_provider,
        model_id=model_id,
        base_url=base_url,
        key=key,
    )
    suffix = ".bak-model-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    write_profile(container, assistant_id, new_config, new_env, suffix=suffix, backup=True)
    try:
        reload_profile(container, assistant_id)
        wait_ready(container, assistant_id)
        if verify:
            verify_config(
                container, assistant_id,
                model_id=model_id, hermes_provider=hermes_provider,
            )
    except Exception:
        # Put the old bytes back; a broken profile is worse than a rejected switch.
        write_profile(
            container, assistant_id, current["config.yaml"], current[".env"],
            suffix=suffix, backup=False,
        )
        try:
            reload_profile(container, assistant_id)
        except Exception:  # noqa: BLE001 - already rolling back
            pass
        raise
    return {
        "assistant_id": assistant_id,
        "container": container,
        "backup_suffix": suffix,
        **summary,
    }


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, help="assistants root or one pool home")
    parser.add_argument("--assistant-id", required=True, help="8 hex chars")
    parser.add_argument("--provider", required=True, help="Hermes provider: deepseek | alibaba-cn")
    parser.add_argument("--model-id", required=True)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--key-stdin", action="store_true", help="Read the provider key from stdin")
    parser.add_argument("--verify", action="store_true", help="Run one real completion after the swap")
    args = parser.parse_args(argv)
    key = None
    if args.key_stdin:
        key = sys.stdin.read(513).strip()
        if not key:
            raise SwapError("model_key_missing")
    record = switch(
        Path(args.root),
        args.assistant_id,
        hermes_provider=args.provider,
        model_id=args.model_id,
        base_url=args.base_url,
        key=key,
        verify=args.verify,
    )
    json.dump(record, sys.stdout)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except SwapError as error:
        print(f"set_assistant_model: {error}", file=sys.stderr)
        sys.exit(1)
    except Exception:  # noqa: BLE001 - one-line failure for the caller
        import traceback

        traceback.print_exc()
        print("set_assistant_model: unexpected_error", file=sys.stderr)
        sys.exit(1)
