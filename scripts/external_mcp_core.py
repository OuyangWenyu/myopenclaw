#!/usr/bin/env python3
"""Facade re-exporting the pure external-MCP core logic.

Sibling modules are loaded by path so callers need no ``sys.path`` edits. All
public names previously exposed by this module remain available.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path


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
checks = _load_sibling("external_mcp_checks", "check_guard")
render = _load_sibling("external_mcp_render", "render_managed_block")
fingerprint = _load_sibling("external_mcp_fingerprint", "build_fingerprint")

for _module in (schema, checks, render, fingerprint):
    for _name in dir(_module):
        if _name.startswith("__") or _name in {
            "_load_sibling",
            "schema",
            "checks",
            "render",
            "fingerprint",
        }:
            continue
        globals().setdefault(_name, getattr(_module, _name))

del _module, _name
