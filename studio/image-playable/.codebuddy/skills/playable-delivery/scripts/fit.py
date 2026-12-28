#!/usr/bin/env python3
"""Shared size fitting: shrink embedded data-URI images until a platform cap is met.

Used by adapt.py (per-platform artifacts) and transform.py (--compress).
Not a CLI entry; it is imported, never whitelisted in toolkit.py.

Rules
- Progressive: tiers go from lossless to increasingly lossy; within a tier the
  largest image goes first; stop the moment the target is reached.
- Pixel dimensions are NEVER changed unless aggressive=True (game code may
  depend on image size). Every change is reported, lossy ones flagged.
- Audio / SVG / GIF / animated images are never touched. When the target
  cannot be reached the report carries a byte breakdown (code / image / audio)
  so the caller can tell the human what to cut.
- Always re-encodes from the ORIGINAL bytes (no generation loss across tiers)
  and keeps a result only if it is smaller than the current one.
- Needs Pillow; degrades to a structured `pillow_unavailable` report.
- Time-boxed by `deadline`; callers share one deadline across platforms.
"""
from __future__ import annotations
import base64
import hashlib
import re
import time
from io import BytesIO

URI_RE = re.compile(r"data:(image|audio)/([a-zA-Z0-9.+-]+);base64,([A-Za-z0-9+/=]+)")
_B64_BLOCK = re.compile(r"[A-Za-z0-9+/]{1400,}={0,2}")
_BROTLI_HINT = re.compile(r"brotli|BrotliDecode|unbrotli", re.I)
_DEFLATE_HINT = re.compile(r"\b(?:pako|fflate|inflate|gunzip)\b")
ZIP_PATH_LEN = len("assets/000.png")
MIN_IMAGE_BYTES = 1024
COMPRESSIBLE = {"png", "jpeg", "jpg", "webp"}

# (label, quality, alpha_mode, scale). alpha_mode: how images WITH alpha are
# re-encoded: "png" lossless, "q256"/"q128"/"q64" palette PNG, "webp" lossy WebP.
SAFE_TIERS = [
    ("lossless", 90, "png", 1.0),
    ("q82", 82, "q256", 1.0),
    ("q70", 70, "webp", 1.0),
    ("q58", 58, "webp", 1.0),
    ("q45", 45, "webp", 1.0),
]
AGGRESSIVE_TIERS = [
    ("q58_x0.85", 58, "webp", 0.85),
    ("q55_x0.7", 55, "webp", 0.7),
    ("q50_x0.55", 50, "webp", 0.55),
    ("q45_x0.4", 45, "webp", 0.4),
]
_CACHE = {}


def _sniff_prefix(raw, text):
    if raw.startswith(b"\x1f\x8b"):
        return "gzip"
    if len(raw) >= 2 and raw[0] == 0x78 and raw[1] in (0x01, 0x5E, 0x9C, 0xDA):
        return "zlib"
    if raw.startswith(b"\x89PNG"):
        return "base64_png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "base64_jpeg"
    if raw.startswith(b"GIF8"):
        return "base64_gif"
    if raw.startswith(b"RIFF") and b"WEBP" in raw[:16]:
        return "base64_webp"
    if _BROTLI_HINT.search(text):
        return "brotli"
    if _DEFLATE_HINT.search(text):
        return "deflate"
    return "base64"


def describe_packed_assets(text):
    """Non-data-URI payloads fit will not recompress.

    Reports encoding and approximate decoded size. Does not decode the payload
    or rewrite it: packed blocks often carry loader offsets and checksums.
    """
    masked = URI_RE.sub(lambda m: " " * (m.end() - m.start()), text)
    groups = {}
    total = 0
    for m in _B64_BLOCK.finditer(masked):
        blob = m.group(0)
        usable = blob[:len(blob) - (len(blob) % 4)]
        if len(usable) < 1400:
            continue
        try:
            prefix = base64.b64decode(usable[:64], validate=False)[:16]
        except Exception:
            continue
        pad = 2 if usable.endswith("==") else 1 if usable.endswith("=") else 0
        approx = (len(usable) // 4) * 3 - pad
        if approx < 1024:
            continue
        kind = _sniff_prefix(prefix, text)
        g = groups.setdefault(kind, {"encoding": kind, "count": 0, "approx_bytes": 0})
        g["count"] += 1
        g["approx_bytes"] += approx
        total += approx
    if not groups:
        return {"present": False, "kinds": [], "approx_bytes": 0, "advice": ""}
    kinds = sorted(groups.values(), key=lambda g: -g["approx_bytes"])
    label = ", ".join("%s x%d" % (g["encoding"], g["count"]) for g in kinds)
    advice = (
        "没有可自动压缩的 data:image 图片。检测到打包资源（%s，约 %d 字节）。"
        "这些块不会被解开重压，避免改坏加载器的偏移和校验。"
        "请在出包前压缩块内素材，或改成 data:image / data:audio URI，或 zip 内独立文件后再跑 fit。"
    ) % (label, total)
    return {"present": True, "kinds": kinds, "approx_bytes": total, "advice": advice}


def _b64_len(n):
    return 4 * ((n + 2) // 3)


def _uri_len(mime, n):
    return len("data:%s;base64," % mime) + _b64_len(n)


def _has_alpha(im):
    return im.mode in ("RGBA", "LA", "PA") or "A" in im.getbands() or \
        (im.mode == "P" and "transparency" in im.info)


def _encode(raw, sub, tier):
    """Return (data, mime, lossless, (w, h)) or None. Raises on bad image data."""
    from PIL import Image
    label, q, alpha_mode, scale = tier
    im = Image.open(BytesIO(raw))
    if getattr(im, "is_animated", False):
        return None
    im.load()
    lossless = scale >= 1.0
    if scale < 1.0:
        w, h = im.size
        im = im.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.LANCZOS)
    size = im.size
    buf = BytesIO()
    if sub in ("jpeg", "jpg"):
        im.convert("RGB").save(buf, format="JPEG", quality=q, optimize=True)
        return buf.getvalue(), "image/jpeg", False, size
    if sub == "webp" and label == "lossless":
        return None  # nothing lossless to gain from a WebP source
    if _has_alpha(im):
        rgba = im.convert("RGBA")
        if alpha_mode == "png":
            rgba.save(buf, format="PNG", optimize=True)
            return buf.getvalue(), "image/png", lossless, size
        if alpha_mode.startswith("q"):
            colors = int(alpha_mode[1:])
            rgba.quantize(colors=colors, method=Image.FASTOCTREE).save(buf, format="PNG", optimize=True)
            return buf.getvalue(), "image/png", False, size
        rgba.save(buf, format="WEBP", quality=q, method=4)
        return buf.getvalue(), "image/webp", False, size
    rgb = im.convert("RGB")
    if label == "lossless":
        rgb.save(buf, format="WEBP", lossless=True, method=4)
        return buf.getvalue(), "image/webp", lossless, size
    rgb.save(buf, format="WEBP", quality=q, method=4)
    return buf.getvalue(), "image/webp", False, size


def _encode_cached(digest, raw, sub, tier):
    key = (digest, tier)
    if key not in _CACHE:
        _CACHE[key] = _encode(raw, sub, tier)
    return _CACHE[key]


def fit_text(text, target, form="single", aggressive=False, budget_s=40.0, budget=None):
    """Time-boxed wrapper. `budget` is a shared {"left": seconds} dict that callers
    pass across many fits (one per platform); only time spent INSIDE fitting is
    charged to it, so audit/zip work elsewhere never starves later platforms."""
    t0 = time.time()
    left = budget["left"] if budget is not None else budget_s
    try:
        return _fit_text(text, target, form, aggressive, t0 + max(0.0, left))
    finally:
        if budget is not None:
            budget["left"] = max(0.0, budget["left"] - (time.time() - t0))


def _fit_text(text, target, form, aggressive, deadline):
    """Shrink inline images of `text` until the measured size is <= target.

    form="single": measured size = bytes of the HTML text (data URIs inline).
    form="zip":    measured size = index.html (URIs -> assets/NNN.ext) + every
                   asset file, uncompressed - the same measure audit.py uses.
    Returns (new_text, report). Never raises on image errors.
    """
    base_bytes = len(text.encode("utf-8"))
    groups, occ = {}, []
    for m in URI_RE.finditer(text):
        try:
            raw = base64.b64decode(m.group(3), validate=False)
        except Exception:
            continue
        if not raw:
            continue
        digest = hashlib.sha256(raw).hexdigest()
        g = groups.get(digest)
        if g is None:
            g = groups[digest] = {
                "kind": m.group(1), "sub": m.group(2).lower(), "raw": raw,
                "cur": raw, "mime": "%s/%s" % (m.group(1), m.group(2)),
                "n": 0, "orig_len": 0, "change": None,
            }
        g["n"] += 1
        g["orig_len"] += m.end() - m.start()
        occ.append((digest, m.start(), m.end()))
    occ_total_len = sum(e - s for _, s, e in occ)
    skeleton = base_bytes - occ_total_len + len(occ) * ZIP_PATH_LEN

    def measure():
        if form == "zip":
            return skeleton + sum(len(g["cur"]) for g in groups.values())
        return base_bytes + sum(
            g["n"] * _uri_len(g["mime"], len(g["cur"])) - g["orig_len"]
            for g in groups.values() if g["change"])

    def breakdown():
        img = sum(len(g["cur"]) for g in groups.values() if g["kind"] == "image")
        aud = sum(len(g["cur"]) for g in groups.values() if g["kind"] == "audio")
        mult = 1.0 if form == "zip" else 4 / 3
        return {"code_bytes": skeleton, "image_bytes": int(img * mult), "audio_bytes": int(aud * mult),
                "note": "image/audio bytes are the contribution to the measured size"}

    before = measure()
    rep = {"attempted": False, "form": form, "mode": "aggressive" if aggressive else "safe",
           "target_bytes": target, "bytes_before": before, "bytes_after": before,
           "within_target": before <= target, "lossy": False, "images_changed": 0,
           "changes": [], "tier_reached": None, "breakdown": breakdown()}
    if before <= target:
        return text, rep
    candidates = sorted((d for d, g in groups.items()
                         if g["kind"] == "image" and g["sub"] in COMPRESSIBLE and len(g["raw"]) >= MIN_IMAGE_BYTES),
                        key=lambda d: -len(groups[d]["raw"]))
    if not candidates:
        packed = describe_packed_assets(text)
        if packed["present"]:
            rep["reason"] = "packed_assets_not_data_uri"
            rep["packed_assets"] = {"kinds": packed["kinds"], "approx_bytes": packed["approx_bytes"]}
            rep["advice"] = packed["advice"]
        else:
            rep["reason"] = "no_compressible_images"
        return text, rep
    try:
        import PIL  # noqa: F401
    except Exception as e:
        rep["reason"] = "pillow_unavailable"
        rep["detail"] = str(e)[:120]
        return text, rep

    rep["attempted"] = True
    errors = []
    tiers = SAFE_TIERS + (AGGRESSIVE_TIERS if aggressive else [])
    out_of_time = False
    for tier in tiers:
        for d in candidates:
            if measure() <= target:
                break
            if time.time() > deadline:
                out_of_time = True
                break
            g = groups[d]
            try:
                res = _encode_cached(d, g["raw"], g["sub"], tier)
            except Exception as e:
                errors.append(str(e)[:100])
                continue
            if not res or len(res[0]) >= len(g["cur"]):
                continue
            data, mime, lossless, size = res
            g["cur"], g["mime"] = data, mime
            g["change"] = {"from_bytes": len(g["raw"]), "to_bytes": len(data),
                           "from_mime": "%s/%s" % (g["kind"], g["sub"]), "to_mime": mime,
                           "tier": tier[0], "lossless": lossless,
                           "scaled": tier[3] < 1.0, "occurrences": g["n"]}
            rep["tier_reached"] = tier[0]
        if out_of_time or measure() <= target:
            break

    changed = {d for d, g in groups.items() if g["change"]}
    if changed:
        parts, last = [], 0
        for d, s, e in occ:
            if d in changed:
                g = groups[d]
                parts.append(text[last:s])
                parts.append("data:%s;base64,%s" % (g["mime"], base64.b64encode(g["cur"]).decode("ascii")))
                last = e
        parts.append(text[last:])
        text = "".join(parts)
    after = measure()
    changes = [groups[d]["change"] for d in changed]
    rep.update({
        "bytes_after": after, "within_target": after <= target,
        "images_changed": len(changed), "images_seen": len(groups),
        "lossy": any(not c["lossless"] for c in changes),
        "scaled": any(c["scaled"] for c in changes),
        "changes": sorted(changes, key=lambda c: -c["from_bytes"])[:12],
        "breakdown": breakdown(),
    })
    if errors:
        rep["image_errors"] = errors[:5]
    if out_of_time:
        rep["reason"] = "time_budget_exhausted"
    elif after > target:
        rep["reason"] = "tiers_exhausted" + ("" if aggressive else "_try_aggressive")
    return text, rep
