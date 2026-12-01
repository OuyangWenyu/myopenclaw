# [myopenclaw] Feishu markdown → Card JSON 2.0 payload builder + LaTeX→image pipeline.
#
# This file is inlined VERBATIM into
# plugins/platforms/feishu/adapter.py by docker/hermes/patch-feishu.py
# at image build time (between sentinel comments), so keep it:
#   - stdlib-only and self-contained (imports allowed; duplicates are harmless)
#   - free of identifiers that collide with adapter.py (the patch script only
#     hard-codes two upstream names — verify new top-level names manually)
#   - without a module docstring / __all__ (it lands mid-file, not as a module)
#
# Two features:
#   1. Card rendering: Feishu's ``post`` + ``md`` renderer degrades headings/lists
#      and shows GFM tables as raw pipe source; Card JSON 2.0's markdown component
#      renders them properly (headings sized, lists bulleted, real tables — max 4
#      per component, ≤5 data rows shown + pagination). Upstream PRs #21000/#29630
#      are unmerged.
#   2. LaTeX formulas: Feishu IM messages (post AND cards) never render formulas —
#      ``$...$``/``$$...$$`` stay source text (verified live 2026-10-14; KaTeX is a
#      Docs-only capability). The only true-render path is formula→image: render
#      PNG via matplotlib mathtext (subprocess, see docker/hermes/render-formula.py),
#      upload via the adapter's image API, and embed as standalone ``img``
#      elements (``size`` gives exact display px; 320px-wide-equivalent scale).
#      Block formulas (``$$...$$``) only. Inline formulas become Unicode text
#      via pylatexenc (``\eta`` → ``η``, ``\langle`` → ``⟨``): the 600px canvas
#      needed to dodge client upscaling cannot sit inside a chat line, so every
#      inline image forced a line break (2026-11-10).
#      ``FEISHU_LATEX_INLINE_IMAGE=1`` opts back into inline ``![](image_key)``.
#
# Tests: tests/test_feishu_markdown_card.py (card builder + patch script),
#        tests/test_feishu_latex.py (formula parsing/substitution/orchestration).

import hashlib
import json
import logging
import os
import re

# Env kill switches: unset / "" / 1 / on / yes / true → enabled; 0 / off / false / no / disabled → off.
MARKDOWN_CARD_ENV = "FEISHU_MARKDOWN_CARD"
LATEX_IMAGE_ENV = "FEISHU_LATEX_IMAGE"
# Feishu card payload cap is ~30KB; stay under it (upstream PR #21000 uses 28000).
MARKDOWN_CARD_MAX_BYTES = 28000
# Max tables per markdown component (Feishu doc: 单个富文本组件中最多可放置四个表格).
MARKDOWN_CARD_MAX_TABLES = 4

_CARD_DISABLED_VALUES = frozenset({"0", "off", "false", "no", "disabled"})
# A GFM table separator row: ``|---|---|``, ``--- | ---`` or ``| :--- | ---: |``
# (leading/trailing pipes are OPTIONAL in GFM). Anchored to its own line and
# requiring both a pipe and a dash, so ``---`` (hr) or ``a | b`` (text) don't match.
_GFM_TABLE_SEP_RE = re.compile(r"^\s*(?=[^\n]*\|)(?=[^\n]*-)[|:\-\s]+$", re.MULTILINE)
# Fenced code blocks (``` or ~~~) — tables/formulas inside are literal text.
_FENCED_BLOCK_RE = re.compile(r"^(```|~~~).*?^\1", re.MULTILINE | re.DOTALL)


def markdown_cards_enabled(env=None):
    # env parameter injection keeps this testable without mutating os.environ.
    value = (os.environ if env is None else env).get(MARKDOWN_CARD_ENV, "")
    return str(value).strip().lower() not in _CARD_DISABLED_VALUES


def latex_images_enabled(env=None):
    value = (os.environ if env is None else env).get(LATEX_IMAGE_ENV, "")
    return str(value).strip().lower() not in _CARD_DISABLED_VALUES


# Inline formulas default to SOURCE TEXT: a rendered inline formula is a
# 600px-wide canvas which cannot sit inside a chat line.
# Non-silent by design: every render/upload failure logs a WARNING (see
# _LATEX_LOG) and degrades to readable Unicode text, never to raw ``$$...$$``.
_LATEX_LOG = logging.getLogger(__name__)
LATEX_INLINE_IMAGE_ENV = "FEISHU_LATEX_INLINE_IMAGE"
_LATEX_INLINE_ENABLED_VALUES = frozenset({"1", "on", "yes", "true", "enabled"})


def latex_inline_images_enabled(env=None):
    value = (os.environ if env is None else env).get(LATEX_INLINE_IMAGE_ENV, "")
    return str(value).strip().lower() in _LATEX_INLINE_ENABLED_VALUES


def _count_gfm_tables(text):
    return len(_GFM_TABLE_SEP_RE.findall(_FENCED_BLOCK_RE.sub("", text)))


def build_markdown_card_payload(markdown, env=None):
    # Card JSON 2.0 payload for a markdown reply, or None to keep the legacy
    # post/text path. Never raises — a builder bug must degrade, not drop the message.
    try:
        if not markdown_cards_enabled(env):
            return None
        if not isinstance(markdown, str) or not markdown.strip():
            return None
        if _count_gfm_tables(markdown) > MARKDOWN_CARD_MAX_TABLES:
            return None
        payload = json.dumps(
            {
                "schema": "2.0",
                # Card 2.0 requires update_multi=true (飞书文档: 暂时仅支持设为 true).
                "config": {"update_multi": True},
                "body": {"elements": [{"tag": "markdown", "content": markdown}]},
            },
            ensure_ascii=False,
        )
        if len(payload.encode("utf-8")) > MARKDOWN_CARD_MAX_BYTES:
            return None
        return payload
    except Exception:
        return None


# ---------------------------------------------------------------------------
# LaTeX formula extraction / card assembly.
#
# Pandoc-style rules for ``$...$``: the opening ``$`` must not be followed by
# whitespace or another ``$`` (and not be backslash-escaped); the closing ``$``
# must not be preceded by whitespace and must not be followed by a digit
# (rejects "$100 and $200" / "$5 to $10" currency). ``$$...$$`` is block math
# (may span lines). Spans inside fenced code blocks and inline code are ignored
# (``$HOME`` etc. must not be touched).
# ---------------------------------------------------------------------------

_BLOCK_MATH_RE = re.compile(r"\$\$(?!\$)(.+?)(?<!\$)\$\$", re.DOTALL)
_INLINE_MATH_RE = re.compile(r"(?<![\\$])\$(?![\s$])([^\n$]*?[^\s$])\$(?![$\d])")
_INLINE_CODE_MASK_RE = re.compile(r"`[^`\n]*`")

# Render parameters (single source of truth; passed to render-formula.py per item).
# Inline: the Feishu client normalizes inline-image display width — narrow images
# get upscaled (blurry + huge; verified 2026-10-14 with a diagnostic card: a
# 600px-wide canvas rendered normal, 77/107px ones were blurry). So inline
# formulas render onto a fixed ~600px canvas (glyph centered, 2x dpi).
INLINE_RENDER_FONT_SIZE = 7.5
INLINE_RENDER_DPI = 180
INLINE_CANVAS_WIDTH = 600
INLINE_CANVAS_MARGIN_X = 24
INLINE_CANVAS_MARGIN_Y = 8
# Block: renders at 622px-wide for the reference formula; display scale picks the
# user-chosen 320px width for that reference (glyph size stays constant across formulas).
BLOCK_RENDER_FONT_SIZE = 26
BLOCK_RENDER_DPI = 200
RENDER_PAD_INCHES = 0.15
BLOCK_DISPLAY_SCALE_NUM = 320
BLOCK_DISPLAY_SCALE_DEN = 622
BLOCK_DISPLAY_MAX_WIDTH = 1000  # Feishu img size cap
# Bump when any render parameter changes — invalidates the image-key cache.
# v3: rendered LaTeX is NORMALIZED first (\lvert → |, \boxed → content, …) and
# CJK formulas switch to a CJK-capable mathtext fontset, so old image_keys no
# longer describe what the same source would render to.
LATEX_RENDER_PARAMS_VERSION = "v3-normalize-cjk"
# Subprocess renderer (present in the image; see docker/hermes/Dockerfile).
LATEX_RENDER_PYTHON = "/opt/hermes/.venv/bin/python3"
LATEX_RENDER_SCRIPT = "/opt/hermes/scripts/render-formula.py"
# Persistent image-key cache (survives container recreation; image_keys are
# server-side resources valid across restarts).
LATEX_IMAGE_CACHE_PATH = "/opt/data/.cache/feishu-latex.json"
# Lazy pylatexenc converter (installed in the image); inline math → Unicode text.
_LATEX_TEXT_CONVERTER = None


def _mask_code_spans(markdown):
    masked = list(markdown)

    def _blank(a, b):
        for i in range(a, b):
            if masked[i] != "\n":
                masked[i] = " "

    for match in _FENCED_BLOCK_RE.finditer(markdown):
        _blank(match.start(), match.end())
    interim = "".join(masked)
    for match in _INLINE_CODE_MASK_RE.finditer(interim):
        _blank(match.start(), match.end())
    return "".join(masked)


def extract_formula_spans(markdown):
    # [{"kind": "inline"|"block", "latex": str, "start": int, "end": int}] in source order.
    # Never raises; returns [] on any problem.
    spans = []
    try:
        if not isinstance(markdown, str) or "$" not in markdown:
            return spans
        masked = _mask_code_spans(markdown)
        for match in _BLOCK_MATH_RE.finditer(masked):
            latex = markdown[match.start() + 2:match.end() - 2].strip()
            if latex:
                spans.append({"kind": "block", "latex": latex,
                              "start": match.start(), "end": match.end()})
        if spans:
            chars = list(masked)
            for span in spans:
                for i in range(span["start"], span["end"]):
                    chars[i] = " "
            masked = "".join(chars)
        for match in _INLINE_MATH_RE.finditer(masked):
            spans.append({"kind": "inline", "latex": markdown[match.start() + 1:match.end() - 1],
                          "start": match.start(), "end": match.end()})
        spans.sort(key=lambda s: s["start"])
        return spans
    except Exception:
        return []


def latex_to_unicode(latex):
    # LaTeX math → Unicode text approximation for INLINE formulas (never raises).
    # Feishu IM cannot render formulas, and an inline image is block-level (the
    # 600px canvas cannot sit inside a chat line), so inline math becomes text:
    # \eta=0.5 → η=0.5, \langle v,u\rangle → ⟨v,u⟩, \mathcal{L} → ℒ.
    # Returns None when pylatexenc is missing or conversion fails → source text.
    global _LATEX_TEXT_CONVERTER
    try:
        if not isinstance(latex, str) or not latex.strip():
            return None
        if _LATEX_TEXT_CONVERTER is None:
            from pylatexenc.latex2text import LatexNodes2Text

            _LATEX_TEXT_CONVERTER = LatexNodes2Text(math_mode="text")
        text = " ".join(_LATEX_TEXT_CONVERTER.latex_to_text(latex).split())
        return text or None
    except Exception:
        return None


def formula_cache_key(kind, latex):
    return hashlib.sha256(
        f"{LATEX_RENDER_PARAMS_VERSION}|{kind}|{latex}".encode("utf-8")
    ).hexdigest()


# ---------------------------------------------------------------------------
# LaTeX normalization (mathtext supports a SUBSET of LaTeX).
#
# The model writes real-world LaTeX: \lvert/\rvert (9 uses in one session),
# \text{中文}, \boxed, \big/\Big, \tfrac, \implies, \le/\ge. mathtext rejects
# most of them with ParseFatalException, and the old pipeline then kept the
# raw source text — indistinguishable from "the feature never ran". Rewrite
# those constructs to mathtext equivalents BEFORE rendering (and before the
# cache key) so coverage follows what models actually write.
#
# Pure string rewriting; never raises; idempotent. Constructs with no mathtext
# equivalent (\underbrace, \begin{aligned}, \\ ...) are left alone on purpose:
# the renderer fails them, the pipeline logs a WARNING and falls back to
# readable Unicode text.
# ---------------------------------------------------------------------------

_NORM_SIMPLE = (
    (re.compile(r"\\lvert(?![A-Za-z])"), "|"),
    (re.compile(r"\\rvert(?![A-Za-z])"), "|"),
    (re.compile(r"\\lVert(?![A-Za-z])"), r"\\Vert"),
    (re.compile(r"\\rVert(?![A-Za-z])"), r"\\Vert"),
    (re.compile(r"\\tfrac(?![A-Za-z])"), r"\\frac"),
    (re.compile(r"\\dfrac(?![A-Za-z])"), r"\\frac"),
    (re.compile(r"\\implies(?![A-Za-z])"), r"\\Longrightarrow"),
    (re.compile(r"\\iff(?![A-Za-z])"), r"\\Longleftrightarrow"),
    (re.compile(r"\\le(?![A-Za-z])"), r"\\leq"),
    (re.compile(r"\\ge(?![A-Za-z])"), r"\\geq"),
    (re.compile(r"\\operatorname\s*\*"), r"\\operatorname"),
    (re.compile(r"\\displaystyle(?![A-Za-z])"), ""),
    (re.compile(r"\\limits(?![A-Za-z])"), ""),
    # \big/\Big/\bigg/\Bigg + l/r/m variants are pure sizing hints.
    (re.compile(r"\\(?:Bigg|bigg|Big|big)(?:[lrm])?(?![A-Za-z])"), ""),
)

# \color{red}{x} → {x} (colour has no mathtext equivalent).
_NORM_COLOR_RE = re.compile(r"\\color\s*\{[^{}]*\}")
# Zero-width / bidi-format code points pasted around formulas (ZWSP, RLM, BOM …):
# CM has no glyphs for them, so one invisible char would fail the whole formula.
_NORM_INVISIBLE_RE = re.compile(
    r"[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff]")


def _unwrap_braced_command(latex, command):
    # Replace "\command{content}" with "content" using BALANCED braces (nested
    # groups such as \boxed{\frac{a}{b}} keep their inner content intact).
    # Anything malformed is left verbatim.
    marker = "\\" + command
    out = []
    i = 0
    while True:
        j = latex.find(marker, i)
        if j < 0:
            out.append(latex[i:])
            break
        if j > 0 and latex[j - 1] == "\\":
            # "\\boxed" is a line break followed by text — not the command.
            out.append(latex[i:j + 1])
            i = j + 1
            continue
        k = j + len(marker)
        if k < len(latex) and latex[k].isalpha():
            out.append(latex[i:k])
            i = k
            continue
        out.append(latex[i:j])
        while k < len(latex) and latex[k].isspace():
            k += 1
        if k >= len(latex) or latex[k] != "{":
            out.append(latex[j:k])  # no argument group — keep as-is
            i = k
            continue
        depth = 0
        start = k + 1
        end = -1
        while k < len(latex):
            if latex[k] == "{":
                depth += 1
            elif latex[k] == "}":
                depth -= 1
                if depth == 0:
                    end = k
                    break
            k += 1
        if end < 0:  # unbalanced — keep the rest verbatim
            out.append(latex[j:])
            i = len(latex)
            break
        out.append(latex[start:end])
        i = end + 1
    return "".join(out)


def _normalize_ampersands(latex):
    # \& has no mathtext meaning; inside \text{...} a plain "&" is legal, outside
    # it needs a \text wrapper (\text{&}). Idempotent: the wrapper contains a
    # plain "&", so a second pass is a no-op.
    out = []
    brace_stack = []  # True when the brace opened a \text group
    in_text = 0
    i = 0
    n = len(latex)
    while i < n:
        if latex.startswith("\\text{", i):
            out.append("\\text{")
            brace_stack.append(True)
            in_text += 1
            i += 6
            continue
        if latex.startswith("\\&", i):
            out.append("&" if in_text > 0 else "\\text{&}")
            i += 2
            continue
        ch = latex[i]
        if ch == "{":
            brace_stack.append(False)
            out.append(ch)
            i += 1
            continue
        if ch == "}":
            if brace_stack and brace_stack.pop():
                in_text = max(0, in_text - 1)
            out.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            out.append(latex[i:i + 2])
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def normalize_latex(latex):
    # Source LaTeX → the mathtext-supported subset of the same formula.
    try:
        if not isinstance(latex, str) or not latex:
            return latex
        text = _NORM_INVISIBLE_RE.sub("", latex)
        for _ in range(10):  # \boxed{\boxed{x}} nests; unwrap to a fixed point
            unwrapped = _unwrap_braced_command(text, "boxed")
            if unwrapped == text:
                break
            text = unwrapped
        text = _NORM_COLOR_RE.sub("", text)
        for pattern, replacement in _NORM_SIMPLE:
            text = pattern.sub(replacement, text)
        text = _normalize_ampersands(text)
        return text
    except Exception:
        return latex


# ---------------------------------------------------------------------------
# Text-path structural rewrites (fallback-to-Unicode only).
#
# pylatexenc does NOT fail on commands it does not know — it silently
# concatenates their arguments: \dfrac{1}{2} → "12", \binom{n}{k} → "nk",
# \frac{a+b}{c+d} → "a+b/c+d" (2026-11-30 review: inline $\dfrac{1}{2}$ was
# shown as "12" with zero warnings). Rewrite the constructs whose text form
# needs structure (parentheses, C(n,k), root index) BEFORE conversion.
#
# These rewrites MUST NOT enter the render path: mathtext renders \frac,
# \binom and \sqrt[n] natively, so rewriting there would degrade the image.
# ``latex_for_text`` is therefore the only caller, and render/cache keys keep
# using ``normalize_latex`` alone.
# ---------------------------------------------------------------------------

# If a \frac argument contains any of these (at any depth), parenthesize it —
# redundant parens are harmless, a missing one changes the value.
_FRAC_OP_CHARS = frozenset("+-=<>")
_FRAC_OP_TOKENS = (r"\pm", r"\mp", r"\cdot", r"\times", r"\div", r"\cup", r"\cap", r"\to")
_TEXT_REWRITE_MAX_PASSES = 10

# Piecewise/multi-line environments pylatexenc flattens into "a b c d".
_MATH_ENV_RE = re.compile(r"\\begin\{(cases|aligned|alignedat)\}(.*?)\\end\{\1\}", re.DOTALL)
# "&" with its surrounding spaces: column separator in cases, alignment anchor in aligned.
_ENV_AMP_RE = re.compile(r"\s*&\s*")

# pylatexenc understands \lvert/\rvert but the normalizer already maps them to
# a literal "|", which pylatexenc then spaces out ("| X|"). Map them to \vert
# FIRST so the text path keeps tight bars ("|X|"); normalize still handles them
# for rendering (mathtext has no \lvert).
_TEXT_VERT_RE = re.compile(r"\\([lr])(vert|Vert)(?![A-Za-z])")


def _take_braced(text, i):
    # text[i] must be "{"; return (content, next_index) with BALANCED braces,
    # or None when malformed. Skips leading whitespace (LaTeX allows "x {1}").
    n = len(text)
    while i < n and text[i].isspace():
        i += 1
    if i >= n or text[i] != "{":
        return None
    depth = 0
    start = i + 1
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2  # escaped char (e.g. \{ ) — never a group boundary
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:i], i + 1
        i += 1
    return None


def _needs_parens(latex):
    if any(ch in _FRAC_OP_CHARS for ch in latex):
        return True
    return any(tok in latex for tok in _FRAC_OP_TOKENS)


_FRAC_CMD_RE = re.compile(r"\\frac(?![A-Za-z])")


def _rewrite_fracs(latex):
    # \frac{A}{B} → A/B, parenthesizing arguments that contain operators.
    # Malformed args: drop the command token and keep the content — leaving it
    # verbatim makes pylatexenc emit its literal macro body ("%s/%s…").
    # Each pass rewrites one \frac, so nested \frac{\frac{a}{b}}{c} converges.
    for _ in range(_TEXT_REWRITE_MAX_PASSES):
        match = _FRAC_CMD_RE.search(latex)
        if match is None:
            return latex
        first = _take_braced(latex, match.end())
        second = _take_braced(latex, first[1]) if first is not None else None
        if second is None:
            latex = latex[:match.start()] + latex[match.end():]
            continue
        num, den = first[0], second[0]
        a = f"({num})" if _needs_parens(num) else num
        b = f"({den})" if _needs_parens(den) else den
        latex = latex[:match.start()] + f"{a}/{b}" + latex[second[1]:]
    return latex


_BINOM_CMD_RE = re.compile(r"\\binom(?![A-Za-z])")
_SQRT_INDEX_RE = re.compile(r"\\sqrt\s*\[([^\[\]]+)\]")


def _rewrite_binom(latex):
    # \binom{A}{B} → C(A,B) — pylatexenc would otherwise emit "AB".
    for _ in range(_TEXT_REWRITE_MAX_PASSES):
        match = _BINOM_CMD_RE.search(latex)
        if match is None:
            return latex
        first = _take_braced(latex, match.end())
        second = _take_braced(latex, first[1]) if first is not None else None
        if second is None:
            latex = latex[:match.start()] + latex[match.end():]
            continue
        latex = latex[:match.start()] + f"C({first[0]},{second[0]})" + latex[second[1]:]
    return latex


def _rewrite_sqrt_index(latex):
    # \sqrt[N]{X} → (X)^(1/N) — pylatexenc drops the index ("√(x)" for a cube root).
    # Plain \sqrt{X} is left alone (pylatexenc already gives "√(X)").
    for _ in range(_TEXT_REWRITE_MAX_PASSES):
        match = _SQRT_INDEX_RE.search(latex)
        if match is None:
            return latex
        braced = _take_braced(latex, match.end())
        if braced is None:
            # Index without a braced radicand ("\sqrt[3]x") — drop the whole
            # token; the content after it is kept verbatim (fail-safe).
            latex = latex[:match.start()] + latex[match.end():]
            continue
        latex = latex[:match.start()] + f"({braced[0]})^(1/{match.group(1)})" + latex[braced[1]:]
    return latex


def _flatten_math_envs(latex):
    # cases/aligned: pylatexenc flattens rows into "a b c d", losing the piecewise
    # structure. Rewrite to "{row1; row2}" BEFORE conversion (\{ so pylatexenc
    # emits literal braces). "&" is a column separator in cases (→ ", ") but a
    # pure alignment anchor in aligned (→ ""). Other environments (pmatrix …)
    # are left untouched — pylatexenc renders them as "[ a b; c d ]".
    def _flatten(match):
        env, body = match.group(1), match.group(2)
        body = _ENV_AMP_RE.sub(", " if env == "cases" else " ", body)
        body = body.replace("\\\\", "; ")
        body = " ".join(body.split())
        return "\\{" + body + "\\}"

    try:
        return _MATH_ENV_RE.sub(_flatten, latex)
    except Exception:
        return latex


def _rewrite_bare_newlines(latex):
    # A bare "\\" outside any environment is a line break mathtext rejects;
    # text form joins rows with "; ". Skipped when an unhandled \begin{…} is
    # still present (its "\\" is a row separator pylatexenc understands).
    if "\\begin{" in latex:
        return latex
    return latex.replace("\\\\", "; ")


def _restore_text_ampersand(latex):
    # normalize_latex turns a\&b into a\text{&}b, but pylatexenc maps
    # \text{&} to "" (or " " inside a longer \text). Map back to \& so the
    # ampersand survives — only this exact token, authored \text{&} behaves
    # the same as model-written \&.
    return latex.replace("\\text{&}", "\\&")


def latex_for_text(latex):
    # LaTeX → display text for the fallback path (never raises):
    # normalize (mathtext subset) → structural rewrites for pylatexenc gaps →
    # Unicode conversion. Returns None when conversion is unavailable, so the
    # caller keeps the source text (with a WARNING).
    try:
        text = _TEXT_VERT_RE.sub(r"\\\2", latex)
        text = normalize_latex(text)
        text = _flatten_math_envs(text)
        text = _rewrite_bare_newlines(text)
        text = _restore_text_ampersand(text)
        text = _rewrite_fracs(text)
        text = _rewrite_binom(text)
        text = _rewrite_sqrt_index(text)
        return latex_to_unicode(text)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# GFM table awareness (inline formulas live inside table cells too).
#
# Inline math becomes Unicode text; "\lvert X\rvert" → "|X|". Inside a GFM
# table row those raw pipes are parsed as column separators and shred the
# table (verified on a real reply). Escape them the GFM way ("\|") ONLY when
# the span actually sits in a table.
# ---------------------------------------------------------------------------


def _in_table(markdown, offset, span=None):
    try:
        if not isinstance(markdown, str) or not isinstance(offset, int) or offset < 0:
            return False
        # Fenced/inline code is literal text — its "table" rows are not tables.
        masked = _mask_code_spans(markdown)
        if isinstance(span, dict):
            # The formula's OWN markup may contain "|" (e.g. $$|x|<=1$$): it must
            # not count as a table pipe when deciding "is this line a table row".
            start, end = span.get("start"), span.get("end")
            if isinstance(start, int) and isinstance(end, int) and 0 <= start < end <= len(masked):
                masked = masked[:start] + " " * (end - start) + masked[end:]
        lines = []
        pos = 0
        for line in masked.split("\n"):
            lines.append((pos, pos + len(line), line))
            pos += len(line) + 1
        index = None
        for i, (start, end, _) in enumerate(lines):
            if start <= offset <= end:
                index = i
                break
        if index is None:
            return False

        def _is_sep(line):
            return bool(_GFM_TABLE_SEP_RE.match(line))

        line = lines[index][2]
        if _is_sep(line):
            return True
        # A table row must itself contain a pipe. A display formula on the line
        # immediately AFTER a table (no blank line) is a new paragraph per GFM,
        # not a row — treating it as one would silently turn it into text.
        if "|" not in line:
            return False
        if index + 1 < len(lines) and _is_sep(lines[index + 1][2]):
            return True  # header row
        j = index - 1
        while j >= 0 and lines[j][2].strip():
            if _is_sep(lines[j][2]):
                return True  # body row
            j -= 1
        return False
    except Exception:
        return False


def _escape_table_pipes(text):
    # Escape bare "|" for GFM table cells; already-escaped "\|" is left alone.
    try:
        return re.sub(r"(?<!\\)\|", r"\\|", str(text))
    except Exception:
        return text


def _positive_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _valid_cache_info(info):
    # Disk cache is attacker-adjacent mutable state (bad edits, old formats):
    # anything that is not {"key": non-empty str, "width"/"height": positive ints}
    # is treated as a MISS so the formula gets re-rendered instead of silently
    # degrading to source text (or, worse, building a card the API rejects).
    try:
        if not isinstance(info, dict):
            return None
        key = info.get("key")
        if not isinstance(key, str) or not key.strip():
            return None
        width, height = info.get("width"), info.get("height")
        if (width is None) != (height is None):
            return None
        if width is not None and not (_positive_int(width) and _positive_int(height)):
            return None
        return info
    except Exception:
        return None


def _short(value, limit=200):
    text = str(value if value is not None else "")
    return text if len(text) <= limit else text[: limit] + "…"


def _fallback_text(markdown, span, latex):
    # Human-readable fallback for a span that could not be rendered as an image.
    # Goes through ``latex_for_text`` (normalize + structural rewrites + Unicode),
    # so the text preserves the math (``\dfrac{1}{2}`` → "1/2"). None when
    # pylatexenc is unavailable so the caller keeps the source text instead.
    text = latex_for_text(latex)
    if not text:
        return None
    if _in_table(markdown, span.get("start", -1), span):
        text = _escape_table_pipes(text)
    return text


def block_display_size(width, height, max_width=BLOCK_DISPLAY_MAX_WIDTH):
    # Display px for a block formula, preserving the render's aspect ratio so
    # scale_type=crop_center never crops. User picked 320px for the 622px reference.
    try:
        w, h = max(1, int(width)), max(1, int(height))
        scale = BLOCK_DISPLAY_SCALE_NUM / BLOCK_DISPLAY_SCALE_DEN
        if w * scale > max_width:
            scale = max_width / w
        return max(1, round(w * scale)), max(1, round(h * scale))
    except Exception:
        return width, height


def _render_item(span):
    inline = span["kind"] == "inline"
    item = {
        "kind": span["kind"],
        "latex": span["latex"],
        "font_size": INLINE_RENDER_FONT_SIZE if inline else BLOCK_RENDER_FONT_SIZE,
        "dpi": INLINE_RENDER_DPI if inline else BLOCK_RENDER_DPI,
        "pad": RENDER_PAD_INCHES,
    }
    if inline:
        item["canvas_width"] = INLINE_CANVAS_WIDTH
        item["canvas_margin_x"] = INLINE_CANVAS_MARGIN_X
        item["canvas_margin_y"] = INLINE_CANVAS_MARGIN_Y
    return item


def build_formula_card_payload(markdown, spans, images, inline_texts=None, block_texts=None):
    # Card JSON 2.0 payload with the message split into interleaved elements:
    # markdown segments (inline formulas embedded as ``![](image_key)`` — client
    # renders them inline) and standalone ``img`` elements for block formulas
    # (``size`` gives the exact display px; inline markdown images have no size API).
    # ``images``: {span_index: {"key": str, "width": int, "height": int}} — a missing
    # entry uses the span's readable fallback (``inline_texts`` / ``block_texts``)
    # and only keeps the SOURCE TEXT when no fallback exists.
    # Returns None to fall back to the legacy post path (never raises).
    try:
        if not isinstance(markdown, str) or not isinstance(spans, list) or not spans:
            return None
        if _count_gfm_tables(markdown) > MARKDOWN_CARD_MAX_TABLES:
            return None
        images = images or {}
        inline_texts = inline_texts or {}
        block_texts = block_texts or {}
        elements = []
        md_buf = []
        cursor = 0

        def _flush_md():
            content = "".join(md_buf)
            if content.strip():
                elements.append({"tag": "markdown", "content": content})
            md_buf.clear()

        for index, span in enumerate(spans):
            md_buf.append(markdown[cursor:span["start"]])
            info = images.get(index) or {}
            key = info.get("key")
            if span["kind"] == "inline":
                if key:
                    md_buf.append(f"![]({key})")
                else:
                    md_buf.append(inline_texts.get(index) or markdown[span["start"]:span["end"]])
            else:  # block → standalone img element
                if key:
                    _flush_md()
                    element = {"tag": "img", "img_key": key,
                               "alt": {"tag": "plain_text", "content": "公式"}}
                    width, height = info.get("width"), info.get("height")
                    if _positive_int(width) and _positive_int(height):
                        dw, dh = block_display_size(width, height)
                        element["scale_type"] = "crop_center"
                        element["size"] = f"{dw}px {dh}px"
                    elements.append(element)
                    md_buf.append("\n")
                else:
                    md_buf.append(block_texts.get(index) or markdown[span["start"]:span["end"]])
            cursor = span["end"]
        md_buf.append(markdown[cursor:])
        _flush_md()
        if not elements:
            return None
        payload = json.dumps(
            {"schema": "2.0", "config": {"update_multi": True}, "body": {"elements": elements}},
            ensure_ascii=False,
        )
        if len(payload.encode("utf-8")) > MARKDOWN_CARD_MAX_BYTES:
            return None
        return payload
    except Exception:
        return None


async def card_payload_with_formula_images(
    markdown, *, render_batch, upload_png, cache=None, enabled=True, inline_images=None
):
    # Full card payload for a chunk, with block formulas rendered to images when
    # possible. Inline formulas stay Unicode text unless ``inline_images`` (or
    # FEISHU_LATEX_INLINE_IMAGE) opts in — images there break the line.
    # ``render_batch(items) -> [{"ok", "png", "width", "height", "error"}]`` and
    # ``upload_png(png_bytes) -> image_key`` are injected (adapter closures /
    # test fakes). LaTeX is NORMALIZED before rendering/caching; any span that
    # still fails renders keeps readable Unicode text and logs a WARNING.
    # Never raises: returns the plain card payload (or None per its rules).
    try:
        if not enabled or not isinstance(markdown, str) or "$" not in markdown:
            return build_markdown_card_payload(markdown)
        spans = extract_formula_spans(markdown)
        if not spans:
            return build_markdown_card_payload(markdown)
        if inline_images is None:
            inline_images = latex_inline_images_enabled()
        cache = cache if cache is not None else {}
        images = {}
        inline_texts = {}
        block_texts = {}
        pending = []  # (span_index, cache_key, span, normalized_latex)
        for index, span in enumerate(spans):
            # Inline formulas are text by default. ANY formula inside a GFM table
            # cell is text too: a standalone img element splits the table row.
            if _in_table(markdown, span["start"], span) or (span["kind"] != "block" and not inline_images):
                text = _fallback_text(markdown, span, span["latex"])
                if text:
                    if span["kind"] == "block":
                        block_texts[index] = text
                    else:
                        inline_texts[index] = text
                else:
                    # pylatexenc missing/failed: the span keeps its source text,
                    # which is exactly the silent degradation this pipeline is
                    # supposed to make observable.
                    _LATEX_LOG.warning(
                        "[Feishu] 公式转 Unicode 失败（保留源码）kind=%s latex=%r",
                        span["kind"], _short(span["latex"]))
                continue
            normalized = normalize_latex(span["latex"])
            ck = formula_cache_key(span["kind"], normalized)
            info = _valid_cache_info(cache.get(ck))
            if info:
                images[index] = info
            else:
                pending.append((index, ck, span, normalized))
        if pending:
            rendered = await render_batch([
                _render_item({"kind": span["kind"], "latex": normalized})
                for _, _, span, normalized in pending
            ])
            if not isinstance(rendered, (list, tuple)):
                _LATEX_LOG.warning(
                    "[Feishu] LaTeX 渲染器返回非法结构（%s），按全部失败处理",
                    type(rendered).__name__)
                rendered = []
            for position, (index, ck, span, normalized) in enumerate(pending):
                # A short result list is a protocol failure, not "nothing to do":
                # treat the missing entries as failed so they warn + fall back.
                result = rendered[position] if position < len(rendered) else None
                if result is not None and not isinstance(result, dict):
                    result = None
                key = None
                if not result or not result.get("ok") or not result.get("png"):
                    _LATEX_LOG.warning(
                        "[Feishu] LaTeX 渲染失败 kind=%s source=%r normalized=%r error=%s",
                        span["kind"], _short(span["latex"]), _short(normalized),
                        _short((result or {}).get("error") or "unknown"),
                    )
                else:
                    try:
                        key = await upload_png(result["png"])
                    except Exception as exc:
                        _LATEX_LOG.warning(
                            "[Feishu] LaTeX 图片上传失败 kind=%s latex=%r: %s",
                            span["kind"], _short(normalized), _short(exc),
                        )
                        key = None
                    else:
                        if not isinstance(key, str) or not key.strip():
                            _LATEX_LOG.warning(
                                "[Feishu] LaTeX 图片上传返回非法 key（%r）kind=%s latex=%r",
                                key, span["kind"], _short(normalized))
                            key = None
                if key:
                    info = {"key": key, "width": result.get("width"), "height": result.get("height")}
                    cache[ck] = info
                    images[index] = info
                    continue
                # Readable fallback: never show raw $$...$$ when pylatexenc can
                # turn the formula into text.
                text = _fallback_text(markdown, span, span["latex"])
                if text:
                    if span["kind"] == "block":
                        block_texts[index] = text
                    else:
                        inline_texts[index] = text
        payload = build_formula_card_payload(markdown, spans, images, inline_texts, block_texts)
        if payload is None:
            # Card declined (>4 tables / >28KB): send() keeps the legacy post
            # payload, which shows formulas as SOURCE. That is observable, not silent.
            _LATEX_LOG.warning(
                "[Feishu] 公式卡片无法承载（表格上限 %d / 体积上限 %d 字节），"
                "回落 post，公式将显示源码 spans=%d",
                MARKDOWN_CARD_MAX_TABLES, MARKDOWN_CARD_MAX_BYTES, len(spans))
        return payload
    except Exception:
        _LATEX_LOG.warning("[Feishu] LaTeX 流水线异常，回退普通卡片", exc_info=True)
        return build_markdown_card_payload(markdown)


def make_subprocess_renderer(python_exe, script_path, timeout=30):
    # Async render_batch backed by the in-image render-formula.py subprocess:
    # ONE process per message (matplotlib import dominates; stdout JSON protocol,
    # PNGs written to a temp dir read back into bytes). Any failure yields
    # per-item {"ok": False} — the pipeline then keeps source text.
    async def render_batch(items):
        import asyncio
        import subprocess
        import tempfile

        def _run():
            try:
                with tempfile.TemporaryDirectory(prefix="feishu-latex-") as outdir:
                    proc = subprocess.run(
                        [python_exe, script_path, "--outdir", outdir],
                        input=json.dumps({"items": items}).encode("utf-8"),
                        capture_output=True, timeout=timeout,
                    )
                    if proc.returncode != 0:
                        reason = (proc.stderr or b"").decode("utf-8", "replace")[-300:]
                        return [{"ok": False, "error": f"renderer exit {proc.returncode}: {reason}"}
                                for _ in items]
                    try:
                        parsed = json.loads((proc.stdout or b"{}").decode("utf-8"))
                    except Exception:
                        return [{"ok": False, "error": "renderer produced invalid JSON"} for _ in items]
                    by_index = {}
                    for entry in parsed.get("results") or []:
                        if isinstance(entry, dict):
                            by_index[entry.get("index")] = entry
                    out = []
                    for i in range(len(items)):
                        entry = by_index.get(i) or {"ok": False, "error": "missing result"}
                        png = None
                        if entry.get("ok"):
                            try:
                                with open(os.path.join(outdir, f"{i}.png"), "rb") as fh:
                                    png = fh.read()
                            except Exception:
                                png = None
                        out.append({"ok": bool(entry.get("ok")) and png is not None, "png": png,
                                    "width": entry.get("width"), "height": entry.get("height"),
                                    "error": entry.get("error")})
                    return out
            except Exception as exc:
                return [{"ok": False, "error": f"renderer spawn failed: {exc}"} for _ in items]

        return await asyncio.to_thread(_run)

    return render_batch


def load_latex_image_cache(path):
    # Best-effort JSON load of {cache_key: {"key","width","height"}}. {} on any problem.
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_latex_image_cache(path, cache):
    # Best-effort atomic write (tmp + replace). NEVER raises, but a failure is
    # OBSERVABLE: a cache that never persists looks exactly like a permanent
    # cache miss (every formula re-rendered AND re-uploaded) — indistinguishable
    # from normal operation without a log line (2026-11-30 review).
    tmp = f"{path}.tmp"
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(cache, fh, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception as exc:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        _LATEX_LOG.warning("[Feishu] 公式缓存写盘失败 path=%s: %s", path, _short(exc))
