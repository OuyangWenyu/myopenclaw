"""Checks for external MCP descriptor secrets, proxy, guard, owner, and toolsets.

Pure logic over already-parsed descriptors and text-level YAML lookups.
"""

from __future__ import annotations

import hashlib
import importlib.util
import re
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


def _load_sibling(name: str, marker: str):
    module = sys.modules.get(name)
    if module is not None and hasattr(module, marker):
        return module
    path = Path(__file__).resolve().parent / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


schema = _load_sibling("external_mcp_schema", "validate_descriptor")
MAX_SECRET_LEN = schema.MAX_SECRET_LEN
MATCH_FORBIDDEN_TOOL_EXPOSED = schema.MATCH_FORBIDDEN_TOOL_EXPOSED
MATCH_GUARD_MISSING = schema.MATCH_GUARD_MISSING
MATCH_GUARD_VERSION_LOW = schema.MATCH_GUARD_VERSION_LOW
MATCH_OWNER_UNBOUND = schema.MATCH_OWNER_UNBOUND
MATCH_TOOLSET_MISMATCH = schema.MATCH_TOOLSET_MISMATCH
MIN_SECRET_LEN = schema.MIN_SECRET_LEN
OWNER_RE = schema.OWNER_RE
VERSION_RE = schema.VERSION_RE
GuardRequirement = schema.GuardRequirement
SecretRefError = schema.SecretRefError
Tier = schema.Tier
parse_file_ref = schema.parse_file_ref

_MISSING = object()


def resolve_secret_ref(
    ref: str, secret_files: Mapping[str, str] | None
) -> Path | None:
    """Resolve a secret ref with the host mapping taking priority."""
    if secret_files and ref in secret_files:
        mapped = secret_files[ref]
        if not isinstance(mapped, str) or not mapped:
            return None
        path = Path(mapped)
        return path if path.is_absolute() else None
    try:
        return parse_file_ref(ref)
    except SecretRefError:
        return None


def validate_secret_value(raw: str) -> tuple[str | None, str]:
    """Validate one secret file's content; returns ``(value, reason)``."""
    value = raw.strip()
    if not value:
        return None, "empty"
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return None, "whitespace_or_control"
    if not (MIN_SECRET_LEN <= len(value) <= MAX_SECRET_LEN):
        return None, "length"
    return value, ""


def secrets_distinct(pairs: Iterable[tuple[str, str]]) -> bool:
    """Return False when two different refs resolve to the same value."""
    by_value: dict[str, str] = {}
    for ref, value in pairs:
        previous = by_value.get(value)
        if previous is not None and previous != ref:
            return False
        by_value[value] = ref
    return True


def hash_owner(owner: str) -> str:
    return hashlib.sha256(owner.encode("utf-8")).hexdigest()


def version_tuple(version: str) -> tuple[int, ...]:
    if not VERSION_RE.fullmatch(version):
        raise ValueError(f"invalid version: {version!r}")
    return tuple(int(part) for part in version.split("."))


def version_ge(left: str, right: str) -> bool:
    a = version_tuple(left)
    b = version_tuple(right)
    length = max(len(a), len(b))
    return a + (0,) * (length - len(a)) >= b + (0,) * (length - len(b))


def has_proxy_env(env: Mapping[str, str]) -> bool:
    for key, value in env.items():
        if (
            key.upper() in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
            and isinstance(value, str)
            and value.strip()
        ):
            return True
    return False


def _no_proxy_tokens(raw: str) -> list[str]:
    return [token.strip() for token in raw.split(",") if token.strip()]


def _no_proxy_token_matches(token: str, host: str) -> bool:
    lowered = token.lower()
    target = host.lower()
    if lowered == "*" or lowered == target:
        return True
    if lowered.startswith("*."):
        base = lowered[2:]
        return bool(base) and (target == base or target.endswith("." + base))
    if lowered.startswith("."):
        base = lowered[1:]
        return bool(base) and (target == base or target.endswith("." + base))
    return False


def check_proxy_bypass(
    env: Mapping[str, str], hosts: Sequence[str]
) -> tuple[bool, str]:
    """Check NO_PROXY/no_proxy coverage when the container has proxy env."""
    if not has_proxy_env(env):
        return True, ""
    missing: list[str] = []
    for name in ("NO_PROXY", "no_proxy"):
        value = env.get(name)
        if not isinstance(value, str) or not value.strip():
            missing.append(name)
    if missing:
        return False, "missing:" + ",".join(missing)
    for name in ("NO_PROXY", "no_proxy"):
        tokens = _no_proxy_tokens(env[name])
        for host in hosts:
            if not any(_no_proxy_token_matches(token, host) for token in tokens):
                return False, f"uncovered:{host}"
    return True, ""


def _parse_double_quoted(text: str) -> tuple[str | None, str]:
    out: list[str] = []
    index = 1
    while index < len(text):
        char = text[index]
        if char == "\\" and index + 1 < len(text):
            nxt = text[index + 1]
            if nxt in ('"', "\\"):
                out.append(nxt)
            else:
                out.append("\\")
                out.append(nxt)
            index += 2
            continue
        if char == '"':
            return "".join(out), text[index + 1 :].strip()
        out.append(char)
        index += 1
    return None, text


def _parse_single_quoted(text: str) -> tuple[str | None, str]:
    out: list[str] = []
    index = 1
    while index < len(text):
        char = text[index]
        if char == "'":
            if index + 1 < len(text) and text[index + 1] == "'":
                out.append("'")
                index += 2
                continue
            return "".join(out), text[index + 1 :].strip()
        out.append(char)
        index += 1
    return None, text


def _split_mapping_line(stripped: str) -> tuple[str, str] | None:
    if not stripped:
        return None
    if stripped[0] in ('"', "'"):
        if stripped[0] == '"':
            key, rest = _parse_double_quoted(stripped)
        else:
            key, rest = _parse_single_quoted(stripped)
        if key is None or not rest.startswith(":"):
            return None
        return key, rest[1:].strip()
    match = re.search(r":(?:\s|$)", stripped)
    if not match:
        return None
    key = stripped[: match.start()].strip()
    if not key:
        return None
    return key, stripped[match.end() :].strip()


def _parse_scalar(token: str) -> object:
    token = token.strip()
    if token.startswith('"'):
        value, _ = _parse_double_quoted(token)
        return value if value is not None else token
    if token.startswith("'"):
        value, _ = _parse_single_quoted(token)
        return value if value is not None else token
    lowered = token.lower()
    if token == "~" or lowered == "null":
        return None
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    if re.fullmatch(r"[+-]?[0-9]+", token):
        return int(token)
    if re.fullmatch(r"[+-]?(?:[0-9]+\.[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", token):
        return float(token)
    return token


def lookup_scalars(
    text: str, paths: Sequence[tuple[str, ...]]
) -> dict[tuple[str, ...], object]:
    """Text-level YAML scalar lookup for a fixed list of key paths."""
    wanted = {tuple(path) for path in paths}
    found: dict[tuple[str, ...], object] = {}
    stack: list[tuple[int, tuple[str, ...]]] = []
    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r")
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        leading = line[: len(line) - len(line.lstrip(" \t"))]
        if "\t" in leading:
            continue
        indent = len(leading)
        if stripped.startswith("-"):
            continue
        while stack and stack[-1][0] >= indent:
            stack.pop()
        split = _split_mapping_line(stripped)
        if split is None:
            continue
        key, rest = split
        parent = stack[-1][1] if stack else ()
        full = parent + (key,)
        if rest == "":
            found.setdefault(full, None)
            stack.append((indent, full))
            continue
        found[full] = _parse_scalar(rest)
    return {path: found[path] for path in wanted if path in found}


def parse_plugin_manifest(text: str) -> dict[str, object]:
    """Parse name/version/provides_hooks from a plugin.yaml document."""
    scalars = lookup_scalars(text, [("name",), ("version",)])
    name = scalars.get(("name",))
    version = scalars.get(("version",))
    if isinstance(version, (int, float)) and not isinstance(version, bool):
        version = str(version)
    hooks: list[str] = []
    in_hooks = False
    hooks_indent = 0
    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r")
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if in_hooks:
            if stripped.startswith("-"):
                item = _parse_scalar(stripped[1:].strip())
                if isinstance(item, str) and item:
                    hooks.append(item)
                continue
            if indent <= hooks_indent:
                in_hooks = False
        if stripped.startswith("provides_hooks:"):
            rest = stripped.split(":", 1)[1].strip()
            if rest.startswith("[") and rest.endswith("]"):
                inner = rest[1:-1].strip()
                if inner:
                    for piece in inner.split(","):
                        item = _parse_scalar(piece.strip())
                        if isinstance(item, str) and item:
                            hooks.append(item)
            else:
                in_hooks = True
                hooks_indent = indent
    return {
        "name": name if isinstance(name, str) else None,
        "version": version if isinstance(version, str) else None,
        "provides_hooks": hooks,
    }


def _typed_equal(actual: object, expected: object) -> bool:
    return type(actual) is type(expected) and actual == expected


def _config_lookup(config_text: str, path: tuple[str, ...]) -> object:
    found = lookup_scalars(config_text, [path])
    return found.get(path, _MISSING)


def check_guard(
    plugin_manifest: Mapping[str, object] | None,
    config_text: str,
    required_guard: GuardRequirement,
    host_config: Mapping[str, Any] | None = None,
) -> tuple[str | None, object]:
    """Check plugin manifest, hooks, version, plugin_settings, host_config."""
    if plugin_manifest is None:
        return MATCH_GUARD_MISSING, "plugin_missing"
    provided = plugin_manifest.get("provides_hooks")
    provided_hooks = provided if isinstance(provided, list) else []
    missing_hooks = [hook for hook in required_guard.hooks if hook not in provided_hooks]
    if missing_hooks:
        return MATCH_GUARD_MISSING, "hooks_missing:" + ",".join(missing_hooks)

    version = plugin_manifest.get("version")
    if (
        not isinstance(version, str)
        or not VERSION_RE.fullmatch(version)
        or not version_ge(version, required_guard.min_version)
    ):
        return MATCH_GUARD_VERSION_LOW, {
            "version": version if isinstance(version, str) else None,
            "min_version": required_guard.min_version,
        }

    settings_root = ("plugins", "entries", required_guard.plugin, "settings")
    for key, expected in required_guard.plugin_settings.items():
        actual = _config_lookup(config_text, settings_root + (key,))
        if actual is _MISSING or not _typed_equal(actual, expected):
            return MATCH_GUARD_MISSING, f"plugin_settings:{key}"

    if host_config:
        for dot_key, expected in host_config.items():
            if expected is None:
                continue
            path = tuple(dot_key.split("."))
            actual = _config_lookup(config_text, path)
            if actual is _MISSING or not _typed_equal(actual, expected):
                return MATCH_GUARD_MISSING, f"host_config:{dot_key}"
    return None, None


def check_owner(
    config_text: str,
    required_guard: GuardRequirement | None,
    owner_binding_sha256: str | None,
) -> tuple[str | None, object]:
    """Check the profile owner binding against the paired owner hash."""
    if required_guard is None or not required_guard.require_owner_binding:
        return None, None
    path = (
        "plugins",
        "entries",
        required_guard.plugin,
        "settings",
        "owner",
    )
    owner = _config_lookup(config_text, path)
    if owner is _MISSING or not isinstance(owner, str):
        return MATCH_OWNER_UNBOUND, {"guard_reason": "OWNER_UNSET"}
    if not OWNER_RE.fullmatch(owner):
        return MATCH_OWNER_UNBOUND, {"guard_reason": "OWNER_INVALID"}
    if owner_binding_sha256 is None or hash_owner(owner) != owner_binding_sha256:
        return MATCH_OWNER_UNBOUND, {"guard_reason": "OWNER_MISMATCH"}
    return None, None


def check_toolset(
    observed_tools: Sequence[str], tier: Tier
) -> tuple[str | None, object]:
    """Assert exact discovered-tool equality and allowlist/forbidden rules."""
    observed = list(observed_tools)
    counts: dict[str, int] = {}
    for tool in observed:
        counts[tool] = counts.get(tool, 0) + 1
    duplicates = sorted(tool for tool, count in counts.items() if count > 1)

    discovered = set(tier.server_discovered_tools)
    observed_set = set(observed)
    missing = sorted(discovered - observed_set)
    extra = sorted(observed_set - discovered)
    if duplicates or missing or extra:
        detail: dict[str, object] = {"missing": missing, "extra": extra}
        if duplicates:
            detail["duplicates"] = duplicates
        return MATCH_TOOLSET_MISMATCH, detail

    allowlist = set(tier.model_allowlist_tools)
    forbidden = set(tier.forbidden_in_allowlist)
    exposed = sorted(allowlist & forbidden)
    if exposed:
        return MATCH_FORBIDDEN_TOOL_EXPOSED, {"forbidden": exposed}
    unaccounted = sorted((observed_set - allowlist) - forbidden)
    if unaccounted:
        return MATCH_TOOLSET_MISMATCH, {"missing": [], "extra": unaccounted}
    return None, None
