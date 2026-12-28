#!/usr/bin/env python3
"""Synthetic toolchain self-test (local, offline, no real browser needed).

Covers: command registry, Python module dispatch, plan confirmation, conflict
detection, atomic apply, forward+reverse replay, frozen-kernel checks, undeclared
diff, evidence binding to the current artifact, empty checklist, stale evidence,
stale report, self-declared acceptance, opaque/algorithm changes, outputs
matrix, and every dimension checker.

It does NOT prove real-browser boot, goal completion, CTA navigation, mute
behaviour, visual fit or user acceptance. `SELFTEST PASS` only means the local
toolchain behaves as documented.
"""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLKIT = os.path.join(HERE, "toolkit.py")
FAILURES = []
CHECKS = 0
TEST_LEDGER = None


def make_png(r, g, b):
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    raw = b"\x00" + bytes([r, g, b, 255])
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def write_json(p, obj):
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    return p


def write_text(p, s):
    with open(p, "w", encoding="utf-8") as f:
        f.write(s)
    return p


def node_binary():
    candidate = os.environ.get("ADCREATIVEBUDDY_NODE_BIN") or shutil.which("node")
    return candidate if candidate and os.path.isfile(candidate) else None


def run_tool(*args, timeout=120, inject=True, env=None):
    prefix = ["--ledger", TEST_LEDGER, "--budget-ms", "86400000",
              "--max-calls", "10000", "--max-identical", "10000"] if (TEST_LEDGER and inject) else []
    cp = subprocess.run([sys.executable, TOOLKIT, *prefix, *[str(a) for a in args]],
                        cwd=HERE, capture_output=True, text=True, timeout=timeout, env=env)
    lines = [x for x in cp.stdout.strip().splitlines() if x.strip()]
    try:
        obj = json.loads(lines[-1]) if lines else {}
    except ValueError:
        obj = {"_unparseable_last_line": lines[-1] if lines else ""}
    return cp.returncode, obj, cp.stderr


def check(name, cond, detail=""):
    global CHECKS
    CHECKS += 1
    if not cond:
        FAILURES.append({"name": name, "detail": str(detail)[:400]})


def ok(name, *args, **kw):
    rc, obj, err = run_tool(*args, **kw)
    check(name, rc == 0 and obj.get("ok") is True, {"rc": rc, "obj": obj, "stderr": err[-200:]})
    return obj


def rejected(name, error, *args):
    rc, obj, err = run_tool(*args)
    # Match the top-level `error` or a structured reason list. NEVER match
    # `detail` / stderr: a name that only appears in a stack trace is not a
    # structured refusal (that was the old false-pass source). An empty
    # expected code is rejected so every case states what it really verifies.
    reasons = []
    for key in ("errors", "reasons", "blocking_reasons", "failed", "items", "checks"):
        v = obj.get(key)
        if isinstance(v, list):
            reasons.extend(x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)
                           for x in v)
    hit = obj.get("error") == error or any(error and error in r for r in reasons)
    check(name, rc != 0 and bool(error) and hit,
          {"rc": rc, "obj": obj, "stderr": err[-200:], "want": error})
    return obj


CTA_IOS = "https://apps.apple.com/app/id123"
CTA_AND = "https://play.google.com/store/apps/details?id=com.demo"
WIN = "if (score >= 10) { win(); }"
MUTE = "var AUDIO_MUTED = true;"


def source_html(png_b64):
    return ("<!doctype html><meta charset=\"utf-8\"><title>synthetic playable</title>\n"
            "<script>\n"
            "var SEED = 12345;\n"
            "var MOVES = 20;\n"
            "var SCREENS = 3;\n"
            + MUTE + "\n"
            "var TUTOR_HINT = \"tap to start\";\n"
            "var CFG = {\"seed\":12345,\"moves\":20};\n"
            "var CTA_IOS = \"" + CTA_IOS + "\";\n"
            "var CTA_ANDROID = \"" + CTA_AND + "\";\n"
            + WIN + "\n"
            "</script>\n"
            "<img src=\"data:image/png;base64," + png_b64 + "\">\n")


def frozen():
    return {"core_mechanic": {"fragment": WIN},
            "win_lose": {"fragment": WIN},
            "cta": {"urls": [CTA_IOS, CTA_AND], "package_names": ["com.demo"]},
            "mute": {"fragment": MUTE}}


def confirmed():
    return {"status": "approved", "by": "user",
            "evidence": "chat: user replied '同意该方案'", "timed_out": False,
            "auto_default": False}


def base_spec(src_name, out_name):
    return {
        "spec_version": "4.0",
        "user_request": "换开局题面、放宽步数、多一屏、加强提示、换主图、改结束卡文案",
        "confirmed": confirmed(),
        "source": {"path": src_name},
        "required_checks": ["contract", "replay"],
        "frozen": frozen(),
        "dimensions": [
            {"id": "instances", "intent": "换开局 seed", "method": "find_replace",
             "fingerprint_regex": r"var SEED = \d+;", "seed": 67890,
             "changes": [{"kind": "text", "find": "var SEED = 12345;",
                          "replace": "var SEED = 67890;", "expect": 1}]},
            {"id": "parameters", "intent": "放宽步数余量", "method": "find_replace",
             "params": [{"id": "moves", "fragment": "var MOVES = 25;",
                         "min": 10, "max": 40, "unit": "steps"}],
             "negative_controls": ["bare_tap", "wrong_target"],
             "trigger_points": ["cta_after_nth_clear"],
             "changes": [{"kind": "text", "find": "var MOVES = 20;",
                          "replace": "var MOVES = 25;", "expect": 1}]},
            {"id": "flow", "intent": "结束卡前多给一关", "method": "find_replace",
             "changes": [{"kind": "text", "find": "var SCREENS = 3;",
                          "replace": "var SCREENS = 4;", "expect": 1}]},
            {"id": "guide", "intent": "首次错误加强提示", "modality": "modal_hint",
             "timing": "before_first_input", "repeat_limit": 2,
             "first_error_reinforcement": True, "skip_policy": "after_2_attempts",
             "checks": [{"id": "hint_landed",
                         "fragment": "var TUTOR_HINT = \"try again\";",
                         "verdict": "main_agent"}],
             "changes": [{"kind": "text", "find": "var TUTOR_HINT = \"tap to start\";",
                          "replace": "var TUTOR_HINT = \"try again\";", "expect": 1}]},
            {"id": "assets", "intent": "换主图", "method": "asset_swap",
             "changes": [{"kind": "asset", "index": 0, "file": "new.png",
                          "mime": "image/png"}]},
            {"id": "presentation", "intent": "改结束卡文案（本轮仅复核）",
             "semantic_keys": ["end_card_title"], "rtl": False,
             "font_fallback": ["sans-serif"], "safe_area": "top_64px",
             "orientation": "portrait", "end_card_layout": "center",
             "dpr_or_performance_profile": "dpr_2",
             "checks": [{"id": "end_card_region", "fragment": WIN,
                         "verdict": "main_agent"}],
             "changes": [], "note": "主 Agent 视觉复核，无字节改动"},
        ],
        "state_graph": {
            "nodes": ["start", "play", "fail", "retry", "end", "cta"],
            "edges": [{"from": "start", "to": "play"}, {"from": "play", "to": "end"},
                      {"from": "play", "to": "fail"}, {"from": "fail", "to": "retry"},
                      {"from": "retry", "to": "play"}, {"from": "end", "to": "cta"}],
            "entry": "start", "exits": ["cta"], "cta_path": ["end", "cta"],
            "paths": {"normal": ["start", "play", "end"],
                      "failure": ["start", "play", "fail"],
                      "retry": ["start", "play", "fail", "retry"],
                      "end": ["start", "play", "end"],
                      "cta": ["start", "play", "end", "cta"]}},
        "flow": {"stages": [{"id": "intro", "duration_ms": 1200},
                            {"id": "play", "duration_ms": 6000},
                            {"id": "end_card", "duration_ms": 1500}],
                 "budget_ms": 12000},
        "outputs": [{"id": "v1", "file": out_name,
                     "dimension_values": {"seed": 67890, "moves": 25}}],
    }


def main():
    global TEST_LEDGER
    with tempfile.TemporaryDirectory(prefix="p2p-selftest-") as run:
        TEST_LEDGER = os.path.join(run, "call_ledger.jsonl")
        # The skill package is read-only on the platform: keep every toolchain
        # scratch file inside this temp dir (auto-removed on exit).
        os.environ["ADCREATIVEBUDDY_SKILL_WORK_DIR"] = os.path.join(run, "work")
        os.environ["ADCREATIVEBUDDY_SKILL_OUTPUT_DIR"] = os.path.join(run, "outputs")
        old_png, new_png = make_png(220, 30, 30), make_png(30, 60, 220)
        src = write_text(os.path.join(run, "source.html"),
                         source_html(base64.b64encode(old_png).decode("ascii")))
        src_bytes_before = open(src, "rb").read()
        with open(os.path.join(run, "new.png"), "wb") as f:
            f.write(new_png)
        spec_p = write_json(os.path.join(run, "spec.json"), dict(
            base_spec("source.html", "derived.html"),
            delivery={"action": "adapt", "platforms": ["meta", "google_ads"], "forms": ["single", "zip"]}))
        out = os.path.join(run, "derived.html")
        plan_p = os.path.join(run, "plan.json")

        # command registry / single-line JSON / environment
        # inject=False: verify the shipped production defaults, not test overrides.
        rc, listing, _ = run_tool("--list", inject=False)
        check("toolkit --list single-line json", rc == 0 and isinstance(listing.get("commands"), dict)
              and len(listing["commands"]) == 19 and {"static-gates", "guard"} <= listing["commands"].keys(),
              listing)
        check("toolkit publishes session budget", listing.get("budget_ms") == 2700000 and
              listing.get("max_total_calls") == 120 and
              listing.get("max_identical_calls") == 2, listing)
        check("every command declares timeout and manual fallback",
              rc == 0 and all(isinstance(v.get("timeout_s"), int) and v["timeout_s"] > 0
                              and v.get("manual_fallback_required") is True
                              for v in listing.get("commands", {}).values()), listing)
        check("timeout registry exposes fallback policy",
              "retry at most once" in str(listing.get("fallback", "")), listing)
        tk_spec = importlib.util.spec_from_file_location("p2p_toolkit_selftest", TOOLKIT)
        tk_mod = importlib.util.module_from_spec(tk_spec)
        tk_spec.loader.exec_module(tk_mod)
        for label, failure in (("command_timeout", tk_mod._timed_out_result("doctor", 60, 60000)),
                               ("signal_exit", tk_mod._signal_exit_result("doctor", 60, 60000, 15))):
            check(label + " has unified fallback fields", failure.get("error") == label and
                  failure.get("ok") is False and failure.get("timeout_s") == 60 and
                  failure.get("elapsed_ms") == 60000 and
                  failure.get("manual_fallback_required") is True and bool(failure.get("fallback")), failure)
        fake_node = write_text(os.path.join(run, "fake_node.py"),
                               "print('{\"ok\":true}');raise SystemExit(1)\n")
        env = dict(os.environ, ADCREATIVEBUDDY_NODE_BIN=sys.executable + " " + fake_node)
        cp = subprocess.run([sys.executable, TOOLKIT, "--ledger", TEST_LEDGER,
                             "--budget-ms", "86400000", "--max-calls", "10000",
                             "--max-identical", "10000", "browser", "--help"],
                            cwd=HERE, capture_output=True, text=True, env=env, timeout=30)
        last = cp.stdout.strip().splitlines()[-1] if cp.stdout.strip() else ""
        check("inner ok:true cannot mask nonzero child exit", cp.returncode != 0 and
              json.loads(last).get("ok") is False and
              json.loads(last).get("error") == "child_nonzero_exit",
              {"rc": cp.returncode, "last": last[-200:], "stderr": cp.stderr[-200:]})
        node_bin = node_binary()
        if node_bin:
            cp = subprocess.run([node_bin, os.path.join(HERE, "browser.mjs"), "--help"],
                                capture_output=True, text=True, timeout=30)
            try:
                browser_help = json.loads(cp.stdout.strip().splitlines()[-1])
            except (ValueError, IndexError):
                browser_help = {}
            check("browser emits timeout/elapsed metadata", cp.returncode == 0 and
                  browser_help.get("ok") is True and "timeout_s" in browser_help and
                  "elapsed_ms" in browser_help, {"stdout": cp.stdout[-200:], "stderr": cp.stderr[-200:]})
        doc = ok("doctor", "doctor", "--run-dir", run)
        check("doctor never installs", doc.get("installs_performed") is False, doc)
        check("doctor reports the browser module and temp dir",
              "playwright_core" in doc and isinstance(doc.get("browser_tmpdir_ready"), bool) and
              doc.get("node_playwright") != "checked_by_browser_command", doc)
        audio_dir = os.path.join(run, "audio-pack")
        rejected("synthesis without a recorded gap is refused", "fallback_reason_required",
                 "assets", "audio-render", "--out-dir", audio_dir, "--seconds", "4")
        pack = ok("render original audio pack", "assets", "audio-render", "--out-dir", audio_dir,
                  "--fallback-reason", "selftest", "--material", "glass", "--play", "match", "--seconds", "4")
        music = next((row for row in pack.get("files", []) if row.get("role") == "music"), {})
        check("audio pack is original, embedded-size safe, and has no data URI",
              pack.get("license") == "original_synthesis" and pack.get("bytes", 10**9) < 400000
              and len(pack.get("files") or []) == 5 and os.path.isfile(music["path"])
              and "data:audio" not in json.dumps(pack) and pack.get("embed", {}).get("start")
              == "source_first_tap_unlock", pack)
        again = ok("render the same audio pack again", "assets", "audio-render", "--out-dir", audio_dir,
                   "--fallback-reason", "selftest", "--material", "glass", "--play", "match", "--seconds", "4")
        check("audio pack is deterministic",
              [row["bytes"] for row in pack["files"]] == [row["bytes"] for row in again["files"]], again)
        inferred = ok("infer audio profile from theme text", "assets", "audio-render",
                      "--out-dir", os.path.join(run, "audio-inferred"), "--fallback-reason", "selftest",
                      "--text", "耳机降噪", "--seconds", "4")
        check("theme text selects the electronic profile", inferred.get("material") == "electronic", inferred)
        rejected("unknown audio material is refused", "unknown_material", "assets", "audio-render",
                 "--out-dir", os.path.join(run, "audio-bad"), "--fallback-reason", "selftest",
                 "--material", "orchestra")
        cue_only = ok("synthesis fills only the missing cue", "assets", "audio-render", "--roles", "win",
                      "--out-dir", os.path.join(run, "audio-cue-only"), "--fallback-reason", "no cleared win cue")
        check("cue-only fallback does not generate or replace a bed",
              [r["role"] for r in cue_only["files"]] == ["win"] and not cue_only["embed"]["music_loop"], cue_only)
        marked = write_text(os.path.join(run, "marked-audio.html"),
                            "<audio loop src='bed.mp3'></audio><audio src='loop.mp3'></audio>"
                            "<!-- <audio loop> --><script>const s='<audio loop>'; new Howl(); new AudioContext()</script>"
                            "data:audio/mpeg;base64,AAAA")
        marked_survey = ok("survey visible audio markup", "assets", "audio-survey", "--html", marked,
                           "--save", os.path.join(run, "marked-audio.json"))
        check("survey counts markup and does not name a bed",
              marked_survey.get("data_audio_count") == 1 and marked_survey.get("looping_audio_tags") == 1
              and marked_survey.get("audio_tag_count") == 2
              and "howler" in marked_survey.get("engine_hints", [])
              and "web_audio" in marked_survey.get("engine_hints", [])
              and marked_survey.get("classified_bed") is None
              and "data:audio" not in json.dumps(marked_survey), marked_survey)
        quiet_html = write_text(os.path.join(run, "runner.html"),
                                "<canvas id=c></canvas><script>requestAnimationFrame(function(){})</script>")
        quiet_survey = ok("survey a playable with no visible audio", "assets", "audio-survey",
                          "--html", quiet_html)
        check("a canvas game is not reported as silence-proof",
              quiet_survey.get("data_audio_count") == 0 and quiet_survey.get("html_visible_only") is True
              and quiet_survey.get("engine_hints") == [], quiet_survey)
        sources = ok("list cleared audio catalogues", "assets", "audio-sources")
        check("catalogues start at OpenGameArt and use the host downloader",
              sources.get("host_tool") == "download_url"
              and sources.get("download_timeout_s") == 20
              and (sources.get("sources") or [{}])[0].get("host") == "opengameart.org"
              and "curl" in (sources.get("forbidden") or [])
              and (sources.get("order") or [""])[-1] == "audio-render", sources)
        stub = write_text(os.path.join(run, "stub.wav"), "not-audio")
        rejected("mixkit is not a playable music source", "mixkit_excludes_playable",
                 "assets", "audio-import", "--file", stub, "--out-dir", os.path.join(run, "audio-mixkit"),
                 "--role", "music", "--origin", "licensed", "--use", "bed", "--title", "T", "--author", "A",
                 "--license", "Mixkit", "--license-url", "https://mixkit.co/license/",
                 "--source-url", "https://mixkit.co/free-stock-music/x/", "--edits", "none")
        rejected("freepd needs the upstream recording match", "freepd_recording_unverified",
                 "assets", "audio-import", "--file", stub, "--out-dir", os.path.join(run, "audio-freepd"),
                 "--role", "music", "--origin", "licensed", "--use", "bed", "--title", "T", "--author", "A",
                 "--license", "CC0-1.0", "--license-url", "https://creativecommons.org/publicdomain/zero/1.0/",
                 "--source-url", "https://freepd.cn/music/comedy", "--edits", "encoded")
        for licence in ("CC-BY-NC-4.0", "CC-BY-ND-4.0", "All rights reserved"):
            rejected("reject unsupported licence " + licence, "audio_license_unsupported",
                     "assets", "audio-import", "--file", stub, "--out-dir", os.path.join(run, "audio-blocked"),
                     "--role", "sfx", "--origin", "licensed", "--use", "move", "--title", "T", "--author", "A",
                     "--license", licence, "--license-url", "https://creativecommons.org/licenses/by/4.0/",
                     "--source-url", "https://opengameart.org/content/test-bed", "--edits", "encoded")
        ffmpeg_bin = shutil.which("ffmpeg")
        if not ffmpeg_bin:
            try:
                import imageio_ffmpeg
                ffmpeg_bin = imageio_ffmpeg.get_ffmpeg_exe()
            except Exception:
                ffmpeg_bin = None
        if ffmpeg_bin and os.path.isfile(ffmpeg_bin):
            wav_path = os.path.join(run, "tone.wav")
            frames = struct.pack("<h", 8000) * 22050
            header = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(frames), b"WAVE", b"fmt ",
                                 16, 1, 1, 22050, 44100, 2, 16, b"data", len(frames))
            with open(wav_path, "wb") as handle:
                handle.write(header + frames)
            imported = ok("import a declared CC0 file", "assets", "audio-import", "--file", wav_path,
                          "--out-dir", os.path.join(run, "audio-licensed"), "--role", "music",
                          "--origin", "licensed", "--use", "opening bed", "--title", "Test Bed",
                          "--author", "Test Author", "--license", "CC0-1.0",
                          "--license-url", "https://creativecommons.org/publicdomain/zero/1.0/",
                          "--source-url", "https://opengameart.org/content/test-bed",
                          "--edits", "encoded mono 48k")
            check("imported audio is a local mp3 without a data URI",
                  imported.get("host") == "opengameart.org" and imported.get("license") == "CC0-1.0"
                  and str(imported.get("path", "")).endswith(".mp3") and os.path.isfile(imported.get("path", ""))
                  and imported.get("bytes", 10**9) < 480000 and "data:audio" not in json.dumps(imported),
                  imported)
            audio_spec = {"dimensions": [{"id": "bgm", "audio": {
                "method": "licensed_import", "evidence": imported["manifest"]}}]}
            audio_spec_path = write_json(os.path.join(run, "audio-import-spec.json"), audio_spec)
            registration = ok("valid BGM ledger binds exact encoded bytes", "assets", "audio",
                              "--spec", audio_spec_path)
            check("ledger does not claim playback", registration["rows"][0]["fulfilled"] is None, registration)
            failed_import = ("assets", "audio-import", "--file", stub,
                             "--out-dir", os.path.dirname(imported["path"]), "--role", "music",
                             "--origin", "supplied", "--rights-evidence", "cleared", "--use", "bed")
            rejected("failed re-encode does not truncate earlier audio", "ffmpeg_failed", *failed_import)
            check("successful prior audio survives failed retry intact",
                  __import__("hashlib").sha256(open(imported["path"], "rb").read()).hexdigest() == imported["sha256"])
            with open(imported["path"], "ab") as handle:
                handle.write(b"altered")
            rc, altered, _ = run_tool("assets", "audio", "--spec", audio_spec_path)
            check("altered audio fails manifest verification", rc != 0 and altered.get("ok") is False, altered)
        else:
            rejected("import reports missing ffmpeg", "ffmpeg_missing", "assets", "audio-import",
                     "--file", stub, "--out-dir", os.path.join(run, "audio-licensed"), "--role", "music",
                     "--origin", "licensed", "--use", "opening bed", "--title", "Test Bed",
                     "--author", "Test Author", "--license", "CC0-1.0",
                     "--license-url", "https://creativecommons.org/publicdomain/zero/1.0/",
                     "--source-url", "https://opengameart.org/content/test-bed", "--edits", "encoded")
        check("call ledger and timing summary are written",
              os.path.isfile(TEST_LEDGER) and
              os.path.isfile(os.path.join(os.path.dirname(TEST_LEDGER), "build_timing.json")),
              TEST_LEDGER)
        budget_ledger = os.path.join(run, "budget_ledger.jsonl")
        with open(budget_ledger, "w", encoding="utf-8") as f:
            f.write(json.dumps({"ts": 0, "command": "doctor", "elapsed_ms": 2700000, "ok": True}) + "\n")
        rc, budget_obj, _ = run_tool("--ledger", budget_ledger, "--budget-ms", "2700000", "doctor")
        check("global budget blocks another expensive run", rc != 0 and
              budget_obj.get("error") == "global_budget_exceeded", budget_obj)
        dup_ledger = os.path.join(run, "dup_ledger.jsonl")
        if os.path.exists(dup_ledger):
            os.unlink(dup_ledger)
        for _ in range(2):
            run_tool("--ledger", dup_ledger, "--max-identical", "2", "doctor", "--run-dir", run)
        rc, dup_obj, _ = run_tool("--ledger", dup_ledger, "--max-identical", "2",
                                  "doctor", "--run-dir", run)
        check("identical repeated call is blocked", rc != 0 and
              dup_obj.get("error") == "duplicate_call_blocked", dup_obj)
        rejected("selftest is not a production entry",
                 "test_entries_are_not_production_commands", "selftest.py")
        if node_bin:
            cache_input = write_text(os.path.join(run, "cache_input.txt"), "first")
            cache_script = (
                "import {readFile,writeFile} from 'node:fs/promises';"
                "const {createBuildCache}=await import(process.argv[1]);"
                "const input=process.argv[3];"
                "const cache=createBuildCache({dir:process.argv[2],revisionFile:process.argv[1]});"
                "const task=()=>cache.get('member',{inputs:[input],params:{quality:'lossless'},"
                "build:async()=>Buffer.from((await readFile(input)).toString().toUpperCase())});"
                "const [a,b]=await Promise.all([task(),task()]);const c=await task();"
                "await writeFile(input,'changed');const d=await task();"
                "let timeoutCode=null;try{await cache.get('slow',{inputs:[input],"
                "build_timeout_ms:1000,build:async()=>new Promise(()=>{})})}catch(e){timeoutCode=e.code}"
                "let emptyCode=null;try{await cache.get('empty',{inputs:[input],"
                "build:async()=>Buffer.alloc(0)})}catch(e){emptyCode=e.code}"
                "const bc=createBuildCache({dir:process.argv[2]+'-budget',"
                "revisionFile:process.argv[1],max_attempts:1});"
                "await bc.get('first',{inputs:[input],build:async()=>Buffer.from('x')});"
                "let budgetCode=null;try{await bc.get('second',{inputs:[input],"
                "build:async()=>Buffer.from('y')})}catch(e){budgetCode=e.code}"
                "console.log(JSON.stringify({totals:cache.totals,"
                "same:a.equals(b),hitSame:a.equals(c),changed:!d.equals(a),"
                "timeoutCode,timeoutMark:cache.totals.timeouts,emptyCode,budgetCode}));")
            cp = subprocess.run([node_bin, "--input-type=module", "-e", cache_script,
                                 os.path.join(HERE, "pack_cache.mjs"),
                                 os.path.join(run, "cache"), cache_input],
                                capture_output=True, text=True, timeout=30)
            try:
                cache_result = json.loads(cp.stdout.strip().splitlines()[-1])
            except (IndexError, ValueError):
                cache_result = {"stdout": cp.stdout[-150:], "stderr": cp.stderr[-150:]}
            check("incremental cache deduplicates concurrent builds, preserves bytes and invalidates changed inputs",
                  cp.returncode == 0 and cache_result.get("same") is True and
                  cache_result.get("hitSame") is True and
                  cache_result.get("changed") is True and
                  cache_result.get("timeoutCode") == "build_timeout" and
                  cache_result.get("timeoutMark") == 1 and
                  cache_result.get("emptyCode") == "empty_build_result" and
                  cache_result.get("budgetCode") == "build_budget_exceeded" and
                  cache_result.get("totals", {}).get("hits") == 1 and
                  cache_result.get("totals", {}).get("misses") == 2, cache_result)

        # single confirmation point: persist a resumable pending proposal
        pending_p = os.path.join(run, "pending_confirmation.json")
        prop = ok("proposal", "proposal", "--spec", spec_p, "--save", pending_p)
        ph = prop["proposal_sha256"]
        check("proposal waits for the user", prop.get("state") == "awaiting_user", prop)
        pending = json.load(open(pending_p, encoding="utf-8"))
        check("pending proposal survives a timed-out question",
              pending.get("proposal_sha256") == ph
              and "NOT consent" in pending.get("timeout_policy", "")
              and "end the turn" in pending.get("timeout_policy", ""), pending)
        unready = json.load(open(spec_p, encoding="utf-8"))
        unready["frozen"]["mute"] = {"declared_unchanged": True}
        unready["dimensions"][-1].pop("note", None)
        unready_p = write_json(os.path.join(run, "spec_proposal_unready.json"), unready)
        rc, pre, _ = run_tool("proposal", "--spec", unready_p,
                              "--save", os.path.join(run, "pending_unready.json"))
        check("proposal rejects unready freeze before expensive build",
              rc != 0 and pre.get("error") == "proposal_preflight_failed"
              and "mute_gate_not_declared" in pre.get("errors", [])
              and "empty_dimension_without_note:presentation" in pre.get("errors", []), pre)
        base = json.load(open(spec_p, encoding="utf-8"))
        base["confirmed"]["proposal_sha256"] = ph
        write_json(spec_p, base)

        # plan / confirmation / conflicts
        plan = ok("plan", "plan", "--spec", spec_p, "--source", src,
                  "--out-dir", run, "--plan-out", plan_p)
        check("plan records 6 dimensions", len(plan.get("dimensions", [])) == 6, plan)
        check("plan records 5 changes", plan.get("change_count") == 5, plan)
        check("plan binds to the approved proposal",
              plan.get("confirmation_binding") == "proposal_hash", plan)
        pobj = json.load(open(plan_p, encoding="utf-8"))
        check("confirmation prompt present", bool(pobj.get("confirmation_prompt")), pobj.get("confirmation_prompt"))
        check("default plan does not grow presentation checks",
              pobj.get("required_checks") == ["contract", "replay"]
              and "表现层" not in pobj.get("confirmation_prompt", ""), pobj.get("required_checks"))

        bad = json.loads(json.dumps(base_spec("source.html", "derived.html")))
        bad["confirmed"]["status"] = "pending"
        r = rejected("plan requires explicit user approval", "plan_not_user_approved",
                     "plan", "--spec", write_json(os.path.join(run, "spec_pending.json"), bad),
                     "--source", src, "--out-dir", run,
                     "--plan-out", os.path.join(run, "plan_pending.json"))
        check("unapproved plan rejected", "spec_invalid" in json.dumps(r), r)

        bad = json.loads(json.dumps(base_spec("source.html", "derived.html")))
        bad["confirmed"]["timed_out"] = True
        bad["confirmed"]["auto_default"] = True
        rc, tobj, _ = run_tool("plan", "--spec", write_json(os.path.join(run, "spec_timeout.json"), bad),
                               "--source", src, "--out-dir", run,
                               "--plan-out", os.path.join(run, "plan_timeout.json"))
        check("timeout auto-default is not consent", rc != 0
              and "timeout_auto_default_is_not_consent" in json.dumps(tobj), tobj)

        bad = json.loads(json.dumps(base_spec("source.html", "derived.html")))
        bad["dimensions"][0]["changes"].append(
            {"kind": "text", "find": "var SEED = 12345;", "replace": "var SEED = 11111;", "expect": 1})
        rc, cobj, _ = run_tool("plan", "--spec", write_json(os.path.join(run, "spec_conflict.json"), bad),
                               "--source", src, "--out-dir", run,
                               "--plan-out", os.path.join(run, "plan_conflict.json"))
        check("conflicting changes rejected", rc != 0 and "conflicting_change" in json.dumps(cobj), cobj)

        drifted = json.loads(json.dumps(base))
        drifted["dimensions"][0]["intent"] = "换成完全不同的玩法"
        rc, dobj, _ = run_tool("plan", "--spec", write_json(os.path.join(run, "spec_drift.json"), drifted),
                               "--source", src, "--out-dir", run,
                               "--plan-out", os.path.join(run, "plan_drift.json"))
        check("proposal drift returns to the confirmation point",
              rc != 0 and dobj.get("error") == "proposal_drift", dobj)
        drifted = json.loads(json.dumps(base))
        drifted["dimensions"][0]["changes"][0]["replace"] = "var SEED = 99999;"
        rejected("confirmed change payload cannot drift", "proposal_drift", "plan",
                 "--spec", write_json(os.path.join(run, "spec_change_drift.json"), drifted),
                 "--source", src, "--plan-out", os.path.join(run, "plan_change_drift.json"))
        with open(src, "ab") as f:
            f.write(b"\n<!-- changed after confirmation -->")
        rejected("source bytes cannot drift after confirmation", "proposal_drift", "plan",
                 "--spec", spec_p, "--source", src,
                 "--plan-out", os.path.join(run, "plan_source_drift.json"))
        with open(src, "wb") as f:
            f.write(src_bytes_before)
        from core import frozen_guard_fragments, proposal_hash
        registered = json.loads(json.dumps(base))
        approved_hash = proposal_hash(registered, run)
        registered["dimensions"][0]["changes"][0]["result_file"] = "source.html"
        registered["dimensions"][0]["changes"][0]["content"] = "<html>generated after approval</html>"
        registered["dimensions"][0]["changes"][0]["expected_fragments"] = list(
            frozen_guard_fragments(registered))
        check("output registration does not change an approved scope",
              proposal_hash(registered, run) == approved_hash)
        registered["confirmed"]["proposal_sha256"] = approved_hash
        ok("plan accepts registration added after approval", "plan", "--spec",
           write_json(os.path.join(run, "spec_registered.json"), registered),
           "--plan-out", os.path.join(run, "plan_registered.json"))
        legacy = json.loads(json.dumps(registered))
        legacy["confirmed"]["proposal_sha256"] = proposal_hash(
            legacy, run, legacy_registration=True)
        ok("previously hashed registration still binds", "plan", "--spec",
           write_json(os.path.join(run, "spec_legacy_registration.json"), legacy),
           "--plan-out", os.path.join(run, "plan_legacy_registration.json"))
        changed_scope = json.loads(json.dumps(registered))
        changed_scope["dimensions"][0]["changes"][0]["expected_fragments"] = ["a new mechanic"]
        rejected("new expected behavior still requires confirmation", "proposal_drift", "plan",
                 "--spec", write_json(os.path.join(run, "spec_new_fragment.json"), changed_scope),
                 "--plan-out", os.path.join(run, "plan_new_fragment.json"))
        changed_asset = json.loads(json.dumps(base))
        changed_asset["dimensions"][4]["changes"][0]["file"] = "other.png"
        rejected("changing the approved asset still requires confirmation", "proposal_drift", "plan",
                 "--spec", write_json(os.path.join(run, "spec_asset_drift.json"), changed_asset),
                 "--plan-out", os.path.join(run, "plan_asset_drift.json"))
        other_src = write_text(os.path.join(run, "other_source.html"), "different source")
        rejected("source override cannot bypass confirmation", "source_changed_since_proposal",
                 "plan", "--spec", spec_p, "--source", other_src,
                 "--plan-out", os.path.join(run, "plan_other_source.json"))

        overwriting = json.loads(json.dumps(base_spec("source.html", "derived.html")))
        overwriting["dimensions"][0]["changes"] = [
            {"kind": "text", "find": WIN, "replace": "if (score >= 5) { win(); }", "expect": 1}]
        rc, fobj, _ = run_tool("plan", "--spec",
                               write_json(os.path.join(run, "spec_overwrite.json"), overwriting),
                               "--source", src, "--out-dir", run,
                               "--plan-out", os.path.join(run, "plan_overwrite.json"))
        check("declared edit cannot overwrite a frozen fragment",
              rc != 0 and "frozen_fragment_overwritten" in json.dumps(fobj), fobj)

        # apply / replay / verify / contract
        sound_spec = json.loads(json.dumps(base))
        sound_spec["dimensions"][0]["intent"] = "换音色"
        rejected("declared audio work needs one survey before confirmation", "audio_survey_required",
                 "proposal", "--spec", write_json(os.path.join(run, "spec_sound.json"), sound_spec),
                 "--save", os.path.join(run, "pending_sound.json"))
        source_survey = ok("survey the derivation source once", "assets", "audio-survey", "--html", src,
                           "--save", os.path.join(run, "source_audio_survey.json"))
        from core import binding as current_binding, load_json, machine_evidence_failure, proposal_hash, sha256_file
        old_sound_hash = proposal_hash(sound_spec, run)
        sound_spec["audio_survey"] = source_survey["survey"]
        sound_spec["confirmed"]["proposal_sha256"] = old_sound_hash
        sound_p = write_json(os.path.join(run, "spec_sound.json"), sound_spec)
        ok("previously approved sound scope accepts the missing operational survey", "plan", "--spec", sound_p,
           "--plan-out", os.path.join(run, "sound_new.json"))
        sound_spec["confirmed"]["proposal_sha256"] = proposal_hash(sound_spec, run, legacy_survey=True)
        write_json(sound_p, sound_spec)
        ok("4.3.5 survey-path fingerprint still accepts the same approved spec", "plan", "--spec", sound_p,
           "--plan-out", os.path.join(run, "sound_legacy.json"))
        rejected("survey must match the actual source override", "audio_survey_stale", "plan", "--spec", sound_p,
                 "--source", quiet_html, "--plan-out", os.path.join(run, "sound_wrong_base.json"))
        seed_only = json.loads(json.dumps(base))
        seed_only["user_request"] = "只换种子，保留原 BGM 与音效"
        seed_only["dimensions"][0]["note"] = "不改音效"
        ok("seed-only spec keeping audio does not add a survey", "proposal",
           "--spec", write_json(os.path.join(run, "seed_only.json"), seed_only),
           "--save", os.path.join(run, "seed_only_pending.json"))
        layer_spec = json.loads(json.dumps(base))
        layer_spec["audio_survey"] = source_survey["survey"]
        layer_spec["presentation_layer"] = {
            "reads": "分数和格子数字", "surfaces": "棋盘和提示箭头",
            "events": "消除和胜负", "bed": "add"}
        layer_spec_p = write_json(os.path.join(run, "spec_layer.json"), layer_spec)
        asset_layer = json.loads(json.dumps(layer_spec))
        asset_layer["presentation_layer"]["surfaces"] = "board.png"
        rejected("presentation confirmation rejects an asset list",
                 "presentation_layer_contains_asset_list:surfaces", "proposal",
                 "--spec", write_json(os.path.join(run, "spec_layer_assets.json"), asset_layer),
                 "--save", os.path.join(run, "pending_layer_assets.json"))
        layer_prop = ok("presentation proposal names the bed", "proposal", "--spec", layer_spec_p,
                        "--save", os.path.join(run, "pending_layer.json"))
        check("presentation confirmation states the new bed and hides the asset list",
              "新增连续背景乐" in layer_prop.get("confirmation_prompt", "")
              and "逐张素材不在这次确认里" in layer_prop.get("confirmation_prompt", "")
              and ".png" not in layer_prop.get("confirmation_prompt", ""), layer_prop.get("confirmation_prompt"))
        layer_spec["confirmed"]["proposal_sha256"] = layer_prop["proposal_sha256"]
        write_json(layer_spec_p, layer_spec)
        layer_plan_p = os.path.join(run, "plan_layer.json")
        ok("presentation plan", "plan", "--spec", layer_spec_p, "--source", src,
           "--out-dir", run, "--plan-out", layer_plan_p)
        layer_plan = json.load(open(layer_plan_p, encoding="utf-8"))
        check("audio survey bytes are bound by newly built plans",
              layer_plan["audio_survey"] in layer_plan["input_files"] and
              layer_plan["audio_survey"]["sha256"] == sha256_file(source_survey["survey"]), layer_plan["audio_survey"])
        check("presentation mode adds three evidence checks",
              layer_plan.get("required_checks") == [
                  "contract", "replay", "presentation.visual", "presentation.route", "presentation.audio"],
              layer_plan.get("required_checks"))
        layer_out = os.path.join(run, "layer.html")
        ok("presentation apply", "apply", "--plan", layer_plan_p, "--out", layer_out, "--run-dir", run)
        from PIL import Image as _LayerImage
        wide, tiny = os.path.join(run, "layer_wide.png"), os.path.join(run, "layer_tiny.png")
        wide_derived = os.path.join(run, "layer_derived.png")
        _LayerImage.new("RGB", (405, 720), (20, 40, 80)).save(wide)
        _LayerImage.new("RGB", (405, 720), (30, 50, 80)).save(wide_derived)
        _LayerImage.new("RGB", (50, 600), (20, 40, 80)).save(tiny)
        next_wide = os.path.join(run, "layer_next.png")
        next_derived = os.path.join(run, "layer_next_derived.png")
        _LayerImage.new("RGB", (405, 720), (20, 42, 80)).save(next_wide)
        _LayerImage.new("RGB", (405, 720), (30, 52, 80)).save(next_derived)
        current = current_binding(layer_plan, layer_out)
        browser_delivery = {"ok": True, "profile": "delivery",
                            "artifact_sha256": current["artifact_sha256"], "bound_to": current}
        frame = lambda p: {"path": p, "sha256": sha256_file(p)}
        story = {**browser_delivery, "command": "browser.story", "frame_count_mismatch": False,
                 "baseline_artifact_sha256": current["source_sha256"], "pairs": [
                     {"original": frame(wide), "derived": frame(wide_derived)},
                     {"original": frame(next_wide), "derived": frame(next_derived)}]}
        wide_review = {"change_basis": "declared_objects_in_play",
                       "evidence": write_json(os.path.join(run, "layer-story.json"), story), "states": [
            {"id": "opening", "applicable": True, "pair": 0, "focus": "surfaces", "alignment": "同一开局画面",
             "glyphs": "readable", "occlusion": "clear", "truncation": "none", "contrast": 4.2},
            {"id": "feedback_after", "applicable": True, "pair": 1, "focus": "events", "alignment": "同一反馈时点",
             "glyphs": "readable", "occlusion": "clear", "truncation": "none"}]}
        visual = ok("presentation visual accepts aligned crops", "presentation", "visual",
                    "--plan", layer_plan_p, "--out", layer_out,
                    "--record", write_json(os.path.join(run, "visual_ok.json"), wide_review),
                    "--save", os.path.join(run, "visual_result.json"))
        check("contrast does not decide the visual check",
              visual.get("ok") is True and visual.get("contrast_decides_pass") is False, visual)
        review_bundle = os.path.join(run, "presentation_review.json")
        ok("prepare references without generating verdicts", "presentation", "prepare",
           "--plan", layer_plan_p, "--out", layer_out, "--story", wide_review["evidence"], "--save", review_bundle)
        rejected("prepared but unreviewed frames do not pass", "presentation_false_gate",
                 "presentation", "visual", "--plan", layer_plan_p, "--out", layer_out, "--record", review_bundle)
        bundle = load_json(review_bundle)
        bundle["reviews"]["visual"].update(wide_review)
        write_json(review_bundle, bundle)
        ok("review bundle feeds the same visual validator", "presentation", "visual",
           "--plan", layer_plan_p, "--out", layer_out, "--record", review_bundle,
           "--save", os.path.join(run, "presentation.visual.json"))
        presentation_checks = write_json(os.path.join(run, "optional_presentation_checks.json"),
                                         [{"id": "presentation.visual", "status": "not_performed"}])
        registered_presentation = ok("auto-bind only a reviewed current presentation result", "evidence", "bind",
           "--plan", layer_plan_p, "--out", layer_out, "--checks", presentation_checks, "--presentation-dir", run,
           "--evidence", os.path.join(run, "optional_presentation_ev.json"))
        check("unreviewed paths and audio stay pending",
              set(registered_presentation.get("presentation_pending", {})) ==
              {"presentation.route", "presentation.audio"}, registered_presentation)
        unreviewed = json.loads(json.dumps(wide_review))
        unreviewed["states"][0].pop("glyphs")
        rc, absent_glyph, _ = run_tool("presentation", "visual", "--plan", layer_plan_p, "--out", layer_out,
                                       "--record", write_json(os.path.join(run, "visual_unreviewed.json"), unreviewed))
        check("readability fields must be positively assessed", rc != 0 and not absent_glyph.get("ok"), absent_glyph)
        identical_story = {**story, "pairs": [{"original": frame(p), "derived": frame(p)} for p in (wide, next_wide)]}
        rc, unchanged, _ = run_tool("presentation", "visual", "--plan", layer_plan_p, "--out", layer_out,
                                    "--record", write_json(os.path.join(run, "visual_unchanged.json"),
                                    {**wide_review, "evidence": write_json(os.path.join(run, "story_unchanged.json"),
                                                                          identical_story)}))
        check("identical pixels do not establish an approved visual change",
              rc != 0 and {"reason": "no_visible_in_play_change"} in unchanged.get("problems", []), unchanged)
        duplicate = json.loads(json.dumps(wide_review))
        duplicate["states"][1]["id"] = "opening"
        rejected("repeating opening is not a second visual state", "presentation_duplicate_state",
                 "presentation", "visual", "--plan", layer_plan_p, "--out", layer_out,
                 "--record", write_json(os.path.join(run, "visual_duplicate.json"), duplicate))
        tiny_review = json.loads(json.dumps(wide_review))
        tiny_story = json.loads(json.dumps(story))
        tiny_story["pairs"][0] = {"original": frame(tiny), "derived": frame(tiny)}
        tiny_review["evidence"] = write_json(os.path.join(run, "tiny_story.json"), tiny_story)
        rc, tiny_obj, _ = run_tool("presentation", "visual", "--plan", layer_plan_p, "--out", layer_out,
                                   "--record", write_json(os.path.join(run, "visual_tiny.json"), tiny_review))
        check("downscaled hook frame cannot clear readability",
              rc != 0 and tiny_obj.get("ok") is False
              and any(item.get("reason") == "crop_too_small" for item in tiny_obj.get("problems") or []),
              tiny_obj)
        rejected("replacement ratio is not a visual pass", "presentation_false_gate",
                 "presentation", "visual", "--plan", layer_plan_p, "--out", layer_out,
                 "--record", write_json(os.path.join(run, "visual_ratio.json"),
                                        {"change_basis": "replacement_ratio", "states": wide_review["states"]}))
        route_probe = {**browser_delivery, "command": "browser.replay", "inputs_dispatched": 1,
                       "opening": frame(wide), "screenshot": frame(wide_derived), "opening_state": "start",
                       "observations": [{"input_type": "tap", "observed_playable_state": "win"}]}
        route_evidence = write_json(os.path.join(run, "route_delivery.json"), route_probe)
        source_route = write_json(os.path.join(run, "route_source.json"),
                                  {**route_probe, "artifact_sha256": current["source_sha256"]})
        route_review = {
            "win": {"applicable": True, "observed": True, "condition": "分数达到原阈值",
                    "evidence": route_evidence, "step": 0, "expected_state": "win"},
            "fail_retry": {"applicable": False, "reason": "母本没有失败重开", "source_evidence": source_route},
            "cta": {"condition": "常驻按钮，不自动打开商店", "target_unchanged": True,
                    "control_observed": True, "evidence": route_evidence, "step": 0, "outcome_note": "结束区入口可见"}}
        route = ok("presentation route accepts a delivery replay", "presentation", "route",
                   "--plan", layer_plan_p, "--out", layer_out,
                   "--record", write_json(os.path.join(run, "route_ok.json"), route_review))
        check("route does not demand an automatic store open",
              route.get("store_auto_open_required") is False and route.get("ok") is True, route)
        bad_route = json.loads(json.dumps(route_review))
        bad_route["win"]["evidence"] = wide_review["evidence"]
        rejected("side-by-side story is not the route check", "review_evidence_not_delivery",
                 "presentation", "route", "--plan", layer_plan_p, "--out", layer_out,
                 "--record", write_json(os.path.join(run, "route_story.json"), bad_route))
        bad_route["win"]["evidence"] = write_json(os.path.join(run, "route_noop.json"), {
            **route_probe, "observations": [{"input_type": "tap", "observed_playable_state": "start"}]})
        rejected("no-op input is not a win", "presentation_route_outcome_not_observed",
                 "presentation", "route", "--plan", layer_plan_p, "--out", layer_out,
                 "--record", write_json(os.path.join(run, "route_noop_review.json"), bad_route))
        wait_cta = write_json(os.path.join(run, "route_wait.json"), {
            **route_probe, "inputs_dispatched": 0, "observations": [{"input_type": "wait"}]})
        bad_route = {**route_review, "cta": {**route_review["cta"], "evidence": wait_cta}}
        rejected("waiting alone is not CTA evidence without an observed control", "presentation_cta_not_replayed",
                 "presentation", "route", "--plan", layer_plan_p, "--out", layer_out,
                 "--record", write_json(os.path.join(run, "route_wait_review.json"), bad_route))
        audio_probe = {**browser_delivery, "command": "browser.audio", "audio_activity_observed": True,
                       "event_sha256": "event-plan", "audio_surface": {"width": 405, "height": 720},
                       "sound_before_input_observed": False,
                       "observations": [{"input_type": "tap", "audio_activity_observed": True},
                                        {"input_type": "tap", "audio_activity_observed": True,
                                         "feedback_trigger_observed": True}]}
        source_audio = write_json(os.path.join(run, "audio_original.json"),
                                  {**audio_probe, "artifact_sha256": current["source_sha256"]})
        quiet = write_json(os.path.join(run, "audio_quiet.json"), {**audio_probe, "mute_gate_observed": False})
        audio_review = {"evidence": quiet, "source_evidence": source_audio,
                        "feedback_masked": False, "feedback_event": "消除",
                        "feedback_step": 1, "bed_review": {"original": "absent", "derived": "present",
                                                          "step": 0, "note": "开局有新增连续背景旋律"}}
        rejected("audio registration and an unflipped mute flag do not pass",
                 "presentation_audio_not_observed", "presentation", "audio",
                 "--plan", layer_plan_p, "--out", layer_out,
                 "--record", write_json(os.path.join(run, "audio_quiet_record.json"), audio_review))
        audio_review["evidence"] = write_json(os.path.join(run, "audio_heard.json"),
                                             {**audio_probe, "mute_gate_observed": True})
        audio = ok("presentation audio accepts a delivery probe", "presentation", "audio",
                   "--plan", layer_plan_p, "--out", layer_out,
                   "--record", write_json(os.path.join(run, "audio_heard_record.json"), audio_review))
        check("audio evidence keeps the confirmed bed",
              audio.get("bed") == "add" and audio.get("registration_is_playback") is False, audio)
        moved_audio = {**audio_probe, "event_sha256": "moved-target", "comparison_sha256": "labeled-route",
                       "mute_gate_observed": True}
        moved_review = {**audio_review,
                        "evidence": write_json(os.path.join(run, "audio_moved.json"), moved_audio)}
        rejected("unrelated source audio is not comparable", "presentation_audio_source_not_comparable",
                 "presentation", "audio", "--plan", layer_plan_p, "--out", layer_out,
                 "--record", write_json(os.path.join(run, "audio_moved_unpaired.json"), moved_review))
        moved_review["source_evidence"] = write_json(os.path.join(run, "audio_original_labeled.json"),
            {**audio_probe, "artifact_sha256": current["source_sha256"], "comparison_sha256": "labeled-route"})
        ok("matching labeled audio steps permit relocated controls", "presentation", "audio",
           "--plan", layer_plan_p, "--out", layer_out,
           "--record", write_json(os.path.join(run, "audio_moved_paired.json"), moved_review))
        bed_only = {**audio_probe, "mute_gate_observed": True,
                    "observations": [{"input_type": "tap", "audio_activity_observed": True}] * 2}
        audio_review["evidence"] = write_json(os.path.join(run, "audio_bed_only.json"), bed_only)
        rejected("advancing bed does not certify operation feedback", "presentation_audio_not_observed",
                 "presentation", "audio", "--plan", layer_plan_p, "--out", layer_out,
                 "--record", write_json(os.path.join(run, "review_bed_only.json"), audio_review))
        with open(wide_derived, "ab") as handle:
            handle.write(b"changed")
        check("replacing an underlying frame invalidates presentation evidence",
              machine_evidence_failure(os.path.join(run, "visual_result.json"),
                                       current["artifact_sha256"], current) == "stale_check_result")

        applied = ok("apply", "apply", "--plan", plan_p, "--out", out, "--run-dir", run)
        check("apply is atomic and hashed", len(applied.get("out_sha256", "")) == 64, applied)
        rep = ok("replay", "replay", "--plan", plan_p, "--out", out,
                 "--save", os.path.join(run, "replay.json"))
        check("replay forward exact without claiming inverse",
              rep.get("forward_byte_exact") is True and rep.get("reverse_byte_exact") is None, rep)
        check("replay does not claim semantic proof", rep.get("semantic_proof") is False, rep)
        ver = ok("verify", "verify", "--plan", plan_p, "--out", out,
                 "--save", os.path.join(run, "verify.json"))
        check("frozen CTA target + mute gate verified",
              ver["frozen_kernel"]["cta_target_frozen"] is True
              and ver["frozen_kernel"]["mute_gate_frozen"] is True, ver.get("frozen_kernel"))
        check("no undeclared diff", ver.get("undeclared_diff") is False, ver)
        con = ok("contract", "contract", "--plan", plan_p, "--out", out,
                 "--save", os.path.join(run, "contract.json"))
        check("contract independent check passes", con.get("ok") is True, con)
        batch_dir = os.path.join(run, "static")
        for name in ("replay", "verify", "contract", "guard"):
            ok("standalone " + name, name, "--plan", plan_p, "--out", out,
               "--save", os.path.join(run, name + ".json"))
        batch = ok("all static gates in one call", "static-gates", "--plan", plan_p, "--out", out,
                   "--run-dir", batch_dir)
        check("batch state files equal standalone gate files",
              set(batch.get("states", {})) == {"replay", "verify", "contract", "guard"} and
              all(open(row["path"], "rb").read() == open(os.path.join(run, name + ".json"), "rb").read()
                  for name, row in batch["states"].items()), batch)
        rejected("batch protects input paths", "path_collision", "static-gates", "--plan", plan_p,
                 "--out", os.path.join(batch_dir, "replay.json"), "--run-dir", batch_dir)
        qa_scope = dict(base_spec("source.html", "derived.html"), playable_qa={"target": "derived"})
        qa_spec_path = write_json(os.path.join(run, "qa_spec.json"), qa_scope)
        qa_proposal = ok("optional QA scope is proposed", "proposal", "--spec", qa_spec_path)
        check("QA scope appears in the confirmation prompt",
              "最终衍生版运行 playable-qa" in qa_proposal.get("confirmation_prompt", ""), qa_proposal)
        qa_scope["confirmed"]["proposal_sha256"] = qa_proposal.get("proposal_sha256")
        qa_scope["playable_qa"]["target"] = "source"
        rejected("changing agreed QA target changes proposal fingerprint", "proposal_drift",
                 "plan", "--spec", write_json(qa_spec_path, qa_scope))

        # semantic attestation is advisory: it never substitutes literal fragments
        spec_core = importlib.util.spec_from_file_location("p2p_core_selftest", os.path.join(HERE, "core.py"))
        core_mod = importlib.util.module_from_spec(spec_core)
        spec_core.loader.exec_module(core_mod)
        biz_failure = core_mod.failure_fields("synthetic_business_error")
        check("business failures carry unified fallback fields",
              biz_failure.get("ok") is False and biz_failure.get("timeout_s") is None and
              biz_failure.get("elapsed_ms") is None and
              biz_failure.get("manual_fallback_required") is True and
              bool(biz_failure.get("fallback")), biz_failure)
        sem_frozen = {"semantic": {"kind": "semantic", "description": "CTA 目标未变",
                                   "evidence_ref": "RUN/evidence.txt"}}
        sem_res = core_mod.check_contract(sem_frozen, "no literal fragments here")
        check("semantic cannot pass contract", sem_res.get("ok") is False, sem_res)
        check("semantic shown but not auto-pass",
              len(sem_res.get("semantic_attestations", [])) == 1
              and sem_res["semantic_attestations"][0].get("auto_pass") is False, sem_res)
        with_sem_literal = dict(sem_frozen, cta={"urls": [CTA_IOS]},
                                mute={"fragment": "muteToggle"},
                                win_lose={"fragment": "youWin"})
        sem_lit_res = core_mod.check_contract(
            with_sem_literal, "target " + CTA_IOS + " muteToggle youWin")
        check("literal still passes with semantic present", sem_lit_res.get("ok") is True, sem_lit_res)

        # tampered negatives
        text = open(out, encoding="utf-8").read()
        tampered_cta = write_text(os.path.join(run, "tampered_cta.html"),
                                  text.replace(CTA_IOS, "https://evil.example/app"))
        rc, vobj, _ = run_tool("verify", "--plan", plan_p, "--out", tampered_cta)
        check("CTA target tampering rejected", rc != 0 and vobj.get("ok") is False, vobj)
        rc, cobj2, _ = run_tool("contract", "--plan", plan_p, "--out", tampered_cta)
        check("contract rejects CTA tampering", rc != 0 and cobj2.get("ok") is False, cobj2)
        injected = write_text(os.path.join(run, "injected.html"), text + "<!-- injected -->\n")
        rc, iobj, _ = run_tool("verify", "--plan", plan_p, "--out", injected)
        check("undeclared edit rejected", rc != 0 and iobj.get("undeclared_diff") is True, iobj)
        bad_batch = rejected("batch records independent results after replay failure", "static_gates_not_passed",
                             "static-gates", "--plan", plan_p, "--out", injected, "--run-dir", batch_dir)
        check("invalid HTML is not hidden by passing contract/guard",
              {k: v["status"] for k, v in bad_batch.get("states", {}).items()} ==
              {"replay": "failed", "verify": "failed", "contract": "passed", "guard": "passed"}, bad_batch)
        rejected("batch refuses missing HTML", "artifact_not_found", "static-gates",
                 "--plan", plan_p, "--out", os.path.join(run, "missing.html"), "--run-dir", batch_dir)
        check("interrupted or unreadable batch cannot retain prior passing state",
              all(core_mod.load_json(os.path.join(batch_dir, n + ".json")).get("status") == "not_performed"
                  for n in ("replay", "verify", "contract", "guard")))
        incomplete = ok("report reads interrupted static batch", "report", "--plan", plan_p, "--out", out,
                        "--run-dir", batch_dir)
        check("unperformed placeholders are not reported as executed failures",
              incomplete.get("status") == "draft" and
              set(incomplete.get("states", {}).values()) == {"not_performed"} and
              "guard_not_performed" in incomplete.get("blocking_reasons", []), incomplete)
        for row in ({"profile": "iterate"}, {"profile": "baseline"}, {"schema": "playable-qa-recording-v1"}):
            epath = write_json(os.path.join(run, "observe_only.json"), dict(row, ok=True))
            check("standalone recordings and iteration are not gate evidence",
                  core_mod.machine_evidence_failure(epath, "x") == "observation_not_gate_evidence", row)
        delivery_path = write_json(os.path.join(run, "stale_delivery.json"), {
            "ok": True, "profile": "delivery", "artifact_sha256": "x",
            "bound_to": {"artifact_sha256": "x", "plan_sha256": "old"},
        })
        check("delivery evidence for the same HTML but an old plan is stale",
              core_mod.machine_evidence_failure(delivery_path, "x", {
                  "artifact_sha256": "x", "plan_sha256": "new"}) == "stale_check_result")
        uri = "data:image/png;base64," + base64.b64encode(new_png).decode("ascii")
        injected_uri = write_text(os.path.join(run, "injected_uri.html"), text + '<img src="' + uri + '">')
        rc, uobj, _ = run_tool("verify", "--plan", plan_p, "--out", injected_uri)
        check("undeclared data URI rejected", rc != 0 and uobj.get("undeclared_diff") is True, uobj)
        tampered_plan = json.load(open(plan_p, encoding="utf-8"))
        tampered_plan["changes"][0]["replace"] = "var SEED = 88888;"
        bad_plan = write_json(os.path.join(run, "tampered_plan.json"), tampered_plan)
        rejected("tampered plan refused", "plan_integrity_mismatch", "verify",
                 "--plan", bad_plan, "--out", out)
        rejected("input cannot be output", "path_collision", "apply",
                 "--plan", plan_p, "--out", src)
        rejected("proposal cannot overwrite spec", "path_collision", "proposal",
                 "--spec", spec_p, "--save", spec_p)
        rejected("flow collect cannot overwrite html", "path_collision", "flow",
                 "collect", "--html", out, "--save", out)
        rc, aobj, _ = run_tool("assets", "check", "--plan", plan_p, "--out", injected)
        check("assets check rejects tampered artifact", rc != 0 and
              aobj.get("artifact_exact") is False, aobj)

        # dimension checkers
        ok("assets probe", "assets", "probe", "--html", out,
           "--save", os.path.join(run, "assets_probe.json"))
        ok("assets check", "assets", "check", "--plan", plan_p, "--out", out,
           "--save", os.path.join(run, "assets_check.json"))
        rc, audio_obj, _ = run_tool("assets", "audio", "--spec", spec_p)
        check("audio checker does not pass with no declaration", rc != 0 and
              audio_obj.get("ok") is False and audio_obj.get("declared") == 0, audio_obj)
        ok("instances validate", "instances", "validate", "--plan", plan_p, "--out", out)
        rc, sol, _ = run_tool("instances", "solvability", "--spec", spec_p)
        check("solvability not auto-passed", rc != 0 and sol.get("ok") is False and
              sol.get("status") == "not_performed" and sol.get("proof") is False, sol)
        ok("instances diversity", "instances", "diversity", "--spec", spec_p)
        ok("parameters check", "parameters", "check", "--plan", plan_p, "--out", out)
        ok("flow collect", "flow", "collect", "--html", out)
        ok("flow graph", "flow", "graph", "--spec", spec_p)
        import hashlib
        write_json(os.path.join(run, "trajectory.json"),
                   {"artifact_sha256": hashlib.sha256(open(out, "rb").read()).hexdigest(),
                    "observations": [{"observed_playable_state": s} for s in
                                     ("start", "play", "fail", "retry", "play", "end", "cta")]})
        ok("flow paths", "flow", "paths", "--spec", spec_p, "--out", out,
           "--trajectory", os.path.join(run, "trajectory.json"))
        rejected("stale trajectory refused", "trajectory_artifact_mismatch", "flow", "paths",
                 "--spec", spec_p, "--out", src, "--trajectory", os.path.join(run, "trajectory.json"))
        ok("flow pacing", "flow", "pacing", "--spec", spec_p)
        ok("guide check", "guide", "check", "--spec", spec_p, "--out", out)
        ok("presentation check", "presentation", "check", "--spec", spec_p, "--out", out)
        ok("presentation variants", "presentation", "variants", "--spec", spec_p)
        no_outputs = json.loads(json.dumps(base))
        no_outputs["outputs"] = []
        rc, empty_variants, _ = run_tool("presentation", "variants", "--spec",
                                         write_json(os.path.join(run, "no_outputs.json"), no_outputs))
        check("empty variants cannot pass", rc != 0 and empty_variants.get("ok") is False,
              empty_variants)
        rejected("variants save cannot overwrite the spec", "path_collision", "presentation",
                 "variants", "--spec", spec_p, "--save", spec_p)
        orig_png_p = os.path.join(run, "orig.png")
        with open(orig_png_p, "wb") as f:
            f.write(old_png)
        reg = ok("assets register", "assets", "register", "--file", os.path.join(run, "new.png"),
                 "--mode", "contain", "--save", os.path.join(run, "assets_register.json"))
        check("registered asset is hashed", len(reg["asset"]["sha256"]) == 64, reg)
        if importlib.util.find_spec("PIL"):
            rb = ok("assets rebuild contain", "assets", "rebuild", "--source", orig_png_p,
                    "--new", os.path.join(run, "new.png"), "--out", os.path.join(run, "rebuilt.png"))
            check("rebuild is uniform and keeps alpha",
                  rb.get("non_uniform_scale") is False and rb.get("alpha_preserved") is True, rb)
            rbd = ok("assets rebuild registered degradation", "assets", "rebuild",
                     "--source", orig_png_p, "--new", os.path.join(run, "new.png"),
                     "--out", os.path.join(run, "rebuilt_reg.png"), "--mode", "registered")
            check("registered without anchors is honestly degraded",
                  rbd.get("degraded") is True and rbd.get("fit_mode") == "contain", rbd)
            rba = ok("assets rebuild with anchors still honest", "assets", "rebuild",
                     "--source", orig_png_p, "--new", os.path.join(run, "new.png"),
                     "--out", os.path.join(run, "rebuilt_reg_anchors.png"),
                     "--mode", "registered", "--anchors", "0,0,1,1")
            check("anchors do not fabricate registration",
                  rba.get("anchors_applied") is False and rba.get("degraded") is True, rba)
        audio_spec = {"spec_version": "4.0", "confirmed": confirmed(),
                      "source": {"path": "source.html"}, "frozen": frozen(),
                      "dimensions": [{"id": "dynamics_audio", "intent": "换成功音效音色（外部素材注入）",
                                      "audio": {"method": "asset_injection", "evidence": "new.png"},
                                      "changes": [], "note": "登记外部素材"}]}
        rejected("PNG cannot fulfill audio", "check_failed", "assets", "audio", "--spec",
                 write_json(os.path.join(run, "spec_audio.json"), audio_spec))
        audio_bad = json.loads(json.dumps(audio_spec))
        audio_bad["dimensions"][0]["audio"] = {}
        rc, ab, _ = run_tool("assets", "audio", "--spec",
                             write_json(os.path.join(run, "spec_audio_bad.json"), audio_bad))
        check("audio without method/evidence is unfulfilled",
              rc != 0 and ab.get("ok") is False, ab)
        ok("instances solver hook", "instances", "solvability", "--spec", spec_p,
           "--solver", sys.executable + " -c \"print(1)\"")
        for solver_cmd in ("definitely_missing_solver_binary",
                           sys.executable + " -c \"raise SystemExit(3)\""):
            rc, solver_fail, _ = run_tool("instances", "solvability", "--spec", spec_p,
                                          "--solver", solver_cmd)
            check("solver failure carries command fallback: " + solver_cmd[:20], rc != 0 and
                  solver_fail.get("ok") is False and
                  solver_fail.get("manual_fallback_required") is True and
                  bool(solver_fail.get("fallback")), solver_fail)
        ok("parameters profile", "parameters", "profile", "--spec", spec_p)
        ok("guide profile", "guide", "profile", "--spec", spec_p)
        ok("hash", "hash", out)

        # evidence + report
        changed_spec = json.load(open(spec_p, encoding="utf-8"))
        changed_spec["required_checks"] = ["contract"]
        changed_spec["confirmed"]["proposal_sha256"] = ph
        rc, phobj, _ = run_tool("plan", "--spec", write_json(os.path.join(run, "spec_required_drift.json"), changed_spec),
                                "--source", src, "--plan-out", os.path.join(run, "plan_required_drift.json"))
        check("required-check drift needs confirmation", rc != 0 and
              phobj.get("error") == "proposal_drift", phobj)
        checks_p = write_json(os.path.join(run, "checks.json"),
                              [{"id": "contract", "status": "passed",
                                "evidence": [os.path.join(run, "contract.json")]},
                               {"id": "replay", "status": "passed",
                                "evidence": [os.path.join(run, "replay.json")]}])
        ev_p = os.path.join(run, "evidence.json")
        ok("evidence bind", "evidence", "bind", "--plan", plan_p, "--out", out,
           "--evidence", ev_p, "--checks", checks_p,
           "--trajectory", os.path.join(run, "trajectory.json"))
        ev = json.load(open(ev_p, encoding="utf-8"))
        check("evidence binds artifact+plan+spec", set(["artifact_sha256", "plan_sha256", "spec_sha256"])
              <= set(ev["bound_to"]), ev["bound_to"])
        check("outputs matrix bound", len(ev.get("outputs", [])) == 1 and ev["outputs"][0]["sha256"], ev.get("outputs"))
        ok("evidence check", "evidence", "check", "--plan", plan_p, "--out", out,
           "--evidence", ev_p, "--save", os.path.join(run, "evidence_check.json"))

        # V4.2: guard (static regression vs original) is a mandatory report state
        rnog = ok("report without guard", "report", "--plan", plan_p, "--out", out,
                  "--run-dir", run, "--guard", os.path.join(run, "no_such_guard.json"))
        check("missing guard keeps report draft", rnog.get("status") == "draft" and
              "guard_not_performed" in rnog.get("blocking_reasons", []), rnog)
        evcheck_doc = json.load(open(os.path.join(run, "evidence_check.json"), encoding="utf-8"))
        prior_report = os.path.join(run, "report.json")
        prior_hash = sha256_file(prior_report)
        collide = write_json(os.path.join(run, "collide_report_evidence.json"), {
            **evcheck_doc, "reference_records": evcheck_doc["reference_records"] + [
                {"path": prior_report, "sha256": prior_hash}]})
        rejected("report cannot overwrite a nested receipt", "path_collision", "report",
                 "--plan", plan_p, "--out", out, "--run-dir", run, "--evidence-check", collide)
        check("colliding report leaves its input unchanged", sha256_file(prior_report) == prior_hash)
        guard_p = os.path.join(run, "guard.json")
        gd = ok("guard passes clean derivative", "guard", "--plan", plan_p, "--out", out,
                "--save", guard_p)
        with open(out, "rb") as f:
            out_digest = hashlib.sha256(f.read()).hexdigest()
        check("guard binds to current artifact", gd.get("status") == "passed" and
              gd.get("artifact_sha256") == out_digest and bool(gd.get("tool_sha256")) and
              gd.get("failed") == [] and gd.get("needs_human") == [], gd)
        out_text = open(out, encoding="utf-8").read()

        def guard_on(name, extra, *more):
            p = write_text(os.path.join(run, name), out_text + extra)
            return run_tool("guard", "--plan", plan_p, "--out", p, *more)

        rc, gext, _ = guard_on("g_ext.html", '<script src="https://cdn.example.com/x.js"></script>')
        check("guard fails new external resource", rc != 0 and gext.get("status") == "failed" and
              gext["failed"][0]["reason"] == "new_external_resource_reference", gext)
        rc, gunq, _ = guard_on("g_unquoted.html", "<script src=https://cdn.example.com/y.js></script>")
        check("guard fails UNQUOTED external src", rc != 0 and gunq.get("status") == "failed" and
              any(f["reason"] == "new_external_resource_reference" for f in gunq.get("failed", [])), gunq)
        rc, ganc, _ = guard_on("g_unquoted_anchor.html", "<a href=https://evil.example/x>go</a>")
        check("guard flags UNQUOTED external anchor", rc == 0 and
              ganc.get("status") == "needs_human" and
              any(n["reason"] == "new_external_link" for n in ganc.get("needs_human", [])), ganc)
        from guard import scan
        store_anchor = '<a href="%s">Install</a>' % CTA_IOS
        for unsafe in ('<base target="_blank">' + store_anchor,
                       store_anchor.replace("<a ", '<a target="_black" '),
                       '<a href="https://redirect.example/install" target="_top">Install</a>'):
            found, _, _ = scan(unsafe, unsafe, ["https://redirect.example/install"])
            check("guard blocks an inherited store link with a non-current target",
                  any(f["reason"] == "store_link_not_same_page" for f in found), found)
        good_anchor = '<base target="_blank">' + store_anchor.replace("<a ", '<a target="_SELF" ')
        check("store anchor can override a global target without changing its URL",
              scan(good_anchor, good_anchor)[0] == [])
        rc, gloc, _ = guard_on("g_local.html", '<img src="sibling.png">')
        check("guard fails new local file reference", rc != 0 and
              any(f["reason"] == "new_local_resource_reference" for f in gloc.get("failed", [])), gloc)
        rc, gcall, _ = guard_on("g_store_call.html",
                                "<script>window.openStoreUrl(window.CURRENT_URL);</script>")
        check("guard allows a store call whose name ends in Url(", rc == 0 and
              gcall.get("status") == "passed" and gcall.get("failed") == [], gcall)
        rc, gcss, _ = guard_on("g_css_url.html", "<style>.x{background:url(sibling.png)}</style>")
        check("guard still fails a real CSS url()", rc != 0 and
              any(f["reason"] == "new_local_resource_reference" and f.get("value") == "sibling.png"
                  for f in gcss.get("failed", [])), gcss)
        rc, quoted, _ = guard_on("g_css_quoted.html", '<style>.x{background:url("art board.png")}</style>')
        check("quoted CSS URL with spaces is a real reference", rc != 0 and
              any(f.get("value") == "art board.png" for f in quoted.get("failed", [])), quoted)
        rc, literal, _ = guard_on("g_css_data_literal.html", '<script>const data="spritesheet";</script>')
        check("JS data variables are not object resources", rc == 0 and not literal.get("failed"), literal)
        rc, obj, _ = guard_on("g_object_data.html", '<object data="sidecar.html"></object>')
        check("real object data still fails", rc != 0 and
              any(f.get("value") == "sidecar.html" for f in obj.get("failed", [])), obj)
        rc, gemo, _ = guard_on("g_emoji.html", "<p>Win \U0001F389</p>")
        check("guard fails new emoji", rc != 0 and
              any(f["reason"] == "new_emoji" for f in gemo.get("failed", [])), gemo)
        api_extra = "<script>fetch('x');localStorage.setItem('k','v')</script>"
        rc, gapi, _ = guard_on("g_api.html", api_extra)
        check("guard flags new network/storage API as needs_human", rc == 0 and
              gapi.get("status") == "needs_human" and gapi.get("requires_human_review") is True and
              {n["id"] for n in gapi.get("needs_human", [])} == {"api:fetch", "api:localStorage"}, gapi)
        rc, gsym, _ = guard_on("g_sym.html", '<p>\u2605</p><a href="https://example.com/x">x</a>')
        check("guard flags symbol and external link as needs_human", rc == 0 and
              {n["id"] for n in gsym.get("needs_human", [])} == {"symbol:U+2605", "link:https://example.com/x"},
              gsym)
        rc, gnost, _ = guard_on("g_api2.html", api_extra, "--accept", "api:fetch,api:localStorage")
        check("guard accept requires user statement", rc != 0 and
              gnost.get("error") == "user_statement_required", gnost)
        rc, gacc, _ = guard_on("g_api3.html", api_extra, "--accept", "api:fetch,api:localStorage",
                               "--user-statement", "用户原话：允许加本地存储")
        check("guard accept with user statement clears needs_human", rc == 0 and
              gacc.get("status") == "passed" and len(gacc.get("accepted_by_user", [])) == 2 and
              gacc.get("user_statement"), gacc)
        from guard import guard_result
        bound_guard = {k: gacc[k] for k in ("artifact_sha256", "tool_sha256", "plan_sha256",
                                           "spec_sha256", "source_sha256")}
        s_text = open(src, encoding="utf-8").read()
        gcheck = out_text + api_extra
        preserved = guard_result({}, s_text, gcheck, len(s_text.encode()), len(gcheck.encode()),
                                 bound_guard, previous=gacc)
        check("same binding preserves and revalidates guard acceptance",
              preserved["status"] == "passed" and preserved["accepted_by_user"] == gacc["accepted_by_user"], preserved)
        nonpreserved = guard_result({}, s_text, gcheck, len(s_text.encode()), len(gcheck.encode()),
                                    {**bound_guard, "artifact_sha256": "changed"}, previous=gacc)
        check("changed binding cannot reuse guard acceptance",
              nonpreserved["status"] == "needs_human" and not nonpreserved["accepted_by_user"], nonpreserved)
        rc, ghard, _ = guard_on("g_ext2.html", '<script src="https://cdn.example.com/y.js"></script>',
                                "--accept", "external_resource:https://cdn.example.com/y.js",
                                "--user-statement", "用户说可以")
        check("guard failed items cannot be accepted", rc != 0 and
              ghard.get("error") == "failed_items_cannot_be_accepted", ghard)
        rc, gwarn, _ = guard_on("g_warn.html", "<!--" + "a" * (2 * 1024 * 1024 + 64) + "-->")
        check("guard warns (not fails) over the 2 MiB Meta limit", rc == 0 and
              gwarn.get("status") == "passed" and
              [w["id"] for w in gwarn.get("warnings", [])] == ["size:meta_html_limit"], gwarn)
        rc, gbig, _ = guard_on("g_big.html", "<!--" + "a" * (5 * 1024 * 1024 + 64) + "-->")
        check("guard fails over the 5 MiB hard limit", rc != 0 and
              any(f["id"] == "size:hard_limit" for f in gbig.get("failed", [])), gbig)
        check("guard needs_human cannot back a passed check",
              core_mod.machine_evidence_failure(
                  write_json(os.path.join(run, "g_api_result.json"), gapi), gapi.get("artifact_sha256"))
              == "needs_human_review", gapi)
        gnh = json.load(open(guard_p, encoding="utf-8"))
        gnh.update({"status": "needs_human", "requires_human_review": True,
                    "needs_human": [{"id": "api:fetch"}]})
        rnh = ok("report with needs_human guard", "report", "--plan", plan_p, "--out", out, "--run-dir", run,
                 "--guard", write_json(os.path.join(run, "guard_nh.json"), gnh))
        check("needs_human guard keeps report draft", rnh.get("status") == "draft" and
              "guard_needs_human" in rnh.get("blocking_reasons", []) and
              rnh.get("guard_needs_human") == ["api:fetch"], rnh)
        rinv = ok("report with foreign guard file", "report", "--plan", plan_p, "--out", out, "--run-dir", run,
                  "--guard", os.path.join(run, "contract.json"))
        check("non-guard result cannot stand in for guard", rinv.get("status") == "draft" and
              "guard_result_invalid" in rinv.get("blocking_reasons", []), rinv)

        rep2 = ok("report", "report", "--plan", plan_p, "--out", out, "--run-dir", run)
        check("report records guard as performed", rep2.get("states", {}).get("guard") == "performed" and
              rep2.get("guard_status") == "passed", rep2)
        check("report separates user acceptance", rep2.get("user_accepted") == "NOT VERIFIED", rep2)
        check("report is checks_passed but not ready", rep2.get("status") ==
              "checks_passed_pending_user_acceptance", rep2)
        check("only dimensions without changes are unverified",
              rep2.get("unverified_dimensions") == ["presentation"], rep2)
        check("passed report emits restricted handoff",
              rep2.get("usage_restriction") == "internal_research_only"
              and rep2.get("delivery_handoff", {}).get("schema") == "p2p-delivery-v1", rep2)
        delivery = os.path.abspath(os.path.join(HERE, "../../playable-delivery/scripts"))
        if os.path.isfile(os.path.join(delivery, "adapt.py")):
            import zipfile

            def deliver(script, *args):
                proc = subprocess.run(
                    [sys.executable, "-B", os.path.join(delivery, script + ".py"), script, *args],
                    cwd=run, env=dict(os.environ, ADCREATIVEBUDDY_SESSION_WORKSPACE=run),
                    capture_output=True, text=True, timeout=30)
                return json.loads(proc.stdout.strip().splitlines()[-1])

            target = os.path.join(run, "adapted")
            handoff_args = ("--out", target, "--platforms", "meta,google_ads",
                            "--handoff", os.path.join(run, "report.json"))
            wrong = deliver("adapt", "--path", src, *handoff_args)
            check("handoff rejects source in place of derivative before writing",
                  wrong.get("detail") == "handoff_artifact_mismatch" and not os.path.exists(target), wrong)
            right = deliver("adapt", "--path", out, *handoff_args)
            check("handoff exports both targets with inherited restriction",
                  right.get("platform_count") == 2 and right.get("usage_restriction") == "internal_research_only"
                  and not right.get("submit_ready"), right)
            google_zip = os.path.join(target, "google_ads.zip")
            with zipfile.ZipFile(google_zip) as zf:
                check("manifest stays outside the Google package",
                      "adapt_manifest.json" not in zf.namelist())
            verdict = deliver("audit", "--path", google_zip, "--platform", "google_ads")
            check("standalone audit rediscovers restriction from packaged bytes",
                  "R2_USAGE" in verdict.get("failed", []) and not verdict.get("submit_ready"), verdict)
            receipt = os.path.join(run, "apply_receipt.json")
            with open(receipt, "rb") as f:
                previous = f.read()
            try:
                with open(receipt, "ab") as f:
                    f.write(b"\n")
                stale = deliver("adapt", "--path", out, *handoff_args)
                check("handoff rejects stale upstream evidence",
                      stale.get("detail") == "handoff_evidence_stale", stale)
            finally:
                with open(receipt, "wb") as f:
                    f.write(previous)
        ok("report is not stale", "evidence", "check", "--plan", plan_p, "--out", out,
           "--evidence", ev_p, "--report", os.path.join(run, "report.json"))
        draft_report = json.load(open(os.path.join(run, "report.json"), encoding="utf-8"))
        draft_report["status"] = "draft"
        draft_p = write_json(os.path.join(run, "report_draft.json"), draft_report)
        rc, drobj, _ = run_tool("evidence", "check", "--plan", plan_p, "--out", out,
                                "--evidence", ev_p, "--report", draft_p)
        check("draft report rejected", rc != 0 and drobj.get("stale_report") is True, drobj)

        # evidence negatives
        failed_json = write_json(os.path.join(run, "qa_failed.json"),
                                 {"ok": False, "artifact_sha256": ev["bound_to"]["artifact_sha256"]})
        fake_pass = write_json(os.path.join(run, "checks_fake_pass.json"), [
            {"id": "visual_fit", "status": "passed", "evidence": [failed_json]}])
        rejected("failed JSON cannot be bound as passed", "failed_check_result", "evidence",
                 "bind", "--plan", plan_p, "--out", out,
                 "--evidence", os.path.join(run, "ev_fake_pass.json"), "--checks", fake_pass)
        forged = json.loads(json.dumps(ev))
        with open(failed_json, "rb") as f:
            failed_digest = hashlib.sha256(f.read()).hexdigest()
        forged["checks"][0]["refs"] = [{"path": failed_json, "sha256": failed_digest}]
        rc, bad_machine, _ = run_tool("evidence", "check", "--plan", plan_p, "--out", out,
                                      "--evidence", write_json(os.path.join(run, "ev_forged.json"), forged))
        check("forged passing evidence rechecked", rc != 0 and
              bad_machine.get("bad_check_results", [{}])[0].get("reason") == "failed_check_result", bad_machine)
        no_hash = write_json(os.path.join(run, "guide_no_hash.json"),
                             {"ok": True, "command": "guide.check"})
        rejected("artifact-bound check without artifact hash refused",
                 "unverified_check_result", "evidence", "bind", "--plan", plan_p,
                 "--out", out, "--evidence", os.path.join(run, "ev_no_hash.json"),
                 "--checks", write_json(os.path.join(run, "checks_no_hash.json"),
                                        [{"id": "guide", "status": "passed", "evidence": [no_hash]}]))
        ref_copy = os.path.join(run, "ref_copy.json")
        shutil.copyfile(os.path.join(run, "contract.json"), ref_copy)
        refs_check = write_json(os.path.join(run, "checks_ref.json"), [
            {"id": "contract", "status": "passed", "evidence": [ref_copy]},
            {"id": "replay", "status": "passed", "evidence": [os.path.join(run, "replay.json")]},
        ])
        ev_ref = os.path.join(run, "ev_ref.json")
        ok("bind independent reference", "evidence", "bind", "--plan", plan_p,
           "--out", out, "--evidence", ev_ref, "--checks", refs_check)
        write_text(ref_copy, "changed")
        rc, badref, _ = run_tool("evidence", "check", "--plan", plan_p,
                                 "--out", out, "--evidence", ev_ref)
        check("stale reference rejected", rc != 0 and ref_copy in badref.get("bad_refs", []), badref)
        rc, eobj, _ = run_tool("evidence", "bind", "--plan", plan_p, "--out", out,
                               "--evidence", os.path.join(run, "ev_empty.json"),
                               "--checks", write_json(os.path.join(run, "checks_empty.json"), []))
        check("empty checklist rejected", rc != 0 and eobj.get("error") == "empty_checklist", eobj)
        rc, sobj, _ = run_tool("evidence", "check", "--plan", plan_p, "--out", injected,
                               "--evidence", ev_p, "--report", os.path.join(run, "report.json"))
        check("stale evidence + stale report rejected",
              rc != 0 and "artifact_sha256" in sobj.get("stale", [])
              and sobj.get("stale_report") is True, sobj)
        self_ev = json.loads(json.dumps(ev))
        self_ev["user_accepted"] = True
        rc, aobj, _ = run_tool("evidence", "check", "--plan", plan_p, "--out", out,
                               "--evidence", write_json(os.path.join(run, "ev_self.json"), self_ev))
        check("acceptance cannot be self-declared",
              rc != 0 and aobj.get("error") == "acceptance_cannot_be_self_declared", aobj)

        rc, traj_obj, _ = run_tool("evidence", "bind", "--plan", plan_p, "--out", out,
                                   "--evidence", os.path.join(run, "ev_traj_missing.json"),
                                   "--checks", checks_p,
                                   "--trajectory", os.path.join(run, "no_such_trajectory.json"))
        check("missing declared trajectory rejected",
              rc != 0 and traj_obj.get("error") == "evidence_file_missing", traj_obj)
        stale_traj = write_json(os.path.join(run, "trajectory_stale.json"),
                                {"artifact_sha256": "0" * 64, "events": []})
        rc, stale_traj_obj, _ = run_tool("evidence", "bind", "--plan", plan_p, "--out", out,
                                         "--evidence", os.path.join(run, "ev_traj_stale.json"),
                                         "--checks", checks_p, "--trajectory", stale_traj)
        check("trajectory from another artifact rejected", rc != 0 and
              stale_traj_obj.get("error") == "trajectory_artifact_mismatch", stale_traj_obj)

        checks_failed = write_json(os.path.join(run, "checks_failed.json"),
                                   [{"id": "visual_fit", "status": "failed",
                                     "evidence": [{"inline": "main agent rejected visual fit"}]}])
        ev_failed = os.path.join(run, "ev_failed.json")
        ok("bind failed-check evidence", "evidence", "bind", "--plan", plan_p, "--out", out,
           "--evidence", ev_failed, "--checks", checks_failed)
        rejected("failed check blocks evidence", "check_failed", "evidence", "check", "--plan", plan_p,
                 "--out", out, "--evidence", ev_failed, "--save",
                 os.path.join(run, "evidence_check_failed.json"))
        rpt = ok("report with failed check", "report", "--plan", plan_p, "--out", out,
                 "--run-dir", run,
                 "--evidence_check", os.path.join(run, "evidence_check_failed.json"))
        check("failed check keeps report draft",
              rpt.get("status") == "draft" and rpt.get("failed_checks") == ["visual_fit"], rpt)

        checks_np = write_json(os.path.join(run, "checks_np.json"),
                               [{"id": "visual_fit", "status": "not_performed",
                                 "evidence": [{"inline": "pending user review"}]}])
        ev_np = os.path.join(run, "ev_np.json")
        ok("bind not-performed checklist", "evidence", "bind", "--plan", plan_p, "--out", out,
           "--evidence", ev_np, "--checks", checks_np)
        rc, npobj, _ = run_tool("evidence", "check", "--plan", plan_p, "--out", out,
                                "--evidence", ev_np, "--save", os.path.join(run, "evidence_check_np.json"))
        check("missing required checks block evidence", rc != 0 and
              set(npobj.get("missing_required", [])) == {"contract", "replay"}, npobj)
        rnp = ok("report with no passed checks", "report", "--plan", plan_p, "--out", out,
                 "--run-dir", run,
                 "--evidence_check", os.path.join(run, "evidence_check_np.json"))
        check("no passed checks keeps report draft",
              rnp.get("status") == "draft"
              and "checklist_has_no_passed_items" in rnp.get("blocking_reasons", []), rnp)

        # Missing plan at the supplied path does not prove intentional bypass.
        rc, bobj, _ = run_tool("report", "--plan", os.path.join(run, "no_such_plan.json"),
                               "--out", out, "--run-dir", run)
        check("missing plan fails without blaming agent",
              rc != 0 and bobj.get("toolkit_bypassed") is None
              and bobj.get("blocking_reasons") == ["plan_not_found_at_path"]
              and bobj.get("status") == "draft" and bobj.get("build_ok") is False
              and bobj.get("ok") is False, bobj)
        rc, nf, _ = run_tool("report", "--plan", os.path.join(run, "no_such_plan.json"),
                             "--out", os.path.join(run, "no_such_artifact.html"), "--run-dir", run)
        check("no artifact still fails", rc != 0 and nf.get("error") == "artifact_not_found", nf)

        # Bulk mapping is explicit, never inferred from filename sorting.
        asset_dir = os.path.join(run, "bulk_assets")
        os.makedirs(asset_dir, exist_ok=True)
        for n in range(2):
            with open(os.path.join(asset_dir, "s%d.png" % n), "wb") as f:
                f.write(make_png(10 + n, 20, 30))
        two_png = (base64.b64encode(make_png(1, 2, 3)).decode("ascii") + '" alt="a">'
                   '<img src="data:image/png;base64,' +
                   base64.b64encode(make_png(4, 5, 6)).decode("ascii"))
        bulk_src = write_text(os.path.join(run, "bulk_src.html"), source_html(two_png))
        bulk_spec = {"spec_version": "4.0", "confirmed": confirmed(),
                     "source": {"path": "bulk_src.html"}, "frozen": frozen(),
                     "dimensions": [{"id": "assets", "intent": "批量换两张主图",
                                     "changes": [{"id": "bulk", "kind": "asset",
                                                  "bulk": {"dir": "bulk_assets",
                                                           "mapping": [{"file": "s1.png", "index": 0},
                                                                       {"file": "s0.png", "index": 1}]}}]}],
                     "outputs": []}
        bs_p = write_json(os.path.join(run, "spec_bulk.json"), bulk_spec)
        bp_p = os.path.join(run, "plan_bulk.json")
        bplan = ok("bulk plan", "plan", "--spec", bs_p, "--source", bulk_src,
                   "--out-dir", run, "--plan-out", bp_p)
        bulk_plan_obj = json.load(open(bp_p, encoding="utf-8"))
        check("bulk expanded to N standard changes",
              bplan.get("change_count") == 2
              and len(bulk_plan_obj.get("changes", [])) == 2
              and all(c.get("kind") == "asset" and isinstance(c.get("index"), int)
                      and c.get("file") and "bulk" not in c
                      for c in bulk_plan_obj["changes"]), bulk_plan_obj.get("changes"))
        bo_p = os.path.join(run, "bulk_out.html")
        ok("bulk apply", "apply", "--plan", bp_p, "--out", bo_p, "--run-dir", run)
        bver = ok("bulk verify", "verify", "--plan", bp_p, "--out", bo_p)
        check("bulk no undeclared diff", bver.get("undeclared_diff") is False, bver)
        check("bulk retains explicit file ordering",
              [os.path.basename(c["file"]) for c in bulk_plan_obj["changes"]] ==
              ["s1.png", "s0.png"], bulk_plan_obj["changes"])
        ambiguous = json.loads(json.dumps(bulk_spec))
        ambiguous["dimensions"][0]["changes"][0]["bulk"] = {
            "dir": "bulk_assets", "pattern": ".png", "target_uri_list": [0, 1]}
        ambiguous_p = write_json(os.path.join(run, "spec_bulk_ambiguous.json"), ambiguous)
        rc, amb, _ = run_tool("plan", "--spec", ambiguous_p,
                              "--source", bulk_src, "--plan-out",
                              os.path.join(run, "plan_bulk_ambiguous.json"))
        check("bulk ambiguous filename sort refused", rc != 0 and
              "bulk_asset_explicit_mapping_required:bulk" in amb.get("errors", []), amb)

        # presentation locale keys: declared key present/count, residual blocks after conversion
        loc_dim = {"id": "presentation", "intent": "日文转英文（合成负例）",
                   "conversion_requested": True, "source_language": "ja-JP",
                   "target_language": "en-US",
                   "locale_keys": {"source": ["開始"], "target": ["Start"]},
                   "checks": [{"id": "cta", "fragment": CTA_IOS}]}
        loc_spec = {"spec_version": "4.0", "confirmed": confirmed(),
                    "source": {"path": "source.html"}, "frozen": frozen(),
                    "dimensions": [loc_dim], "outputs": []}
        loc_spec_p = write_json(os.path.join(run, "spec_locale.json"), loc_spec)
        loc_out = write_text(os.path.join(run, "locale_out.html"),
                             source_html(base64.b64encode(old_png).decode("ascii")) + "開始 Start")
        rc, lobj, _ = run_tool("presentation", "check", "--spec", loc_spec_p, "--out", loc_out)
        check("locale residual source blocks", rc != 0 and lobj.get("ok") is False
              and any(r.get("id", "").startswith("locale_residual") and r.get("ok") is False
                      for r in lobj.get("checks", [])), lobj.get("checks"))
        check("locale scan is declared-only, no font auto-pass",
              lobj.get("language_policy", {}).get("auto_pass") is False
              and lobj.get("language_policy", {}).get("key_completeness") ==
              "declared_set_present_count_only_not_semantic", lobj.get("language_policy"))
        # no conversion: only source keys required; missing target key must not fail
        noconv_dim = dict(loc_dim, conversion_requested=False,
                          locale_keys={"source": ["開始"], "target": ["Start"]})
        noconv_spec = dict(loc_spec, dimensions=[noconv_dim])
        noconv_p = write_json(os.path.join(run, "spec_locale_noconv.json"), noconv_spec)
        noconv_out = write_text(os.path.join(run, "locale_noconv.html"),
                                source_html(base64.b64encode(old_png).decode("ascii")) + "開始")
        rc, ncobj, _ = run_tool("presentation", "check", "--spec", noconv_p, "--out", noconv_out)
        check("no-conversion target key does not gate ok", rc == 0 and ncobj.get("ok") is True, ncobj)
        empty_loc = dict(loc_spec, dimensions=[dict(loc_dim, locale_keys={"source": [], "target": []})])
        empty_p = write_json(os.path.join(run, "spec_locale_empty.json"), empty_loc)
        rc, empty_obj, _ = run_tool("presentation", "check", "--spec", empty_p, "--out", loc_out)
        check("empty locale inventory refused", rc != 0 and
              empty_obj.get("error") == "locale_keys_incomplete", empty_obj)
        no_checks = dict(loc_spec, dimensions=[{"id": "presentation", "intent": "layout-only"}])
        no_checks_p = write_json(os.path.join(run, "spec_presentation_empty.json"), no_checks)
        rc, no_checks_obj, _ = run_tool("presentation", "check", "--spec", no_checks_p,
                                        "--out", loc_out)
        check("presentation no executable checks not green", rc != 0 and
              no_checks_obj.get("performed") is False and no_checks_obj.get("ok") is False,
              no_checks_obj)
        rc, bad_out, _ = run_tool("presentation", "check", "--spec", noconv_p,
                                  "--out", noconv_out, "--save", noconv_p)
        check("presentation save cannot overwrite spec", rc != 0 and
              bad_out.get("error") == "path_collision", bad_out)

        # json_path: an embedded JSON container must be reversible byte-exactly
        jspec = {"spec_version": "4.0", "confirmed": confirmed(),
                 "source": {"path": "source.html"}, "frozen": frozen(),
                 "dimensions": [{"id": "instances", "intent": "改内嵌配置的步数",
                                 "changes": [{"kind": "json_path",
                                              "container_find": "{\"seed\":12345,\"moves\":20}",
                                              "path": "moves", "old": 20, "new": 25}]}],
                 "outputs": []}
        jspec_p = write_json(os.path.join(run, "spec_json.json"), jspec)
        jplan_p = os.path.join(run, "plan_json.json")
        jout = os.path.join(run, "json.html")
        ok("json_path plan", "plan", "--spec", jspec_p, "--source", src,
           "--out-dir", run, "--plan-out", jplan_p)
        ok("json_path apply", "apply", "--plan", jplan_p, "--out", jout, "--run-dir", run)
        jrep = ok("json_path replay", "replay", "--plan", jplan_p, "--out", jout)
        check("json_path forward byte exact", jrep.get("forward_byte_exact") is True, jrep)
        jver = ok("json_path verify", "verify", "--plan", jplan_p, "--out", jout)
        check("json_path no undeclared diff", jver.get("undeclared_diff") is False, jver)

        # a short `find` must not mask an undeclared extra instance in the artifact
        short_src = write_text(os.path.join(run, "short.html"),
                               "var A = 20;\n" + WIN + "\n" + MUTE + "\n" + CTA_IOS + "\n")
        short_spec = {"spec_version": "4.0", "confirmed": confirmed(),
                      "source": {"path": "short.html"}, "frozen": frozen(),
                      "dimensions": [{"id": "parameters", "intent": "调 A",
                                      "changes": [{"kind": "text", "find": "20",
                                                   "replace": "25", "expect": 1}]}],
                      "outputs": []}
        ss_p = write_json(os.path.join(run, "spec_short.json"), short_spec)
        sp_p = os.path.join(run, "plan_short.json")
        so_p = os.path.join(run, "short_out.html")
        ok("short-find plan", "plan", "--spec", ss_p, "--source", short_src,
           "--out-dir", run, "--plan-out", sp_p)
        ok("short-find apply", "apply", "--plan", sp_p, "--out", so_p, "--run-dir", run)
        write_text(so_p, open(so_p, encoding="utf-8").read() + "var B = 20;\n")
        rc, shobj, _ = run_tool("verify", "--plan", sp_p, "--out", so_p)
        check("undeclared extra find instance is not masked",
              rc != 0 and shobj.get("undeclared_diff") is True, shobj)

        # opaque / algorithm path: no forced global double-string replay
        opaque_content = (source_html(base64.b64encode(old_png).decode("ascii"))
                          .replace("var SEED = 12345;", "var SEED = 99999;")
                          .replace("var MOVES = 20;", "var MOVES = 30;"))
        ospec = {"spec_version": "4.0", "confirmed": confirmed(),
                 "source": {"path": "source.html"}, "frozen": frozen(),
                 "dimensions": [{"id": "algorithm", "intent": "算法整体重排题面与难度",
                                 "changes": [{"kind": "algorithm", "content": opaque_content,
                                              "note": "主 Agent 算法生成完整结果，登记生成方式",
                                              "expected_fragments": [
                                                  "var SEED = 99999;", "var MOVES = 30;",
                                                  CTA_IOS, CTA_AND, MUTE, WIN]}]}],
                 "outputs": []}
        ospec_p = write_json(os.path.join(run, "spec_opaque.json"), ospec)
        oplan_p = os.path.join(run, "plan_opaque.json")
        oout = os.path.join(run, "opaque.html")
        ok("opaque plan", "plan", "--spec", ospec_p, "--source", src,
           "--out-dir", run, "--plan-out", oplan_p)
        ok("opaque apply", "apply", "--plan", oplan_p, "--out", oout, "--run-dir", run)
        ore = ok("opaque replay", "replay", "--plan", oplan_p, "--out", oout)
        check("opaque replay is reconstructible but not reversible",
              ore.get("forward_byte_exact") is True and ore.get("reverse_byte_exact") is None
              and ore.get("non_reversible"), ore)
        ove = ok("opaque verify", "verify", "--plan", oplan_p, "--out", oout)
        check("opaque verify uses exact rebuild",
              ove.get("diff_scope") == "exact_forward_rebuild_whole_file", ove)
        ok("opaque contract", "contract", "--plan", oplan_p, "--out", oout)
        opaque_notes = json.loads(json.dumps(ospec))
        opaque_notes["frozen"]["extra_fragments"] = ["var MOVES = 20;"]
        opaque_notes["frozen"]["cta"]["package_names"] = ["com.example.frozen"]
        minimal = opaque_notes["dimensions"][0]["changes"][0]
        minimal["expected_fragments"] = ["var SEED = 99999;"]
        mixed = json.loads(json.dumps(opaque_notes))
        mixed["dimensions"][0]["changes"][0]["expected_fragments"] += [
            CTA_IOS, WIN, "var MOVES = 20;", "com.example.frozen"]
        check("exact duplicates do not disturb other expectations in proposal",
              proposal_hash(opaque_notes, run) == proposal_hash(mixed, run))
        moved_package = json.loads(json.dumps(opaque_notes))
        moved_package["frozen"]["cta"]["package_names"] = ["com.example.changed"]
        check("actual CTA package changes approval",
              proposal_hash(opaque_notes, run) != proposal_hash(moved_package, run))
        mixed["frozen"]["extra_fragments"] = ["var MOVES = 30;"]
        check("actual frozen extra changes approval", proposal_hash(opaque_notes, run) != proposal_hash(mixed, run))
        ospec["dimensions"][0]["changes"][0].pop("expected_fragments")
        write_json(ospec_p, ospec)
        ok("opaque does not need duplicate witnesses", "plan", "--spec", ospec_p,
           "--source", src, "--out-dir", run, "--plan-out", oplan_p)
        ospec["dimensions"][0]["changes"][0]["content"] = opaque_content.replace(MUTE, "")
        write_json(ospec_p, ospec)
        rejected("opaque candidate must still contain frozen bytes", "opaque_frozen_contract_failed",
                 "plan", "--spec", ospec_p, "--source", src, "--plan-out", oplan_p)
        ospec["frozen"]["mute"]["fragment"] = "missing_source_mute_witness"
        write_json(ospec_p, ospec)
        rejected("missing source witness is caught before asking", "frozen_witness_not_in_source:mute_gate",
                 "proposal", "--spec", ospec_p)

        check("original baseline unchanged by apply", open(src, "rb").read() == src_bytes_before)

        # V4: from-bundle adapter (generic static-PNG bundle, no external skill)
        bundle_dir = os.path.join(run, "artbundle")
        img_dir = os.path.join(bundle_dir, "images")
        os.makedirs(img_dir, exist_ok=True)
        art_png = os.path.join(img_dir, "sprite_chest.png")
        with open(art_png, "wb") as f:
            f.write(make_png(200, 30, 40))
        art_sha = hashlib.sha256(open(art_png, "rb").read()).hexdigest()
        manifest = {"schema_version": "1.0", "generator": "unit-test-fixture",
                    "plan_digest": "unit-test-digest", "status": "approved",
                    "assets": [{"key": "sprite_chest", "state": "normal", "type": "sprite",
                                "file": "images/sprite_chest.png", "sha256": art_sha,
                                "source": "code_render", "logical_size": [1, 1],
                                "pixel_size": [1, 1]}]}
        manifest_p = write_json(os.path.join(bundle_dir, "manifest.json"), manifest)
        # A source with a single image data URI at index 0.
        src_bundle = write_text(os.path.join(run, "source_bundle.html"),
                                '<img src="data:image/png;base64,' +
                                base64.b64encode(make_png(1, 2, 3)).decode() + '">')
        handoff_p = os.path.join(run, "handoff_from_bundle.json")
        rc, fb, _ = run_tool("assets", "from-bundle", "--manifest", manifest_p,
                             "--bundle", bundle_dir, "--source", src_bundle,
                             "--mapping", "sprite_chest=0", "--save", handoff_p)
        staged_path = fb.get("changes", [{}])[0].get("file")
        check("from-bundle stages PNG into stable work dir", rc == 0 and
              fb.get("ok") is True and len(fb.get("changes", [])) == 1 and
              fb["changes"][0].get("kind") == "asset" and
              os.path.isabs(staged_path or "") and
              os.path.isfile(staged_path or "") and
              staged_path != art_png and
              "from_bundle" in os.path.normpath(staged_path or ""), fb)
        check("from-bundle binding records bundle_path + staged_path + sha256",
              fb.get("source_binding", {}).get("assets", [{}])[0].get("bundle_path") == art_png and
              fb["source_binding"]["assets"][0].get("staged_path") == staged_path and
              fb["source_binding"]["assets"][0].get("sha256") == art_sha, fb)
        check("from-bundle binds manifest + needs_review without review",
              fb.get("needs_review") is True and
              fb.get("source_binding", {}).get("manifest", {}).get("sha256") and
              fb["source_binding"].get("rights_unchanged") is True and
              fb["source_binding"].get("requires_human_review") is True, fb)
        # Evidence gate: a handoff with requires_human_review must fail a passed check.
        check("needs_review handoff fails evidence gate",
              os.path.isfile(handoff_p) and
              core_mod.machine_evidence_failure(handoff_p, "any-artifact-sha") == "needs_human_review",
              {"handoff": handoff_p, "gate": core_mod.machine_evidence_failure(
                  handoff_p, "any-artifact-sha") if os.path.isfile(handoff_p) else None})
        rc, fb_bad, _ = run_tool("assets", "from-bundle", "--manifest", manifest_p,
                                 "--bundle", bundle_dir, "--source", src_bundle,
                                 "--mapping", "sprite_chest=5")
        check("from-bundle rejects out-of-range index", rc != 0 and
              fb_bad.get("error") == "mapping_index_out_of_range", fb_bad)
        rc, fb_bad2, _ = run_tool("assets", "from-bundle", "--manifest", manifest_p,
                                  "--bundle", bundle_dir, "--source", src_bundle)
        check("from-bundle requires --source and --mapping", rc != 0 and
              fb_bad2.get("error") == "missing_args", fb_bad2)
        bad_digest = json.loads(json.dumps(manifest))
        bad_digest["plan_digest"] = "../../escape"
        bad_manifest_p = write_json(os.path.join(bundle_dir, "manifest_bad_digest.json"), bad_digest)
        rejected("from-bundle refuses traversal in plan_digest", "invalid_plan_digest",
                 "assets", "from-bundle", "--manifest", bad_manifest_p,
                 "--bundle", bundle_dir, "--source", src_bundle,
                 "--mapping", "sprite_chest=0")
        rejected("--save cannot overwrite --spec (structured code)", "path_collision",
                 "flow", "pacing", "--spec", spec_p, "--save", spec_p)

        # V4.2: review material + optional asset checks
        pac = ok("flow pacing reference", "flow", "pacing", "--spec", spec_p)
        check("pacing reference is D-level and advisory",
              pac.get("reference", {}).get("evidence_level") == "D" and
              "total_outside_reference" in pac.get("reference_observations", {}), pac)
        if importlib.util.find_spec("PIL") is not None:
            cmp_png = os.path.join(run, "assets_compare.png")
            cmp = ok("assets compare sheet", "assets", "compare", "--plan", plan_p, "--out", out,
                     "--save-png", cmp_png)
            check("compare sheet bound to artifact", cmp.get("compared", 0) >= 1 and
                  os.path.isfile(cmp_png) and cmp.get("artifact_sha256") == out_digest and
                  cmp.get("aesthetic_judgement") == "main_agent_only", cmp)
            rejected("compare cannot overwrite the artifact", "path_collision", "assets", "compare",
                     "--plan", plan_p, "--out", out, "--save-png", out)
            from PIL import Image as _Img
            big_a, big_b = os.path.join(run, "rb_orig.png"), os.path.join(run, "rb_new.png")
            _Img.new("RGBA", (64, 48), (200, 20, 20, 255)).save(big_a)
            _Img.new("RGBA", (128, 96), (20, 20, 200, 255)).save(big_b)
            wb = ok("rebuild webp", "assets", "rebuild", "--source", big_a, "--new", big_b,
                    "--out", os.path.join(run, "rb_out.webp"), "--format", "webp", "--quality", "80")
            check("webp rebuild flags mime change and browser recheck",
                  wb.get("mime") == "image/webp" and wb.get("requires_browser_recheck") is True and
                  wb.get("target_size") == [64, 48], wb)
            rejected("rebuild rejects unknown format", "unknown_format", "assets", "rebuild",
                     "--source", big_a, "--new", big_b, "--out", os.path.join(run, "rb_x.gif"),
                     "--format", "gif")
        wav_p = os.path.join(run, "silence.wav")
        import wave
        with wave.open(wav_p, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(8000)
            w.writeframes(b"\x00\x00" * 8000)
        ah_save = os.path.join(run, "audio_health.json")
        ah = ok("audio-health runs or reports not_performed", "assets", "audio-health",
                "--file", wav_p, "--save", ah_save)
        bundled_ffmpeg = None
        try:
            import imageio_ffmpeg
            bundled_ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            bundled_ffmpeg = None
        if shutil.which("ffmpeg") or os.environ.get("FFMPEG_BIN") or (
                bundled_ffmpeg and os.path.isfile(bundled_ffmpeg)):
            check("audio-health flags a silent clip", ah.get("status") == "needs_human" and
                  {f["id"] for f in ah.get("findings", [])} >= {"too_quiet"}, ah)
        else:
            check("audio-health without ffmpeg is not_performed, never a pass",
                  ah.get("status") == "not_performed" and
                  core_mod.machine_evidence_failure(ah_save, "x") == "failed_check_result", ah)
        rejected("audio-health refuses an image slot", "media_type_mismatch", "assets",
                 "audio-health", "--html", src, "--index", "0")

        # Node dispatch (optional layer)
        if node_bin:
            ok("node dispatch", "browser", "--help")
            node_state = "entry_dispatched (browser runtime untested)"
            qa_dir = os.path.join(run, "qa")
            os.makedirs(qa_dir, exist_ok=True)

            def qa_page(color, extra=""):
                return ("<!doctype html><meta charset='utf-8'><title>qa</title>"
                        "<style>html,body{margin:0;height:100%;background:#222;overflow:hidden}</style>"
                        "<canvas id=c></canvas><script>"
                        "var c=document.getElementById('c'),g=c.getContext('2d'),taps=0,ac=null;"
                        "function fit(){c.width=innerWidth;c.height=innerHeight}fit();"
                        "addEventListener('resize',fit);"
                        "function f(t){g.fillStyle='#222';g.fillRect(0,0,c.width,c.height);"
                        "g.fillStyle='" + color + "';var x=(t/4)%c.width;"
                        "g.fillRect(x,c.height*0.2,c.width*0.4,c.height*0.6);requestAnimationFrame(f)}"
                        "requestAnimationFrame(f);"
                        "addEventListener('pointerdown',function(){taps++;"
                        "if(taps===1){ac=new AudioContext();ac.resume()}"
                        "else if(window.mraid)mraid.open('" + CTA_IOS + "');"
                        "else if(window.FbPlayableAd)FbPlayableAd.onCTAClick();"
                        "else window.open('" + CTA_IOS + "','_self')});" + extra + "</script>")

            qa_orig = write_text(os.path.join(qa_dir, "orig.html"), qa_page("#e44"))
            qa_good = write_text(os.path.join(qa_dir, "good.html"), qa_page("#44e"))
            qa_bad = write_text(os.path.join(qa_dir, "bad.html"), qa_page(
                "#44e", "new Image().src='https://cdn.example.com/p.png';"
                        "var im=new Image();im.src='sibling.png';"
                        "var a0=new AudioContext();a0.resume();"
                        "setTimeout(function(){window.open('" + CTA_IOS + "')},800);"))
            qa_events = write_json(os.path.join(qa_dir, "events.json"),
                                   [{"type": "tap", "x": 200, "y": 360}, {"type": "wait", "ms": 200},
                                    {"type": "tap", "x": 200, "y": 360}])
            base_qa = os.path.join(qa_dir, "baseline_qa.json")
            rc, bq, _ = run_tool("browser", "qa", "--file", qa_orig, "--events", qa_events,
                                 "--idle-ms", "3000", "--out-dir", os.path.join(qa_dir, "o"),
                                 "--report-out", base_qa, timeout=170)
            if bq.get("error"):
                node_state = "entry_dispatched; browser runtime untested (%s)" % bq["error"]
            else:
                node_state = "browser runtime exercised (qa/story/cta container)"
                check("qa baseline runs on a generic page", rc == 0 and bq.get("status") == "passed" and
                      bq.get("observations", {}).get("hook_change_ratio", 0) >= 0.03 and
                      os.path.isfile(base_qa), bq)
                rc, gq, _ = run_tool("browser", "qa", "--file", qa_good, "--baseline", base_qa,
                                     "--source", qa_orig, "--events", qa_events, "--idle-ms", "3000",
                                     "--out-dir", os.path.join(qa_dir, "g"),
                                     "--report-out", os.path.join(qa_dir, "good_qa.json"), timeout=170)
                check("qa passes a clean derivative against the original", rc == 0 and
                      gq.get("status") == "passed" and gq.get("baseline_mode") == "regression_vs_original" and
                      len(gq.get("screenshots", [])) >= 8, gq)
                rc, xq, _ = run_tool("browser", "qa", "--file", qa_bad, "--baseline", base_qa,
                                     "--source", qa_orig, "--events", qa_events, "--idle-ms", "3000",
                                     "--out-dir", os.path.join(qa_dir, "b"), timeout=170)
                bad_ids = {c["id"] for c in xq.get("checks", []) if c.get("verdict") == "failed"}
                check("qa fails network/local/audio/idle-CTA regressions", rc != 0 and
                      xq.get("status") == "failed" and
                      {"no_new_external_requests", "no_new_local_file_requests",
                       "no_sound_before_first_input", "no_cta_without_input"} <= bad_ids,
                      {"rc": rc, "failed": sorted(bad_ids), "obs": xq.get("observations")})
                rejected("qa baseline must come from the declared source", "baseline_not_from_source",
                         "browser", "qa", "--file", qa_good, "--baseline", base_qa, "--source", qa_good,
                         "--idle-ms", "3000", "--out-dir", os.path.join(qa_dir, "s"))
                rejected("qa baseline without declared source is refused", "baseline_source_required",
                         "browser", "qa", "--file", qa_good, "--baseline", base_qa,
                         "--idle-ms", "3000", "--out-dir", os.path.join(qa_dir, "ns"))
                story_png = os.path.join(qa_dir, "story.png")
                rc, sq, _ = run_tool("browser", "story", "--file", qa_good, "--baseline-file", qa_orig,
                                     "--events", qa_events, "--out", story_png, timeout=170)
                check("story renders original|derived pairs", rc == 0 and sq.get("frames") == 3 and
                      os.path.isfile(story_png) and sq.get("aesthetic_judgement") == "main_agent_only", sq)
                rc, cq, _ = run_tool("browser", "cta", "--file", qa_orig, "--expect", CTA_IOS,
                                     "--events", qa_events, "--container", "mraid", "--settle-ms", "800",
                                     timeout=170)
                check("mraid stand-in observes mraid.open target", rc == 0 and
                      cq.get("target_matched") is True and cq.get("container") == "mraid" and
                      cq.get("cta_navigation") == "host_controlled" and
                      cq.get("cta_on_first_input") is False and
                      any(c.get("method") == "mraid.open" for c in cq.get("method_calls", [])), cq)
                tap_cta = write_json(os.path.join(qa_dir, "tap_cta.json"),
                                     [{"type": "tap", "x": 40, "y": 25}, {"type": "wait", "ms": 100}])
                button = "<button style='width:200px;height:60px'>Install</button><script>document.querySelector('button').onclick=()=>"
                for label, markup, mode in (
                    ("same-page open", button + f"open('{CTA_IOS}','_self')</script>", "same_page"),
                    ("same-page location", button + f"location.assign('{CTA_IOS}')</script>", "same_page"),
                    ("same-page anchor", f'<a href="{CTA_IOS}" style="display:block;width:200px;height:60px">Install</a>', "same_page"),
                    ("omitted target", button + f"open('{CTA_IOS}')</script>", "failed"),
                    ("explicit blank", button + f"open('{CTA_IOS}','_blank')</script>", "failed"),
                    ("named context", button + f"open('{CTA_IOS}','_black')</script>", "failed"),
                    ("base target", f'<base target="_blank"><a href="{CTA_IOS}" style="display:block;width:200px;height:60px">Install</a>', "failed"),
                    ("dynamic top target", button + f"""{{let a=document.createElement('a');a.href='{CTA_IOS}';a.target='_top';document.body.append(a);a.click()}}</script>""", "failed"),
                ):
                    path_cta = write_text(os.path.join(qa_dir, "cta-fixture.html"), "<!doctype html>" + markup)
                    rc, result, _ = run_tool("browser", "cta", "--file", path_cta, "--expect", CTA_IOS,
                                             "--events", tap_cta, "--settle-ms", "0")
                    check("CTA replay classifies " + label, (rc != 0) == (mode == "failed") and
                          result.get("cta_navigation") == mode and result.get("target_matched") is True and
                          result.get("browser_navigation_completed") is False, result)
                rc, fb_cta, _ = run_tool("browser", "cta", "--file", qa_orig, "--expect", CTA_IOS,
                                         "--events", qa_events, "--container", "fb", "--settle-ms", "0")
                check("URL-less SDK is host-controlled, never a verified store URL",
                      rc == 0 and fb_cta.get("cta_navigation") == "host_controlled"
                      and fb_cta.get("target_matched") is False, fb_cta)
                missing_tmp = os.path.join(run, "fresh-runtime")
                shot_env = os.environ.copy()
                shot_env["TMPDIR"] = missing_tmp
                rc, shot, _ = run_tool(
                    "browser", "screenshot", "--html", qa_orig, "--save",
                    os.path.join(qa_dir, "alias.png"), timeout=60, env=shot_env)
                check("html/save aliases survive a missing browser temp dir", rc == 0 and
                      shot.get("device_scale_factor") == 2 and shot.get("input") == "native_touch" and
                      os.path.isdir(missing_tmp), shot)
                rc, pq, _ = run_tool("browser", "probe", "--file", qa_orig, timeout=60)
                check("probe reports canvas on the shared touch surface", rc == 0 and
                      pq.get("device_pixel_ratio") == 2 and pq.get("canvases") and
                      pq.get("engine", {}).get("present") is False and pq.get("input") == "native_touch", pq)
                rejected("html and file cannot disagree", "conflicting_flag_alias",
                         "browser", "screenshot", "--html", qa_orig, "--file", qa_good, "--out",
                         os.path.join(qa_dir, "conflict.png"))
                rejected("unknown container refused", "unknown_container", "browser", "cta", "--file", qa_orig,
                         "--expect", CTA_IOS, "--container", "nosuch")
                # Exercise the production profiles on an actual image-only
                # derivation, with the full (15s) QA window and three viewports.
                tex_orig = write_text(os.path.join(run, "tex_orig.html"), qa_page("#e44") +
                                      '<img style="position:absolute;inset:30px;width:80px;height:80px" src="data:image/png;base64,'
                                      + base64.b64encode(old_png).decode("ascii") + '">')
                tex_out = os.path.join(run, "tex_derived.html")
                tex_plan = os.path.join(run, "tex_plan.json")
                tex_run = os.path.join(run, "tex_static")
                tex_spec = base_spec("tex_orig.html", "tex_derived.html")
                tex_spec["dimensions"] = [d for d in tex_spec["dimensions"] if d["id"] == "assets"]
                tex_spec["frozen"]["win_lose"] = tex_spec["frozen"]["core_mechanic"] = {"fragment": "if(taps===1)"}
                tex_spec["frozen"]["mute"] = {"fragment": "ac.resume()"}
                tex_spec["frozen"]["cta"] = {"urls": [CTA_IOS]}
                tex_spec_path = write_json(os.path.join(run, "tex_spec.json"), tex_spec)
                ok("plan image-only derivative", "plan", "--spec", tex_spec_path, "--plan-out", tex_plan)
                ok("apply image-only derivative", "apply", "--plan", tex_plan, "--out", tex_out, "--run-dir", tex_run)
                gpath = os.path.join(tex_run, "guard.json")
                delivery = ("browser", "qa", "--profile", "delivery", "--file", tex_out,
                            "--plan", tex_plan, "--guard", gpath, "--source", tex_orig)
                rejected("delivery refuses missing guard before browser launch", "delivery_guard_not_current", *delivery)
                ok("static checks for image-only derivative", "static-gates", "--plan", tex_plan,
                   "--out", tex_out, "--run-dir", tex_run)
                baseline_args = ("browser", "qa", "--profile", "baseline", "--file", tex_orig, "--events", qa_events)
                full_base = ok("full profile records original baseline", *baseline_args)
                hit = ok("original baseline reused", *baseline_args)
                hit_at_limit = ok("cache hit is allowed after the duplicate rebuild budget is spent",
                                  "--max-identical", "1", *baseline_args)
                check("duplicate limit does not turn a verified hit into rebuild", hit_at_limit["baseline_cache"] == "hit")
                check("cached baseline reuses the full three-viewport result",
                      full_base.get("baseline_cache") == "miss" and hit.get("baseline_cache") == "hit" and
                      hit.get("report_out") == full_base.get("report_out") and hit.get("idle_ms") == 15000 and
                      len(hit.get("observations", {}).get("viewports", [])) == 3, hit)
                derived_result = os.path.join(qa_dir, "tex_derived.json")
                base_report = full_base.get("report_out", "")
                accepted = ok("full QA on clean image variant", *delivery, "--baseline", base_report,
                              "--events", qa_events, "--out-dir", os.path.join(qa_dir, "tex"),
                              "--report-out", derived_result)
                check("delivery preserves existing check coverage",
                      accepted.get("profile") == "delivery" and accepted.get("status") == "passed" and
                      accepted.get("idle_ms") == 15000 and accepted.get("bound_to", {}).get("artifact_sha256") ==
                      accepted.get("artifact_sha256") and accepted.get("observations", {}).get("inputs_dispatched") == 2 and
                      {row["id"] for row in accepted.get("checks", [])} == {row["id"] for row in gq.get("checks", [])},
                      accepted)
                short = os.path.join(qa_dir, "short.json")
                rejected("delivery cannot shrink the idle window", "delivery_requires_baseline_report_and_default_idle",
                         *delivery, "--baseline", base_report, "--idle-ms", "3000", "--report-out", short)
                rejected("delivery rejects original baseline with a different event plan", "baseline_context_mismatch",
                         *delivery, "--baseline", base_report, "--report-out", short)
                ok("bad preflight did not consume corrected second QA attempt", *delivery,
                   "--baseline", base_report, "--events", qa_events, "--out-dir", os.path.join(qa_dir, "tex2"),
                   "--report-out", os.path.join(qa_dir, "second.json"))
                rejected("renaming QA outputs cannot buy a third delivery attempt", "delivery_attempt_budget_exceeded",
                         *delivery, "--baseline", base_report, "--events", qa_events,
                         "--report-out", os.path.join(qa_dir, "third.json"))
                iter_png = os.path.join(qa_dir, "iterate.png")
                scoped = ok("iteration produces original and variant comparisons", "browser", "story",
                            "--profile", "iterate", "--file", tex_out, "--baseline-file", tex_orig,
                            "--events", qa_events, "--out", iter_png, "--at", "0")
                check("iteration captures first interaction without claiming delivery",
                      scoped.get("frames") == 2 and scoped.get("profile") == "iterate" and os.path.isfile(iter_png), scoped)
                story_report = os.path.join(qa_dir, "story_delivery.json")
                story_live = ok("delivery story writes native image pairs with current binding", "browser", "story",
                                "--profile", "delivery", "--html", tex_out, "--baseline-file", tex_orig,
                                "--plan", tex_plan, "--guard", gpath, "--events", qa_events,
                                "--save", os.path.join(qa_dir, "story_delivery.png"), "--report-out", story_report,
                                "--at", "0")
                pair = story_live.get("pairs", [{}])[0]
                check("story records independently hashed native image paths",
                      os.path.isfile(story_report) and pair.get("original") and pair.get("derived")
                      and _LayerImage.open(pair["derived"]["path"]).size == (810, 1440)
                      and pair["original"]["sha256"] == sha256_file(pair["original"]["path"]), pair)
                browser_audio = write_text(os.path.join(qa_dir, "audio_closure.html"), """<!doctype html>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>button {position:absolute;left:8px;width:90px;height:40px;} #a{top:8px}#b{top:60px}</style>
<button id="a">Start</button><button id="b">Mute</button>
<script>(() => {let ac, gate; a.onclick = () => {
  ac = new AudioContext(); gate = ac.createGain(); gate.connect(ac.destination);
  const osc = ac.createOscillator(); osc.connect(gate); osc.start();
  ac.resume().then(() => {const cue = ac.createOscillator(); cue.connect(gate); cue.start(); cue.stop(ac.currentTime + 0.1);});
}; b.onclick = () => {gate.gain.value = 0;};})();</script>""")
                audio_events = write_json(os.path.join(qa_dir, "closure_events.json"), [
                    {"type": "tap", "x": 40, "y": 20}, {"type": "wait", "ms": 250},
                    {"type": "mute", "x": 40, "y": 80}])
                audio_live = ok("browser audio records WebAudio and a closure-scoped gain mute", "browser", "audio",
                                "--file", browser_audio, "--events", audio_events,
                                "--report-out", os.path.join(qa_dir, "closure_audio.json"))
                check("muting can be verified without a global mute flag",
                      audio_live.get("audio_activity_observed") is True
                      and audio_live.get("mute_gate_observed") is True
                      and audio_live.get("sound_before_input_observed") is False
                      and audio_live.get("js_mute_gate") == "not_observed", audio_live)
                aligned_alternatives = [[
                    {"type": "tap", "state": "start", "x": x, "y": 20}, wait,
                    {"type": "mute", "state": "mute", "x": x, "y": 80}]
                    for x, wait in [(40, {"type": "wait", "ms": 250}), (50, {"type": "wait", "ms": 250}),
                                    (50, {"type": "wait", "duration_ms": 250})]]
                checks = [ok("browser compares named audio steps across relocated targets", "browser", "audio",
                             "--file", browser_audio, "--events",
                             write_json(os.path.join(qa_dir, f"audio_aligned_{i}.json"), route))
                          for i, route in enumerate(aligned_alternatives)]
                check("semantic route signature binds names and timing but not coordinates",
                      checks[0].get("comparison_sha256")
                      and checks[0]["comparison_sha256"] == checks[1].get("comparison_sha256")
                      and checks[0]["comparison_sha256"] != checks[2].get("comparison_sha256")
                      and checks[0].get("event_sha256") != checks[1].get("event_sha256")
                      and audio_live.get("comparison_sha256") is None, checks)
                flag_only = write_text(os.path.join(qa_dir, "audio_flag.html"),
                    open(browser_audio, encoding="utf-8").read().replace(
                        "gate.gain.value = 0", "window.muted = true").replace(
                        "let ac, gate;", "let ac, gate; window.muted = false;"))
                flag_live = ok("browser audio observes decoy mute flag", "browser", "audio",
                               "--file", flag_only, "--events", audio_events)
                check("flag alone is not mute", flag_live.get("mute_gate_observed") is False
                      and flag_live.get("js_mute_gate") == "window_flag", flag_live)
                disconnected = write_text(os.path.join(qa_dir, "audio_disconnected.html"),
                    open(browser_audio, encoding="utf-8").read().replace(
                        "osc.connect(gate);", "").replace("cue.connect(gate);", ""))
                disconnected_result = ok("disconnected source is diagnostic only", "browser", "audio",
                                         "--file", disconnected, "--events", audio_events)
                check("silent disconnected source and unrelated mute don't count",
                      disconnected_result.get("audio_activity_observed") is False
                      and disconnected_result.get("mute_gate_observed") is False, disconnected_result)
                touch_demo = write_text(os.path.join(qa_dir, "touch_ms.html"), """<!doctype html>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>body{margin:0;min-height:100vh;touch-action:none}</style>
<script>window.__playable={state:[]};let t;let moves;
addEventListener('touchstart',()=>{t=performance.now();moves=0;});
addEventListener('touchmove',()=>{moves++;});
addEventListener('touchend',()=>window.__playable.state.push([performance.now()-t,moves]));
</script>""")
                touch_events = write_json(os.path.join(qa_dir, "touch_ms.json"), [
                    {"type": "hold", "x": 50, "y": 50, "ms": 150, "state": "hold"},
                    {"type": "drag", "x1": 60, "y1": 60, "x2": 280, "y2": 60, "duration_ms": 160,
                     "state": "swipe", "capture": True}])
                touch_live = ok("native touch replay supports holds and timed swipes", "browser", "replay",
                                "--file", touch_demo, "--events", touch_events,
                                "--report-out", os.path.join(qa_dir, "touch_replay.json"))
                durations = (touch_live.get("final") or {}).get("playable_state")
                check("touch durations and movement are observed by the page",
                      bool(durations) and len(durations) == 2 and durations[0][0] >= 130
                      and durations[1][0] >= 140 and durations[1][1] > 0, durations)
                shot = ((touch_live.get("checkpoints") or [{}])[0]).get("screenshot") or {}
                check("one replay keeps the named checkpoint frame",
                      len(touch_live.get("checkpoints") or []) == 1
                      and touch_live["checkpoints"][0].get("state") == "swipe"
                      and os.path.isfile(shot.get("path", ""))
                      and shot.get("sha256") == sha256_file(shot["path"]), touch_live.get("checkpoints"))
        else:
            rc, nobj, _ = run_tool("browser", "--help")
            check("node missing reported structurally", rc == 3
                  and nobj.get("error") == "interpreter_unavailable"
                  and nobj.get("elapsed_ms") is not None
                  and nobj.get("manual_fallback_required") is True, nobj)
            node_state = "not_performed (node not on PATH; browser runtime untested)"

        not_covered = ["goal completion / user acceptance",
                       "real CTA navigation (intercepted by design)",
                       "real ad-network container SDKs (stubs only)",
                       "listening judgement of audio timbre", "aesthetic style fit"]
        if not node_state.startswith("browser runtime exercised"):
            not_covered.insert(0, "real browser boot")
        report = {"checks": CHECKS, "failures": FAILURES,
                  "node_layer": node_state,
                  "not_covered": not_covered}
        if FAILURES:
            print(json.dumps({"ok": False, "SELFTEST": "FAIL", **report},
                             ensure_ascii=False, indent=2))
            return 1
        print("SELFTEST PASS (%d checks)" % CHECKS)
        print(json.dumps({"ok": True, **report}, ensure_ascii=False, separators=(",", ":")))
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
