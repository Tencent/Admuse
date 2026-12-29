#!/usr/bin/env python3
"""Build a channel-compliant zip from a single playable HTML.

- root index.html; extracted assets under assets/ referenced by relative paths
- deterministic: fixed timestamp, sorted names, no compression metadata drift
- zip-slip safe: asset names are sanitized to basename only
- thresholds: index.html <=2MB, files <=100. The 5MB gate reports both the
  uploaded zip and the uncompressed member sum. Generic packing does not
  document which number the cap uses: both over is a hard fail, disagreement
  is size_status=needs_human (ok stays false).
"""
from __future__ import annotations
import base64
import hashlib
import json
import os
import re
import sys
import zipfile

from adapt import judge_size
from handoff import MARKER, RESTRICTION, validate

FIVE_MB = 5 * 1024 * 1024
TWO_MB = 2 * 1024 * 1024
MAX_FILES = 100
FIXED_TIME = (1980, 1, 1, 0, 0, 0)
FALLBACK = (
    "packing is deterministic but the result still needs `audit --mode zip` and a "
    "bound browser replay bound to the zip sha256. If over threshold, reduce raw "
    "assets (aim 3.5MB) or split per channel; never claim submit_ready from packing alone."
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


DATA_URI = re.compile(r"data:(image|audio)/([a-zA-Z0-9.+-]+);base64,([A-Za-z0-9+/=\s]+)")


def safe_name(mime_sub, idx):
    ext = mime_sub.lower().replace("jpeg", "jpg").replace("x-m4a", "m4a")
    ext = re.sub(r"[^a-z0-9]", "", ext) or "bin"
    return "assets/%03d.%s" % (idx, ext)


def cmd_pack(opts):
    src = opts.get("path") or (opts.get("_pos") or [None])[0]
    out = opts.get("out")
    if not src or not os.path.isfile(src):
        return fail("source_not_found", path=src)
    if not out:
        return fail("out_required", hint="pass --out <package.zip>")
    if os.path.realpath(src) == os.path.realpath(out) or (os.path.exists(out) and os.path.samefile(src, out)):
        return fail("output_overwrites_input")
    raw = open(src, "rb").read()
    platform = (opts.get("platform") or "").strip().lower()
    try:
        handoff = validate(opts, src, raw, "pack", [platform] if platform else [], ["zip"], [out])
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return fail("invalid_derivation_handoff", detail=str(exc))
    text = raw.decode("utf-8", "replace")
    restricted = handoff is not None or MARKER in text
    counter = [0]
    extracted = []

    def repl(m):
        kind, subtype, b64 = m.group(1), m.group(2), m.group(3)
        try:
            data = base64.b64decode(re.sub(r"\s+", "", b64), validate=False)
        except Exception:
            return m.group(0)
        if not data:
            return m.group(0)
        name = safe_name(subtype, counter[0])
        counter[0] += 1
        extracted.append((name, data, len(m.group(0))))
        return name

    # In a combined zip-only request preserve every byte of the verified HTML.
    # Generic standalone packing retains its existing asset-extraction behavior.
    index_bytes = raw if restricted else DATA_URI.sub(repl, text).encode("utf-8")
    entries = [("index.html", index_bytes)] + [(n, d) for n, d, _ in extracted]
    total = sum(len(d) for _, d in entries)
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        if restricted:
            zf.comment = RESTRICTION.encode("ascii")
        for name, data in sorted(entries, key=lambda x: x[0]):
            info = zipfile.ZipInfo(name, date_time=FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, data)
    pkg = open(out, "rb").read()
    size_status = judge_size(total, len(pkg), FIVE_MB, "zip", "unspecified")
    index_over = len(index_bytes) > TWO_MB
    count_over = len(entries) > MAX_FILES
    over = size_status == "failed" or index_over or count_over
    ok = size_status == "passed" and not index_over and not count_over
    return {
        "ok": ok, "command": "pack", "output": out,
        "artifact_sha256": sha(pkg), "source_sha256": sha(raw),
        "entries": [{"name": n, "bytes": len(d)} for n, d in sorted(entries, key=lambda x: x[0])],
        "file_count": len(entries), "total_bytes": total, "uncompressed_bytes": total,
        "zip_file_bytes": len(pkg), "index_bytes": len(index_bytes),
        "size_status": size_status,
        "thresholds": {"five_mb": FIVE_MB, "two_mb": TWO_MB, "max_files": MAX_FILES},
        "over_threshold": over,
        "assets_extracted": len(extracted),
        "all_paths_relative": True, "root_index": True, "zip_slip_safe": True,
        "needs_replay": True,
        "usage_restriction": RESTRICTION if restricted else None,
        "handoff": handoff,
        "manual_fallback_required": not ok,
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
        return emit({"ok": True, "command": "pack", "help": "pack --path <html> --out <zip>"})
    if argv[0] != "pack":
        return emit(fail("unknown_command", name=argv[0]), 2)
    try:
        return emit(cmd_pack(parse(argv[1:])))
    except Exception as e:
        return emit(fail("internal_error", detail=str(e)), 3)


if __name__ == "__main__":
    raise SystemExit(main())
