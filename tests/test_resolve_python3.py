"""launchd 安装脚本挑解释器：不许信 `which python3`，不许挑 conda 或 <3.10。

2026-11-15 卸载 anaconda 后，install-collect-agentops.sh 当初烤进 plist 的
`/opt/anaconda3/bin/python3` 变成 `exit 127`，AgentOps 采集静默停了 11 天 ——
发现它的方式是早上那份报告里「inbox 十天没更新」，而不是任何一条显式报错。
这里把当时的教训固化成行为断言：conda 路径要跳过、太老的 python 要跳过、
选出来的必须真能跑 `dict | None` 那种语法。
"""

import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
LAUNCHD_DIR = REPO_ROOT / "scripts" / "launchd"
RESOLVER = REPO_ROOT / "scripts" / "lib" / "resolve-python3.sh"


def _resolve(path_prefix: str | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    if path_prefix is not None:
        env["PATH"] = f"{path_prefix}:{env['PATH']}"
    return subprocess.run(
        ["bash", "-c", f'source "{RESOLVER}" && resolve_python3'],
        capture_output=True,
        text=True,
        env=env,
    )


def _write_shim(directory: Path, version_result: int) -> Path:
    """伪造一个 python3：任何 `-c` 调用都以 version_result 退出（0 = 够新）。"""
    directory.mkdir(parents=True, exist_ok=True)
    shim = directory / "python3"
    shim.write_text(f"#!/bin/sh\nexit {version_result}\n", encoding="utf-8")
    shim.chmod(0o755)
    return shim


def test_resolver_skips_conda_even_when_first_in_path(tmp_path: Path) -> None:
    # `command -v python3` 会返回这个路径，它看起来「够新」，但位于 anaconda3 下
    conda_bin = tmp_path / "anaconda3" / "bin"
    _write_shim(conda_bin, 0)
    result = _resolve(path_prefix=str(conda_bin))
    assert result.returncode == 0, result.stderr
    assert "anaconda3" not in result.stdout, result.stdout


def test_resolver_skips_python_below_310(tmp_path: Path) -> None:
    old_bin = tmp_path / "old-python" / "bin"
    shim = _write_shim(old_bin, 1)  # 版本探测失败
    result = _resolve(path_prefix=str(old_bin))
    if result.returncode != 0:
        pytest.skip("本机没有 >= 3.10 的 python3 可回退")
    assert str(shim) not in result.stdout


def test_resolver_returns_usable_python() -> None:
    result = _resolve()
    assert result.returncode == 0, result.stderr
    interpreter = result.stdout.strip()
    assert Path(interpreter).is_file()
    probe = subprocess.run(
        [interpreter, "-c", "type(None) | type({})"], capture_output=True, text=True
    )
    assert probe.returncode == 0, probe.stderr


def test_installers_use_the_shared_resolver() -> None:
    for name in ("install-collect-agentops.sh", "install-dailyinfo-push-check.sh"):
        text = (LAUNCHD_DIR / name).read_text(encoding="utf-8")
        assert "scripts/lib/resolve-python3.sh" in text, name
        assert 'PYTHON3="$(which python3' not in text, name


def test_templates_never_bake_conda() -> None:
    templates = list(LAUNCHD_DIR.glob("*.plist.template"))
    assert templates, "没有找到 plist 模板"
    for template in templates:
        text = template.read_text(encoding="utf-8")
        assert "/opt/anaconda3" not in text, template.name
        # 只有会调 python 的模板才需要占位符（healthchecks 那个是纯 shell）
        if "python" in text:
            assert "__PYTHON3__" in text, template.name
