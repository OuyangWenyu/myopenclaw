"""守卫：飞书公式→图片流水线的纯函数部分（docker/hermes/feishu_markdown_card.py 的 LaTeX 扩展）。

背景：飞书 IM 消息（post 与卡片同）不支持公式渲染，`$...$`/`$$...$$` 永远只是
源码文本（2026-10-14 实测 + 官方语法清单确认）。唯一真渲染路径 = 渲染成 PNG 嵌
卡片：行内用 `![](image_key)`（卡片 markdown 内嵌图，实测可用）、块级用独立 img
组件（`size` 属性控显示尺寸 —— 用户拍板参考公式 320px 宽等比；行内 A 档 ≈13px
字面与正文齐平）。卡片 body 因此是**多元素交错**：[markdown 段, img, markdown 段…]。

本测试钉住三块不变量：
① 解析：pandoc 规则（开 `$` 后无空格 / 闭 `$` 前无空格且**后不接数字**）+ 跳过
   代码块与行内代码（`$HOME` 不误伤）+ 货币反例（"$100 and $200" 不得匹配）
② 卡片组装与回退：行内→markdown 元素内 `![](key)`；块级→img 元素带 size；
   渲染/上传失败→**该段保留源码**；缓存命中→不重复渲染上传；表格超限→None
③ 流水线永不抛异常（最坏退化为普通卡片/None）；开关矩阵；缓存磁盘往返；
   子进程渲染器协议（stdin JSON → outdir PNG + stdout 结果清单）

Run: uv run --with pytest --with pyyaml pytest tests/test_feishu_latex.py -v
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
MODULE_PATH = REPO_ROOT / "docker" / "hermes" / "feishu_markdown_card.py"


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader, f"cannot load {path}"
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def m():
    return _load(MODULE_PATH, "feishu_markdown_card_latex")


def _spans(m, text):
    return m.extract_formula_spans(text)


def _mk_png():
    # 最小合法 PNG（1x1）够 fake/协议测试用；真实尺寸走 width/height 字段。
    return bytes.fromhex(
        "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
        "0000000d4944415478da63f8cfc0f01f00050001ff9d5a1d1d0000000049454e44ae426082")


# ---------------------------------------------------------------------------
# ① 解析
# ---------------------------------------------------------------------------


class TestFormulaSpans:
    def test_inline_basic(self, m):
        text = r"内积 $\langle v,u\rangle$ 的量法"
        spans = _spans(m, text)
        assert len(spans) == 1
        s = spans[0]
        assert s["kind"] == "inline"
        assert s["latex"] == r"\langle v,u\rangle"
        assert text[s["start"]:s["end"]] == r"$\langle v,u\rangle$"

    def test_block_single_line(self, m):
        spans = _spans(m, r"$$p=\frac{a}{b}$$")
        assert len(spans) == 1 and spans[0]["kind"] == "block"
        assert spans[0]["latex"] == r"p=\frac{a}{b}"

    def test_block_multiline(self, m):
        spans = _spans(m, "推导：\n$$\np = \\frac{a}{b}\n$$\n完毕")
        assert len(spans) == 1 and spans[0]["kind"] == "block"
        assert "frac" in spans[0]["latex"]

    def test_multiple_spans_in_order(self, m):
        spans = _spans(m, r"先 $a$ 再 $$b+c$$ 最后 $d$")
        assert [s["kind"] for s in spans] == ["inline", "block", "inline"]
        assert [s["latex"] for s in spans] == ["a", "b+c", "d"]

    def test_code_fence_skipped(self, m):
        spans = _spans(m, "```sh\nVAR=$HOME$x$\n```\n真公式 $a+b$")
        assert len(spans) == 1 and spans[0]["latex"] == "a+b"

    def test_inline_code_skipped(self, m):
        spans = _spans(m, "`$HOME` 和 `$x$` 不是公式，$a$ 是")
        assert len(spans) == 1 and spans[0]["latex"] == "a"

    @pytest.mark.parametrize("text", [
        "$100 and $200",           # 闭 $ 后接数字 → pandoc 规则拒绝
        "$5 to $10",
        "价格是 $100",              # 无配对
        "$ 有空格开头$",             # 开 $ 后空格
        "$结尾有空格 $",             # 闭 $ 前空格
        r"\$x\$ 被转义的美元",       # 转义
        "裸 $ 一个不配对",
    ])
    def test_false_positives_rejected(self, m, text):
        assert _spans(m, text) == []

    def test_inline_with_digits_is_math(self, m):
        spans = _spans(m, r"周长 $2\pi r$ 公式")
        assert len(spans) == 1 and spans[0]["latex"] == r"2\pi r"

    def test_render_item_carries_canvas_for_inline_only(self, m):
        # 行内必须带 600px 画布参数（客户端把窄图放大 → 模糊+大；画布=客户端显示宽
        # 才 1:1 清晰，2026-10-14 诊断卡实测）；块级走天然尺寸 + size 属性。
        inline = m._render_item({"kind": "inline", "latex": "a"})
        assert inline["canvas_width"] == 600       # 客户端归一化显示宽
        assert inline["dpi"] == 180
        assert inline["font_size"] == 7.5
        block = m._render_item({"kind": "block", "latex": "a"})
        assert "canvas_width" not in block
        assert block["dpi"] == 200
        assert block["font_size"] == 26


# ---------------------------------------------------------------------------
# ② 卡片组装与回退
# ---------------------------------------------------------------------------


def _elements(m, payload):
    body = json.loads(payload)
    assert body["schema"] == "2.0"
    return body["body"]["elements"]


class TestCardAssembly:
    def test_inline_embedded_in_markdown_element(self, m):
        text = r"内积 $\langle v,u\rangle$ 的量法"
        spans = _spans(m, text)
        payload = m.build_formula_card_payload(text, spans, {0: {"key": "img_1"}})
        elements = _elements(m, payload)
        assert len(elements) == 1
        assert elements[0]["tag"] == "markdown"
        assert elements[0]["content"] == "内积 ![](img_1) 的量法"

    def test_block_becomes_sized_img_element(self, m):
        text = r"推导 $$p=q$$ 完毕"
        spans = _spans(m, text)
        payload = m.build_formula_card_payload(
            text, spans, {0: {"key": "img_b", "width": 622, "height": 196}})
        elements = _elements(m, payload)
        tags = [e["tag"] for e in elements]
        assert "img" in tags
        img = next(e for e in elements if e["tag"] == "img")
        assert img["img_key"] == "img_b"
        assert img["scale_type"] == "crop_center"
        dw, dh = m.block_display_size(622, 196)
        assert img["size"] == f"{dw}px {dh}px"
        # 前后文字各自成 markdown 段
        md = [e for e in elements if e["tag"] == "markdown"]
        assert any("推导" in e["content"] for e in md)
        assert any("完毕" in e["content"] for e in md)

    def test_missing_image_keeps_source_text(self, m):
        text = r"$a$ 和 $b$"
        spans = _spans(m, text)
        payload = m.build_formula_card_payload(text, spans, {1: {"key": "img_b"}})
        elements = _elements(m, payload)
        content = "".join(e["content"] for e in elements if e["tag"] == "markdown")
        assert "$a$" in content       # 第一段无 key → 留源码
        assert "![](img_b)" in content

    def test_formula_only_message_yields_img_only(self, m):
        text = r"$$E=mc^2$$"
        spans = _spans(m, text)
        payload = m.build_formula_card_payload(
            text, spans, {0: {"key": "img_e", "width": 300, "height": 120}})
        elements = _elements(m, payload)
        assert elements[0]["tag"] == "img"

    def test_table_overflow_returns_none(self, m):
        table = "| a | b |\n|---|---|\n| 1 | 2 |"
        text = "$x$ " + "\n\n".join([table] * 5)
        spans = _spans(m, text)
        assert m.build_formula_card_payload(text, spans, {0: {"key": "img"}}) is None


# ---------------------------------------------------------------------------
# 缓存键 / 展示尺寸 / 开关 / 持久化
# ---------------------------------------------------------------------------


class TestCacheKeyAndSizing:
    def test_cache_key_stable_and_sensitive(self, m):
        k1 = m.formula_cache_key("inline", r"\frac{a}{b}")
        k2 = m.formula_cache_key("inline", r"\frac{a}{b}")
        k3 = m.formula_cache_key("block", r"\frac{a}{b}")
        k4 = m.formula_cache_key("inline", r"\frac{a}{c}")
        assert k1 == k2 and k1 != k3 and k1 != k4

    def test_block_display_size_keeps_ratio(self, m):
        w, h = m.block_display_size(622, 196)
        assert w == 320
        assert abs(h - round(196 * 320 / 622)) <= 1

    def test_block_display_size_capped_at_1000(self, m):
        w, h = m.block_display_size(4000, 200)
        assert w <= 1000
        assert abs((w / h) - (4000 / 200)) < 0.05

    @pytest.mark.parametrize("value", ["0", "off", "false", "no", "disabled", " OFF "])
    def test_switch_disabled(self, m, value):
        assert m.latex_images_enabled(env={m.LATEX_IMAGE_ENV: value}) is False

    @pytest.mark.parametrize("env", [{}, {"FEISHU_LATEX_IMAGE": "1"}, {"FEISHU_LATEX_IMAGE": "on"}])
    def test_switch_default_on(self, m, env):
        assert m.latex_images_enabled(env=env) is True

    @pytest.mark.parametrize(
        "env",
        [{}, {"FEISHU_LATEX_INLINE_IMAGE": ""}, {"FEISHU_LATEX_INLINE_IMAGE": "0"},
         {"FEISHU_LATEX_INLINE_IMAGE": "off"}],
    )
    def test_inline_switch_default_off(self, m, env):
        assert m.latex_inline_images_enabled(env=env) is False

    @pytest.mark.parametrize("value", ["1", "on", "true", "yes", "enabled", " ON "])
    def test_inline_switch_opt_in(self, m, value):
        assert m.latex_inline_images_enabled(env={m.LATEX_INLINE_IMAGE_ENV: value}) is True

    def test_cache_persistence_roundtrip(self, m, tmp_path):
        p = str(tmp_path / "cache.json")
        data = {"abc": {"key": "img_1", "width": 320, "height": 101}}
        m.save_latex_image_cache(p, data)
        assert m.load_latex_image_cache(p) == data
        assert m.load_latex_image_cache(str(tmp_path / "missing.json")) == {}
        (tmp_path / "corrupt.json").write_text("{oops")
        assert m.load_latex_image_cache(str(tmp_path / "corrupt.json")) == {}


# ---------------------------------------------------------------------------
# ③ 编排（异步，注入 fake renderer/uploader）
# ---------------------------------------------------------------------------


class TestLatexToUnicode:
    def test_converts_greek_and_symbols(self, m):
        pytest.importorskip("pylatexenc")
        assert m.latex_to_unicode(r"\eta=0.5") == "η=0.5"
        assert m.latex_to_unicode(r"\langle v,u\rangle") == "⟨v,u⟩"

    def test_empty_or_non_string_returns_none(self, m):
        assert m.latex_to_unicode("") is None
        assert m.latex_to_unicode("   ") is None

    def test_converter_failure_returns_none(self, m, monkeypatch):
        monkeypatch.setattr(m, "_LATEX_TEXT_CONVERTER", object())
        assert m.latex_to_unicode(r"\eta") is None


class _Fakes:
    def __init__(self, render_ok=True, fail_index=None, upload_ok=True):
        self.render_calls = 0
        self.upload_calls = 0
        self.render_ok = render_ok
        self.fail_index = fail_index
        self.upload_ok = upload_ok
        self.items = []

    async def render_batch(self, items):
        self.render_calls += 1
        self.items = list(items)
        out = []
        for i, _ in enumerate(items):
            if not self.render_ok or self.fail_index == i:
                out.append({"ok": False, "error": "render failed"})
            else:
                out.append({"ok": True, "png": _mk_png(), "width": 622, "height": 196})
        return out

    async def upload(self, png):
        self.upload_calls += 1
        if not self.upload_ok:
            raise RuntimeError("upload failed")
        return f"img_fake_{self.upload_calls}"


def _run(coro):
    return asyncio.run(coro)


class _CaptureWarnings:
    """Collect WARNING+ records from any logger (module loggers propagate to root)."""

    def __init__(self):
        self.records = []
        self._handler = logging.Handler(level=logging.WARNING)

    def __enter__(self):
        self._handler.emit = self.records.append
        logging.getLogger().addHandler(self._handler)
        return self.records

    def __exit__(self, *exc):
        logging.getLogger().removeHandler(self._handler)
        return False


def caplog_warnings():
    return _CaptureWarnings()


class TestOrchestration:
    def test_no_formulas_returns_plain_card_without_rendering(self, m):
        f = _Fakes()
        text = "**普通回复**没有公式"
        out = _run(m.card_payload_with_formula_images(
            text, render_batch=f.render_batch, upload_png=f.upload))
        elements = _elements(m, out)
        assert len(elements) == 1 and elements[0]["content"] == text
        assert f.render_calls == 0 and f.upload_calls == 0

    def test_inline_becomes_unicode_and_block_rendered(self, m, monkeypatch):
        # 行内公式转 Unicode 文本：飞书没法行内渲染公式，图片会整行换行（2026-11-10）。
        monkeypatch.setattr(m, "latex_to_unicode", lambda latex: "⟨v,u⟩")
        f = _Fakes()
        text = r"内积 $\langle v,u\rangle$ 与 $$p=q$$"
        out = _run(m.card_payload_with_formula_images(
            text, render_batch=f.render_batch, upload_png=f.upload))
        elements = _elements(m, out)
        content = "".join(e.get("content", "") for e in elements if e["tag"] == "markdown")
        assert "⟨v,u⟩" in content                     # 行内转 Unicode
        assert "$" not in content
        assert "img_fake" not in content              # 行内不嵌图
        img = next(e for e in elements if e["tag"] == "img")
        assert img["img_key"] == "img_fake_1"         # 块级独立 img
        assert img["size"].startswith("320px ")
        assert f.render_calls == 1 and f.upload_calls == 1

    def test_inline_source_when_conversion_unavailable(self, m, monkeypatch):
        monkeypatch.setattr(m, "latex_to_unicode", lambda latex: None)
        f = _Fakes()
        text = r"内积 $\langle v,u\rangle$ 与 $$p=q$$"
        out = _run(m.card_payload_with_formula_images(
            text, render_batch=f.render_batch, upload_png=f.upload))
        elements = _elements(m, out)
        content = "".join(e.get("content", "") for e in elements if e["tag"] == "markdown")
        assert r"$\langle v,u\rangle$" in content     # 转换不可用 → 源码兜底
        assert f.upload_calls == 1

    def test_inline_images_opt_in(self, m):
        f = _Fakes()
        text = r"内积 $\langle v,u\rangle$ 与 $$p=q$$"
        out = _run(m.card_payload_with_formula_images(
            text, render_batch=f.render_batch, upload_png=f.upload, inline_images=True))
        elements = _elements(m, out)
        content = "".join(e.get("content", "") for e in elements if e["tag"] == "markdown")
        assert "img_fake_1" in content                # 行内嵌进 markdown 段
        img = next(e for e in elements if e["tag"] == "img")
        assert img["img_key"] == "img_fake_2"         # 块级独立 img
        assert f.render_calls == 1 and f.upload_calls == 2

    def test_render_failure_falls_back_to_unicode_text(self, m, monkeypatch):
        # 行内图渲染失败 → 该段转 Unicode 文本（不是源码）；其余段照常出图 + WARNING。
        monkeypatch.setattr(m, "latex_to_unicode", lambda latex: latex)
        f = _Fakes(fail_index=0)
        text = r"$a$ 和 $b$"
        with caplog_warnings() as records:
            out = _run(m.card_payload_with_formula_images(
                text, render_batch=f.render_batch, upload_png=f.upload, inline_images=True))
        elements = _elements(m, out)
        content = "".join(e.get("content", "") for e in elements if e["tag"] == "markdown")
        assert "$a$" not in content                   # 失败段不再裸露源码
        assert "img_fake_1" in content                # 第二段成功
        assert any("渲染失败" in r.message for r in records)

    def test_upload_failure_falls_back_to_unicode_text(self, m, monkeypatch):
        monkeypatch.setattr(m, "latex_to_unicode", lambda latex: latex)
        f = _Fakes(upload_ok=False)
        text = r"$a+b$"
        with caplog_warnings() as records:
            out = _run(m.card_payload_with_formula_images(
                text, render_batch=f.render_batch, upload_png=f.upload, inline_images=True))
        elements = _elements(m, out)
        assert "$a+b$" not in elements[0]["content"]
        assert "a+b" in elements[0]["content"]
        assert any("上传失败" in r.message for r in records)

    def test_cache_hit_skips_render_and_upload(self, m):
        f = _Fakes()
        text = r"$a+b$"
        cache = {}
        out1 = _run(m.card_payload_with_formula_images(
            text, render_batch=f.render_batch, upload_png=f.upload, cache=cache,
            inline_images=True))
        assert f.render_calls == 1 and f.upload_calls == 1
        out2 = _run(m.card_payload_with_formula_images(
            text, render_batch=f.render_batch, upload_png=f.upload, cache=cache,
            inline_images=True))
        assert out2 == out1
        assert f.render_calls == 1 and f.upload_calls == 1
        assert cache  # 缓存已写入

    def test_disabled_switch_returns_plain_card(self, m):
        f = _Fakes()
        text = r"$a+b$"
        out = _run(m.card_payload_with_formula_images(
            text, render_batch=f.render_batch, upload_png=f.upload, enabled=False))
        elements = _elements(m, out)
        assert elements[0]["content"] == text and f.render_calls == 0

    def test_renderer_raising_never_breaks_message(self, m):
        async def boom(items):
            raise RuntimeError("renderer exploded")
        text = r"$a+b$ 后面还有字"
        out = _run(m.card_payload_with_formula_images(
            text, render_batch=boom, upload_png=_Fakes().upload, inline_images=True))
        elements = _elements(m, out)
        assert text in elements[0]["content"]         # 退回原始源码的普通卡片

    def test_no_empty_image_markdown_leaks(self, m):
        f = _Fakes()
        text = r"$a$ 中间 $b$ 结尾"
        out = _run(m.card_payload_with_formula_images(
            text, render_batch=f.render_batch, upload_png=f.upload, inline_images=True))
        content = "".join(e.get("content", "") for e in elements_of(out) if e["tag"] == "markdown")
        assert "![]( )" not in content and content.count("![](img_fake_") == 2


# ---------------------------------------------------------------------------
# ④ LaTeX 归一化（mathtext 只支持子集：真实会话里的 \lvert/\boxed/\big 等必须改写）
# ---------------------------------------------------------------------------


class TestNormalizeLatex:
    @pytest.mark.parametrize(
        "raw, want",
        [
            (r"a\lvert x\rvert b", r"a| x| b"),
            (r"\lVert x\rVert", r"\Vert x\Vert"),
            (r"\tfrac{1}{2}", r"\frac{1}{2}"),
            (r"a\implies b", r"a\Longrightarrow b"),
            (r"a\iff b", r"a\Longleftrightarrow b"),
            (r"a\le b", r"a\leq b"),
            (r"a\ge b", r"a\geq b"),
            (r"\operatorname*{argmax}_x", r"\operatorname{argmax}_x"),
            (r"\boxed{x=1}", r"x=1"),
            (r"\big( x \big)", r"( x )"),
            (r"\Bigg[ x \Bigg]", r"[ x ]"),
            (r"\bigl( x \bigr)", r"( x )"),
            (r"\displaystyle \frac{a}{b}", r" \frac{a}{b}"),
            (r"\sum\limits_{i} x", r"\sum_{i} x"),
            (r"\color{red}{x}", r"{x}"),
            (r"a\&b", r"a\text{&}b"),
        ],
    )
    def test_maps_unsupported_constructs(self, m, raw, want):
        assert m.normalize_latex(raw) == want

    def test_user_formula(self, m):
        raw = r"\lvert \text{轨道}(x)\rvert=\frac{\lvert G\rvert}{\lvert \mathrm{Stab}(x)\rvert}"
        assert m.normalize_latex(raw) == r"| \text{轨道}(x)|=\frac{| G|}{| \mathrm{Stab}(x)|}"

    def test_boxed_nested_keeps_inner(self, m):
        assert m.normalize_latex(r"\boxed{\frac{a}{b}}") == r"\frac{a}{b}"
        assert m.normalize_latex(r"\boxed{\boxed{x}}") == "x"

    def test_ampersand_inside_text_stays_inside(self, m):
        # 不能生成嵌套 \text{...}：mathtext 对嵌套 \text 报缺字形。
        assert m.normalize_latex(r"\text{a\&b}") == r"\text{a&b}"
        assert m.normalize_latex(r"\text{\&}") == r"\text{&}"

    def test_supported_commands_untouched(self, m):
        for latex in (
            r"\left( x \right)",
            r"\vert x \vert",
            r"\{x \mid x>0\}",
            r"\leq \geq \Longleftrightarrow",
            r"\mathbb{R} \mathcal{L} \mathrm{Stab}",
            r"\, \; \! \ ",
            r"\sqrt[3]{x} \binom{n}{k}",
        ):
            assert m.normalize_latex(latex) == latex

    def test_escaped_boxed_linebreak_untouched(self, m):
        # "\\boxed{x}" = 换行 + 文本 boxed（不是 \boxed 命令），不能被拆成 "\x"
        assert m.normalize_latex(r"\\boxed{x}") == r"\\boxed{x}"

    def test_unknown_command_untouched(self, m):
        assert m.normalize_latex(r"\foo{x}") == r"\foo{x}"

    def test_idempotent(self, m):
        for latex in (
            r"\boxed{\lvert x\rvert}=\tfrac{1}{2}",
            r"a\&b",
            r"\text{a\&b}",
            r"\boxed{\boxed{x}}",
            r"\color{red}{x}\implies y",
            r"\big( \lVert x\rVert \big)",
        ):
            once = m.normalize_latex(latex)
            assert m.normalize_latex(once) == once

    def test_invisible_format_chars_stripped(self, m):
        assert m.normalize_latex("\u200b\\lvert x\\rvert\ufeff") == "| x|"

    def test_non_string_passthrough(self, m):
        assert m.normalize_latex(None) is None
        assert m.normalize_latex("") == ""


# ---------------------------------------------------------------------------
# ⑤ 表格里的行内公式：转换后产生的 "|" 必须转义，否则冲散 GFM 列结构
# ---------------------------------------------------------------------------


class TestTablePipeEscape:
    TABLE = "| 情形 | 值 |\n|---|---|\n| $\\lvert X\\rvert$ | 1 |"
    PLAIN = "内积 $\\lvert X\\rvert$ 与 $\\langle v,u\\rangle$"

    def test_in_table_detection(self, m):
        spans = m.extract_formula_spans(self.TABLE)
        assert m._in_table(self.TABLE, spans[0]["start"]) is True

    def test_out_of_table_detection(self, m):
        spans = m.extract_formula_spans(self.PLAIN)
        assert m._in_table(self.PLAIN, spans[0]["start"]) is False

    def test_escape_does_not_double_escape(self, m):
        assert m._escape_table_pipes(r"\|X\|") == r"\|X\|"

    def test_converted_inline_in_table_is_escaped(self, m):
        pytest.importorskip("pylatexenc")
        f = _Fakes()
        out = _run(m.card_payload_with_formula_images(
            self.TABLE, render_batch=f.render_batch, upload_png=f.upload))
        content = "".join(e.get("content", "") for e in elements_of(out) if e["tag"] == "markdown")
        assert r"\|X\|" in content                 # 转义后的竖线
        assert "|X|" not in content.replace(r"\|X\|", "")  # 没有裸竖线残留
        assert f.render_calls == 0

    def test_table_without_leading_pipe_detected(self, m):
        text = "a | b\n--- | ---\n$\\lvert X\\rvert$ | 1"
        assert m._count_gfm_tables(text) == 1
        spans = m.extract_formula_spans(text)
        assert m._in_table(text, spans[0]["start"]) is True

    def test_table_without_leading_pipe_escaped(self, m):
        pytest.importorskip("pylatexenc")
        text = "a | b\n--- | ---\n$\\lvert X\\rvert$ | 1"
        f = _Fakes()
        out = _run(m.card_payload_with_formula_images(
            text, render_batch=f.render_batch, upload_png=f.upload))
        content = "".join(e.get("content", "") for e in elements_of(out) if e["tag"] == "markdown")
        assert r"\|X\|" in content

    def test_five_tables_without_leading_pipe_counted(self, m):
        table = "a | b\n--- | ---\n1 | 2"
        assert m._count_gfm_tables("\n\n".join([table] * 5)) == 5

    def test_tilde_fence_is_not_a_formula(self, m):
        text = "~~~\n$x+y$\n~~~\n正文 $a$"
        assert [s["latex"] for s in m.extract_formula_spans(text)] == ["a"]

    def test_fenced_table_is_not_a_table(self, m):
        text = "```\n| a | b |\n|---|---|\n```\n普通 $\\lvert x\\rvert$ 段落"
        spans = m.extract_formula_spans(text)
        assert m._in_table(text, spans[0]["start"]) is False

    def test_block_formula_immediately_after_table_renders_image(self, m):
        # 表格结束后的独立公式行没有竖线 → GFM 视作新段落，必须出图（不能被误判成表格行）。
        text = "| a | b |\n|---|---|\n| 1 | 2 |\n$$E=mc^2$$"
        f = _Fakes()
        out = _run(m.card_payload_with_formula_images(
            text, render_batch=f.render_batch, upload_png=f.upload))
        assert any(e["tag"] == "img" for e in elements_of(out))
        assert f.render_calls == 1

    def test_block_formula_with_pipes_after_table_renders_image(self, m):
        # 公式自身含 "|"（$$|x|\le 1$$）时，不能被当作"这一行是表格行"。
        text = "| a | b |\n|---|---|\n| 1 | 2 |\n$$|x|\\le 1$$"
        f = _Fakes()
        out = _run(m.card_payload_with_formula_images(
            text, render_batch=f.render_batch, upload_png=f.upload))
        assert any(e["tag"] == "img" for e in elements_of(out))
        assert f.render_calls == 1

    def test_block_formula_inside_table_becomes_text(self, m):
        # 块级公式在表格单元格里不能出独立 img（会把行劈开），必须转文本并转义竖线。
        pytest.importorskip("pylatexenc")
        text = "| a | b |\n|---|---|\n| $$\\lvert x\\rvert$$ | 1 |"
        f = _Fakes()
        out = _run(m.card_payload_with_formula_images(
            text, render_batch=f.render_batch, upload_png=f.upload))
        elements = elements_of(out)
        assert all(e["tag"] != "img" for e in elements)
        content = "".join(e.get("content", "") for e in elements if e["tag"] == "markdown")
        assert r"\|x\|" in content
        assert f.render_calls == 0

    def test_out_of_table_stays_unescaped(self, m):
        pytest.importorskip("pylatexenc")
        f = _Fakes()
        out = _run(m.card_payload_with_formula_images(
            self.PLAIN, render_batch=f.render_batch, upload_png=f.upload))
        content = "".join(e.get("content", "") for e in elements_of(out) if e["tag"] == "markdown")
        assert "|X|" in content
        assert r"\|X\|" not in content


# ---------------------------------------------------------------------------
# ⑥ 失败可见性：渲染/上传/流水线异常都必须留下 WARNING
# ---------------------------------------------------------------------------


class TestFailureVisibility:
    def test_render_failure_logs_warning(self, m):
        f = _Fakes(render_ok=False)
        with caplog_warnings() as records:
            _run(m.card_payload_with_formula_images(
                r"$$a=b$$", render_batch=f.render_batch, upload_png=f.upload))
        assert any("LaTeX 渲染失败" in r.getMessage() for r in records)
        assert any(r.levelno == logging.WARNING for r in records)

    def test_render_failure_warning_carries_reason(self, m):
        f = _Fakes(render_ok=False)
        with caplog_warnings() as records:
            _run(m.card_payload_with_formula_images(
                r"$$a=b$$", render_batch=f.render_batch, upload_png=f.upload))
        messages = [r.getMessage() for r in records]
        assert any("render failed" in msg for msg in messages)

    def test_upload_failure_logs_warning(self, m):
        f = _Fakes(upload_ok=False)
        with caplog_warnings() as records:
            _run(m.card_payload_with_formula_images(
                r"$$a=b$$", render_batch=f.render_batch, upload_png=f.upload))
        assert any("上传失败" in r.getMessage() for r in records)

    def test_pipeline_exception_logs_warning(self, m):
        async def boom(items):
            raise RuntimeError("renderer exploded")

        with caplog_warnings() as records:
            _run(m.card_payload_with_formula_images(
                r"$$a=b$$", render_batch=boom, upload_png=_Fakes().upload))
        assert any("流水线异常" in r.getMessage() for r in records)

    def test_short_renderer_results_warn_and_fall_back(self, m, monkeypatch):
        # 协议异常：渲染器返回的结果条数少于请求数 —— 缺的必须按失败处理（告警+回退），
        # 不能被 zip 静默截断成"保留源码"。
        monkeypatch.setattr(m, "latex_to_unicode", lambda latex: latex)

        async def one_short(items):
            return [{"ok": True, "png": _mk_png(), "width": 10, "height": 10}]

        with caplog_warnings() as records:
            out = _run(m.card_payload_with_formula_images(
                r"前 $$a=b$$ 中 $$c=d$$ 后", render_batch=one_short, upload_png=_Fakes().upload))
        content = "".join(e.get("content", "") for e in elements_of(out) if e["tag"] == "markdown")
        assert "$$c=d$$" not in content
        assert any("渲染失败" in r.getMessage() for r in records)

    def test_inline_conversion_failure_warns(self, m, monkeypatch):
        # pylatexenc 缺失/转换异常时行内公式会裸露源码 —— 必须可观测。
        monkeypatch.setattr(m, "latex_to_unicode", lambda latex: None)
        f = _Fakes()
        with caplog_warnings() as records:
            out = _run(m.card_payload_with_formula_images(
                r"内积 $a+b$ 完", render_batch=f.render_batch, upload_png=f.upload))
        content = "".join(e.get("content", "") for e in elements_of(out) if e["tag"] == "markdown")
        assert "$a+b$" in content  # 无转换器时只能保留源码
        assert any("转 Unicode 失败" in r.getMessage() for r in records)


class TestDegradationContracts:
    def test_malformed_cache_entries_are_cache_misses(self, m, monkeypatch):
        # 坏缓存条目不能让公式静默退回源码：必须当 miss 重新渲染。
        monkeypatch.setattr(m, "latex_to_unicode", lambda latex: latex)
        for bad in ({"key": ""}, {"key": "   "}, "", None, {"width": 1, "height": 1}, [1],
                    {"key": "img", "width": "abc", "height": "def"},
                    {"key": "img", "width": 0, "height": 0},
                    {"key": "img", "width": -1, "height": 5},
                    {"key": "img", "width": 1}, {"key": "img", "height": 1},
                    {"key": 5}):
            cache = {m.formula_cache_key("block", "a=b"): bad}
            f = _Fakes()
            out = _run(m.card_payload_with_formula_images(
                r"$$a=b$$", render_batch=f.render_batch, upload_png=f.upload, cache=cache))
            elements = elements_of(out)
            assert any(e["tag"] == "img" for e in elements), bad
            assert f.render_calls == 1, bad

    def test_card_abandon_logs_warning(self, m):
        pytest.importorskip("pylatexenc")
        five = "\n\n".join(["| a | b |\n|---|---|\n| 1 | 2 |"] * 5)
        text = "## 对比\n\n$$a=b$$\n\n" + five
        f = _Fakes()
        with caplog_warnings() as records:
            out = _run(m.card_payload_with_formula_images(
                text, render_batch=f.render_batch, upload_png=f.upload))
        assert out is None
        assert any("无法承载" in r.getMessage() for r in records)

    def test_upload_empty_key_logs_warning(self, m, monkeypatch):
        monkeypatch.setattr(m, "latex_to_unicode", lambda latex: "a=b")

        async def empty_upload(png):
            return ""

        f = _Fakes()
        with caplog_warnings() as records:
            out = _run(m.card_payload_with_formula_images(
                r"$$a=b$$", render_batch=f.render_batch, upload_png=empty_upload))
        assert any("非法 key" in r.getMessage() for r in records)
        content = "".join(e.get("content", "") for e in elements_of(out) if e["tag"] == "markdown")
        assert "$$" not in content and "a=b" in content

    def test_non_dict_renderer_results_degrade_readably(self, m, monkeypatch):
        monkeypatch.setattr(m, "latex_to_unicode", lambda latex: "a=b")

        async def truthy_garbage(items):
            return [1, "x"]

        with caplog_warnings() as records:
            out = _run(m.card_payload_with_formula_images(
                r"$$a=b$$", render_batch=truthy_garbage, upload_png=_Fakes().upload))
        assert any("渲染失败" in r.getMessage() for r in records)
        content = "".join(e.get("content", "") for e in elements_of(out) if e["tag"] == "markdown")
        assert "$$" not in content and "a=b" in content

    def test_upload_non_string_key_warns(self, m, monkeypatch):
        monkeypatch.setattr(m, "latex_to_unicode", lambda latex: "a=b")

        async def weird_upload(png):
            return 5

        with caplog_warnings() as records:
            _run(m.card_payload_with_formula_images(
                r"$$a=b$$", render_batch=_Fakes().render_batch, upload_png=weird_upload))
        assert any("非法 key" in r.getMessage() for r in records)

    def test_payload_over_limit_logs_abandon_warning(self, m, monkeypatch):
        monkeypatch.setattr(m, "latex_to_unicode", lambda latex: "a=b")
        f = _Fakes()
        text = ("字" * 20000) + r" $$a=b$$"
        with caplog_warnings() as records:
            out = _run(m.card_payload_with_formula_images(
                text, render_batch=f.render_batch, upload_png=f.upload))
        assert out is None
        assert any("无法承载" in r.getMessage() for r in records)

    def test_malformed_renderer_shape_degrades_readably(self, m, monkeypatch):
        monkeypatch.setattr(m, "latex_to_unicode", lambda latex: "a=b")

        async def malformed(items):
            return {"oops": True}

        with caplog_warnings() as records:
            out = _run(m.card_payload_with_formula_images(
                r"$$a=b$$", render_batch=malformed, upload_png=_Fakes().upload))
        assert any("非法结构" in r.getMessage() for r in records)
        content = "".join(e.get("content", "") for e in elements_of(out) if e["tag"] == "markdown")
        assert "$$" not in content and "a=b" in content

    def test_no_warning_on_happy_path(self, m, monkeypatch):
        monkeypatch.setattr(m, "latex_to_unicode", lambda latex: "u")
        f = _Fakes()
        with caplog_warnings() as records:
            _run(m.card_payload_with_formula_images(
                r"内积 $a$ 与 $$a=b$$", render_batch=f.render_batch, upload_png=f.upload))
        assert records == []


# ---------------------------------------------------------------------------
# ⑦ 块级失败回退：Unicode 文本优先，转换不可用才源码（不再裸露 $$...$$）
# ---------------------------------------------------------------------------


class TestBlockFallback:
    def test_block_failure_uses_unicode_text(self, m, monkeypatch):
        monkeypatch.setattr(m, "latex_to_unicode", lambda latex: "a=b")
        f = _Fakes(render_ok=False)
        out = _run(m.card_payload_with_formula_images(
            r"结论：$$a=b$$ 完毕", render_batch=f.render_batch, upload_png=f.upload))
        elements = elements_of(out)
        content = "".join(e.get("content", "") for e in elements if e["tag"] == "markdown")
        assert "a=b" in content and "$$" not in content
        assert all(e["tag"] != "img" for e in elements)

    def test_block_failure_without_conversion_keeps_source(self, m, monkeypatch):
        monkeypatch.setattr(m, "latex_to_unicode", lambda latex: None)
        f = _Fakes(render_ok=False)
        out = _run(m.card_payload_with_formula_images(
            r"结论：$$a=b$$ 完毕", render_batch=f.render_batch, upload_png=f.upload))
        content = "".join(e.get("content", "") for e in elements_of(out) if e["tag"] == "markdown")
        assert "$$a=b$$" in content

    def test_block_success_still_renders_image(self, m):
        f = _Fakes()
        out = _run(m.card_payload_with_formula_images(
            r"$$a=b$$", render_batch=f.render_batch, upload_png=f.upload))
        assert any(e["tag"] == "img" for e in elements_of(out))


# ---------------------------------------------------------------------------
# ⑥ 文本回退保真：pylatexenc 对未知命令**不报错**，而是拼参数静默输出 ——
#    \dfrac{1}{2} → "12"、\binom{n}{k} → "nk"（2026-11-30 review 的生产事故：
#    行内 $\dfrac{1}{2}$ 显示成 12 且零 WARNING）。文本路径必须先归一化
#    （normalize_latex）+ 结构性改写（latex_for_text），而结构性改写**只属于
#    文本路径** —— mathtext 原生支持 \frac/\binom/\sqrt[n]，改写进渲染路径
#    会把渲染图弄坏。
# ---------------------------------------------------------------------------


class TestTextFallbackFidelity:
    @pytest.mark.parametrize(
        "raw, want",
        [
            (r"\dfrac{1}{2}", "1/2"),
            (r"\tfrac{1}{2}", "1/2"),          # 经 normalize（\tfrac→\frac）
            (r"\frac{1}{2}", "1/2"),
            (r"\dfrac{x}{y}", "x/y"),
            (r"\frac{a+b}{c+d}", "(a+b)/(c+d)"),  # 不加括号 → a+b/c+d 读错
            (r"\frac{\partial L}{\partial \theta}", "∂L/∂θ"),
            (r"\binom{n}{k}", "C(n,k)"),
            (r"\sqrt[3]{x}", "(x)^(1/3)"),
            (r"\sqrt{x^2+1}", "√(x^2+1)"),
            (r"a\implies b", "a⟹b"),          # 经 normalize（\Longrightarrow）
        ],
    )
    def test_text_fallback_preserves_math(self, m, raw, want):
        pytest.importorskip("pylatexenc")
        assert m.latex_for_text(raw) == want

    def test_cases_keeps_structure(self, m):
        pytest.importorskip("pylatexenc")
        out = m.latex_for_text(r"\begin{cases} a & b\\ c & d\end{cases}")
        assert out == "{a, b; c, d}"

    def test_aligned_keeps_rows(self, m):
        pytest.importorskip("pylatexenc")
        out = m.latex_for_text(r"\begin{aligned} x &= 1\\ y &= 2\end{aligned}")
        assert out == "{x = 1; y = 2}"

    def test_escaped_ampersand_survives_normalize(self, m):
        # normalize 会把 a\&b 改写成 a\text{&}b，而 pylatexenc 对 \text{&}
        # 输出空串 —— 文本路径必须把它换回 \& 才能保住 &。
        pytest.importorskip("pylatexenc")
        assert m.latex_for_text(r"a\&b") == "a&b"

    def test_fallback_text_normalizes_before_converting(self, m):
        pytest.importorskip("pylatexenc")
        md = "学习率 $\\tfrac{1}{2}$"
        span = m.extract_formula_spans(md)[0]
        assert m._fallback_text(md, span, span["latex"]) == "1/2"

    def test_table_cell_dfrac_correct_and_silent(self, m):
        # 行内/表格转文本是预期行为（不是失败）：内容必须对，且不得告警。
        pytest.importorskip("pylatexenc")
        f = _Fakes(render_ok=False)
        md = "| 式 | 含义 |\n|---|---|\n| $\\dfrac{1}{2}$ | 一半 |"
        with caplog_warnings() as records:
            out = _run(m.card_payload_with_formula_images(
                md, render_batch=f.render_batch, upload_png=f.upload))
        content = "".join(e.get("content", "") for e in elements_of(out) if e["tag"] == "markdown")
        assert "1/2" in content
        assert records == []

    def test_text_rewrites_never_reach_renderer(self, m):
        # \binom / \sqrt[n] 必须以归一化后的原样交给渲染器（图要真渲染）——
        # 结构性改写只属于文本回退路径。
        f = _Fakes()
        md = r"结论 $$\binom{n}{k}+\sqrt[3]{x}$$ 完"
        _run(m.card_payload_with_formula_images(
            md, render_batch=f.render_batch, upload_png=f.upload))
        sent = [item["latex"] for item in f.items]
        assert any(r"\binom{n}{k}" in s and r"\sqrt[3]{x}" in s for s in sent)

    def test_unparsable_construct_passes_through(self, m):
        # fail-safe：改写器不认识的构造原样交给 pylatexenc，不发明语法。
        pytest.importorskip("pylatexenc")
        out = m.latex_for_text(r"\frac{a+b}")
        assert out == "a+b"


# ---------------------------------------------------------------------------
# 缓存写盘可观测性：save 失败打 WARNING（仍不抛异常），load 保持静默
# ---------------------------------------------------------------------------


class TestCacheSaveObservability:
    def test_save_failure_logs_warning_and_cleans_tmp(self, m, tmp_path, monkeypatch):
        target = tmp_path / "cache.json"
        target.write_text("{}", encoding="utf-8")

        def _boom(*_a, **_k):
            raise OSError("Resource deadlock would occur")

        monkeypatch.setattr(m.os, "replace", _boom)
        with caplog_warnings() as records:
            m.save_latex_image_cache(str(target), {"k": {"key": "img", "width": 1, "height": 1}})
        assert any("公式缓存" in str(r) for r in records), [str(r) for r in records]
        assert not (tmp_path / "cache.json.tmp").exists()

    def test_save_mkdir_failure_logs_warning(self, m, tmp_path):
        blocker = tmp_path / "notadir"
        blocker.write_text("x", encoding="utf-8")
        target = blocker / "cache.json"  # 父路径是文件 → makedirs 失败
        with caplog_warnings() as records:
            m.save_latex_image_cache(str(target), {"k": {"key": "img"}})
        assert any("公式缓存" in str(r) for r in records), [str(r) for r in records]

    def test_load_missing_file_stays_silent(self, m, tmp_path):
        with caplog_warnings() as records:
            assert m.load_latex_image_cache(str(tmp_path / "nope.json")) == {}
        assert records == []


# ---------------------------------------------------------------------------
# ⑧ 缓存键与渲染入参：归一化后的 LaTeX 才是唯一依据
# ---------------------------------------------------------------------------


class TestBuilderSizeGuard:
    def test_non_positive_dims_emit_no_size(self, m):
        pytest.importorskip("pylatexenc")
        text = r"$$a=b$$"
        spans = m.extract_formula_spans(text)
        for bad in ({"key": "img", "width": "abc", "height": "def"},
                    {"key": "img", "width": 0, "height": 0},
                    {"key": "img", "width": True, "height": 1},
                    {"key": "img", "width": -1, "height": 5},
                    {"key": "img"}):
            payload = m.build_formula_card_payload(text, spans, {0: bad})
            img = next(e for e in elements_of(payload) if e["tag"] == "img")
            assert "size" not in img, bad


class TestNormalizedPipeline:
    def test_renderer_receives_normalized_latex(self, m):
        f = _Fakes()
        _run(m.card_payload_with_formula_images(
            r"$$\lvert x\rvert$$", render_batch=f.render_batch, upload_png=f.upload))
        assert f.items and f.items[0]["latex"] == "| x|"

    def test_cache_key_uses_normalized_latex(self, m, monkeypatch):
        monkeypatch.setattr(m, "latex_to_unicode", lambda latex: None)
        seeded = m.formula_cache_key("block", "| x|")
        cache = {seeded: {"key": "img_seed", "width": 100, "height": 40}}
        f = _Fakes()
        out = _run(m.card_payload_with_formula_images(
            r"$$\lvert x\rvert$$", render_batch=f.render_batch, upload_png=f.upload, cache=cache))
        assert f.render_calls == 0 and f.upload_calls == 0
        assert any(e.get("img_key") == "img_seed" for e in elements_of(out))

    def test_reported_formula_end_to_end(self, m):
        # 2026-11-24 生产事故的原公式：归一化后必须真的去渲染，并产出 img 元素。
        f = _Fakes()
        text = r"统一公式：$$\lvert \text{轨道}(x)\rvert=\frac{\lvert G\rvert}{\lvert \mathrm{Stab}(x)\rvert}$$"
        out = _run(m.card_payload_with_formula_images(
            text, render_batch=f.render_batch, upload_png=f.upload))
        assert f.items[0]["latex"] == (
            r"| \text{轨道}(x)|=\frac{| G|}{| \mathrm{Stab}(x)|}")
        assert any(e["tag"] == "img" for e in elements_of(out))

    def test_cache_write_uses_normalized_key(self, m):
        f = _Fakes()
        cache = {}
        _run(m.card_payload_with_formula_images(
            r"$$\lvert x\rvert$$", render_batch=f.render_batch, upload_png=f.upload, cache=cache))
        assert m.formula_cache_key("block", "| x|") in cache
        assert m.formula_cache_key("block", r"\lvert x\rvert") not in cache


def elements_of(payload):
    return json.loads(payload)["body"]["elements"]


# ---------------------------------------------------------------------------
# 子进程渲染器协议（用假渲染脚本在宿主机全链路验证）
# ---------------------------------------------------------------------------

_FAKE_RENDERER = '''#!/usr/bin/env python3
import json, os, struct, sys

outdir = None
args = sys.argv[1:]
if "--outdir" in args:
    outdir = args[args.index("--outdir") + 1]
payload = json.loads(sys.stdin.read() or "{}")
results = []
for i, item in enumerate(payload.get("items", [])):
    if item.get("latex") == "boom":
        results.append({"index": i, "ok": False, "error": "mathtext parse error"})
        continue
    png = bytes.fromhex(
        "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
        "0000000d4944415478da63f8cfc0f01f00050001ff9d5a1d1d0000000049454e44ae426082")
    with open(os.path.join(outdir, f"{i}.png"), "wb") as fh:
        fh.write(png)
    results.append({"index": i, "ok": True, "width": 200, "height": 60})
print(json.dumps({"results": results}))
'''


class TestSubprocessRenderer:
    def test_protocol_roundtrip_with_fake_script(self, m, tmp_path):
        script = tmp_path / "fake-render.py"
        script.write_text(_FAKE_RENDERER)
        render = m.make_subprocess_renderer(sys_executable(), str(script))
        items = [{"kind": "inline", "latex": "a+b", "font_size": 7.5, "dpi": 90, "pad": 0.15},
                 {"kind": "block", "latex": "boom", "font_size": 26, "dpi": 200, "pad": 0.15}]
        results = _run(render(items))
        assert results[0]["ok"] is True and results[0]["png"]
        assert results[0]["width"] == 200 and results[0]["height"] == 60
        assert results[1]["ok"] is False and "parse error" in results[1]["error"]

    def test_missing_script_yields_per_item_failure(self, m, tmp_path):
        render = m.make_subprocess_renderer(sys_executable(), str(tmp_path / "nope.py"))
        results = _run(render([{"kind": "inline", "latex": "a", "font_size": 7.5, "dpi": 90, "pad": 0.15}]))
        assert results[0]["ok"] is False and results[0]["error"]


def sys_executable():
    import sys
    return sys.executable
