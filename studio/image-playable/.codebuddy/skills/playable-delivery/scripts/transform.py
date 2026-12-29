#!/usr/bin/env python3
"""Equivalence-only CTA rewrite + size advice. Never rewrites asset rights.

After any rewrite the caller MUST re-run audit and a bound browser replay against
the NEW artifact hash. This module never declares submit_ready.
"""
from __future__ import annotations
import hashlib
import json
import os
import re
import sys

FIVE_MB = 5 * 1024 * 1024
ADVISORY_RAW_MB = 3.5 * 1024 * 1024
FALLBACK = (
    "rewrites are equivalence-only and must be verified: re-run `audit` on the new "
    "artifact, then a bound browser replay bound to its sha256. Asset rights are "
    "never rewritten automatically - replace research_only assets manually with "
    "licensed ones and re-register the manifest."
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


def protected_split(text):
    """Split only on comments; keep quoted strings inside code segments.

    Rewrites target statements like `location.href='url';` whose URL is quoted,
    so cutting at quote boundaries would break the match. We only protect
    comments (HTML/JS), which must never be rewritten.
    """
    segs = []
    i, n = 0, len(text)
    buf = []
    quote = None
    esc = False
    while i < n:
        c = text[i]
        if quote:
            buf.append(c)
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == quote:
                quote = None
            i += 1
            continue
        if c in ("'", '"', "`"):
            quote = c
            buf.append(c)
            i += 1
            continue
        if text[i:i+4] == "<!--":
            if buf:
                segs.append(("code", "".join(buf))); buf = []
            j = text.find("-->", i + 4)
            j = n if j < 0 else j + 3
            segs.append(("comment", text[i:j])); i = j
            continue
        if c == "/" and i + 1 < n and text[i+1] == "/":
            if buf:
                segs.append(("code", "".join(buf))); buf = []
            j = text.find("\n", i + 2)
            j = n if j < 0 else j
            segs.append(("comment", text[i:j])); i = j
            continue
        if c == "/" and i + 1 < n and text[i+1] == "*":
            if buf:
                segs.append(("code", "".join(buf))); buf = []
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            segs.append(("comment", text[i:j])); i = j
            continue
        buf.append(c)
        i += 1
    if buf:
        segs.append(("code", "".join(buf)))
    return segs


def _mraid_open_repl(m):
    """mraid.open(u) -> window.open(u,'_self'), but never touch probe calls.

    `mraid.open("")` / `mraid.open()` are feature-detection probes; rewriting them
    to window.open would open a blank window. Only rewrite calls with a non-empty
    argument that looks like a store URL / variable.
    """
    arg = m.group(1).strip()
    if not arg or re.fullmatch(r"['\"]\s*['\"]", arg):
        return m.group(0)
    return "window.open(%s, '_self')" % arg


_END_ASSIGNMENT = r"(?:;|(?=\r?\n[ \t]*(?:[A-Za-z_$][\w$]*[ \t]*[.(=]|\}|</script\b))|(?=\Z))"
REWRITES = [
    # location.href = URL  ->  window.open(URL, '_self')  (both navigate current window)
    (re.compile(r"(?<![\w$.])(?:window\.)?location\.href[ \t]*=[ \t]*([^;\r\n]+?)" + _END_ASSIGNMENT),
     lambda m: "window.open(%s, '_self');" % m.group(1).strip()),
    (re.compile(r"\bwindow\.location[ \t]*=[ \t]*([^;\r\n]+?)" + _END_ASSIGNMENT),
     lambda m: "window.open(%s, '_self');" % m.group(1).strip()),
    (re.compile(r"\blocation\.assign\s*\(\s*([^)]+)\)\s*;"), lambda m: "window.open(%s, '_self');" % m.group(1).strip()),
    # window.open(URL, '_blank') -> '_self'
    (re.compile(r"(window\.open\s*\([^,]+,\s*)['\"]_blank['\"]"), lambda m: m.group(1) + "'_self'"),
    # window.open(URL) with no target -> add '_self'
    (re.compile(r"\bwindow\.open\s*\(([^,()]+)\)"), lambda m: "window.open(%s, '_self')" % m.group(1).strip()
     if not m.group(1).strip().lower().startswith(("'_", "\"_", "'about", "data:")) else m.group(0)),
    # mraid.open(non-empty) -> window.open(...,'_self'); probe calls are skipped
    (re.compile(r"\bmraid\.open\s*\(([^()]*)\)"), _mraid_open_repl),
]


def rewrite_code(code):
    from adapt import store_argument

    changes = []
    for pat, repl in REWRITES:
        def sub(m):
            old = m.group(0)
            arg = m.group(1)
            if arg.lstrip().startswith("window.open"):
                arg = arg[arg.index("(") + 1:arg.rindex(",")]
            if not store_argument(arg, code):
                return old
            new = repl(m)
            if new != old:
                changes.append({"from": old[:160], "to": new[:160]})
            return new
        code = pat.sub(sub, code)
    return code, changes


def resolve_target(opts):
    """(target_bytes, source). Explicit --target-bytes > --platform cap > legacy 92% of 5MB."""
    if opts.get("target_bytes"):
        try:
            return int(opts["target_bytes"]), "target_bytes"
        except ValueError:
            raise ValueError("target_bytes must be an integer")
    pid = (opts.get("platform") or "").strip().lower()
    if pid:
        import adapt
        platforms = adapt.load_matrix()["platforms"]
        if pid not in platforms:
            raise KeyError(pid)
        cfg = platforms[pid]
        cap = adapt.caps_for(cfg, "single")[0] or adapt.caps_for(cfg, "zip")[0]
        return (cap or FIVE_MB), "platform:" + pid + ("" if cap else ":cap_unconfirmed->5MB")
    return int(FIVE_MB * 0.92), "default_92pct_of_5MB"


def compress_images(text, target_bytes, aggressive=False):
    """Progressive image shrink via fit.py (shared with adapt). Audio untouched."""
    import fit
    new, rep = fit.fit_text(text, target_bytes, "single", aggressive, budget_s=60.0)
    return new, rep


def cmd_transform(opts):
    src = opts.get("path") or (opts.get("_pos") or [None])[0]
    out = opts.get("out")
    if not src or not os.path.isfile(src):
        return fail("source_not_found", path=src)
    if not out:
        return fail("out_required", hint="pass --out <path>")
    raw = open(src, "rb").read()
    text = raw.decode("utf-8", "replace")
    before = sha(raw)
    segs = protected_split(text)
    all_changes = []
    rewritten = []
    for kind, seg in segs:
        if kind == "code":
            new, ch = rewrite_code(seg)
            rewritten.append(new)
            all_changes.extend(ch)
        else:
            rewritten.append(seg)
    cta_text = "".join(rewritten)
    compression = {"attempted": False}
    if opts.get("compress") in ("1", "true", "yes", True):
        try:
            target, target_src = resolve_target(opts)
        except (KeyError, ValueError) as e:
            return fail("invalid_compress_target", detail=str(e))
        cta_text, compression = compress_images(cta_text, target, (opts.get("fit") or "").lower() == "aggressive")
        compression["target_source"] = target_src
    result = cta_text.encode("utf-8")
    after = sha(result)
    # Never touch rights markers; report them explicitly.
    low = text.lower()
    rights_signal = "research_only/deployable=false" if re.search(r"research_only|deployable\s*[=:]\s*false", low) else \
                    ("deployable=true" if re.search(r"deployable\s*[=:]\s*true", low) else "unmarked")
    # Always write a deliverable output (unchanged samples are copied verbatim).
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "wb") as f:
        f.write(result)
    return {
        "ok": True, "command": "transform",
        "source_sha256": before, "output_sha256": after,
        "changed": before != after, "changes": all_changes,
        "output_path": out,
        "rights_signal": rights_signal,
        "rights_rewritten": False,
        "compression": compression,
        "size": {"source_bytes": len(raw), "output_bytes": len(result),
                 "five_mb": FIVE_MB, "over_limit": len(result) > FIVE_MB,
                 "advisory_raw_bytes": ADVISORY_RAW_MB,
                 "advice": "base64 涨约33%；原始素材建议压到3.5MB(3670016字节)内以稳过5MB"},
        "needs_replay": before != after,
        "next_steps": (["re-run audit --path <out>", "browser replay bound to output_sha256"] if before != after else []),
        "manual_fallback_required": rights_signal != "deployable=true",
        "fallback": FALLBACK,
    }


def parse(argv):
    opts, pos = {}, []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("--") and i + 1 < len(argv) and not argv[i+1].startswith("--"):
            opts[a[2:].replace("-", "_")] = argv[i+1]; i += 2
        else:
            pos.append(a); i += 1
    opts["_pos"] = pos
    return opts


def main():
    argv = sys.argv[1:]
    if not argv or argv[0] in ("-h", "--help"):
        return emit({"ok": True, "command": "transform", "help": "transform --path <html> --out <new.html> [--compress 1 [--platform <id> | --target-bytes N] [--fit aggressive]]"})
    if argv[0] != "transform":
        return emit(fail("unknown_command", name=argv[0]), 2)
    try:
        return emit(cmd_transform(parse(argv[1:])))
    except Exception as e:
        return emit(fail("internal_error", detail=str(e)), 3)


if __name__ == "__main__":
    raise SystemExit(main())
