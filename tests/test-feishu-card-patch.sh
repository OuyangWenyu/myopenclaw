#!/usr/bin/env bash
# Test: 飞书 markdown 卡片化补丁必须在部署镜像里**真的生效且行为正确**
#
# 背景（本测试要钉死的缺陷与机制）：
#
#   飞书 ``post`` + ``md`` 渲染器不支持 GFM 表格 —— 实测（向 DM 发探针 → API
#   拉回服务端存储逐行 dump）表格被存成**一整段字面管道符文本**、标题降级为
#   普通文字、行内代码失去等宽。飞书卡片（interactive, Card JSON 2.0）的
#   markdown 组件能真渲染这些（表格 ≤5 行数据 + 分页、每组件 ≤4 表）。
#   上游 PR #21000/#29630 均未 merge，所以我们构建时对 adapter.py 做文本手术
#   （见 docker/hermes/patch-feishu-adapter.py）。
#
#   失效模式（本测试存在的理由）：base image ``nousresearch/hermes-agent:latest``
#   无 pin，若锚点失配 —— 补丁脚本会**在构建时**非零退出（fail-loud）；但若有人
#   绕过构建（本地热改容器、回滚镜像 tag 回旧层），补丁会**静默消失**，消息回落
#   post。本测试因此不只验"哨兵字符串在文件里"，还验**行为**：假 client 捕获
#   发出的 msg_type，table markdown 必须走 interactive、纯文本必须 text、
#   >4 表必须回落 post、开关 off 必须 post、卡片被拒必须降级 post 重试。
#
#   兼容性断言（防未来上游变化）：_build_outbound_payload 签名不得变（edit_message
#   路径靠它保持 post）；补丁不得引入 allow_card 之类新参数。
#
# 依赖: 运行中的 hermes 容器，或本地 myopenclaw/hermes:latest 镜像（docker run 回退）
# 用法: bash tests/test-feishu-card-patch.sh
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "${REPO_ROOT}"

PASS=0
FAIL=0

check() {
    local desc="$1"
    if eval "$2"; then
        echo "  ✓ $desc"
        PASS=$((PASS + 1))
    else
        echo "  ✗ FAIL: $desc"
        FAIL=$((FAIL + 1))
    fi
}

echo "=== Test: 飞书 markdown 卡片化补丁（静态 + 行为） ==="
echo

# 探测脚本：直接在容器里加载**部署中的** adapter，用假 client 跑 send()。
# 只写单引号安全的形式（整个赋值用单引号包裹，内部一律双引号）。
PYCODE='import asyncio, importlib.util, inspect, json, logging, os, sys, tempfile, types

os.environ["HERMES_HOME"] = tempfile.mkdtemp()
os.environ.pop("FEISHU_MARKDOWN_CARD", None)
sys.path.insert(0, "/opt/hermes")

import plugins.platforms.feishu.adapter as A
from gateway.config import PlatformConfig

SRC_PATH = "/opt/hermes/plugins/platforms/feishu/adapter.py"
src = open(SRC_PATH, encoding="utf-8").read()
print("RESULT sentinel", 1 if "[myopenclaw] feishu markdown card patch" in src else 0)
print("RESULT no-allow-card", 1 if "allow_card" not in src else 0)
gw_src = open("/opt/hermes/gateway/run.py", encoding="utf-8").read()
print("RESULT topic-marker", 1 if "[myopenclaw] feishu topic reply anchor patch" in gw_src else 0)
print("RESULT latex-module", 1 if (hasattr(A, "card_payload_with_formula_images") and hasattr(A, "extract_formula_spans")
      and hasattr(A, "make_subprocess_renderer") and hasattr(A, "latex_images_enabled")
      and hasattr(A, "latex_inline_images_enabled")) else 0)
print("RESULT hint-math", 1 if (A._MARKDOWN_HINT_RE.search("$E=mc^2$")
      and not A._MARKDOWN_HINT_RE.search("价格是 $100")) else 0)
print("RESULT render-script", 1 if os.path.exists("/opt/hermes/scripts/render-formula.py") else 0)
_sig = inspect.signature(A.FeishuAdapter._build_outbound_payload)
print("RESULT outbound-signature", 1 if (list(_sig.parameters) == ["self", "content", "prefer_post"]
      and _sig.parameters["prefer_post"].kind == inspect.Parameter.KEYWORD_ONLY
      and _sig.parameters["prefer_post"].default is False) else 0)
print("RESULT retry-guard", 1 if "msg_type in (\"interactive\", \"post\")"
      in inspect.getsource(A.FeishuAdapter._feishu_send_with_retry) else 0)
print("RESULT funcs", 1 if (hasattr(A, "build_markdown_card_payload") and hasattr(A, "markdown_cards_enabled")) else 0)
print("RESULT regex-card", 1 if (A._POST_CONTENT_INVALID_RE.search("card table number over limit")
      and A._POST_CONTENT_INVALID_RE.search("content format of the card type is incorrect")
      and A._POST_CONTENT_INVALID_RE.search("content format of the post type is incorrect")) else 0)

try:
    A._load_lark_oapi()
except Exception:
    pass

TABLE = "| 表头 | 值 |\n|---|---|\n| A | 1 |"
FIVE = "\n\n".join(TABLE for _ in range(5))

class FakeResp:
    def __init__(self, ok=True, code=0, msg="success"):
        self._ok, self.code, self.msg = ok, code, msg
        self.data = types.SimpleNamespace(message_id="om_probe", image_key="img_fake_upload")
    def success(self):
        return self._ok

def _body(request):
    return getattr(request, "body", None) or getattr(request, "request_body", None)

class FakeAPI:
    def __init__(self):
        self.requests = []
        self.fail_on = None
        self.image_uploads = 0
    def create(self, request):
        b = _body(request)
        self.requests.append((b.msg_type, b.content))
        if self.fail_on == b.msg_type:
            self.fail_on = None
            return FakeResp(ok=False, code=230099, msg="card table number over limit")
        return FakeResp()
    def image_create(self, request):
        self.image_uploads += 1
        return FakeResp()

async def _direct(self, func, *args):
    return func(*args)

async def main():
    adapter = A.FeishuAdapter(PlatformConfig())
    api = FakeAPI()
    adapter._client = types.SimpleNamespace(im=types.SimpleNamespace(
        v1=types.SimpleNamespace(message=api, image=types.SimpleNamespace(create=api.image_create))))
    adapter._run_blocking = types.MethodType(_direct, adapter)
    # 守卫防污染：公式缓存指到 /tmp —— 假 image_key 绝不写进生产缓存文件
    A.LATEX_IMAGE_CACHE_PATH = "/tmp/guard-latex-cache.json"
    try:
        os.unlink("/tmp/guard-latex-cache.json")
    except OSError:
        pass

    api.requests.clear()
    r = await adapter.send("oc_probe", "## 标题\n\n" + TABLE)
    mt, content = api.requests[0]
    print("RESULT send-card", 1 if (mt == "interactive" and r.success and r.message_id == "om_probe") else "0")
    try:
        card = json.loads(content)
        shape = card.get("schema") == "2.0" and card["body"]["elements"][0]["tag"] == "markdown"
    except Exception:
        shape = False
    print("RESULT card-shape", 1 if shape else 0)

    api.requests.clear()
    await adapter.send("oc_probe", "just plain text 你好")
    print("RESULT send-text", 1 if api.requests[0][0] == "text" else "0")

    api.requests.clear()
    await adapter.send("oc_probe", FIVE)
    print("RESULT send-post-5tables", 1 if api.requests[0][0] == "post" else "0")

    os.environ["FEISHU_MARKDOWN_CARD"] = "off"
    api.requests.clear()
    await adapter.send("oc_probe", "## T\n\n**bold**\n\n" + TABLE)
    print("RESULT kill-switch-off", 1 if api.requests[0][0] == "post" else "0")
    os.environ.pop("FEISHU_MARKDOWN_CARD")

    api.requests.clear()
    api.fail_on = "interactive"
    r = await adapter.send("oc_probe", "## 标题\n\n" + TABLE)
    types_seq = [m for m, _ in api.requests]
    print("RESULT fallback-chain", 1 if (types_seq == ["interactive", "post"] and r.success) else "0")

    mt, _ = adapter._build_outbound_payload("## 标题\n\n" + TABLE)
    print("RESULT outbound-not-cardified", 1 if mt == "post" else "0")

    # ---- LaTeX 公式→图片流水线 ----
    render = A.make_subprocess_renderer(A.LATEX_RENDER_PYTHON, A.LATEX_RENDER_SCRIPT)
    rr = await render([
        A._render_item({"kind": "inline", "latex": "a+b"}),
        A._render_item({"kind": "block", "latex": "\\frac{a}{b}"}),
    ])
    ok_png = bool(rr[0].get("ok") and rr[1].get("ok")
                  and (rr[0].get("png") or b"").startswith(b"\x89PNG"))
    print("RESULT render-real", 1 if ok_png else "0")
    print("RESULT render-dims", 1 if (rr[0].get("width") == A.INLINE_CANVAS_WIDTH
          and rr[1].get("width") and rr[1]["width"] != A.INLINE_CANVAS_WIDTH) else "0")

    api.requests.clear(); api.image_uploads = 0
    r = await adapter.send("oc_probe", "内积 $\\langle v,u\\rangle$ 与 $$p=\\frac{a}{b}$$")
    content = api.requests[0][1]
    no_inline = "![](img_fake_upload" not in content   # 行内默认保留源码
    has_block = "\"img_key\": \"img_fake_upload\"" in content and "\"size\": \"" in content
    print("RESULT formula-send", 1 if (api.requests[0][0] == "interactive" and no_inline
          and has_block and r.success) else "0")

    api.requests.clear(); api.image_uploads = 0
    await adapter.send("oc_probe", "内积 $\\langle v,u\\rangle$ 与 $$p=\\frac{a}{b}$$")
    print("RESULT formula-cache", 1 if api.image_uploads == 0 else "0")

    api.requests.clear()
    await adapter.send("oc_probe", "行内 $\\eta=0.5$ 应同行")
    c = api.requests[0][1]
    print("RESULT formula-inline-unicode", 1 if ("η=0.5" in c and "$" not in c
          and "img_fake_upload" not in c) else "0")

    os.environ["FEISHU_LATEX_INLINE_IMAGE"] = "1"
    api.requests.clear()
    r = await adapter.send("oc_probe", "内积 $\\langle v,u\\rangle$ 与 $$p=\\frac{a}{b}$$")
    content = api.requests[0][1]
    has_inline = "![](img_fake_upload" in content
    has_block = "\"img_key\": \"img_fake_upload\"" in content
    print("RESULT formula-inline-opt-in", 1 if (has_inline and has_block and r.success) else "0")
    os.environ.pop("FEISHU_LATEX_INLINE_IMAGE")

    os.environ["FEISHU_LATEX_IMAGE"] = "off"
    api.requests.clear()
    await adapter.send("oc_probe", "内积 $$p=q$$ 的量法")
    print("RESULT formula-switch-off", 1 if ("img_fake_upload" not in api.requests[0][1]
          and "$$" in api.requests[0][1]) else "0")
    os.environ.pop("FEISHU_LATEX_IMAGE")

    api.requests.clear()
    await adapter.send("oc_probe", "$$\\notacommand{x}$$ 渲染应失败")
    c = api.requests[0][1]
    print("RESULT formula-fallback", 1 if ("img_fake_upload" not in c and "$$" not in c) else "0")

    # ---- LaTeX 归一化：mathtext 不支持的命令必须在渲染前改写 ----
    print("RESULT normalize-lvert", 1 if A.normalize_latex("\\lvert x\\rvert") == "| x|" else "0")
    print("RESULT normalize-battery", 1 if (
        A.normalize_latex("\\tfrac{1}{2}") == "\\frac{1}{2}"
        and A.normalize_latex("\\boxed{x=1}") == "x=1"
        and A.normalize_latex("a\\implies b") == "a\\Longrightarrow b"
        and A.normalize_latex("a\\le b") == "a\\leq b"
        and A.normalize_latex("\\big( x \\big)") == "( x )"
        and A.normalize_latex("a\\&b") == "a\\text{&}b"
        and A.normalize_latex("\\boxed{\\boxed{x}}") == "x"
    ) else "0")

    # ---- 真实渲染：归一化后的真实会话构造 + CJK 必须出图（无占位方块） ----
    battery = ["\\lvert x\\rvert", "\\tfrac{1}{2}", "\\boxed{x=1}", "a\\le b",
               "a\\implies b", "\\big( x \\big)", "\\text{轨道}", "a\\&b",
               "\\boxed{\\boxed{x}}", "\\text{データ}", "\\text{한국어}",
               "轨道=1", "\\sqrt{轨道}", "\\mathbf{轨道}",
               "\\lvert \\text{轨道}(x)\\rvert=\\frac{\\lvert G\\rvert}{\\lvert \\mathrm{Stab}(x)\\rvert}"]
    rb = await render([A._render_item({"kind": "block", "latex": A.normalize_latex(x)})
                       for x in battery])
    print("RESULT render-battery", 1 if (len(rb) == len(battery) and all(x.get("ok") for x in rb)) else "0")
    print("RESULT render-cjk", 1 if (rb[battery.index("\\text{轨道}")].get("ok")
          and rb[battery.index("\\text{轨道}")].get("width")) else "0")
    print("RESULT render-exact-formula", 1 if rb[-1].get("ok") else "0")
    rr_unsupported = await render([A._render_item({"kind": "block", "latex": "\\underbrace{a+b}_{c}"})])
    print("RESULT render-unsupported-fails", 1 if (rr_unsupported and rr_unsupported[0].get("ok") is False) else "0")
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location("_rf", "/opt/hermes/scripts/render-formula.py")
    _rf = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_rf)
    _split_cm = "T=25\\text{°C}" in "T=25\\text{°C}" and _rf._mathtext_rc("T=25\\text{°C}").get("mathtext.fontset") == "cm"
    _split_cjk = _rf._mathtext_rc("\\text{轨道}").get("mathtext.fontset") == "custom"
    print("RESULT fontset-split", 1 if (_split_cm and _split_cjk) else "0")

    rr_glyph = await render([A._render_item({"kind": "block", "latex": "\\text{\U0001F600}"})])
    print("RESULT render-dummy-glyph-fails", 1 if (rr_glyph and rr_glyph[0].get("ok") is False
          and "glyph" in (rr_glyph[0].get("error") or "")) else "0")

    # ---- 表格内行内公式：转换出的竖线必须转义 ----
    api.requests.clear(); api.image_uploads = 0
    await adapter.send("oc_probe", "## 表\n\n| 情形 | 值 |\n|---|---|\n| $\\lvert X\\rvert$ | 1 |")
    try:
        card = json.loads(api.requests[0][1])
        md_text = "".join(e.get("content", "") for e in card["body"]["elements"]
                          if e.get("tag") == "markdown")
    except Exception:
        md_text = ""
    print("RESULT table-pipe-escape", 1 if ("\\|X\\|" in md_text) else "0")

    # ---- 无前导竖线的 GFM 表格（a | b / --- | ---）同样要转义 ----
    api.requests.clear(); api.image_uploads = 0
    await adapter.send("oc_probe", "## 表\n\na | b\n--- | ---\n| $\\lvert X\\rvert$ | 1 |")
    try:
        card = json.loads(api.requests[0][1])
        md_text2 = "".join(e.get("content", "") for e in card["body"]["elements"]
                           if e.get("tag") == "markdown")
    except Exception:
        md_text2 = ""
    print("RESULT table-no-leading-pipe", 1 if ("\\|X\\|" in md_text2) else "0")

    # ---- 文本回退保真：$\dfrac{1}{2}$ 曾静默显示成 "12"、$\binom{n}{k}$ 成 "nk"
    #      （2026-11-30 review 的生产事故；文本路径必须先归一化 + 结构性改写）----
    api.requests.clear(); api.image_uploads = 0
    await adapter.send("oc_probe", "学习率 $\\dfrac{1}{2}$ 与 $\\binom{n}{k}$")
    try:
        card = json.loads(api.requests[0][1])
        md_text3 = "".join(e.get("content", "") for e in card["body"]["elements"]
                           if e.get("tag") == "markdown")
    except Exception:
        md_text3 = ""
    print("RESULT text-fidelity-inline", 1 if ("1/2" in md_text3 and "C(n,k)" in md_text3
          and "12" not in md_text3 and "nk" not in md_text3.replace("C(n,k)", "")) else "0")

    api.requests.clear(); api.image_uploads = 0
    await adapter.send("oc_probe", "## 表\n\n| 式 | 含义 |\n|---|---|\n| $\\dfrac{1}{2}$ | 一半 |")
    try:
        card = json.loads(api.requests[0][1])
        md_text4 = "".join(e.get("content", "") for e in card["body"]["elements"]
                           if e.get("tag") == "markdown")
    except Exception:
        md_text4 = ""
    print("RESULT text-fidelity-table", 1 if ("1/2" in md_text4 and "12" not in md_text4) else "0")

    # ---- 生产原公式端到端：卡片 + img、无 $$ 源码、无 WARNING ----
    captured0 = []

    class _C0(logging.Handler):
        def emit(self, rec):
            captured0.append(rec.getMessage())

    h0 = _C0(level=logging.WARNING)
    logging.getLogger().addHandler(h0)
    try:
        api.requests.clear(); api.image_uploads = 0
        r0 = await adapter.send("oc_probe", "统一公式：$$\\lvert \\text{轨道}(x)\\rvert=\\frac{\\lvert G\\rvert}{\\lvert \\mathrm{Stab}(x)\\rvert}$$")
    finally:
        logging.getLogger().removeHandler(h0)
    mt0, content0 = api.requests[0]
    print("RESULT exact-formula-card", 1 if (mt0 == "interactive" and "img_key" in content0
          and "$$" not in content0 and not captured0 and r0.success) else "0")

    # ---- 卡片承载不了（>4 表）时必须留 WARNING（否则会静默回落 post 显示源码） ----
    five_tables = "\n\n".join(["| a | b |\n|---|---|\n| 1 | 2 |"] * 5)
    captured1 = []

    class _C1(logging.Handler):
        def emit(self, rec):
            captured1.append(rec.getMessage())

    h1 = _C1(level=logging.WARNING)
    logging.getLogger().addHandler(h1)
    try:
        api.requests.clear(); api.image_uploads = 0
        await adapter.send("oc_probe", "## 对比\n\n$$a=b$$\n\n" + five_tables)
    finally:
        logging.getLogger().removeHandler(h1)
    print("RESULT card-abandon-warns", 1 if any("无法承载" in m for m in captured1) else "0")

    # ---- 失败可见性：渲染失败必须打 WARNING，且卡片里不再裸露 $$ 源码 ----
    captured = []

    class _Capture(logging.Handler):
        def emit(self, rec):
            captured.append(rec.getMessage())

    handler = _Capture(level=logging.WARNING)
    logging.getLogger().addHandler(handler)
    try:
        api.requests.clear(); api.image_uploads = 0
        await adapter.send("oc_probe", "$$\\underbrace{a+b}_{c}$$ 失败样本")
    finally:
        logging.getLogger().removeHandler(handler)
    try:
        card = json.loads(api.requests[0][1])
        md_text = "".join(e.get("content", "") for e in card["body"]["elements"]
                          if e.get("tag") == "markdown")
    except Exception:
        md_text = ""
    print("RESULT warn-on-render-failure", 1 if any("LaTeX" in m for m in captured) else "0")
    print("RESULT block-fallback-unicode", 1 if ("$$" not in md_text and "a+b" in md_text) else "0")

    from gateway.run import GatewayRunner
    from gateway.config import Platform
    class _Stub:
        _is_telegram_dm_topic_target = staticmethod(lambda *a, **k: False)
    md = GatewayRunner._thread_metadata_for_target(
        _Stub(), Platform.FEISHU, "oc_x", "omt_x", reply_to_message_id="om_msg")
    print("RESULT topic-anchor", 1 if md == {"thread_id": "omt_x", "reply_to_message_id": "om_msg"} else "0")
    md2 = GatewayRunner._thread_metadata_for_target(_Stub(), Platform.FEISHU, "oc_x", "omt_x")
    print("RESULT topic-no-anchor", 1 if md2 == {"thread_id": "omt_x"} else "0")

asyncio.run(main())
'

PROBE_TARGET=""
# HERMES_IMAGE=... 强制探测指定镜像（部署前验证新镜像；不碰运行中的容器）
PROBE_IMAGE="${HERMES_IMAGE:-myopenclaw/hermes:latest}"
if [[ -z "${HERMES_IMAGE:-}" && -n "$(docker compose ps -q hermes 2>/dev/null)" ]]; then
    PROBE_TARGET="运行中的 hermes 容器"
    OUTPUT="$(printf '%s' "${PYCODE}" | docker compose exec -T hermes \
        /opt/hermes/.venv/bin/python3 - 2>/dev/null)" || true
elif docker image inspect "${PROBE_IMAGE}" >/dev/null 2>&1; then
    PROBE_TARGET="镜像 ${PROBE_IMAGE}（容器未运行或 HERMES_IMAGE 指定）"
    OUTPUT="$(printf '%s' "${PYCODE}" | docker run --rm -i -w /opt/hermes \
        --entrypoint /opt/hermes/.venv/bin/python3 \
        "${PROBE_IMAGE}" - 2>/dev/null)" || true
else
    PROBE_TARGET="无可探测目标"
    OUTPUT=""
fi
echo "探测目标: ${PROBE_TARGET:-未知}"
echo "${OUTPUT:-（探测无输出）}" | sed 's/^/  | /'
echo

if [[ -z "${OUTPUT}" ]]; then
    echo "  ✗ FAIL: 探测失败（既无运行中的 hermes 容器，也找不到镜像）"
    echo
    echo "结果: 0 通过, 1 失败"
    exit 1
fi

r() { grep -q "^RESULT $1 1$" <<< "${OUTPUT}"; }

# --- 静态：补丁存在且没有破坏性的结构改动 ---
check "哨兵注释在 adapter.py 里（补丁已应用）" 'r sentinel'
check "话题回复锚点已在 gateway 生效（标记）" 'r topic-marker'
check "未引入 allow_card 新参数（edit 路径语义不变）" 'r no-allow-card'
check "_build_outbound_payload 签名未变（edit_message 仍走 post/text）" 'r outbound-signature'
check "retry helper 已覆盖 interactive（内容错误立即降级）" 'r retry-guard'
check "卡片构造函数存在（build_markdown_card_payload / markdown_cards_enabled）" 'r funcs'
check "内容错误正则覆盖 post/card 两类报文" 'r regex-card'
check "公式渲染模块已内联（解析/编排/子进程渲染器）" 'r latex-module'
check "markdown 检测认得 \$..\$ 且不误判货币" 'r hint-math'
check "渲染脚本 render-formula.py 在镜像内" 'r render-script'

# --- 行为：假 client 捕获真实发出的 msg_type ---
check "表格 markdown → 卡片（interactive）且发送成功" 'r send-card'
check "卡片 payload 是合法 Card JSON 2.0（markdown 组件）" 'r card-shape'
check "纯文本 → text（不被卡片化）" 'r send-text'
check "5 个表格 → 回落 post（>4 表超卡片限制）" 'r send-post-5tables'
check "FEISHU_MARKDOWN_CARD=off → 回落 post（kill switch）" 'r kill-switch-off'
check "卡片被 API 拒绝 → 降级 post 重试且最终成功" 'r fallback-chain'
check "edit 路径（_build_outbound_payload 直调）仍为 post" 'r outbound-not-cardified'
check "feishu 话题 metadata 带上 reply_to_message_id 锚点" 'r topic-anchor'
check "无锚点参数时 metadata 保持原样（不画蛇添足）" 'r topic-no-anchor'
check "mathtext 真实渲染出合法 PNG（行内+块级）" 'r render-real'
check "行内=600px 固定画布（客户端归一化宽）/块级=天然宽" 'r render-dims'
check "含公式回复 → 行内不嵌图 + 块级 img（带 size）" 'r formula-send'
check "重复公式缓存命中（零重复渲染上传）" 'r formula-cache'
check "行内公式 → Unicode 文本（不换行）" 'r formula-inline-unicode'
check "FEISHU_LATEX_INLINE_IMAGE=1 → 行内也嵌图" 'r formula-inline-opt-in'
check "FEISHU_LATEX_IMAGE=off → 保留源码文本" 'r formula-switch-off'
check "渲染失败 → 回退可读文本（不丢内容、不裸露 \$\$）" 'r formula-fallback'
check "\lvert 归一化为竖线（mathtext 不支持）" 'r normalize-lvert'
check "真实会话构造全部归一化（tfrac/boxed/implies/le/big）" 'r normalize-battery'
check "归一化后的真实构造全部真渲染成功" 'r render-battery'
check "CJK 公式用 CJK 字体真渲染（未出占位方块）" 'r render-cjk'
check "无 mathtext 等价物的构造明确失败（不静默）" 'r render-unsupported-fails'
check "表格内行内公式的竖线已转义（列结构不被冲散）" 'r table-pipe-escape'
check "无前导竖线的 GFM 表格同样转义" 'r table-no-leading-pipe'
check "文本回退保真：行内 dfrac 1/2、binom C(n,k)（不再是 12 / nk）" 'r text-fidelity-inline'
check "文本回退保真：表格内 dfrac → 1/2（不再是 12）" 'r text-fidelity-table'
check "生产原公式端到端 → 卡片含 img、无源码、无 WARNING" 'r exact-formula-card'
check "卡片承载不了时留 WARNING（不静默回落 post）" 'r card-abandon-warns'
check "原公式归一化后真渲染成功" 'r render-exact-formula'
check "缺字形（emoji）明确失败（占位方块不再静默出厂）" 'r render-dummy-glyph-fails'
check "字体选择 split：°C 走 CM / 中文走 CJK 字体" 'r fontset-split'
check "渲染失败打 WARNING（可观测）" 'r warn-on-render-failure'
check "块级失败回退 Unicode 文本（不再裸露 \$\$ 源码）" 'r block-fallback-unicode'

echo
echo "结果: ${PASS} 通过, ${FAIL} 失败"
[[ ${FAIL} -eq 0 ]] || exit 1
