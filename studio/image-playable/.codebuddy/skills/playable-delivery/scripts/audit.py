#!/usr/bin/env python3
"""Static acceptance for Playable Ads channel submission (12 SPEC rules).

Called through toolkit.py (thin entry) in production. All commands emit a single
line of JSON. Machine rules are byte/text based; subjective items are reported as
needs_human and never folded into ok. See references/SPEC.md for the single source
of truth on thresholds and scanning order.
"""
from __future__ import annotations
import functools
import hashlib
import json
import os
import re
import sys
import zipfile

FIVE_MB = 5 * 1024 * 1024
TWO_MB = 2 * 1024 * 1024
MAX_FILES = 100
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True  # never write __pycache__ into the (read-only) skill package
from adapt import (  # noqa: E402
    EXITAPI_URL, PANGLE_SDK_URL, WRAP_RE, dead_cta_spans, judge_size, load_matrix,
)
import fit  # noqa: E402
from handoff import MARKER, RESTRICTION
from html.parser import HTMLParser
from posixpath import dirname, join, normpath
from urllib.parse import unquote, urlsplit

FALLBACK = (
    "manual_required: machine scan is advisory for needs_human items; replace "
    "research_only assets with licensed ones, fix CTA写法 (generic profile: "
    "window.open(url,'_self'); platform profile: the network's own CTA call), "
    "re-run audit and do a bound browser replay against the current artifact hash. "
    "Never self-declare submit_ready."
)

# Platform profile (`--platform <id>`): judge an adapt output by its own
# network's contract instead of the generic union profile.
PLATFORM_CTA_SIGNATURE = {
    "fb_onCTAClick": r"FbPlayableAd\.onCTAClick\s*\(",
    "exitapi": r"ExitApi\.exit\s*\(",
    "mraid_open": r"mraid\.open\s*\(",
    "openAppStore": r"openAppStore\s*\(",
    "sc_onCTAClick": r"ScPlayableAd\.onCTAClick\s*\(",
    "mintegral_install": r"(?<![\w$])install\s*\(\s*\)",
    "postmessage_download": r"postMessage\s*\(\s*['\"]download['\"]",
    "yandex_clickurl": r"getClickURLNum\s*\(",
    "kwai_openAppStore": r"playableSDK\.openAppStore\s*\(",
    # 登记已核实模式；实际参数和 stub 检查走通用 CTA 分支。
    "window_open_self": r"window\.open\s*\(",
}


def platform_profile(pid):
    """Return the audit profile for a platform id, or None for the generic one."""
    if not pid:
        return None
    platforms = load_matrix()["platforms"]
    pid = pid.strip().lower()
    if pid not in platforms:
        raise KeyError(pid)
    cfg = platforms[pid]
    tf = cfg.get("transform", {})
    allowed = []
    if tf.get("inject_exitapi_script"):
        allowed.append(EXITAPI_URL)
    if tf.get("inject_sdk_script"):
        allowed.append(PANGLE_SDK_URL)
    caps = cfg.get("size_caps") if isinstance(cfg.get("size_caps"), dict) else {}
    mode = tf.get("cta_mode", "")
    intrinsic = []
    evidence = str(cfg.get("evidence", "C"))
    if evidence.startswith("C"):
        intrinsic.append("evidence_C")
    if tf.get("needs_human"):
        intrinsic.append(str(tf["needs_human"]))
    if mode not in PLATFORM_CTA_SIGNATURE:
        intrinsic.append("cta_api_unverified")
    if tf.get("standalone_rebuild"):
        intrinsic.append("unimplemented:standalone_rebuild")
    if tf.get("inject_lifecycle") and cfg.get("lifecycle_hooks"):
        intrinsic.append("lifecycle_not_wired")
    if cfg.get("size_cap_bytes") is None and not caps:
        intrinsic.append("size_cap_unconfirmed")
    return {
        "id": pid, "cta_mode": mode, "allowed_urls": allowed,
        "evidence": evidence, "delivery_mode": cfg.get("delivery_mode", "self_serve"),
        "package_type": cfg["package_type"],
        "intrinsic_reasons": intrinsic,
        "mraid_provided": mode == "mraid_open" or bool(tf.get("ensure_mraid")),
        "zip_size_measure": cfg.get("zip_size_measure") or "unspecified",
        "single_cap": caps.get("single_html") or caps.get("single") or cfg.get("size_cap_bytes") or FIVE_MB,
        "zip_cap": caps.get("zip") or cfg.get("size_cap_bytes") or FIVE_MB,
        "index_cap": caps.get("index_in_zip") or cfg.get("index_size_cap_bytes") or TWO_MB,
        "max_files": cfg.get("file_count_cap") or MAX_FILES,
    }


def is_allowed(url, profile):
    return bool(profile) and url in profile["allowed_urls"]


def check_platform(profile):
    """Platform-intrinsic risk that no artifact fix can clear (evidence C,
    unverified CTA name, unimplemented rebuild). Same reasons adapt reports."""
    if not profile:
        return item("P1_PLATFORM", "not_applicable", "通用联盟口径，无平台固有风险")
    reasons = profile["intrinsic_reasons"]
    return item("P1_PLATFORM", "needs_human" if reasons else "passed",
                {"platform": profile["id"], "evidence": profile["evidence"],
                 "delivery_mode": profile["delivery_mode"], "reasons": reasons},
                "C级证据/CTA未核实/未实现的平台改造，必须人工与渠道确认，永不自动放行")


def emit(obj, code=0):
    print(json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str))
    return code


def fail(error, **extra):
    out = {"ok": False, "error": error, "manual_fallback_required": True, "fallback": FALLBACK}
    out.update(extra)
    return out


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ------------------------------------------------------------------ text utilities
def strip_html_comments(text):
    return re.sub(r"<!--[\s\S]*?-->", "", text)


_JS_TOKEN = re.compile(
    r"(\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`"   # terminated string: keep
    r"|[\"'`][\s\S]*\Z)"                                                # unterminated: keep to EOF
    r"|//[^\n]*|/\*(?:[\s\S]*?\*/|[\s\S]*\Z)", re.S)


def strip_js_comments(text):
    """Remove // and /* */ comments while respecting quoted strings (incl. data URIs).

    Regex tokenizer (C speed): multi-MB inlined playables made the former
    char-by-char loop cost seconds per call.
    """
    return _JS_TOKEN.sub(lambda m: m.group(1) or "", text)


@functools.lru_cache(maxsize=4)
def normalized_code(text):
    return strip_js_comments(strip_html_comments(text))


def line_of(text, pos):
    return text.count("\n", 0, pos) + 1


# ------------------------------------------------------------------ rule catalogue
RULES = [
    {"id": "S1_EXT", "mode": "single", "spec": "1", "kind": "machine", "desc": "后缀 .html/.htm"},
    {"id": "S2_SIZE", "mode": "both", "spec": "2/7", "kind": "machine", "desc": "单文件按文件字节；zip 按平台体积口径"},
    {"id": "S3_INLINE", "mode": "single", "spec": "3", "kind": "machine", "desc": "JS/CSS/图/音全内联"},
    {"id": "S4_DATAURI", "mode": "single", "spec": "4", "kind": "machine", "desc": "图片 base64 data URI"},
    {"id": "S5_CODE_INLINE", "mode": "single", "spec": "5", "kind": "machine", "desc": "代码内联进单文件"},
    {"id": "Z1_INDEX", "mode": "zip", "spec": "6", "kind": "machine", "desc": "根目录 index.html"},
    {"id": "Z2_COUNT", "mode": "zip", "spec": "7", "kind": "machine", "desc": "zip 文件数≤上限"},
    {"id": "Z3_INDEX_SIZE", "mode": "zip", "spec": "8", "kind": "machine", "desc": "index.html ≤ 2MB"},
    {"id": "Z4_RELPATH", "mode": "zip", "spec": "9", "kind": "machine", "desc": "资源相对路径"},
    {"id": "C1_COMMON", "mode": "both", "spec": "11", "kind": "machine+human", "desc": "无mraid依赖/0外部请求/竖屏/多分辨率"},
    {"id": "M1_CTA", "mode": "both", "spec": "12", "kind": "machine", "desc": "CTA window.open(url,'_self')"},
    {"id": "R1_RIGHTS", "mode": "both", "spec": "§4", "kind": "human", "desc": "素材权利 deployable"},
]


def detect_mode(path):
    low = path.lower()
    if low.endswith(".zip"):
        return "zip"
    if low.endswith(".html") or low.endswith(".htm"):
        return "single"
    return None


def load_artifact(path, mode):
    """Return (entries, main_text, main_bytes) where entries is list of (name, bytes)."""
    if mode == "single":
        data = open(path, "rb").read()
        return [("index.html", data)], data.decode("utf-8", "replace"), data
    with zipfile.ZipFile(path) as zf:
        names = [n for n in zf.namelist() if not n.endswith("/")]
        entries = [(n, zf.read(n)) for n in names]
    idx = None
    for n, _ in entries:
        if n == "index.html":
            idx = n
            break
    if idx is None:
        return entries, "", None
    data = dict(entries)[idx]
    return entries, data.decode("utf-8", "replace"), data


# ------------------------------------------------------------------ individual checks
def item(rid, status, evidence, note=""):
    return {"id": rid, "status": status, "evidence": evidence, "note": note}


def check_ext(path, mode):
    if mode == "zip":
        return item("S1_EXT", "not_applicable", "zip形态不适用")
    ext = os.path.splitext(path)[1].lower()
    return item("S1_EXT", "passed" if ext in (".html", ".htm") else "failed", ext)


def _covered(pos, spans):
    return any(s <= pos < e for s, e in spans)


def check_size(entries, mode, main_bytes, profile=None, zip_file_bytes=None):
    uncompressed = sum(len(b) for _, b in entries)
    limit = (profile["zip_cap"] if mode == "zip" else profile["single_cap"]) if profile else FIVE_MB
    measure = "file" if mode != "zip" else ((profile or {}).get("zip_size_measure") or "unspecified")
    form = "zip" if mode == "zip" else "single"
    status = judge_size(uncompressed, zip_file_bytes, limit, form, measure)
    gate = zip_file_bytes if measure == "zip_file" and zip_file_bytes is not None else uncompressed
    note = ""
    if status == "needs_human":
        note = "zip 文件字节与解包成员字节分处上限两侧；该平台没有写明按哪一个验收"
    elif measure == "zip_file" and status == "passed" and uncompressed > limit:
        note = "按上传 zip 文件字节验收；解包成员之和超过上限，只作体积参考"
    ev = {"total_bytes": gate, "uncompressed_bytes": uncompressed, "zip_file_bytes": zip_file_bytes,
          "limit_bytes": limit, "decimal_5MB": 5000000, "size_measure": measure,
          "within_limit": status == "passed"}
    return item("S2_SIZE", status, ev, note)


CSS_REF = re.compile(r"""url\(\s*(?:"([^"]*)"|'([^']*)'|([^)\s]+))\s*\)|@import\s+(?:"([^"]*)"|'([^']*)')""", re.I)


def css_refs(css):
    return [next(s for s in m.groups() if s is not None)
            for m in CSS_REF.finditer(re.sub(r"/\*.*?\*/", "", css, flags=re.S))]


class Resources(HTMLParser):
    def __init__(self):
        super().__init__()
        self.refs = []
        self.in_style = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.in_style = self.in_style or tag == "style"
        if tag in {"script", "img", "audio", "video", "source", "iframe", "embed", "track", "input"}:
            self.refs.append(attrs.get("src"))
        if tag in {"link", "image", "use", "base"}:
            self.refs.extend((attrs.get("href"), attrs.get("xlink:href")))
        if tag == "video":
            self.refs.append(attrs.get("poster"))
        if tag == "object":
            self.refs.append(attrs.get("data"))
        if attrs.get("style"):
            self.refs.extend(css_refs(attrs["style"]))

    def handle_endtag(self, tag):
        if tag == "style":
            self.in_style = False

    def handle_data(self, data):
        if self.in_style:
            self.refs.extend(css_refs(data))


def resource_problems(entries, mode, profile):
    names = {name for name, _ in entries}
    bad, missing = [], []
    for name, raw in entries:
        text = raw.decode("utf-8", "replace")
        if name.lower().endswith((".html", ".htm")):
            parser = Resources()
            parser.feed(text)
            refs = parser.refs
        elif name.lower().endswith(".css"):
            refs = css_refs(text)
        else:
            continue
        for value in filter(None, refs):
            ref = value.strip()
            if not ref or ref.lower().startswith(("data:", "#")) or is_allowed(ref, profile):
                continue
            try:
                parts = urlsplit(ref)
                relative = unquote(parts.path)
            except ValueError:
                relative = "/"
                parts = None
            resolved = normpath(join(dirname(name), relative))
            if (mode == "single" or not parts or parts.scheme or parts.netloc
                    or relative.startswith("/") or "\\" in relative or resolved.startswith("../")):
                bad.append({"member": name, "url": ref})
            elif resolved not in names:
                missing.append(resolved)
    return bad, sorted(set(missing))


def check_single_inline(main_text, mode, profile=None):
    if mode == "zip":
        return item("S3_INLINE", "not_applicable", "zip形态由Z4_RELPATH覆盖")
    external, _ = resource_problems([("index.html", main_text.encode("utf-8"))], mode, profile)
    status = "failed" if external else "passed"
    return item("S3_INLINE", status, {"external_refs": external,
                                      "allowed_by_platform": profile["allowed_urls"] if profile else []})


def check_datauri(main_text, mode):
    if mode == "zip":
        return item("S4_DATAURI", "not_applicable", "zip形态用相对路径资源")
    imgs = re.findall(r'<img\b[^>]*src\s*=\s*["\']([^"\']+)["\']', main_text, re.I)
    css_urls = re.findall(r'url\(["\']?(data:image/[^)"\']+)', main_text, re.I)
    non_data = [u for u in imgs if not u.lower().startswith("data:image/")]
    data_count = sum(1 for u in imgs if u.lower().startswith("data:image/")) + len(css_urls)
    status = "passed" if not non_data and data_count > 0 else ("failed" if non_data else "needs_human")
    return item("S4_DATAURI", status, {"data_uri_images": data_count, "non_data_images": non_data})


def check_code_inline(main_text, mode, profile=None):
    if mode == "zip":
        return item("S5_CODE_INLINE", "not_applicable", "zip形态由Z4_RELPATH覆盖")
    code = normalized_code(main_text)
    ext_scripts = re.findall(r'<script\b[^>]*src\s*=\s*["\']([^"\']+)["\']', code, re.I)
    ext_styles = re.findall(r'<link\b[^>]*rel\s*=\s*["\']?stylesheet[^>]*href\s*=\s*["\']([^"\']+)["\']', code, re.I)
    bad = [u for u in ext_scripts + ext_styles
           if u.lower().startswith(("http://", "https://", "//")) and not is_allowed(u, profile)]
    return item("S5_CODE_INLINE", "failed" if bad else "passed", {"external_code": bad})


def check_zip_index(entries, mode):
    if mode != "zip":
        return item("Z1_INDEX", "not_applicable", "单文件形态不适用")
    names = [n for n, _ in entries]
    ok = "index.html" in names
    return item("Z1_INDEX", "passed" if ok else "failed", {"index_present": ok, "files": names[:20]})


def check_zip_count(entries, mode, profile=None):
    if mode != "zip":
        return item("Z2_COUNT", "not_applicable", "单文件形态不适用")
    n = len(entries)
    limit = profile["max_files"] if profile else MAX_FILES
    return item("Z2_COUNT", "passed" if n <= limit else "failed", {"file_count": n, "limit": limit})


def check_zip_index_size(main_bytes, mode, profile=None):
    if mode != "zip" or main_bytes is None:
        return item("Z3_INDEX_SIZE", "not_applicable", "无 index.html 或非zip形态")
    n = len(main_bytes)
    limit = profile["index_cap"] if profile else TWO_MB
    return item("Z3_INDEX_SIZE", "passed" if n <= limit else "failed",
                {"index_bytes": n, "limit_bytes": limit})


def check_zip_relpath(main_text, entries, mode, profile=None):
    if mode != "zip":
        return item("Z4_RELPATH", "not_applicable", "单文件形态不适用")
    names = {n for n, _ in entries}
    bad, missing = resource_problems(entries, mode, profile)
    for ref in sorted(set(re.findall(r"[\"'(=]\s*(?:\./)?(assets/[\w.-]+\.[A-Za-z0-9]+)", main_text))):
        if ref not in names:
            missing.append(ref)
    return item("Z4_RELPATH", "failed" if bad or missing else "passed",
                {"non_relative_refs": bad, "missing_assets": missing})


# ------------------------------------------------------------------ network scan
NETWORK_PATTERNS = [
    ("XMLHttpRequest", re.compile(r"\bXMLHttpRequest\b")),
    ("fetch", re.compile(r"\bfetch\s*\(")),
    ("WebSocket", re.compile(r"\bWebSocket\s*\(")),
    ("import", re.compile(r"@import\b")),
    ("font_face", re.compile(r"@font-face\b")),
]


# Patterns that are only API/library presence - not by themselves an external call.
# Official spec bans external network CALLS, not the mere presence of these tokens.
LIB_API_PATTERNS = [
    ("XMLHttpRequest", re.compile(r"\bXMLHttpRequest\b")),
    ("fetch", re.compile(r"\bfetch\s*\(")),
    ("WebSocket", re.compile(r"\bWebSocket\s*\(")),
    ("import", re.compile(r"@import\b")),
    ("font_face", re.compile(r"@font-face\b")),
]
# A hardcoded external URL passed to a network API is a real call -> violation.
HARDCODED_CALL_RE = re.compile(
    r'(?<!window\.)\bfetch\s*\(\s*["\']((?:https?:)?//[^"\']+)["\']'   # fetch('http...')
    r'|\.open\s*\(\s*["\'][A-Z]+["\']\s*,\s*["\']((?:https?:)?//[^"\']+)["\']'  # xhr.open('GET','http...')
    r'|\bWebSocket\s*\(\s*["\']((?:https?:)?//[^"\']+)["\']'
    r'|(?:src|href)\s*=\s*["\'](https?://[^"\']+)["\']'
    r'|url\(\s*["\']?(https?://[^)"\'\s]+)', re.I)
# NOTE: window.open(storeUrl,'_self') is an allowed navigation (the CTA), NOT an
# external resource request; the negative lookbehind + method-arg form above
# deliberately excludes it. Only data/resource calls with a hardcoded URL count.


def network_scan(main_text, mode, profile=None):
    """Align with official wording: ban external network CALLS, not library tokens.

    - hardcoded external URL / external src|href / CSS url(http) -> failed (real call)
    - network API tokens present but only with dynamic args -> needs_human
      (cannot statically prove a call; kept blocking, never auto-pass)
    - none -> passed
    A platform profile whitelists only the network's own SDK script URLs.
    """
    code = normalized_code(main_text)
    hard, allowed = [], []
    for m in HARDCODED_CALL_RE.finditer(code):
        url = next((g for g in m.groups() if g), "")
        if is_allowed(url, profile):
            allowed.append(url)
            continue
        hard.append({"kind": "hardcoded_external", "line": line_of(code, m.start()), "url": url,
                     "snippet": code[max(0, m.start()-30):m.start()+70].strip()[:120]})
    api_tokens = []
    for kind, pat in LIB_API_PATTERNS:
        for m in pat.finditer(code):
            api_tokens.append({"kind": kind, "line": line_of(code, m.start()),
                               "snippet": code[max(0, m.start()-40):m.start()+60].strip()[:120]})
    if hard:
        status = "failed"
    elif api_tokens:
        status = "needs_human"
    else:
        status = "passed"
    ev = {"external_requests": hard, "library_api_tokens": api_tokens,
          "allowed_platform_sdk": allowed,
          "scan_order": ["strip_html_comments", "strip_js_comments", "scan_code"],
          "rationale": "官方原文禁外部网络调用；硬编码URL判违规，动态参数的库API无法静态证明，标needs_human（仍阻塞）"}
    return item("C1_COMMON_NET", status, ev), code


def check_common(main_text, mode, profile=None):
    """Three-state synthesis aligned to official common constraints.

    Official text: must work without mraid.js; portrait + responsive; no external
    calls. We fail only on machine-provable violations; unprovable items become
    needs_human (still blocking). We do NOT invent a viewport-meta hard gate.
    On a platform profile whose container provides MRAID, mraid calls are expected.
    """
    net, code = network_scan(main_text, mode, profile)
    # mraid: fail only on unguarded runtime calls (would break without mraid.js).
    stub_def = re.search(r"window\.mraid\s*=\s*window\.mraid\s*\|\|", code)
    guarded = bool(re.search(r"typeof\s+mraid\s*!==?\s*['\"]undefined['\"]|window\.mraid\s*&&|if\s*\(\s*window\.mraid", code))
    mraid_calls = [m.group(0) for m in re.finditer(r"\bmraid\.(?:open|init|start)\s*\(", code)]
    container_mraid = bool(profile and profile["mraid_provided"])
    mraid_dep = bool(mraid_calls and not stub_def and not guarded and not container_mraid)
    # portrait/responsive: viewport meta is one positive signal, not the only way.
    viewport = re.search(r'<meta\b[^>]*name\s*=\s*["\']viewport["\'][^>]*>', main_text, re.I)
    device_width = bool(viewport and "width=device-width" in viewport.group(0))
    responsive_signal = bool(re.search(r"@media|devicePixelRatio|innerWidth|innerHeight|canvas\.width|\.style\.width|vh\b|vw\b", code))
    portrait_evidence = device_width or responsive_signal

    statuses = [net["status"]]
    if mraid_dep:
        statuses.append("failed")
    if not portrait_evidence:
        statuses.append("needs_human")
    if "failed" in statuses:
        overall = "failed"
    elif "needs_human" in statuses:
        overall = "needs_human"
    else:
        overall = "passed"

    net_ev = dict(net["evidence"])
    net_ev["status"] = net["status"]
    return item("C1_COMMON", overall,
                {"network": net_ev, "mraid_dependency": mraid_dep,
                 "mraid_calls": mraid_calls, "has_defensive_stub": bool(stub_def),
                 "has_guard": guarded,
                 "portrait_viewport": device_width, "responsive_signal": responsive_signal,
                 "portrait_evidence": portrait_evidence},
                "官方只要求竖屏+响应式与无外部调用；无 viewport meta 不直接判违规，标 needs_human 由真机确认")


# ------------------------------------------------------------------ CTA check
BAD_CTA_PATTERNS = [
    ("location.href", re.compile(r"\blocation\.href\s*=")),
    ("location.assign", re.compile(r"\blocation\.assign\s*\(")),
    ("target_blank", re.compile(r"<a\b[^>]*target\s*=\s*['\"]_blank['\"]", re.I)),
]
# mraid.open is NOT a CTA bad-pattern here: official Must only mandates
# window.open('_self') for the CTA itself. `mraid.open("")` is a capability probe,
# not a CTA jump; charging it as a bad CTA is a false positive. mraid dependency
# (must work without mraid.js) is evaluated in check_common instead.


def platform_cta_check(main_text, mode, profile):
    """Platform profile: the network's own CTA call must be present.

    Adapt output wraps every rendered CTA in /*adk-cta*/ markers; a network
    without a verified CTA call (empty cta_mode) stays needs_human.
    """
    if profile["cta_mode"] == "window_open_self":
        # window_open_self 沿用通用 CTA 检查，不把 stub 或混合 _blank 当合规调用。
        return cta_check(main_text, mode)
    code = normalized_code(main_text)
    dead = dead_cta_spans(code)
    sig = PLATFORM_CTA_SIGNATURE.get(profile["cta_mode"])
    bad_patterns = []
    for kind, pat in BAD_CTA_PATTERNS:
        for m in pat.finditer(code):
            if _covered(m.start(), dead):
                continue
            bad_patterns.append({"kind": kind, "line": line_of(code, m.start())})
    wrapped = [w.group(1)[:160] for w in WRAP_RE.finditer(main_text)
               if not _covered(w.start(), dead_cta_spans(main_text))]
    hits = list(re.finditer(sig, code)) if sig else []
    live = [m for m in hits if not _covered(m.start(), dead)]
    packed = fit.describe_packed_assets(main_text)
    reason = ""
    if bad_patterns:
        status = "failed"
    elif not sig:
        status = "needs_human"
    elif live:
        status = "passed"
    elif packed["present"]:
        status = "needs_human"
        reason = "cta_not_in_cleartext"
    else:
        status = "failed"
    return item("M1_CTA", status, {
        "profile": profile["id"], "cta_mode": profile["cta_mode"] or None,
        "expected_call": sig, "expected_call_hits": len(live),
        "dead_code_hits_ignored": len(hits) - len(live),
        "reason": reason,
        "packed_assets": packed["kinds"] if packed["present"] else [],
        "adk_wrapped_ctas": wrapped, "bad_patterns": bad_patterns,
        "note": "平台口径：CTA 必须是该渠道自己的、会执行的调用。只出现在 console.log(function(){...}.toString()) 里的不算；明文没有、资源在编码块里时标 needs_human（cta_not_in_cleartext），不判 failed",
    })


def cta_check(main_text, mode, profile=None):
    if profile:
        return platform_cta_check(main_text, mode, profile)
    code = normalized_code(main_text)
    dead = dead_cta_spans(code)
    opens = []
    dead_ignored = 0
    for m in re.finditer(r"window\.open\s*\(", code):
        if _covered(m.start(), dead):
            dead_ignored += 1
            continue
        # extract balanced-ish args up to closing paren on same statement
        start = m.end()
        depth = 1
        j = start
        while j < len(code) and depth > 0:
            if code[j] == "(":
                depth += 1
            elif code[j] == ")":
                depth -= 1
            j += 1
        args = code[start:j-1]
        second = re.search(r",\s*['\"]([^'\"]+)['\"]", args)
        target = second.group(1) if second else None
        # Only the current statement line decides stub context. A wide window
        # would swallow a real CTA that merely sits near a defensive mraid stub.
        line_start = code.rfind("\n", 0, m.start()) + 1
        line_end = code.find("\n", m.end())
        line_end = len(code) if line_end < 0 else line_end
        stmt = code[line_start:line_end].lower()
        is_stub = bool(re.search(r"window\.mraid\s*=\s*window\.mraid\s*\|\||stub|shim|noop", stmt))
        opens.append({"line": line_of(code, m.start()), "target": target,
                      "is_stub_context": is_stub, "args": args.strip()[:160]})
    real_opens = [o for o in opens if not o["is_stub_context"]]
    good = [o for o in real_opens if o["target"] == "_self"]
    bad_target = [o for o in real_opens if o["target"] not in (None, "_self")]
    bad_patterns = []
    for kind, pat in BAD_CTA_PATTERNS:
        for m in pat.finditer(code):
            if _covered(m.start(), dead):
                continue
            bad_patterns.append({"kind": kind, "line": line_of(code, m.start())})
    packed = fit.describe_packed_assets(main_text)
    reason = ""
    if bad_patterns or bad_target or (real_opens and not good):
        status = "failed"
    elif good:
        status = "passed"
    else:
        status = "needs_human"
        if packed["present"]:
            reason = "cta_not_in_cleartext"
    return item("M1_CTA", status, {
        "window_open_calls": opens, "cta_calls": real_opens, "compliant_calls": good,
        "bad_target_calls": bad_target, "bad_patterns": bad_patterns,
        "stub_calls_ignored": [o for o in opens if o["is_stub_context"]],
        "dead_code_hits_ignored": dead_ignored,
        "reason": reason,
        "packed_assets": packed["kinds"] if packed["present"] else [],
        "zip_only_once_rule": "zip 只需一次即可；本判定不因多次合规调用而失败" if mode == "zip" else "",
    })


def rights_check(main_text, manifest=None):
    text = main_text
    if manifest and os.path.isfile(manifest):
        text += "\n" + open(manifest, encoding="utf-8", errors="replace").read()
    low = text.lower()
    research = bool(re.search(r"research_only|deployable\s*[=:]\s*false", low))
    deployable = bool(re.search(r"deployable\s*[=:]\s*true", low))
    if research and not deployable:
        status = "failed"
    elif deployable and not research:
        status = "passed"
    elif research and deployable:
        status = "needs_human"
    else:
        status = "needs_human"
    return item("R1_RIGHTS", status, {
        "research_only_signal": research, "deployable_signal": deployable,
        "note": "三级判定；无标记不默认放行。素材权利转换绝不自动执行。"
    })


# ------------------------------------------------------------------ commands
def cmd_rules(opts=None):
    return {"ok": True, "command": "rules", "spec": "SPEC.md", "rules": RULES,
            "thresholds": {"five_mb": FIVE_MB, "two_mb": TWO_MB, "max_files": MAX_FILES}}


def resolve_profile(opts):
    """(profile, error_dict). No --platform -> generic union profile."""
    pid = opts.get("platform")
    if not pid:
        return None, None
    try:
        return platform_profile(pid), None
    except KeyError:
        return None, fail("unknown_platform", platform=pid,
                          available=sorted(load_matrix()["platforms"]))


def cmd_audit(opts):
    path = opts.get("path") or (opts.get("_pos") or [None])[0]
    if not path or not os.path.exists(path):
        return fail("artifact_not_found", path=path)
    profile, err = resolve_profile(opts)
    if err:
        return err
    mode = opts.get("mode") or detect_mode(path)
    if mode not in ("single", "zip"):
        return fail("mode_undetermined", path=path, hint="pass --mode single|zip")
    entries, main_text, main_bytes = load_artifact(path, mode)
    if mode == "zip" and main_bytes is None:
        return fail("index_html_missing", path=path)
    zip_file_bytes = os.path.getsize(path) if mode == "zip" else None
    restricted = MARKER in main_text
    if mode == "zip":
        with zipfile.ZipFile(path) as archive:
            restricted |= archive.comment == RESTRICTION.encode("ascii")
    form = "snippet" if mode == "single" and path.lower().endswith(".snippet.html") else mode
    allowed_forms = (["snippet"] if profile["delivery_mode"] == "bid_response"
                     else profile["package_type"].split("|")) if profile else []
    package_status = ("passed" if form in allowed_forms else "failed") if profile else "not_applicable"
    manifest = opts.get("manifest")
    if manifest and not os.path.isfile(manifest):
        return fail("rights_manifest_not_found", path=manifest)
    rights_manifest = ({"path": os.path.abspath(manifest), "sha256": sha256_file(manifest)}
                       if manifest else None)
    checks = [
        check_ext(path, mode),
        check_size(entries, mode, main_bytes, profile, zip_file_bytes),
        check_single_inline(main_text, mode, profile),
        check_datauri(main_text, mode),
        check_code_inline(main_text, mode, profile),
        check_zip_index(entries, mode),
        check_zip_count(entries, mode, profile),
        check_zip_index_size(main_bytes, mode, profile),
        check_zip_relpath(main_text, entries, mode, profile),
        check_common(main_text, mode, profile),
        cta_check(main_text, mode, profile),
        rights_check(main_text, manifest),
        check_platform(profile),
        item("P2_PACKAGE", package_status, {"actual": form, "allowed": allowed_forms}),
        item("R2_USAGE", "failed" if restricted else "not_applicable",
             RESTRICTION if restricted else "no inherited restriction marker"),
    ]
    applicable = [c for c in checks if c["status"] != "not_applicable"]
    failed = [c["id"] for c in applicable if c["status"] == "failed"]
    needs = [c["id"] for c in applicable if c["status"] == "needs_human"]
    artifact = sha256_file(path)
    return {"ok": not failed and not needs, "command": "audit", "mode": mode,
            "profile": profile["id"] if profile else "generic_union",
            "artifact_path": os.path.abspath(path),
            "artifact_sha256": artifact, "checks": checks,
            "failed": failed, "needs_human": needs,
            "blocked": failed + needs,
            "usage_restriction": RESTRICTION if restricted else None,
            "rights_manifest": rights_manifest,
            "submit_ready": False,
            "thresholds": {"five_mb": FIVE_MB, "two_mb": TWO_MB, "max_files": MAX_FILES},
            "manual_fallback_required": bool(failed or needs), "fallback": FALLBACK}


def cmd_cta(opts):
    path = opts.get("path") or (opts.get("_pos") or [None])[0]
    if not path or not os.path.exists(path):
        return fail("artifact_not_found", path=path)
    profile, err = resolve_profile(opts)
    if err:
        return err
    mode = opts.get("mode") or detect_mode(path) or "single"
    _, text, _ = load_artifact(path, mode)
    res = cta_check(text, mode, profile)
    return {"ok": res["status"] == "passed", "command": "cta.check", "mode": mode,
            "profile": profile["id"] if profile else "generic_union",
            "artifact_sha256": sha256_file(path), "check": res,
            "manual_fallback_required": res["status"] != "passed", "fallback": FALLBACK}


def cmd_network(opts):
    path = opts.get("path") or (opts.get("_pos") or [None])[0]
    if not path or not os.path.exists(path):
        return fail("artifact_not_found", path=path)
    profile, err = resolve_profile(opts)
    if err:
        return err
    mode = opts.get("mode") or detect_mode(path) or "single"
    _, text, _ = load_artifact(path, mode)
    res, _ = network_scan(text, mode, profile)
    return {"ok": res["status"] == "passed", "command": "network.scan", "mode": mode,
            "profile": profile["id"] if profile else "generic_union",
            "artifact_sha256": sha256_file(path), "check": res,
            "manual_fallback_required": res["status"] != "passed", "fallback": FALLBACK}


def cmd_rights(opts):
    path = opts.get("path") or (opts.get("_pos") or [None])[0]
    if not path or not os.path.exists(path):
        return fail("artifact_not_found", path=path)
    mode = opts.get("mode") or detect_mode(path) or "single"
    _, text, _ = load_artifact(path, mode)
    res = rights_check(text, opts.get("manifest"))
    return {"ok": res["status"] == "passed", "command": "rights.check", "check": res,
            "manual_fallback_required": res["status"] != "passed", "fallback": FALLBACK}


COMMANDS = {"rules": cmd_rules, "audit": cmd_audit, "cta": cmd_cta,
            "network": cmd_network, "rights": cmd_rights}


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
        return emit({"ok": True, "commands": sorted(COMMANDS), "help": "audit.py <command> [args]"})
    name = argv[0]
    if name not in COMMANDS:
        return emit(fail("unknown_command", name=name, available=sorted(COMMANDS)), 2)
    opts = parse(argv[1:])
    try:
        return emit(COMMANDS[name](opts))
    except Exception as e:
        return emit(fail("internal_error", detail=str(e)), 3)


if __name__ == "__main__":
    raise SystemExit(main())
