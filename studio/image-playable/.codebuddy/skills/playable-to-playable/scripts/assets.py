#!/usr/bin/env python3
"""Assets dimension: image/audio instances, rebuild, registration and checks.

Style fit is a main-agent judgement. This module supplies proxy metrics,
byte-level facts and hard guards. `audio-render` writes an original BGM and
cue pack; it does not claim that the artifact plays the audio.
"""
from __future__ import annotations

import base64
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from audio_license import (ALLOWED_HOSTS, AUDIO_EXTS, catalogue, encode_mp3, licence_record,
                           survey_html_audio)
from audio_pack import MATERIALS, PLAYS, SPECTACLES, TRACK_ROLES, render_pack
from core import (DATA_URI_RE, _default_work_dir, atomic_write_json, checked_plan, emit, fail,
                  is_audio_dimension, load_json, need, parse_args, read_bytes, read_text, resolve, sha256_bytes, sha256_file,
                  guard_outputs, plan_inputs, rebuild_from_plan)

USAGE = {
    "probe": "probe --html FILE [--save FILE]",
    "register": "register --file FILE [--mode contain|cover|registered] [--mime M] [--save FILE]",
    "rebuild": ("rebuild --source ORIG.png --new NEW.png --out OUT.png [--mode contain|cover|registered] "
                "[--protect x,y,w,h] [--format png|webp] [--quality 82]"),
    "check": "check --plan PLAN.json --out HTML [--save FILE]",
    "audio": "audio --spec SPEC.json [--save FILE]",
    "audio-survey": "audio-survey --html FILE [--save FILE]",
    "audio-sources": "audio-sources",
    "audio-import": ("audio-import --file LOCAL --out-dir DIR --role music|sfx --origin licensed|supplied "
                     "--use TEXT [--title T --author A --license L --license-url URL --source-url URL "
                     "--edits TEXT --attribution TEXT --recording-match TEXT --rights-evidence TEXT] "
                     "[--name STEM] [--max-seconds N] [--save FILE]"),
    "audio-render": ("audio-render --out-dir DIR --fallback-reason TEXT [--material NAME] [--play NAME] "
                     "[--spectacle NAME] [--text HINT] [--seconds 8] [--roles music,move,win,fail,cta] [--save FILE]"),
    "from-bundle": ("from-bundle --manifest MANIFEST.json --bundle DIR --source HTML "
                    "--mapping key=index,... [--save FILE]"),
    "compare": "compare --plan PLAN.json --out HTML --save-png FILE [--save FILE]",
    "audio-health": "audio-health (--file AUDIO | --html HTML --index N) [--save FILE]",
}


def _pil():
    try:
        from PIL import Image, ImageOps
        return Image, ImageOps
    except ImportError:
        return None, None


def decode_uri(m):
    s = m.group(3)
    try:
        return base64.b64decode(s + "=" * (-len(s) % 4))
    except ValueError:
        return b""


def probe(html_text):
    img, _ = _pil()
    out = []
    for i, m in enumerate(DATA_URI_RE.finditer(html_text)):
        raw = decode_uri(m)
        item = {"index": i, "media": m.group(1), "mime": m.group(1) + "/" + m.group(2),
                "bytes": len(raw), "sha256": sha256_bytes(raw),
                "base64_length": len(m.group(3))}
        if m.group(1) == "image" and img and raw:
            try:
                im = img.open(io.BytesIO(raw))
                item["width"], item["height"], item["format"] = im.width, im.height, im.format
                if "A" in im.convert("RGBA").getbands():
                    item["alpha_bbox"] = list(im.convert("RGBA").getchannel("A").getbbox() or ())
            except Exception as e:
                item["decode_error"] = str(e)
        out.append(item)
    return out


def style_proxy(path):
    img, _ = _pil()
    if not img or not os.path.isfile(path):
        return {"available": False, "reason": "pillow_or_file_missing"}
    try:
        im = img.open(path).convert("RGB")
        small = im.resize((32, 32))
        px = list(small.getdata())
        avg = [round(sum(p[i] for p in px) / len(px), 1) for i in range(3)]
        return {"available": True, "mean_rgb": avg,
                "mean_luma": round(0.2126 * avg[0] + 0.7152 * avg[1] + 0.0722 * avg[2], 1)}
    except Exception as e:
        return {"available": False, "reason": str(e)}


def cmd_probe(opts, pos):
    p = need(opts, "html") or (pos[0] if pos else None)
    if not p or not os.path.isfile(p):
        return fail("html_not_found", usage=USAGE["probe"])
    items = probe(read_text(p))
    res = {"ok": True, "command": "assets.probe", "html": os.path.abspath(p),
           "count": len(items), "items": items,
           "coverage_note": "matches data:(image|audio|video)/...;base64,... only"}
    save = need(opts, "save")
    if save:
        atomic_write_json(resolve(save, os.getcwd()), res)
    return emit(res)


def cmd_register(opts, pos):
    p = need(opts, "file") or (pos[0] if pos else None)
    if not p or not os.path.isfile(p):
        return fail("asset_file_not_found", usage=USAGE["register"])
    img, _ = _pil()
    info = {"path": os.path.abspath(p), "sha256": sha256_file(p),
            "bytes": os.path.getsize(p), "mime": need(opts, "mime"),
            "fit_mode": need(opts, "mode") or "contain", "protect": need(opts, "protect")}
    if img:
        try:
            im = img.open(p)
            info.update({"width": im.width, "height": im.height, "format": im.format})
            info["alpha_bbox"] = list(im.convert("RGBA").getchannel("A").getbbox() or ())
        except Exception as e:
            info["decode_error"] = str(e)
    idx = need(opts, "index")
    if idx is not None and (not str(idx).isdigit() or int(idx) < 0):
        return fail("bad_asset_index")
    change = {"kind": "asset", "index": int(idx) if idx is not None else None, "file": info["path"],
              "mime": info["mime"], "record": {"before": None, "after": info["sha256"]},
              "note": "fit_mode=%s; non-uniform stretch forbidden" % info["fit_mode"]}
    res = {"ok": True, "command": "assets.register", "asset": info,
           "change_snippet": change, "style_proxy": style_proxy(p),
           "aesthetic_judgement": "main_agent_only"}
    save = need(opts, "save")
    if save:
        atomic_write_json(resolve(save, os.getcwd()), res)
    return emit(res)


def cmd_rebuild(opts, pos):
    src, new, out = need(opts, "source"), need(opts, "new"), need(opts, "out")
    if not all((src, new, out)) or not os.path.isfile(src) or not os.path.isfile(new):
        return fail("missing_args", usage=USAGE["rebuild"])
    img, ops = _pil()
    if not img:
        return fail("dependency_missing", needed="pillow>=10",
                    note="requirements.txt installs Python deps into the per-skill venv")
    mode = need(opts, "mode") or "contain"
    if mode not in ("contain", "cover", "registered"):
        return fail("unknown_fit_mode", mode=mode)
    orig = img.open(src).convert("RGBA")
    art = img.open(new).convert("RGBA")
    tw, th = orig.size
    sx, sy = tw / art.width, th / art.height
    scale = max(sx, sy) if mode == "cover" else min(sx, sy)
    if mode == "registered":
        scale = min(sx, sy)
    rw, rh = max(1, round(art.width * scale)), max(1, round(art.height * scale))
    resized = art.resize((rw, rh), img.LANCZOS)
    if mode == "cover":
        fitted = ops.fit(resized.convert("RGB"), (tw, th), method=img.LANCZOS).convert("RGBA")
    else:
        fitted = img.new("RGBA", (tw, th), (0, 0, 0, 0))
        fitted.paste(resized, ((tw - rw) // 2, (th - rh) // 2))
    fitted.putalpha(orig.getchannel("A"))  # preserve the original alpha boundary
    protect = need(opts, "protect")
    if protect:
        try:
            box = tuple(float(x) for x in str(protect).split(","))
        except ValueError:
            return fail("bad_protect_box", value=protect)
        if len(box) != 4:
            return fail("bad_protect_box", value=protect)
    anchors = need(opts, "anchors")
    # Per-sprite registration is NOT implemented here. `registered` records the
    # intent only; the actual operation is always uniform `contain`.
    degraded = mode == "registered"
    effective = "contain" if degraded else mode
    fmt = need(opts, "format")
    if fmt not in (None, "png", "webp"):
        return fail("unknown_format", format=fmt)
    quality = need(opts, "quality") or "82"
    if not str(quality).isdigit() or not 1 <= int(quality) <= 100:
        return fail("bad_quality", quality=quality)
    if fmt == "webp":
        from PIL import features
        if not features.check("webp"):
            return fail("dependency_missing", needed="pillow built with webp")
    out = os.path.abspath(out)
    guard_outputs([out], [src, new])
    extra = {}
    if fmt == "webp":
        fitted.save(out, "WEBP", quality=int(quality), method=6)
        extra = {"format": "webp", "quality": int(quality), "mime": "image/webp",
                 "change_mime": "image/webp", "requires_browser_recheck": True,
                 "format_note": "lossy; data URI mime changes to image/webp. Some engines pick a "
                                "decoder by mime: rerun browser qa/story before claiming success"}
        if not out.lower().endswith(".webp"):
            extra["warning"] = "out_extension_not_webp"
    elif fmt == "png":
        fitted.save(out, "PNG")
        extra = {"format": "png", "mime": "image/png"}
    else:
        fitted.save(out)
    return emit({"ok": True, "command": "assets.rebuild", "out": out,
                 "sha256": sha256_file(out), "target_size": [tw, th],
                 "bytes": os.path.getsize(out), **extra,
                 "art_size": [art.width, art.height],
                 "requested_fit_mode": mode, "fit_mode": effective,
                 "anchors_provided": bool(anchors), "anchors_applied": False,
                 "degraded": degraded,
                 "protect_box_recorded_only": bool(protect),
                 "scale_x": round(scale, 6), "scale_y": round(scale, 6),
                 "non_uniform_scale": False, "alpha_preserved": True,
                 "protect_box": protect,
                 "note": "registered is intent-only: this tool always does uniform contain "
                         "fitting, even with --anchors. Per-sprite registration and protect-box "
                         "cropping must be produced by the main agent and written back via asset change"})


def cmd_check(opts, pos):
    plan_path, out = need(opts, "plan"), need(opts, "out")
    if not plan_path or not out or not os.path.isfile(out):
        return fail("missing_args", usage=USAGE["check"])
    plan = checked_plan(os.path.abspath(plan_path))
    rebuilt, receipts, errors = rebuild_from_plan(plan, os.path.dirname(os.path.abspath(plan_path)))
    exact = not errors and read_text(out) == rebuilt
    out_uris = probe(read_text(out))
    src_uris = probe(read_text(plan["source_path"]))
    last_by_index = {ch["index"]: ch["id"] for ch in plan["changes"]
                     if ch["kind"] in ("asset", "data_uri")}
    rows = []
    for ch in plan["changes"]:
        if ch["kind"] not in ("asset", "data_uri"):
            continue
        i = ch["index"]
        cur = out_uris[i] if i < len(out_uris) else None
        old = src_uris[i] if i < len(src_uris) else None
        expected = sha256_file(resolve(ch["file"], os.path.dirname(plan["spec_path"]))) if ch.get("file") else None
        final = last_by_index[i] == ch["id"]
        ok = exact and any(r["id"] == ch["id"] for r in receipts)
        reasons = []
        if not exact:
            reasons.append("artifact_not_exact_plan_rebuild")
        if final and not cur:
            reasons.append("asset_not_embedded")
            ok = False
        if final and cur and cur.get("decode_error"):
            reasons.append("asset_decode_error")
            ok = False
        if final and expected and cur and cur["sha256"] != expected:
            reasons.append("embedded_bytes_do_not_match_registered_asset")
            ok = False
        if not final:
            reasons.append("intermediate_change_superseded")
        rows.append({"id": ch["id"], "index": i, "ok": ok, "reasons": reasons,
                     "media": cur["media"] if cur else None,
                     "before_sha256": old["sha256"] if old else None,
                     "after_sha256": cur["sha256"] if cur else None})
    # resource_hash changes do not touch the HTML, so they previously produced
    # checked=0 with ok=true. Record them as checked evidence rows so a declared
    # resource difference cannot silently pass with zero checks.
    for ch in plan["changes"]:
        if ch.get("kind") != "resource_hash":
            continue
        rec_obj = ch.get("record") or {}
        receipt = next((r for r in receipts if r.get("id") == ch["id"]
                        and r.get("kind") == "resource_hash"), None)
        reasons = []
        ok = exact and receipt is not None
        if not ok:
            reasons.append("resource_hash_not_applied")
        if not rec_obj.get("before") or not rec_obj.get("after"):
            reasons.append("resource_hash_record_incomplete")
            ok = False
        elif rec_obj.get("before") == rec_obj.get("after"):
            reasons.append("resource_hash_before_equals_after")
            ok = False
        rows.append({"id": ch["id"], "index": None, "ok": ok, "reasons": reasons,
                     "kind": "resource_hash", "member": rec_obj.get("member"),
                     "before_sha256": rec_obj.get("before"),
                     "after_sha256": rec_obj.get("after")})
    res = {"ok": exact and bool(rows) and all(r["ok"] for r in rows), "command": "assets.check",
           "artifact_sha256": sha256_file(out), "artifact_exact": exact,
           "checked": len(rows), "rows": rows,
           "style_proxy_note": "see assets register",
           "aesthetic_judgement": "main_agent_only",
           "note": "byte checks do not prove copyright status or visual fit"}
    save = need(opts, "save")
    if save:
        atomic_write_json(resolve(save, os.getcwd()), res)
    return emit(res, 0 if res["ok"] else 2)


def cmd_audio(opts, pos):
    spec_path = need(opts, "spec") or (pos[0] if pos else None)
    if not spec_path or not os.path.isfile(spec_path):
        return fail("spec_not_found", usage=USAGE["audio"])
    spec = load_json(os.path.abspath(spec_path))
    declared = [d for d in spec.get("dimensions", []) if is_audio_dimension(d)]
    methods = {"parameter_profile", "asset_injection", "synth", "open_pack", "licensed_import"}
    rows, inputs = [], [spec_path]

    def valid_file(row, base):
        stored = row.get("path") if isinstance(row, dict) else None
        path = resolve(stored, base) if isinstance(stored, str) else None
        if path and os.path.isfile(path):
            inputs.append(path)
            return bool(row.get("sha256") and sha256_file(path) == row["sha256"])
        return False

    for d in declared:
        audio = d.get("audio") if isinstance(d.get("audio"), dict) else {}
        m = audio.get("method")
        proof = audio.get("evidence")
        proof_path = resolve(proof, os.path.dirname(os.path.abspath(spec_path))) if isinstance(proof, str) else None
        if proof_path:
            inputs.append(proof_path)
        audio_file = bool(proof_path and os.path.isfile(proof_path) and
                          os.path.splitext(proof_path)[1].lower() in AUDIO_EXTS)
        pack = {}
        if m in ("open_pack", "licensed_import") and proof_path and os.path.isfile(proof_path):
            try:
                pack = load_json(proof_path)
            except (OSError, ValueError):
                pack = {}
        pack = pack if isinstance(pack, dict) else {}
        base = os.path.dirname(proof_path) if proof_path else ""
        files = pack.get("files")
        pack_ok = (m == "open_pack" and pack.get("license") == "original_synthesis"
                   and bool(str(pack.get("fallback_reason") or "").strip())
                   and isinstance(files, list) and bool(files)
                   and all(valid_file(row, base) for row in files))
        licensed_ok = False
        if m == "licensed_import" and pack.get("role") in ("music", "sfx"):
            try:
                licence_record(pack.get("origin"), pack)
                licensed_ok = valid_file(pack, base)
            except ValueError:
                pass
        if m == "open_pack":
            evidence_ok = pack_ok
        elif m == "licensed_import":
            evidence_ok = licensed_ok
        elif m == "asset_injection":
            evidence_ok = audio_file
        else:
            evidence_ok = bool(d.get("changes"))
        digest = sha256_file(proof_path) if audio_file else (pack["sha256"] if licensed_ok else None)
        complete = m in methods and evidence_ok
        rows.append({"dimension": d["id"], "method": m,
                     "declaration_complete": complete, "fulfilled": None,
                     "asset_sha256": digest,
                     "note": "declaration only; artifact playback and timbre not verified"})
    res = {"ok": bool(rows) and all(r["declaration_complete"] for r in rows), "command": "assets.audio",
           "declared": len(declared), "rows": rows,
           "supported_methods": sorted(methods),
           "note": "declaration completeness is not audio replacement or playback proof"}
    save = need(opts, "save")
    if save:
        save = resolve(save, os.getcwd())
        guard_outputs([save], inputs)
        atomic_write_json(save, res)
    return emit(res, 0 if res["ok"] else 2)


def _outside_skill(path):
    path = os.path.realpath(path)
    skill_root = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    return os.path.commonpath([path, skill_root]) != skill_root


def cmd_audio_sources(opts, pos):
    return emit({"ok": True, "command": "assets.audio-sources", **catalogue(),
                 "synth_profiles": {"material": sorted(MATERIALS), "play": sorted(PLAYS),
                                    "spectacle": sorted(SPECTACLES)}})


def cmd_audio_survey(opts, pos):
    html = need(opts, "html") or (pos[0] if pos else None)
    if not html or not os.path.isfile(html):
        return fail("source_not_found", usage=USAGE["audio-survey"])
    html = os.path.abspath(html)
    payload = read_bytes(html)
    summary = survey_html_audio(payload.decode("utf-8", "surrogateescape"))
    summary.update({"ok": True, "command": "assets.audio-survey", "source": html,
                    "source_sha256": sha256_bytes(payload), "source_bytes": len(payload)})
    save = need(opts, "save")
    if save:
        target = os.path.abspath(resolve(save, os.getcwd()))
        if not _outside_skill(target):
            return fail("output_inside_skill", usage=USAGE["audio-survey"])
        guard_outputs([target], [html])
        atomic_write_json(target, summary)
        summary = dict(summary)
        summary["survey"] = target
    return emit(summary)


def cmd_audio_import(opts, pos):
    source = need(opts, "file") or (pos[0] if pos else None)
    out_dir = need(opts, "out_dir")
    role = need(opts, "role")
    origin = need(opts, "origin")
    if not source or not out_dir or role not in ("music", "sfx") or not origin:
        return fail("missing_args", usage=USAGE["audio-import"])
    source = os.path.abspath(source)
    out_dir = os.path.abspath(out_dir)
    if not _outside_skill(out_dir):
        return fail("output_inside_skill", usage=USAGE["audio-import"])
    if not os.path.isfile(source) or os.path.splitext(source)[1].lower() not in AUDIO_EXTS:
        return fail("audio_file_not_found", path=source, usage=USAGE["audio-import"])
    fields = {key: need(opts, key) for key in (
        "title", "author", "license", "license_url", "source_url", "edits", "use",
        "attribution", "recording_match", "rights_evidence")}
    max_seconds = need(opts, "max_seconds")
    if max_seconds is not None:
        if not str(max_seconds).isdigit() or not 1 <= int(max_seconds) <= 90:
            return fail("audio_seconds_out_of_range", usage=USAGE["audio-import"])
        max_seconds = int(max_seconds)
    try:
        host = licence_record(origin, fields)
    except ValueError as exc:
        code = str(exc).split(":", 1)[0]
        return fail(code if code.isidentifier() else "audio_import_failed",
                    detail=str(exc), usage=USAGE["audio-import"], allowed_hosts=list(ALLOWED_HOSTS))
    ffmpeg = _ffmpeg()
    if not ffmpeg:
        return fail("ffmpeg_missing", usage=USAGE["audio-import"])
    name = need(opts, "name") or role
    if not name.replace("-", "").replace("_", "").isalnum():
        return fail("invalid_audio_name", name=name)
    os.makedirs(out_dir, exist_ok=True)
    dest = os.path.join(out_dir, name + ".mp3")
    save = os.path.abspath(need(opts, "save") or os.path.join(out_dir, name + ".json"))
    if not _outside_skill(dest) or not _outside_skill(save):
        return fail("output_inside_skill", usage=USAGE["audio-import"])
    try:
        guard_outputs([dest, save], [source])
        source_sha = sha256_file(source)
        with tempfile.TemporaryDirectory(prefix=".audio-import-", dir=out_dir) as temp:
            encoded = os.path.join(temp, "audio.mp3")
            size = encode_mp3(ffmpeg, source, encoded, max_seconds)
            if sha256_file(source) != source_sha:
                return fail("audio_source_changed")
            encoded_sha = sha256_file(encoded)
            os.replace(encoded, dest)
    except subprocess.TimeoutExpired:
        return fail("audio_encode_timeout")
    except ValueError as exc:
        code = str(exc).split(":", 1)[0]
        return fail(code if code.isidentifier() else "audio_import_failed", detail=str(exc))
    record = {"origin": origin, "role": role, "host": host, "name": name,
              "path": os.path.abspath(dest), "bytes": size, "sha256": encoded_sha,
              "source_file_sha256": source_sha,
              "channels": 1, "bitrate": "48k", "max_seconds": max_seconds,
              **{key: value for key, value in fields.items() if value},
              "embed": {"music_volume": 0.18, "cue_volume": 0.7, "music_loop": role == "music",
                        "start": "source_first_tap_unlock",
                        "forbidden": ["autoplay", "external_url", "mute_gate_change"]},
              "note": "Local encode of a cleared file. The HTML embeds this MP3 and does not request the source URL. "
                      "Import does not prove playback or that the declared licence was actually checked."}
    guard_outputs([save], [source, dest])
    atomic_write_json(save, record)
    return emit({"ok": True, "command": "assets.audio-import", "manifest": save,
                 "origin": origin, "role": role, "host": host, "path": record["path"],
                 "bytes": size, "sha256": record["sha256"], "license": fields.get("license"),
                 "embed": record["embed"], "note": record["note"]})


def cmd_audio_render(opts, pos):
    out_dir = need(opts, "out_dir") or (pos[0] if pos else None)
    if not out_dir:
        return fail("missing_args", usage=USAGE["audio-render"])
    out_dir = os.path.abspath(out_dir)
    if not _outside_skill(out_dir):
        return fail("output_inside_skill", usage=USAGE["audio-render"])
    reason = need(opts, "fallback_reason")
    if not reason or not str(reason).strip():
        return fail("fallback_reason_required", usage=USAGE["audio-render"])
    seconds = need(opts, "seconds") or "8"
    if not str(seconds).isdigit():
        return fail("audio_seconds_out_of_range", usage=USAGE["audio-render"])
    save = os.path.abspath(need(opts, "save") or os.path.join(out_dir, "audio_pack.json"))
    roles = tuple(str(need(opts, "roles")).split(",")) if need(opts, "roles") else TRACK_ROLES
    roles = tuple(r.strip() for r in roles)
    if not roles or len(set(roles)) != len(roles) or any(r not in TRACK_ROLES for r in roles):
        return fail("invalid_audio_roles")
    tracks = [os.path.join(out_dir, name + ".wav") for name in roles]
    if any(not _outside_skill(path) for path in [save, *tracks]):
        return fail("output_inside_skill", usage=USAGE["audio-render"])
    guard_outputs([save, *tracks], [])
    try:
        os.makedirs(out_dir, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".audio-render-", dir=out_dir) as stage_dir:
            pack = render_pack(stage_dir, material=need(opts, "material"), play=need(opts, "play"),
                               spectacle=need(opts, "spectacle") or "spotlight_confetti_finale",
                               seconds=int(seconds), text=need(opts, "text") or "", roles=roles)
            for row in pack["files"]:
                dest = os.path.join(out_dir, row["role"] + ".wav")
                os.replace(row["path"], dest)
                row["path"] = dest
    except ValueError as exc:
        code = str(exc).split(":", 1)[0]
        return fail(code if code.isidentifier() else "audio_render_failed",
                    detail=str(exc), usage=USAGE["audio-render"],
                    materials=sorted(MATERIALS), plays=sorted(PLAYS), spectacles=sorted(SPECTACLES))
    pack["role_in_workflow"] = "fallback_after_cleared_download"
    pack["fallback_reason"] = str(reason).strip()
    atomic_write_json(save, pack)
    return emit({"ok": True, "command": "assets.audio-render", "manifest": save,
                 "material": pack["material"], "play": pack["play"], "spectacle": pack["spectacle"],
                 "bpm": pack["bpm"], "bytes": pack["bytes"], "files": pack["files"],
                 "license": pack["license"], "embed": pack["embed"], "note": pack["note"]})


def _parse_mapping(raw):
    """Parse 'key=index,key=index' into an ordered list; never infer by order."""
    pairs = []
    if not raw or not isinstance(raw, str):
        return pairs, ["mapping_required"]
    for token in raw.split(","):
        token = token.strip()
        if not token:
            continue
        if "=" not in token:
            return [], ["mapping_bad_token:%s" % token]
        key, idx = token.split("=", 1)
        key = key.strip()
        if not key or not idx.strip().isdigit():
            return [], ["mapping_bad_token:%s" % token]
        pairs.append((key, int(idx.strip())))
    if not pairs:
        return [], ["mapping_required"]
    return pairs, []


def cmd_from_bundle(opts, pos):
    """Register static PNGs from an external bundle as current-schema asset changes.

    This is a path/binding adapter only. It does not judge aesthetics, rights,
    gameplay or acceptability, and it never changes the audit/three-state policy.
    --source is mandatory: asset.index is the ordinal of a data URI in the source
    HTML, so an unchecked index could replace an audio slot with an image.
    """
    manifest_path = need(opts, "manifest")
    bundle = need(opts, "bundle")
    source = need(opts, "source")
    mapping_raw = need(opts, "mapping")
    if not all((manifest_path, bundle, source, mapping_raw)):
        return fail("missing_args", usage=USAGE["from-bundle"])
    manifest_path = os.path.abspath(manifest_path)
    bundle = os.path.abspath(bundle)
    source = os.path.abspath(source)
    if not os.path.isfile(manifest_path):
        return fail("manifest_not_found", path=manifest_path)
    if not os.path.isdir(bundle):
        return fail("bundle_not_found", path=bundle)
    if not os.path.isfile(source):
        return fail("source_not_found", path=source)

    pairs, perr = _parse_mapping(mapping_raw)
    if perr:
        return fail("mapping_invalid", errors=perr)

    try:
        manifest = load_json(manifest_path)
    except (ValueError, UnicodeError, OSError) as e:
        return fail("manifest_invalid", detail=str(e))
    if not isinstance(manifest, dict) or not isinstance(manifest.get("assets"), list):
        return fail("manifest_invalid", reason="assets_not_list")
    by_key = {}
    for a in manifest["assets"]:
        if isinstance(a, dict) and isinstance(a.get("key"), str):
            by_key[a["key"]] = a

    root = os.path.realpath(bundle)
    missing_keys, bad_type, mapped_models = [], [], []
    for key, _ in pairs:
        if key not in by_key:
            missing_keys.append(key)
            continue
        typ = by_key[key].get("type")
        if typ == "model":
            mapped_models.append(key)
        elif typ not in ("sprite", "ui", "background"):
            bad_type.append({"key": key, "type": typ})
    if missing_keys:
        return fail("mapping_key_not_in_manifest", keys=missing_keys)
    if bad_type:
        return fail("asset_type_unsupported", items=bad_type)
    if mapped_models:
        return fail("model_assets_excluded", keys=mapped_models,
                    note="this channel replaces static image data URIs by index; a 3D model "
                         "has no verified mapping or semantic check here (not a claim that "
                         "single-file HTML cannot carry a glTF loader)")
    # Unmapped 3D assets are recorded as not-delivered: a scope/evidence limit,
    # not "3D is impossible". They do not block the mapped static PNGs.
    excluded = [{"key": a.get("key"), "reason": "model_not_mapped_or_delivered"}
                for a in manifest["assets"]
                if isinstance(a, dict) and a.get("type") == "model"
                and a.get("key") not in {k for k, _ in pairs}]

    # Re-index the source with the SAME regex core.apply_changes uses.
    source_text = read_text(source)
    uri_matches = list(DATA_URI_RE.finditer(source_text))
    indices = [idx for _, idx in pairs]
    if len(set(indices)) != len(indices):
        return fail("mapping_duplicate_index", indices=indices)
    bad_idx = [idx for idx in indices if idx < 0 or idx >= len(uri_matches)]
    if bad_idx:
        return fail("mapping_index_out_of_range", indices=bad_idx,
                    available=len(uri_matches))

    changes, binding_assets, warnings = [], [], []
    for key, idx in pairs:
        entry = by_key[key]
        rel = entry.get("file")
        if not isinstance(rel, str) or not rel:
            return fail("asset_file_missing_in_manifest", key=key)
        path = os.path.abspath(os.path.join(bundle, rel))
        try:
            inside = os.path.commonpath([root, os.path.realpath(path)]) == root
        except ValueError:
            inside = False
        if not inside:
            return fail("asset_path_outside_bundle", key=key, path=path)
        if not os.path.isfile(path):
            return fail("asset_file_missing", key=key, path=path)
        actual = sha256_file(path)
        expected = entry.get("sha256")
        if expected and actual != expected:
            return fail("asset_sha256_mismatch", key=key,
                        manifest_sha256=expected, actual_sha256=actual)
        src_media = uri_matches[idx].group(1)
        if src_media != "image":
            return fail("media_type_mismatch", key=key, index=idx,
                        source_media=src_media, target="image")
        mime = "image/png"
        # Stage the PNG into this skill's stable work dir. The upstream bundle
        # is a transient artifact; plan/apply/verify lock asset paths, so
        # pointing at the bundle would break once it is cleaned up.
        # plan_digest comes from an external manifest: never let it become a
        # path component (../ traversal or an absolute path would allow writes
        # outside the work dir). Only a short, flat, ASCII identifier is legal.
        digest = str(manifest.get("plan_digest") or "unpinned")
        if (not digest or len(digest) > 64 or digest in (".", "..") or ".." in digest
                or os.path.isabs(digest)
                or not all((c.isascii() and (c.isalnum() or c in "_.-")) for c in digest)):
            return fail("invalid_plan_digest", value=digest)
        stage_dir = os.path.join(_default_work_dir(), "from_bundle", digest)
        os.makedirs(stage_dir, exist_ok=True)
        safe_name = "%s__%s%s" % (key.replace("/", "_").replace("\\", "_"),
                                  actual[:12], os.path.splitext(rel)[1] or ".png")
        staged = os.path.abspath(os.path.join(stage_dir, safe_name))
        if not (os.path.isfile(staged) and sha256_file(staged) == actual):
            shutil.copyfile(path, staged)
        changes.append({"kind": "asset", "index": idx,
                        "file": staged, "mime": mime})
        binding_assets.append({"key": key, "state": entry.get("state", "normal"),
                               "index": idx, "sha256": actual,
                               "bundle_path": path, "staged_path": staged,
                               "source": entry.get("source"),
                               "logical_size": entry.get("logical_size"),
                               "pixel_size": entry.get("pixel_size")})
        ls, ps = entry.get("logical_size"), entry.get("pixel_size")
        if isinstance(ls, list) and isinstance(ps, list) and len(ls) == len(ps) == 2 \
                and (ls[0] != ps[0] or ls[1] != ps[1]):
            warnings.append("size_mismatch:%s logical=%s pixel=%s" % (key, ls, ps))

    review_path = need(opts, "review")
    review_rec = None
    needs_review = True
    if review_path:
        rp = os.path.abspath(resolve(review_path, os.getcwd()))
        if not os.path.isfile(rp):
            return fail("review_file_missing", path=rp)
        try:
            review = load_json(rp)
        except (ValueError, UnicodeError, OSError) as e:
            return fail("review_invalid", detail=str(e))
        if not isinstance(review, dict):
            return fail("review_invalid", reason="not_object")
        decision = review.get("decision")
        digest_ok = bool(review.get("bundle_digest") and
                         review["bundle_digest"] == manifest.get("bundle_digest"))
        approved = decision == "approved" and digest_ok and \
                   review.get("reviewer") in ("human", "vlm")
        review_rec = {"path": rp, "sha256": sha256_file(rp),
                      "decision": decision, "reviewer": review.get("reviewer"),
                      "bundle_digest_bound": digest_ok}
        needs_review = not approved

    binding = {
        "schema": "p2p-asset-handoff/1",
        "ok": True,
        "command": "assets.from-bundle",
        "generator": manifest.get("generator"),
        "plan_digest": manifest.get("plan_digest"),
        "manifest": {"path": manifest_path, "sha256": sha256_file(manifest_path)},
        "source": {"path": source, "sha256": sha256_file(source)},
        "review": review_rec,
        "assets": binding_assets,
        "rights_unchanged": True,
        "needs_review": needs_review,
        # Consumed by evidence.check/machine_evidence_failure: when this handoff
        # is attached as evidence to a passed check, the check is downgraded so
        # it cannot silently produce a checks_passed report without a human review.
        "requires_human_review": needs_review,
        "note": "source facts only; not visual acceptance, not rights proof",
    }
    result = {
        "ok": True, "command": "assets.from-bundle",
        "source_sha256": sha256_file(source),
        "manifest_sha256": sha256_file(manifest_path),
        "changes": changes,
        "source_binding": binding,
        "excluded": excluded,
        "warnings": warnings,
        "needs_review": needs_review,
        "next_steps": ["put changes into derivation_spec assets dimension",
                       "plan -> apply -> assets check -> evidence bind (attach handoff JSON as a check evidence file)",
                       "browser replay bound to current artifact hash"],
    }
    save = need(opts, "save")
    if save:
        target = os.path.abspath(resolve(save, os.getcwd()))
        guard_outputs([target], [manifest_path, source] +
                      [os.path.abspath(os.path.join(bundle, by_key[k]["file"])) for k, _ in pairs] +
                      ([review_rec["path"]] if review_rec else []))
        atomic_write_json(target, binding)
        result["handoff_file"] = target
    return emit(result, 0)


def _image_from_bytes(img, raw):
    im = img.open(io.BytesIO(raw))
    im.load()
    return im.convert("RGBA")


def _proxy(im):
    small = im.convert("RGB").resize((32, 32))
    px = list(small.getdata())
    avg = [round(sum(p[i] for p in px) / len(px), 1) for i in range(3)]
    return {"mean_rgb": avg, "mean_luma": round(0.2126 * avg[0] + 0.7152 * avg[1] + 0.0722 * avg[2], 1)}


def _checker(img, size, cell=10):
    bg = img.new("RGBA", size, (200, 200, 200, 255))
    from PIL import ImageDraw
    d = ImageDraw.Draw(bg)
    for y in range(0, size[1], cell):
        for x in range(0, size[0], cell):
            if (x // cell + y // cell) % 2:
                d.rectangle([x, y, x + cell - 1, y + cell - 1], fill=(255, 255, 255, 255))
    return bg


def cmd_compare(opts, pos):
    """Side-by-side original vs replacement for every final image change.

    Review material for the main agent's style judgement; it decides nothing.
    """
    plan_path, out, png_out = need(opts, "plan"), need(opts, "out"), need(opts, "save_png")
    if not plan_path or not out or not png_out or not os.path.isfile(out):
        return fail("missing_args", usage=USAGE["compare"])
    img, _ = _pil()
    if not img:
        return fail("dependency_missing", needed="pillow>=10")
    from PIL import ImageDraw
    plan_path = os.path.abspath(plan_path)
    plan = checked_plan(plan_path)
    src_m = list(DATA_URI_RE.finditer(read_text(plan["source_path"])))
    out_m = list(DATA_URI_RE.finditer(read_text(out)))
    final = {}
    for ch in plan["changes"]:
        if ch.get("kind") in ("asset", "data_uri") and isinstance(ch.get("index"), int):
            final[ch["index"]] = ch["id"]
    tile, pad, label_h = 160, 10, 18
    rows, pairs = [], []
    for idx in sorted(final):
        if idx >= len(src_m) or idx >= len(out_m):
            rows.append({"index": idx, "change": final[idx], "ok": False, "reason": "index_out_of_range"})
            continue
        if src_m[idx].group(1) != "image" or out_m[idx].group(1) != "image":
            rows.append({"index": idx, "change": final[idx], "ok": False, "reason": "not_an_image_slot"})
            continue
        try:
            before, after = _image_from_bytes(img, decode_uri(src_m[idx])), _image_from_bytes(img, decode_uri(out_m[idx]))
        except Exception as e:
            rows.append({"index": idx, "change": final[idx], "ok": False, "reason": "decode_error", "detail": str(e)})
            continue
        ar_b, ar_a = before.width / before.height, after.width / after.height
        rows.append({"index": idx, "change": final[idx], "ok": True,
                     "before": {"size": [before.width, before.height], "alpha_bbox": list(before.getchannel("A").getbbox() or ()),
                                **_proxy(before)},
                     "after": {"size": [after.width, after.height], "alpha_bbox": list(after.getchannel("A").getbbox() or ()),
                               **_proxy(after)},
                     "aspect_changed": abs(ar_b - ar_a) > 0.02})
        pairs.append((idx, before, after))
    if not pairs:
        return fail("nothing_to_compare", rows=rows)
    width = pad * 3 + tile * 2
    sheet = img.new("RGBA", (width, pad + len(pairs) * (tile + label_h + pad)), (30, 30, 30, 255))
    draw = ImageDraw.Draw(sheet)
    y = pad
    for idx, before, after in pairs:
        draw.text((pad, y), "#%d original %dx%d" % (idx, before.width, before.height), fill=(230, 230, 230, 255))
        draw.text((pad * 2 + tile, y), "replacement %dx%d" % (after.width, after.height), fill=(230, 230, 230, 255))
        y += label_h
        for x, im in ((pad, before), (pad * 2 + tile, after)):
            cell = _checker(img, (tile, tile))
            thumb = im.copy()
            thumb.thumbnail((tile, tile))
            cell.alpha_composite(thumb, ((tile - thumb.width) // 2, (tile - thumb.height) // 2))
            sheet.paste(cell, (x, y))
        y += tile + pad
    png_out = os.path.abspath(png_out)
    try:
        guard_outputs([png_out], plan_inputs(plan, plan_path) + [out])
    except ValueError as exc:
        return fail("path_collision", detail=str(exc))
    sheet.convert("RGB").save(png_out, "PNG")
    res = {"ok": all(r["ok"] for r in rows), "command": "assets.compare",
           "artifact_sha256": sha256_file(out), "sheet": png_out, "sheet_sha256": sha256_file(png_out),
           "compared": len(pairs), "rows": rows, "aesthetic_judgement": "main_agent_only",
           "note": "review sheet only: palette/line/shading/proportion fit is the main agent's call"}
    save = need(opts, "save")
    if save:
        target = os.path.abspath(resolve(save, os.getcwd()))
        try:
            guard_outputs([target], plan_inputs(plan, plan_path) + [out, png_out])
        except ValueError as exc:
            return fail("path_collision", detail=str(exc))
        atomic_write_json(target, res)
    return emit(res, 0 if res["ok"] else 2)


AUDIO_CLIP_DB = -0.1
AUDIO_QUIET_MEAN_DB = -35.0
AUDIO_LEADING_SILENCE_S = 0.5


def _ffmpeg():
    """PATH ffmpeg, or the imageio-ffmpeg binary forge uses when PATH has none."""
    cand = os.environ.get("FFMPEG_BIN") or shutil.which("ffmpeg")
    if cand and os.path.isfile(cand):
        return cand
    try:
        import imageio_ffmpeg
        cand = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None
    return cand if cand and os.path.isfile(cand) else None


def cmd_audio_health(opts, pos):
    """Optional loudness/clipping/leading-silence check. Requires ffmpeg.

    Without ffmpeg it reports status=not_performed (never a pass), so it can
    not back a passed checklist item.
    """
    path, html, index = need(opts, "file"), need(opts, "html"), need(opts, "index")
    if bool(path) == bool(html):
        return fail("missing_args", usage=USAGE["audio-health"])
    source = {}
    if path:
        if not os.path.isfile(path):
            return fail("audio_file_not_found", path=os.path.abspath(path))
        raw = open(path, "rb").read()
        source = {"file": os.path.abspath(path), "sha256": sha256_file(path)}
    else:
        if not os.path.isfile(html) or index is None or not str(index).isdigit():
            return fail("missing_args", usage=USAGE["audio-health"])
        matches = list(DATA_URI_RE.finditer(read_text(html)))
        i = int(index)
        if i >= len(matches):
            return fail("index_out_of_range", index=i, available=len(matches))
        if matches[i].group(1) != "audio":
            return fail("media_type_mismatch", index=i, media=matches[i].group(1), target="audio")
        raw = decode_uri(matches[i])
        source = {"html": os.path.abspath(html), "html_sha256": sha256_file(html), "index": i,
                  "mime": "audio/" + matches[i].group(2)}
    source["audio_sha256"] = sha256_bytes(raw)
    ff = _ffmpeg()
    if not ff:
        res = {"ok": True, "command": "assets.audio-health", "status": "not_performed",
               "reason": "ffmpeg_missing", "source": source,
               "note": "optional check; install ffmpeg or set FFMPEG_BIN to run it. "
                       "not_performed can never back a passed check"}
    else:
        try:
            cp = subprocess.run([ff, "-hide_banner", "-nostats", "-i", "pipe:0", "-af",
                                 "volumedetect,silencedetect=n=-50dB:d=0.3", "-f", "null", "-"],
                                input=raw, capture_output=True, timeout=60)
        except (OSError, subprocess.SubprocessError) as e:
            return fail("ffmpeg_failed", detail=str(e))
        log = cp.stderr.decode("utf-8", "replace")
        mean = re.search(r"mean_volume:\s*(-?[\d.]+|-inf) dB", log)
        peak = re.search(r"max_volume:\s*(-?[\d.]+|-inf) dB", log)
        if cp.returncode != 0 or not mean or not peak:
            return fail("ffmpeg_failed", returncode=cp.returncode, detail=log[-400:])
        def to_f(m):
            return float("-inf") if m.group(1) == "-inf" else float(m.group(1))
        mean_db, max_db = to_f(mean), to_f(peak)
        starts = [float(x) for x in re.findall(r"silence_start:\s*(-?[\d.]+)", log)]
        ends = [float(x) for x in re.findall(r"silence_end:\s*(-?[\d.]+)", log)]
        leading = ends[0] if starts and ends and starts[0] <= 0.05 else 0.0
        findings = []
        if max_db >= AUDIO_CLIP_DB:
            findings.append({"id": "clipping", "max_volume_db": max_db, "threshold_db": AUDIO_CLIP_DB})
        if mean_db < AUDIO_QUIET_MEAN_DB:
            findings.append({"id": "too_quiet", "mean_volume_db": mean_db, "threshold_db": AUDIO_QUIET_MEAN_DB})
        if leading > AUDIO_LEADING_SILENCE_S:
            findings.append({"id": "leading_silence", "seconds": leading, "threshold_s": AUDIO_LEADING_SILENCE_S})
        status = "needs_human" if findings else "passed"
        res = {"ok": True, "command": "assets.audio-health", "status": status,
               "requires_human_review": bool(findings), "findings": findings,
               "mean_volume_db": mean_db, "max_volume_db": max_db, "leading_silence_s": leading,
               "source": source, "ffmpeg": ff,
               "note": "loudness heuristics only; timbre and mix fit remain a listening judgement"}
    save = need(opts, "save")
    if save:
        target = os.path.abspath(resolve(save, os.getcwd()))
        guard_outputs([target], [p for p in (path, html) if p])
        atomic_write_json(target, res)
    return emit(res)


HANDLERS = {"probe": cmd_probe, "register": cmd_register, "rebuild": cmd_rebuild,
            "check": cmd_check, "audio": cmd_audio, "audio-survey": cmd_audio_survey,
            "audio-sources": cmd_audio_sources,
            "audio-import": cmd_audio_import, "audio-render": cmd_audio_render,
            "from-bundle": cmd_from_bundle, "compare": cmd_compare, "audio-health": cmd_audio_health}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        return emit({"ok": True, "usage": USAGE})
    cmd, rest = argv[0], argv[1:]
    if "--help" in rest or "-h" in rest:
        return emit({"ok": True, "usage": {cmd: USAGE.get(cmd)}})
    if cmd not in HANDLERS:
        return fail("unknown_subcommand", name=cmd, available=sorted(HANDLERS))
    opts, pos = parse_args(rest)
    save = opts.get("save")
    if save and any(os.path.abspath(save) == os.path.abspath(v)
                    for k, v in opts.items() if k != "save" and isinstance(v, str) and v):
        return fail("path_collision", command=cmd, detail="--save points at an input file")
    try:
        return HANDLERS[cmd](opts, pos)
    except ValueError as e:
        if os.environ.get("P2P_DEBUG"):
            raise
        code = str(e).split(":", 1)[0]
        return fail(code if code.isidentifier() else "exception",
                    command=cmd, detail=str(e))
    except Exception as e:
        if os.environ.get("P2P_DEBUG"):
            raise
        return fail("exception", command=cmd, type=type(e).__name__, detail=str(e))


if __name__ == "__main__":
    raise SystemExit(main())
