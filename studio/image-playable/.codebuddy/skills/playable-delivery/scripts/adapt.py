#!/usr/bin/env python3
"""One-creative -> N-platform export (adaptation layer, no game logic rewrite).

Reads references/platforms.json (single source of truth). For each requested
platform it applies the platform's transform recipe to a source playable HTML:
CTA injection, config.json/orientation declaration, script injection/stripping,
lifecycle hooks and package shape (single HTML vs zip).

Design rules (from the overseas research report, section 8.1):
- platform-agnostic core stays untouched; only the adaptation layer changes;
- evidence A platforms export normally; evidence C platforms ALWAYS emit
  needs_human and never claim submit_ready (CTA names unverified);
- every artifact carries its own sha256, platform id and evidence grade;
- this module NEVER declares submit_ready - that stays a human/validator step;
- CTA rewrite is idempotent: rendered calls are wrapped in /*adk-cta*/ markers
  and collapsed back before re-rendering, so re-adapting an output is safe;
- every rendered CTA is guarded, so a build opened outside its container does
  not throw on tap.

Called through toolkit.py. Emits one line of compact JSON; the full manifest is
written to <out>/adapt_manifest.json (host stdout is truncated at ~16KB).
"""
from __future__ import annotations
import base64
import hashlib
import io
import json
import os
import re
import sys
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import fit  # noqa: E402
from handoff import MARKER, RESTRICTION, validate  # noqa: E402
ROOT = os.path.dirname(HERE)
MATRIX = os.path.join(ROOT, "references", "platforms.json")
FIXED_TIME = (1980, 1, 1, 0, 0, 0)
DEFAULT_MAX_FILES = 100
COMMON_CAP = 5 * 1024 * 1024
FIT_BUDGET_S = 40.0  # shared by all platforms; toolkit kills adapt at 100s
# Same URLs as scenario-playable-ads scripts/build.py (the two external
# references a network allows; everything else must be inline).
EXITAPI_URL = "https://tpc.googlesyndication.com/pagead/gadgets/html5/api/exitapi.js"
PANGLE_SDK_URL = "https://sf16-muse-va.ibytedtos.com/obj/union-fe-nc-i18n/playable/sdk/playable-sdk.js"
FALLBACK = (
    "adaptation is static and advisory: C-level platforms need their CTA "
    "function name confirmed with the network; every exported build must be "
    "validated in the platform preview tool and a small real campaign before "
    "production. Never self-declare submit_ready."
)


def emit(obj, code=0):
    print(json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str))
    return code


def fail(error, **extra):
    out = {"ok": False, "error": error, "manual_fallback_required": True, "fallback": FALLBACK}
    out.update(extra)
    return out


def sha(data):
    return hashlib.sha256(data).hexdigest()


def load_matrix():
    with open(MATRIX, encoding="utf-8") as f:
        return json.load(f)


def js_str(value):
    return json.dumps(value, ensure_ascii=False)


# ------------------------------------------------------------------ CTA model
CTA_MARKER = "__ADK_CTA__"
WRAP_OPEN = "/*adk-cta*/("
WRAP_CLOSE = ")/*adk-cta-end*/"
WRAP_RE = re.compile(r"/\*adk-cta\*/\(([\s\S]*?)\)/\*adk-cta-end\*/")
MARKER_RE = re.compile(re.escape(CTA_MARKER) + r"\(([^()]*)\)")

# Not preceded by an identifier char or a dot, so `obj.install()` and
# `window.FbPlayableAd.onCTAClick()` are matched once, as a whole.
_P = r"(?<![\w.$])"
CTA_FORMS = [
    ("window_open_target", _P + r"window\.open\s*\(\s*(?P<a0>[^,()]+?)\s*,\s*['\"]_(?:self|blank|top|parent)['\"]\s*\)"),
    ("window_open", _P + r"window\.open\s*\(\s*(?P<a1>[^,()]+?)\s*\)"),
    ("mraid_open", _P + r"(?:window\.)?mraid\.open\s*\(\s*(?P<a2>[^()]*?)\s*\)"),
    ("fb", _P + r"(?:window\.)?FbPlayableAd\.onCTAClick\s*\(\s*\)"),
    ("exitapi", _P + r"(?:window\.)?ExitApi\.exit\s*\(\s*\)"),
    ("kwai", _P + r"(?:window\.)?playableSDK\.openAppStore\s*\(\s*\)"),
    ("open_app_store", _P + r"(?:window\.)?openAppStore\s*\(\s*\)"),
    ("snap", _P + r"(?:window\.)?ScPlayableAd\.onCTAClick\s*\(\s*\)"),
    ("postmessage", _P + r"(?:window\.)?parent\.postMessage\s*\(\s*['\"]download['\"]\s*,\s*['\"]\*['\"]\s*\)"),
    # A call, never a definition: `function install(){` / `install(){` are left alone.
    ("install", _P + r"(?:window\.)?install\s*\(\s*\)(?!\s*\{)"),
]
CTA_RE = re.compile("|".join("(?P<f%d>%s)" % (i, p) for i, (_, p) in enumerate(CTA_FORMS)))
ARG_GROUPS = {"f0": "a0", "f1": "a1", "f2": "a2"}

CTA_RENDER = {
    "fb_onCTAClick": lambda a: "window.FbPlayableAd&&window.FbPlayableAd.onCTAClick()",
    "exitapi": lambda a: "window.ExitApi&&window.ExitApi.exit()",
    "mraid_open": lambda a: ("window.mraid&&window.mraid.open?window.mraid.open(%s)"
                             ":window.open(%s,'_self')" % (a, a)),
    "openAppStore": lambda a: "window.openAppStore&&window.openAppStore()",
    "sc_onCTAClick": lambda a: "window.ScPlayableAd&&window.ScPlayableAd.onCTAClick()",
    "mintegral_install": lambda a: "typeof window.install==='function'&&window.install()",
    "postmessage_download": lambda a: "window.parent&&window.parent.postMessage('download','*')",
    "yandex_clickurl": lambda a: ("window.yandexHTML5BannerApi&&window.open("
                                  "window.yandexHTML5BannerApi.getClickURLNum(1),'_blank')"),
    "kwai_openAppStore": lambda a: "window.playableSDK&&window.playableSDK.openAppStore()",
    "window_open_self": lambda a: "window.open(%s,'_self')" % a,
}
URL_MODES = {"mraid_open", "window_open_self"}


def stub_spans(text):
    """Spans of defensive `window.mraid = window.mraid || {...}` object literals.

    CTA-looking calls inside a stub are the stub's own fallback, not the ad's
    CTA; rewriting them would make the stub call itself.
    """
    spans = []
    for m in re.finditer(r"window\.mraid\s*=\s*window\.mraid\s*\|\|\s*\{", text):
        i, depth, quote, esc = m.end(), 1, None, False
        while i < len(text) and depth:
            c = text[i]
            if quote:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == quote:
                    quote = None
            elif c in "'\"`":
                quote = c
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
            i += 1
        spans.append((m.start(), i))
    return spans


_CONSOLE_CALL = re.compile(r"console\s*\.\s*(?:log|debug|info|warn|error)\s*\(", re.I)
_FUNC_HEAD = re.compile(r"function\s*(?:[\w$]+\s*)?\([^)]*\)\s*\{")


def _ident_boundary(text, i):
    return i == 0 or text[i - 1] not in "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_$"


def _span_end(text, i, open_ch, close_ch):
    """Index just after the closer matching the opener at i, or None.

    Strings and comments are opaque, so a brace inside them does not change depth.
    """
    depth = 0
    quote = None
    esc = False
    while i < len(text):
        c = text[i]
        if quote:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == quote:
                quote = None
            i += 1
            continue
        if c in "\"'`":
            quote = c
            i += 1
            continue
        if c == "/" and i + 1 < len(text) and text[i + 1] == "/":
            nl = text.find("\n", i)
            i = len(text) if nl < 0 else nl + 1
            continue
        if c == "/" and i + 1 < len(text) and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            i = len(text) if end < 0 else end + 2
            continue
        if c == open_ch:
            depth += 1
        elif c == close_ch:
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return None


def _direct_console_arg(prefix):
    """True when `prefix` is only whitespace, grouping parens, or a finished argument."""
    i = len(prefix)
    while i > 0 and prefix[i - 1] in " \t\r\n(":
        i -= 1
    return i == 0 or prefix[i - 1] == ","


def _follows_tostring(text, body_end, limit):
    """Function body is stringified, not called: `}.toString(` or `}).toString(`."""
    j = body_end
    while j < limit and text[j] in " \t\r\n":
        j += 1
    if j < limit and text[j] == ")":
        j += 1
        while j < limit and text[j] in " \t\r\n":
            j += 1
    if not text.startswith(".toString", j):
        return False
    k = j + len(".toString")
    while k < limit and text[k] in " \t\r\n":
        k += 1
    return k < limit and text[k] == "("


def _dead_funcs(text, start, end):
    """Bodies of function expressions that are only `.toString()`'d for console.*."""
    found = []
    i = start
    quote = None
    esc = False
    while i < end:
        c = text[i]
        if quote:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == quote:
                quote = None
            i += 1
            continue
        if c in "\"'`":
            quote = c
            i += 1
            continue
        if c == "/" and i + 1 < end and text[i + 1] == "/":
            nl = text.find("\n", i, end)
            i = end if nl < 0 else nl + 1
            continue
        if c == "/" and i + 1 < end and text[i + 1] == "*":
            stop = text.find("*/", i + 2, end)
            i = end if stop < 0 else stop + 2
            continue
        if c == "f" and _ident_boundary(text, i):
            m = _FUNC_HEAD.match(text, i)
            if m and m.end() <= end and _direct_console_arg(text[start:i]):
                brace = m.end() - 1
                body_end = _span_end(text, brace, "{", "}")
                if body_end and body_end <= end and _follows_tostring(text, body_end, end):
                    if brace + 1 < body_end - 1:
                        found.append((brace + 1, body_end - 1))
                    i = body_end
                    continue
        i += 1
    return found


def dead_cta_spans(text):
    """Function bodies handed to console.* only as `.toString()`.

    Those calls never run. `eval(function(){...}.toString())` and
    `new Function(...)` are not console sinks, so they stay live and can still
    be rewritten. A hit inside one of these spans is not an injection anchor.
    """
    spans = []
    i = 0
    n = len(text)
    quote = None
    esc = False
    while i < n:
        c = text[i]
        if quote:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == quote:
                quote = None
            i += 1
            continue
        if c in "\"'`":
            quote = c
            i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            nl = text.find("\n", i)
            i = n if nl < 0 else nl + 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
            continue
        if c == "c" and _ident_boundary(text, i):
            m = _CONSOLE_CALL.match(text, i)
            if m:
                arg_open = m.end() - 1
                arg_close = _span_end(text, arg_open, "(", ")")
                if arg_close:
                    spans.extend(_dead_funcs(text, m.end(), arg_close - 1))
                    i = arg_close
                    continue
        i += 1
    return spans


def dead_anchor_count(text):
    spans = dead_cta_spans(text)
    if not spans:
        return 0
    return sum(1 for m in CTA_RE.finditer(text) if any(s <= m.start() < e for s, e in spans))


def _excise(text, spans):
    parts, pieces, last = [], [], 0
    for s, e in sorted(spans):
        if e <= s or s < last:
            continue
        parts.append(text[last:s])
        parts.append("\x00ADKDEAD%d\x00" % len(pieces))
        pieces.append(text[s:e])
        last = e
    parts.append(text[last:])
    return "".join(parts), pieces


def _restore(text, pieces):
    for i, piece in enumerate(pieces):
        token = "\x00ADKDEAD%d\x00" % i
        if token not in text:
            return None
        text = text.replace(token, piece, 1)
    return text


def judge_size(uncompressed, zip_file_bytes, limit, form, measure):
    """Size status for one artifact.

    single: the file's own bytes.
    zip + zip_file: the uploaded zip (Meta, Google).
    zip + unspecified: both numbers must sit on the same side of the cap.
    Disagreement is needs_human. index.html limits are not decided here.
    """
    if form != "zip":
        return "passed" if uncompressed <= limit else "failed"
    z = uncompressed if zip_file_bytes is None else zip_file_bytes
    if measure == "zip_file":
        return "passed" if z <= limit else "failed"
    file_ok = z <= limit
    raw_ok = uncompressed <= limit
    if file_ok and raw_ok:
        return "passed"
    if file_ok or raw_ok:
        return "needs_human"
    return "failed"


def _overshoot(status, uncompressed, zip_file_bytes, cap, form, measure):
    if cap <= 0:
        return 1.0
    if form != "zip":
        return uncompressed / float(cap)
    z = uncompressed if zip_file_bytes is None else zip_file_bytes
    if status == "needs_human":
        return 1.0
    gate = z if measure == "zip_file" else max(z, uncompressed)
    return gate / float(cap)


def collapse_wrapped(text):
    """Turn previously rendered CTAs back into markers (idempotency)."""
    def repl(m):
        arg = re.search(r"mraid\.open\(([^()]*)\)", m.group(1))
        if not arg:
            # window.open('_self') 再次适配时保留 URL 表达式，不退回检测到的单端地址。
            arg = re.search(r"window\.open\s*\(\s*(.*?)\s*,\s*['\"]_self['\"]\s*\)",
                            m.group(1), re.S)
        return "%s(%s)" % (CTA_MARKER, arg.group(1).strip() if arg else "")
    return WRAP_RE.sub(repl, text)


_NORM_CACHE = {}


def normalize_cta(text):
    """Memoized: the result depends only on the text, and a multi-MB source is
    otherwise rescanned once per platform (seconds each)."""
    hit = _NORM_CACHE.get(text)
    if hit is None:
        _NORM_CACHE.clear()
        hit = _NORM_CACHE[text] = _normalize_cta(text)
    return hit[0], list(hit[1])


def _normalize_cta(text, allowed_urls=None):
    """Collapse every recognized CTA call into a marker carrying its URL arg.

    Left untouched on purpose:
    - calls inside a defensive `window.mraid = window.mraid || {...}` stub;
    - calls that live only inside `console.log(function(){...}.toString())`
      (the function is never invoked; eval/new Function sinks are not this);
    - `mraid.open("")` / `window.open("")`: capability probes, not a CTA -
      turning them into a store jump would fire on load;
    - `install()` when the source defines its own `install` (a game function,
      not the Mintegral CTA).
    """
    dead = dead_cta_spans(text)
    if not dead:
        return _rewrite_cta(text, allowed_urls)
    excised, pieces = _excise(text, dead)
    rewritten, found = _rewrite_cta(excised, allowed_urls)
    restored = _restore(rewritten, pieces)
    if restored is None:
        return _rewrite_cta(text, allowed_urls)
    return restored, found


def _rewrite_cta(text, allowed_urls=None):
    if allowed_urls is None:
        text = collapse_wrapped(text)
    else:
        # Combined runs never trust caller-provided adaptation markers.
        if WRAP_RE.search(text) or MARKER_RE.search(text):
            return text, []
    spans = stub_spans(text)
    own_install = defines_install(text)
    found = [{"form": "existing_marker", "arg": a[:120]} for a in MARKER_RE.findall(text)]

    def repl(m):
        if any(s <= m.start() < e for s, e in spans):
            return m.group(0)
        form = next(g for g, v in m.groupdict().items() if v is not None and g.startswith("f"))
        name = CTA_FORMS[int(form[1:])][0]
        if name == "install" and own_install:
            return m.group(0)
        arg = (m.group(ARG_GROUPS[form]) or "").strip() if form in ARG_GROUPS else ""
        if form in ARG_GROUPS and (not arg or re.fullmatch(r"(['\"`])\s*\1", arg)):
            return m.group(0)
        if form in ARG_GROUPS and not store_argument(arg, text, allowed_urls):
            return m.group(0)
        found.append({"form": name, "arg": arg[:120]})
        return "%s(%s)" % (CTA_MARKER, arg)

    return CTA_RE.sub(repl, text), found


STORE_LITERAL = re.compile(r"""(['"])(https?://(?:play\.google\.com|apps\.apple\.com|itunes\.apple\.com)/[^'"\s]+)\1""", re.I)


def store_argument(arg, text, allowed_urls=None):
    """Recognize literal store targets or a simple, locally declared store binding."""
    def value(expr, depth=0):
        expr = expr.strip()
        match = STORE_LITERAL.fullmatch(expr)
        if match:
            return allowed_urls is None or match[2] in allowed_urls
        if depth >= 3 or not re.fullmatch(r"[\w$]+", expr):
            return False
        bindings = re.findall(r"\b(?:const|let|var)\s+" + re.escape(expr) +
                              r"\s*=[ \t]*([^\r\n;]+)", text)
        if len(bindings) != 1:
            return False
        rhs = bindings[0].strip()
        choice = re.fullmatch(r"[\w$!.]+\s*\?\s*([\w$]+)\s*:\s*([\w$]+)", rhs)
        return (all(value(branch, depth + 1) for branch in choice.groups()) if choice
                else (bool(STORE_LITERAL.fullmatch(rhs)) and value(rhs, depth + 1)))
    return value(arg)


def detect_store_url(text):
    """Best-effort store URL from the source, for callback-style CTAs."""
    m = re.search(r"https?://(?:play\.google\.com|apps\.apple\.com|itunes\.apple\.com)[^\s'\"<>\\)]+", text)
    return m.group(0) if m else None


def render_cta(text, mode, store_url, store_src):
    """Replace markers with the guarded, wrapped platform call."""
    renderer = CTA_RENDER[mode]
    state = {"count": 0, "placeholder": False}

    def repl(m):
        state["count"] += 1
        src_arg = m.group(1).strip()
        if store_src == "cli" or not src_arg:
            if store_url:
                arg = js_str(store_url)
            else:
                arg = js_str("STORE_URL")
                if mode in URL_MODES:
                    state["placeholder"] = True
        else:
            arg = src_arg
        return WRAP_OPEN + renderer(arg) + WRAP_CLOSE

    return MARKER_RE.sub(repl, text), state


def defines_install(text):
    return bool(re.search(r"function\s+install\s*\(|(?<![\w.$])install\s*[:=]\s*(?:function|\()", text))


# ------------------------------------------------------------------ injections
def insert_before_head_end(text, snippet):
    idx = text.lower().find("</head>")
    if idx < 0:
        return snippet + "\n" + text
    return text[:idx] + snippet + "\n" + text[idx:]


def inject_script(text, src, position="head"):
    """Inject a <script src> once, honoring the network's placement rule."""
    if src in text:
        return text, False
    tag = '<script src="%s"></script>' % src
    low = text.lower()
    if position == "body_first_script":
        # Pangle: bottom of <body>, right before the developer's first script.
        body = low.find("<body")
        start = low.find(">", body) + 1 if body >= 0 else 0
        idx = low.find("<script", start)
        if idx < 0:
            idx = low.rfind("</body>")
        if idx < 0:
            return text + "\n" + tag, True
        return text[:idx] + tag + "\n" + text[idx:], True
    return insert_before_head_end(text, tag), True


def strip_mraid(text):
    """Remove external mraid.js includes (Meta/Moloco forbid the MRAID format)."""
    return re.sub(r'<script\b[^>]*src\s*=\s*["\'][^"\']*mraid[^"\']*["\'][^>]*>\s*</script>',
                  "", text, flags=re.I)


def ensure_mraid_stub(text):
    """Defensive MRAID stub so the file does not crash without a container."""
    if re.search(r"window\.mraid\s*=", text):
        return text
    stub = ("<script>window.mraid=window.mraid||{open:function(u){window.open(u,'_self')},"
            "getState:function(){return 'default'},addEventListener:function(){},"
            "removeEventListener:function(){},isViewable:function(){return true}};</script>")
    return insert_before_head_end(text, stub)


def inject_lifecycle(text, hooks):
    """Expose a dispatcher; the game must call window.__adkLifecycle('<hook>')."""
    if not hooks or "window.__adkLifecycle" in text:
        return text
    stub = ("<script>window.__adkLifecycleHooks=%s;window.__adkLifecycle=function(n){"
            "try{if(window.__adkLifecycleHooks.indexOf(n)>=0&&typeof window[n]==='function')"
            "window[n]()}catch(e){}};</script>" % js_str(list(hooks)))
    return insert_before_head_end(text, stub)


def inject_orientation_meta(text, platform):
    """Google ad.orientation meta declaration."""
    if platform.get("orientation_field") != "ad.orientation":
        return text
    if re.search(r'<meta\b[^>]*name\s*=\s*["\']ad\.orientation["\']', text, re.I):
        return text
    vals = platform.get("orientation_values") or []
    content = vals[0] if vals else "portrait"
    return insert_before_head_end(text, '<meta name="ad.orientation" content="%s">' % content)


# ------------------------------------------------------------------ packaging
DATA_URI_RE = re.compile(r"data:(image|audio)/([a-zA-Z0-9.+-]+);base64,([A-Za-z0-9+/=]+)")


def asset_ext(subtype):
    ext = subtype.lower().replace("jpeg", "jpg").replace("x-m4a", "m4a").replace("svg+xml", "svg")
    return re.sub(r"[^a-z0-9]", "", ext) or "bin"


def extract_data_uri_assets(text):
    """Split embedded data URIs into assets/ files with relative paths.

    Returns (index_text, [(name, bytes)]). Identical payloads share one file.
    """
    assets, seen = [], {}

    def repl(m):
        try:
            data = base64.b64decode(m.group(3), validate=False)
        except Exception:
            return m.group(0)
        if not data:
            return m.group(0)
        digest = sha(data)
        if digest not in seen:
            name = "assets/%03d.%s" % (len(assets), asset_ext(m.group(2)))
            seen[digest] = name
            assets.append((name, data))
        return seen[digest]

    return DATA_URI_RE.sub(repl, text), assets


def zip_blob(entries):
    """Exact bytes write_zip will put on disk. Audit measures this length for zip_file caps."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in sorted(entries, key=lambda x: x[0]):
            info = zipfile.ZipInfo(name, date_time=FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, data)
    return buf.getvalue()


def write_zip(out_path, entries, blob=None):
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    data = blob if blob is not None else zip_blob(entries)
    with open(out_path, "wb") as f:
        f.write(data)


def to_bid_response_snippet(text, pid):
    """Strip the document shell: an embeddable MRAID snippet for an OpenRTB
    bid response, not a self-serve upload package. Assets stay inline."""
    t = re.sub(r"<!doctype[^>]*>", "", text, flags=re.I)
    t = re.sub(r"</?html[^>]*>", "", t, flags=re.I)
    t = re.sub(r"<head[^>]*>|</head>", "", t, flags=re.I)
    t = re.sub(r"<body[^>]*>|</body>", "", t, flags=re.I)
    t = re.sub(r"<meta\s+charset=[^>]*>", "", t, flags=re.I)
    banner = ("<!-- %s: MRAID bid-response snippet. For OpenRTB/DSP delivery only; "
              "NOT a self-serve upload package. Validate in the DSP/bidder. -->\n" % pid)
    return banner + t.strip()


# ------------------------------------------------------------------ per-platform
UNIMPLEMENTED_TRANSFORMS = {
    "standalone_rebuild": "Yandex standalone HTML5 banner rebuild is not automated; rebuild by hand per Yandex spec",
}


def plan_forms(package, cfg):
    """Package forms to try, in preference order. A `single|zip` platform tries
    the single HTML first and falls back to its zip only if still over the cap."""
    ptype = str(cfg.get("package_type", ""))
    if package == "zip" or (package == "keep_input" and ptype == "zip"):
        return ["zip"]
    if package == "keep_input" and "|" in ptype:
        return ["single", "zip"]
    return ["single"]


def caps_for(cfg, form):
    """(cap, index_cap, max_files) for the ACTUAL package form."""
    size_caps = cfg.get("size_caps") if isinstance(cfg.get("size_caps"), dict) else {}
    if form == "zip":
        return (size_caps.get("zip") or cfg.get("size_cap_bytes"),
                size_caps.get("index_in_zip") or cfg.get("index_size_cap_bytes"),
                cfg.get("file_count_cap") or DEFAULT_MAX_FILES)
    return (size_caps.get("single_html") or size_caps.get("single") or cfg.get("size_cap_bytes"), None, None)


def build_form(text, form, config_json):
    """Artifact content in memory.

    content_bytes is the uncompressed measure (single: the HTML file;
    zip: sum of member bytes). zip_file_bytes is the uploaded zip itself.
    """
    if form == "zip":
        index, assets = extract_data_uri_assets(text)
        entries = [("index.html", index.encode("utf-8"))] + assets
        if config_json is not None:
            entries.append(("config.json", json.dumps(config_json, ensure_ascii=False).encode("utf-8")))
        blob = zip_blob(entries)
        return {"entries": entries, "content_bytes": sum(len(b) for _, b in entries),
                "zip_file_bytes": len(blob), "zip_blob": blob}
    data = text.encode("utf-8")
    return {"data": data, "content_bytes": len(data), "zip_file_bytes": None}


def fit_summary(rep):
    if not rep:
        return None
    keep = ("attempted", "form", "mode", "target_bytes", "bytes_before", "bytes_after", "within_target",
            "lossy", "scaled", "images_changed", "images_seen", "tier_reached", "reason", "advice",
            "packed_assets", "breakdown", "changes")
    out = {k: rep[k] for k in keep if k in rep}
    out["changes"] = out.get("changes", [])[:5]
    return out


def try_form(text, form, cfg, config_json, fit_mode, budget):
    cap, index_cap, max_files = caps_for(cfg, form)
    cap_unconfirmed = cap is None
    eff_cap = cap or COMMON_CAP
    measure = cfg.get("zip_size_measure") or "unspecified"
    art = build_form(text, form, config_json)
    rep = None
    size_status = judge_size(art["content_bytes"], art.get("zip_file_bytes"), eff_cap, form, measure)
    if size_status == "failed" and fit_mode != "off":
        margin = 256 if form == "zip" else 0  # config.json + estimate slack
        text2, rep = fit.fit_text(text, eff_cap - margin, form, fit_mode == "aggressive", budget=budget)
        if rep.get("images_changed"):
            text = text2
            art = build_form(text, form, config_json)
            size_status = judge_size(art["content_bytes"], art.get("zip_file_bytes"), eff_cap, form, measure)
    index_len = len(art["entries"][0][1]) if form == "zip" else None
    size_ok = size_status == "passed"
    index_ok = index_cap is None or index_len is None or index_len <= index_cap
    count_ok = max_files is None or form != "zip" or len(art["entries"]) <= max_files
    return {
        "form": form, "text": text, "art": art, "cap": eff_cap, "index_cap": index_cap,
        "max_files": max_files if form == "zip" else None, "cap_unconfirmed": cap_unconfirmed,
        "size_ok": size_ok, "size_status": size_status, "size_measure": measure if form == "zip" else "file",
        "index_ok": index_ok, "count_ok": count_ok,
        "ok": size_ok and index_ok and count_ok,
        "content_bytes": art["content_bytes"], "zip_file_bytes": art.get("zip_file_bytes"),
        "fit": fit_summary(rep),
        "overshoot": _overshoot(size_status, art["content_bytes"], art.get("zip_file_bytes"), eff_cap, form, measure),
    }


def self_audit(path, pid):
    """Run the platform's own audit profile on the artifact just written."""
    try:
        import audit
        r = audit.cmd_audit({"path": path, "platform": pid})
    except Exception as e:
        return {"error": "%s: %s" % (type(e).__name__, str(e)[:120]), "failed": []}
    if r.get("error"):
        return {"error": r["error"], "failed": []}
    ev = {c["id"]: str(c["evidence"])[:200] for c in r["checks"] if c["status"] == "failed"}
    return {"profile": r.get("profile"), "failed": r["failed"], "needs_human": r["needs_human"],
            "failed_evidence": ev}


def adapt_one(src_text, store_url, store_src, pid, cfg, out_dir, fit_mode="safe", budget=None,
              allowed_urls=None):
    tf = cfg.get("transform", {})
    mode = tf.get("cta_mode", "")
    text = src_text
    reasons = []

    # 1) CTA: only when we know the network's call; otherwise keep the source as-is.
    forms, cta = [], {"count": 0, "placeholder": False}
    if mode in CTA_RENDER:
        text, forms = (normalize_cta(text) if allowed_urls is None
                       else _normalize_cta(text, allowed_urls))
        if forms:
            text, cta = render_cta(text, mode, store_url, store_src)
    did_cta = cta["count"] > 0

    # 2) network scripts / mraid handling
    if tf.get("inject_exitapi_script"):
        text, _ = inject_script(text, EXITAPI_URL, "head")
    if tf.get("inject_sdk_script"):
        text, _ = inject_script(text, PANGLE_SDK_URL, "body_first_script")
    if tf.get("strip_mraid"):
        text = strip_mraid(text)
    if tf.get("ensure_mraid"):
        text = ensure_mraid_stub(text)

    # 3) lifecycle hooks: a dispatcher only; the game still has to call it.
    hooks = cfg.get("lifecycle_hooks") or []
    lifecycle_injected = bool(tf.get("inject_lifecycle") and hooks)
    if lifecycle_injected:
        text = inject_lifecycle(text, hooks)

    # 4) orientation declaration
    text = inject_orientation_meta(text, cfg)
    config_json = None
    if tf.get("write_config_json"):
        field = cfg.get("orientation_field") or "playable_orientation"
        val = tf.get("force_orientation", cfg.get("orientation_value", 0))
        config_json = {"playable_orientation": val}
        if field != "playable_orientation":
            config_json[field] = val

    # 5) audio/video stripping (Yandex)
    if tf.get("strip_audio_video"):
        text = re.sub(r"<(audio|video)\b[^>]*>[\s\S]*?</\1>", "", text, flags=re.I)

    # 6) package shape + size fitting. Each candidate form is built in memory,
    # shrunk to ITS cap when over (fit.py), and only the chosen one is written.
    package = tf.get("package", "keep_input")
    os.makedirs(out_dir, exist_ok=True)
    is_bid_response = cfg.get("delivery_mode") == "bid_response"
    if is_bid_response:
        text = to_bid_response_snippet(text, pid)
    forms_to_try = plan_forms(package, cfg)
    attempts = [try_form(text, f, cfg, config_json, fit_mode, budget) for f in forms_to_try]
    ok_attempts = [a for a in attempts if a["ok"]]
    chosen = ok_attempts[0] if ok_attempts else min(attempts, key=lambda a: a["overshoot"])
    entries = chosen["art"].get("entries")
    if chosen["form"] == "zip":
        out_path = os.path.join(out_dir, pid + ".zip")
        write_zip(out_path, entries, blob=chosen["art"].get("zip_blob"))
        package_used = "zip"
        files = sorted(n for n, _ in entries)
    else:
        files = []
        if config_json is not None:
            cfg_path = os.path.join(out_dir, pid + ".config.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump(config_json, f, ensure_ascii=False)
            files.append(os.path.basename(cfg_path))
        out_path = os.path.join(out_dir, pid + (".snippet.html" if is_bid_response else ".html"))
        with open(out_path, "wb") as f:
            f.write(chosen["art"]["data"])
        package_used = "mraid_snippet" if is_bid_response else "single"
        files.insert(0, os.path.basename(out_path))
    # A stale artifact of a form NOT chosen (earlier run) must not sit beside the new one.
    if len(forms_to_try) > 1:
        other = os.path.join(out_dir, pid + (".html" if chosen["form"] == "zip" else ".zip"))
        if os.path.isfile(other):
            os.replace(other, other + ".superseded")

    with open(out_path, "rb") as f:
        data = f.read()
    cap, index_cap, max_files = chosen["cap"], chosen["index_cap"], chosen["max_files"]
    cap_unconfirmed = chosen["cap_unconfirmed"]
    within_cap, index_within, count_within = chosen["size_ok"], chosen["index_ok"], chosen["count_ok"]
    size_status = chosen["size_status"]
    fit_used = chosen["fit"]
    notes = []
    if fit_used and fit_used.get("images_changed"):
        notes.append("images re-encoded to meet the size cap (%s%s): review visually; the source file is unchanged" % (
            "lossy" if fit_used.get("lossy") else "lossless",
            ", pixel dimensions reduced" if fit_used.get("scaled") else ""))
    if any((a["fit"] or {}).get("reason") == "pillow_unavailable" for a in attempts):
        notes.append("over the cap but Pillow is unavailable, so images could not be compressed (check requirements.txt prewarm)")
    packed_note = next((a["fit"].get("advice") for a in attempts
                        if (a.get("fit") or {}).get("reason") == "packed_assets_not_data_uri"
                        and (a.get("fit") or {}).get("advice")), None)
    if packed_note:
        notes.append(packed_note)
    if len(attempts) > 1 and chosen["form"] != forms_to_try[0]:
        notes.append("%s form was over its cap%s; fell back to %s form" % (
            forms_to_try[0], " (compression disabled)" if fit_mode == "off" else " even after compression",
            chosen["form"]))
    if chosen["form"] == "zip" and cfg.get("unconfirmed"):
        notes.append("unconfirmed by the platform docs: " + "; ".join(map(str, cfg["unconfirmed"])))
    audit_result = self_audit(out_path, pid)
    audit_reasons = ["audit_failed:" + c for c in audit_result.get("failed", [])]
    if audit_result.get("error"):
        audit_reasons.append("audit_error")

    evidence = str(cfg.get("evidence", "C"))
    hard_over = []
    if size_status == "failed":
        hard_over.append("size")
    elif size_status == "needs_human":
        reasons.append("size_measure_ambiguous")
        notes.append("zip file is %s bytes but uncompressed members sum to %s; cap is %s and this platform does not document which number it checks" % (
            chosen.get("zip_file_bytes"), chosen["content_bytes"], cap))
    if not index_within:
        hard_over.append("index")
    if not count_within:
        hard_over.append("file_count")
    if hard_over:
        reasons.append("size_or_count_over_cap")
    if cap_unconfirmed:
        reasons.append("size_cap_unconfirmed")
    if chosen["form"] == "zip" and cfg.get("unconfirmed"):
        reasons.append("package_layout_unconfirmed")
    if tf.get("needs_human"):
        reasons.append(str(tf["needs_human"]))
    if mode not in CTA_RENDER:
        reasons.append("cta_api_unverified")
    if evidence.startswith("C"):
        reasons.append("evidence_C")
    if mode in CTA_RENDER and not did_cta:
        reasons.append("no_cta_detected")
        if dead_anchor_count(src_text):
            notes.append("CTA-looking calls exist only inside console.log(function(){...}.toString()); they were left untouched because that function never runs")
    if cta["placeholder"]:
        reasons.append("store_url_missing")
    if mode == "mintegral_install" and defines_install(src_text):
        reasons.append("install_name_collision")
    unimplemented = [k for k in UNIMPLEMENTED_TRANSFORMS if tf.get(k)]
    reasons += ["unimplemented:" + k for k in unimplemented]
    if lifecycle_injected:
        reasons.append("lifecycle_not_wired")
    reasons += audit_reasons
    intrinsic_human = ["audit_needs_human:" + c for c in audit_result.get("needs_human", [])]

    return {
        "platform": pid,
        "name": cfg.get("name", pid),
        "evidence": evidence,
        "delivery_mode": cfg.get("delivery_mode", "self_serve"),
        "output": out_path,
        "artifact_sha256": sha(data),
        "bytes": len(data),
        "content_bytes": chosen["content_bytes"],
        "zip_file_bytes": chosen.get("zip_file_bytes"),
        "size_measure": chosen.get("size_measure"),
        "size_status": size_status,
        "size_cap_bytes": cap,
        "within_cap": within_cap,
        "over_cap": hard_over,
        "fit": fit_used,
        "attempts": [{k: a[k] for k in ("form", "content_bytes", "zip_file_bytes", "cap", "size_status", "ok")} for a in attempts],
        "notes": notes,
        "audit": audit_result,
        "index_size_cap_bytes": index_cap,
        "index_within_cap": index_within,
        "file_count": len(entries) if entries else len(files),
        "file_count_cap": max_files,
        "package": package_used,
        "files": files,
        "cta_mode": mode,
        "cta_detected_forms": len(forms),
        "cta_rendered": did_cta,
        "cta_rendered_calls": cta["count"],
        "config_json": config_json,
        "lifecycle_hooks": hooks if lifecycle_injected else [],
        "lifecycle_wired": False if lifecycle_injected else None,
        "unimplemented_transforms": {k: UNIMPLEMENTED_TRANSFORMS[k] for k in unimplemented},
        "status": "needs_human" if reasons else "exported",
        "audit_status": "blocked" if audit_reasons or intrinsic_human else "static_clear",
        "audit_blockers": audit_reasons + intrinsic_human,
        "needs_human_reasons": reasons,
        "submit_ready": False,
        "qa_tool": cfg.get("qa_tool"),
        "prerequisite": cfg.get("prerequisite"),
        "delivery_warning": (
            "bid_response delivery: MRAID creative for OpenRTB bid response, "
            "NOT a self-serve upload package; validate in the DSP/bidder"
        ) if is_bid_response else None,
    }


def default_out_dir():
    root = os.environ.get("ADCREATIVEBUDDY_SKILL_OUTPUT_DIR") or os.path.join(os.getcwd(), "outputs")
    return os.path.join(root, "playable-delivery", "adapt")


def cmd_adapt(opts, matrix):
    src = opts.get("path") or (opts.get("_pos") or [None])[0]
    if not src or not os.path.isfile(src):
        return fail("source_not_found", path=src)
    out_dir = os.path.abspath(opts.get("out") or default_out_dir())
    with open(src, "rb") as f:
        raw = f.read()
    text = raw.decode("utf-8", "replace")
    if opts.get("store_url"):
        store_url, store_src = opts["store_url"], "cli"
    else:
        store_url = detect_store_url(text)
        store_src = "detected" if store_url else "missing"

    platforms = matrix["platforms"]
    requested = (opts.get("platforms") or "all").strip()
    if requested.lower() == "all":
        ids = list(matrix.get("auto_export_platforms", platforms.keys()))
    else:
        ids = []
        for p in requested.split(","):
            p = p.strip().lower()
            if p and p not in ids:
                ids.append(p)
    unknown = [p for p in ids if p not in platforms]
    if unknown or not ids:
        return fail("unknown_platform", unknown=unknown,
                    available=sorted(platforms.keys()),
                    hint="platforms=all or a comma list, e.g. meta,google_ads,applovin")

    # self_serve vs bid_response; keeps an exchange snippet from being taken
    # for a self-serve upload package.
    delivery = (opts.get("delivery") or "all").lower()
    if delivery not in ("all", "self_serve", "bid_response"):
        return fail("invalid_delivery", delivery=delivery,
                    valid=["all", "self_serve", "bid_response"])
    if delivery != "all":
        ids = [p for p in ids if platforms[p].get("delivery_mode", "self_serve") == delivery]
        if not ids:
            return fail("no_platform_for_delivery", delivery=delivery,
                        hint="use --platforms all or include platforms of this delivery mode")

    forms = {f for pid in ids for f in (
        ["snippet"] if platforms[pid].get("delivery_mode") == "bid_response"
        else plan_forms(platforms[pid].get("transform", {}).get("package", "keep_input"), platforms[pid]))}
    destinations = [os.path.join(out_dir, name) for name in
                    ["adapt_manifest.json", *(pid + suffix for pid in ids
                                              for suffix in (".html", ".zip", ".snippet.html"))]]
    try:
        handoff = validate(opts, src, raw, "adapt", ids, forms, destinations)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return fail("invalid_derivation_handoff", detail=str(exc))
    restricted = handoff is not None or MARKER in text
    urls = None
    if restricted:
        if MARKER not in text:
            text = MARKER + "\n" + text
        if handoff:
            urls = handoff["cta"].get("urls") or []
            store_url = urls[0] if len(urls) == 1 else None
            store_src = "handoff" if store_url else "missing"

    fit_mode = (opts.get("fit") or "safe").lower()
    if fit_mode not in ("safe", "aggressive", "off"):
        return fail("invalid_fit", fit=fit_mode, valid=["safe", "aggressive", "off"])
    try:
        budget = max(5.0, min(float(opts.get("fit_budget") or FIT_BUDGET_S), FIT_BUDGET_S))
    except ValueError:
        budget = FIT_BUDGET_S
    fit_budget = {"left": budget}
    if any(os.path.realpath(p) == os.path.realpath(src) or
           (os.path.exists(p) and os.path.samefile(p, src)) for p in destinations):
        return fail("output_overwrites_input")
    # Tightest cap first: its deep-tier encodes are cached and reused by every
    # looser platform, so the shared time budget is spent once.
    def tightest(pid):
        cfg = platforms[pid]
        forms = plan_forms(cfg.get("transform", {}).get("package", "keep_input"), cfg)
        return min(caps_for(cfg, f)[0] or COMMON_CAP for f in forms)

    done = {pid: adapt_one(text, store_url, store_src, pid, platforms[pid], out_dir, fit_mode, fit_budget, urls)
            for pid in sorted(ids, key=tightest)}
    results = [done[pid] for pid in ids]
    if restricted:
        for result in results:
            result["usage_restriction"] = RESTRICTION
    manifest_path = os.path.join(out_dir, "adapt_manifest.json")
    common = {
        "ok": True,
        "command": "adapt",
        "schema": "playable-adapt-manifest-v2",
        "source": os.path.abspath(src),
        "source_sha256": sha(raw),
        "store_url": store_url,
        "store_url_source": store_src,
        "requested": requested,
        "fit_mode": fit_mode,
        "delivery_filter": delivery,
        "out_dir": out_dir,
        "manifest_path": manifest_path,
        "platform_count": len(results),
        "exported": sum(1 for r in results if r["status"] == "exported"),
        "needs_human": sum(1 for r in results if r["status"] == "needs_human"),
        "submit_ready": False,
        "manual_fallback_required": True,
        "fallback": FALLBACK,
        "next_steps": [
            "read adapt_manifest.json for per-platform details",
            "audit each artifact with --platform <id>",
            ("internal research only; do not submit or run a campaign" if restricted
             else "run each artifact through its qa_tool with evidence bound to artifact_sha256"),
        ],
    }
    if restricted:
        common.update(usage_restriction=RESTRICTION, handoff=handoff)
    manifest = dict(common, results=results,
                    delivery_modes=matrix.get("delivery_modes", {}),
                    common_core=matrix.get("common_core", {}))
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    # Compact stdout: one short row per platform; details live in the manifest.
    return dict(common, results=[{
        "platform": r["platform"], "status": r["status"],
        "audit_status": r["audit_status"], "audit_blockers": r["audit_blockers"],
        "reasons": r["needs_human_reasons"], "file": os.path.basename(r["output"]),
        "bytes": r["bytes"], "within_cap": r["within_cap"] and r["index_within_cap"],
        "package": r["package"], "notes": r["notes"],
        "fit": ({k: r["fit"][k] for k in ("lossy", "scaled", "images_changed", "bytes_before", "bytes_after", "reason")
                 if k in r["fit"]} if r["fit"] and r["fit"].get("attempted") else None),
        "audit_failed": r["audit"].get("failed", []),
    } for r in results])


def cmd_platforms(opts, matrix):
    requested = (opts.get("platform") or "").strip().lower()
    platforms = matrix["platforms"]
    if requested:
        if requested not in platforms:
            return fail("unknown_platform", platform=requested, available=sorted(platforms))
        return {"ok": True, "command": "platforms", "platform": requested, "spec": platforms[requested]}
    return {
        "ok": True, "command": "platforms",
        "count": len(platforms), "ids": sorted(platforms.keys()),
        "auto_export": matrix.get("auto_export_platforms", []),
        "delivery_modes": matrix.get("delivery_modes", {}),
        "by_delivery": {
            mode: [p for p in platforms if platforms[p].get("delivery_mode", "self_serve") == mode]
            for mode in ("self_serve", "bid_response")
        },
        "evidence_levels": matrix.get("evidence_levels", {}),
        "common_core": matrix.get("common_core", {}),
        "cta_api_catalog": matrix.get("cta_api_catalog", {}),
    }


COMMANDS = {"adapt": cmd_adapt, "platforms": cmd_platforms}


def parse(argv):
    opts, pos = {}, []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("--") and i + 1 < len(argv) and not argv[i + 1].startswith("--"):
            opts[a[2:].replace("-", "_")] = argv[i + 1]
            i += 2
        else:
            pos.append(a)
            i += 1
    opts["_pos"] = pos
    return opts


def main():
    argv = sys.argv[1:]
    if not argv or argv[0] in ("-h", "--help"):
        return emit({"ok": True, "commands": sorted(COMMANDS),
                     "help": "adapt.py platforms [--platform id] | adapt.py adapt --path <html> [--out <dir>] "
                             "[--platforms all|meta,google_ads,...] [--delivery all|self_serve|bid_response] "
                             "[--store-url <url>] [--fit safe|aggressive|off]"})
    name = argv[0]
    if name not in COMMANDS:
        return emit(fail("unknown_command", name=name, available=sorted(COMMANDS)), 2)
    try:
        return emit(COMMANDS[name](parse(argv[1:]), load_matrix()))
    except Exception as e:
        return emit(fail("internal_error", detail="%s: %s" % (type(e).__name__, e)), 3)


if __name__ == "__main__":
    raise SystemExit(main())
