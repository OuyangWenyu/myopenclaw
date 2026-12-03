#!/usr/bin/env python3
# [myopenclaw] LaTeX → PNG renderer for the Feishu formula pipeline.
#
# Runs as a SUBPROCESS of the Hermes gateway (see make_subprocess_renderer in
# docker/hermes/feishu_markdown_card.py) so matplotlib never loads into the
# gateway process itself. One process per message batch; matplotlib's import
# cost is paid once per batch, not once per formula.
#
# Protocol:
#   argv:  --outdir DIR
#   stdin: {"items": [{"kind": "inline"|"block", "latex": str,
#                      "font_size": float, "dpi": int, "pad": float}]}
#   stdout: {"results": [{"index": i, "ok": true, "width": int, "height": int}
#                        | {"index": i, "ok": false, "error": str}]}
#   side effect: DIR/{i}.png for every ok item.
#   Per-item failures never fail the batch (exit 0 unless the payload itself is
#   unreadable); render parameters come from the caller (single source of truth
#   lives in feishu_markdown_card.py and rides in the JSON).
#
# Failure semantics (2026-11-24): an item MUST NOT silently render boxes. CJK
# formulas switch the mathtext fontset to WenQuanYi Zen Hei (CM has no CJK
# glyphs); if that font is missing, or matplotlib substitutes any dummy glyph,
# the item returns ok=false with the reason so the caller can log a WARNING and
# degrade to readable Unicode text.

import argparse
import json
import logging
import os
import re
import struct
import sys
import warnings

# CJK formulas need a font that actually has CJK glyphs: Computer Modern has
# none, and mathtext silently substitutes "dummy symbols" (2026-11-24: a
# \text{轨道} formula rendered as boxes while the pipeline reported success).
# The base image ships WenQuanYi Zen Hei; mathtext "custom" fontset can use it
# with the usual cm fallback for symbols. Emit a hard per-item error if the
# font is missing or any glyph is substituted — the caller logs a WARNING and
# falls back to readable Unicode text instead of shipping boxes.
CJK_FONT = "WenQuanYi Zen Hei"
# Only CJK-family scripts switch to the custom fontset: Computer Modern has no
# glyphs for them (dummy boxes), while typographic Latin-1 (°, ±, ×, é …) stays
# on cm so mixed formulas keep the TeX italic look. A glyph the chosen font still
# lacks is a HARD error (see _assert_no_dummy_glyphs) — e.g. emoji fails loudly
# instead of shipping boxes.
_WIDE_SCRIPT_RE = re.compile(
    "[\u1100-\u11ff\u2e80-\u303f\u3040-\u30ff\u3100-\u31ff"
    "\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff"
    "\uff00-\uffef\U00020000-\U0002FA1F]")
_CJK_FONT_CACHE = {}


def _cjk_font_available() -> bool:
    if "ok" not in _CJK_FONT_CACHE:
        try:
            from matplotlib import font_manager

            font_manager.findfont(CJK_FONT, fallback_to_default=False)
            _CJK_FONT_CACHE["ok"] = True
        except Exception:
            _CJK_FONT_CACHE["ok"] = False
    return bool(_CJK_FONT_CACHE["ok"])


def _mathtext_rc(latex: str) -> dict:
    if not _WIDE_SCRIPT_RE.search(latex):
        return {"mathtext.fontset": "cm"}
    if not _cjk_font_available():
        raise RuntimeError(f"CJK formula but no CJK font ({CJK_FONT})")
    return {
        "mathtext.fontset": "custom",
        "mathtext.rm": CJK_FONT,
        # All custom faces stay on WQY: it/bf must cover the SAME script as rm,
        # otherwise bare CJK written inside math (\sqrt{轨道}, \mathbf{轨道},
        # even $轨道$) hits a font with no CJK glyphs and the whole formula fails.
        # Trade-off: Latin variables in CJK formulas render upright (WQY has no
        # italic face) — correctness of CJK beats the italic look here.
        "mathtext.it": CJK_FONT,
        "mathtext.bf": CJK_FONT,
        "mathtext.cal": CJK_FONT,
        "mathtext.sf": CJK_FONT,
        "mathtext.tt": CJK_FONT,
        "mathtext.fallback": "cm",
    }


def _assert_no_dummy_glyphs(caught, log_messages=()) -> None:
    # matplotlib logs missing-glyph substitutions through ``matplotlib.mathtext``
    # (WARNING), and some versions emit a UserWarning instead — catch both.
    texts = [str(getattr(w, "message", w)) for w in caught] + list(log_messages)
    for message in texts:
        if "does not have a glyph" in message or "dummy symbol" in message:
            raise RuntimeError(f"mathtext missing glyph: {message[:160]}")


class _GlyphWarningCollector(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.messages = []

    def emit(self, record) -> None:  # noqa: D102 - minimal handler
        try:
            self.messages.append(record.getMessage())
        except Exception:
            pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Render LaTeX formulas to PNG (matplotlib mathtext)")
    parser.add_argument("--outdir", required=True)
    args = parser.parse_args()

    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except Exception as exc:
        print(json.dumps({"results": [], "error": f"invalid stdin JSON: {exc}"}))
        return 0
    items = payload.get("items") or []

    results = []
    try:
        import io

        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib import rcParams

        # Computer Modern — the TeX look the user approved in the sizing probe.
        # CJK formulas switch to the custom (WenQuanYi) fontset per item.
        rcParams["mathtext.fontset"] = "cm"
        # findfont weight-fallback chatter is noise, not a rendering failure.
        logging.getLogger("matplotlib.font_manager").setLevel(logging.ERROR)
    except Exception as exc:
        for i in range(len(items)):
            results.append({"index": i, "ok": False, "error": f"matplotlib unavailable: {exc}"[:300]})
        print(json.dumps({"results": results}))
        return 0

    def _render_inline_canvas(path, latex, font_size, dpi, pad, canvas_width, margin_x, margin_y):
        # The Feishu client normalizes INLINE image display width: narrow images get
        # upscaled (blurry + huge). Diagnostic card verdict (2026-10-14): a canvas
        # matching the client's display width (~600px) renders 1:1 and normal. So:
        # tight-render in memory, then compose centered on the fixed-width canvas.
        fig = plt.figure(figsize=(0.01, 0.01), dpi=dpi)
        try:
            fig.patch.set_facecolor("white")
            fig.text(0, 0, f"${latex}$", fontsize=font_size, color="#1f2329")
            buf = io.BytesIO()
            fig.savefig(buf, format="png", dpi=dpi, bbox_inches="tight", pad_inches=0, facecolor="white")
        finally:
            plt.close(fig)
        buf.seek(0)
        tight = plt.imread(buf, format="png")
        glyph_h, glyph_w = tight.shape[0], tight.shape[1]
        out_w = max(canvas_width, glyph_w + 2 * margin_x)
        out_h = glyph_h + 2 * margin_y
        canvas = plt.figure(figsize=(out_w / dpi, out_h / dpi), dpi=dpi)
        try:
            canvas.patch.set_facecolor("white")
            axes = canvas.add_axes((0, 0, 1, 1))
            axes.set_axis_off()
            axes.imshow(tight, extent=(margin_x, margin_x + glyph_w, margin_y, margin_y + glyph_h))
            axes.set_xlim(0, out_w)
            axes.set_ylim(0, out_h)
            canvas.savefig(path, dpi=dpi, facecolor="white")
        finally:
            plt.close(canvas)

    for i, item in enumerate(items):
        try:
            latex = str(item.get("latex") or "")
            if not latex.strip():
                raise ValueError("empty latex")
            font_size = float(item.get("font_size") or 20)
            dpi = int(item.get("dpi") or 200)
            pad = item.get("pad")
            pad = 0.15 if pad is None else float(pad)
            kind = str(item.get("kind") or "block")

            path = os.path.join(args.outdir, f"{i}.png")
            glyph_log = _GlyphWarningCollector()
            root_logger = logging.getLogger()
            root_logger.addHandler(glyph_log)
            try:
                with matplotlib.rc_context(_mathtext_rc(latex)):
                    with warnings.catch_warnings(record=True) as caught:
                        warnings.simplefilter("always")
                        if kind == "inline" and item.get("canvas_width"):
                            _render_inline_canvas(path, latex, font_size, dpi, pad,
                                                  int(item["canvas_width"]),
                                                  int(item.get("canvas_margin_x") or 24),
                                                  int(item.get("canvas_margin_y") or 8))
                        else:
                            fig = plt.figure(figsize=(0.01, 0.01), dpi=dpi)
                            try:
                                fig.patch.set_facecolor("white")
                                fig.text(0, 0, f"${latex}$", fontsize=font_size, color="#1f2329")
                                fig.savefig(path, dpi=dpi, bbox_inches="tight",
                                            pad_inches=pad, facecolor="white")
                            finally:
                                plt.close(fig)
            finally:
                root_logger.removeHandler(glyph_log)
            _assert_no_dummy_glyphs(caught, glyph_log.messages)

            with open(path, "rb") as fh:
                header = fh.read(24)
            width, height = struct.unpack(">II", header[16:24])
            results.append({"index": i, "ok": True, "width": width, "height": height})
        except Exception as exc:
            results.append({"index": i, "ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]})

    print(json.dumps({"results": results}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
