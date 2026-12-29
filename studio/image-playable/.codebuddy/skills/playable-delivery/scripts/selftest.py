#!/usr/bin/env python3
"""Offline selftest for playable-delivery.

Covers 12 SPEC rules with positive/negative synthetic samples, CTA/network edge
cases (comment stripping, stub vs real CTA), toolkit budget/timeout/exit-code
semantics, multi-platform adapt regressions (JS syntax via node when available,
zip asset completeness, idempotency, install() collision) and the platform audit
profile. Two historical real artifacts are checked when present, skipped
otherwise. No network; writes only to a temp dir.
"""
from __future__ import annotations
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
AUDIT = os.path.join(HERE, "audit.py")
TRANSFORM = os.path.join(HERE, "transform.py")
PACK = os.path.join(HERE, "pack.py")
REPORT = os.path.join(HERE, "report.py")
TOOLKIT = os.path.join(HERE, "toolkit.py")
ADAPT = os.path.join(HERE, "adapt.py")
# Optional historical fixtures (not shipped with the skill). Override with
# DELIVERY_SAMPLES_DIR; missing samples are SKIPPED, not failed.
SAMPLES_DIR = os.environ.get("DELIVERY_SAMPLES_DIR") or os.path.normpath(os.path.join(ROOT, os.pardir, "runs"))
REAL_1 = os.path.join(SAMPLES_DIR, "match3_candy_reskin_20261117_185516", "match3_candy_playable.html")
REAL_2 = os.path.join(SAMPLES_DIR, "watersort_variant_easy_diff2", "watersort_variant_easy_diff2.html")
NODE = os.environ.get("ADCREATIVEBUDDY_NODE_BIN") or shutil.which("node")

CHECKS = []
SKIPS = []


def check(name, cond, detail=None):
    CHECKS.append({"name": name, "ok": bool(cond), "detail": detail})


def skip(name, why):
    SKIPS.append({"name": name, "why": why})


def run_py(path, *args, timeout=60, env=None, cwd=None):
    cp = subprocess.run([sys.executable, path, *[str(a) for a in args]],
                        cwd=cwd or HERE, capture_output=True, text=True, timeout=timeout,
                        env=dict(os.environ, **(env or {})))
    try:
        return cp.returncode, json.loads(cp.stdout.strip().splitlines()[-1])
    except Exception:
        return cp.returncode, {"_raw": cp.stdout, "_err": cp.stderr}


def audit(path, mode="single"):
    return run_py(AUDIT, "audit", "--path", path, "--mode", mode)[1]


def cmap(res):
    return {c["id"]: c for c in res.get("checks", [])}


def write(tmp, name, text):
    p = os.path.join(tmp, name)
    open(p, "w", encoding="utf-8").write(text)
    return p


GOOD = """<!doctype html><html><head>
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">
<style>body{margin:0}canvas{width:100vw;height:100vh}</style></head><body>
<canvas id="g" width="500" height="900"></canvas>
<img src="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jZ1kAAAAASUVORK5CYII=">
<script>
window.mraid = window.mraid || {};
document.getElementById('g').addEventListener('click', function(){
  window.open('https://apps.apple.com/app/id123', '_self');
});
</script></body></html>"""


def main():
    with tempfile.TemporaryDirectory() as tmp:
        # --- positive sample
        good = write(tmp, "good.html", GOOD)
        r = audit(good)
        m = cmap(r)
        check("good: S1_EXT", m["S1_EXT"]["status"] == "passed")
        check("good: S2_SIZE", m["S2_SIZE"]["status"] == "passed")
        check("good: S3_INLINE", m["S3_INLINE"]["status"] == "passed")
        check("good: S4_DATAURI", m["S4_DATAURI"]["status"] == "passed")
        check("good: S5_CODE_INLINE", m["S5_CODE_INLINE"]["status"] == "passed")
        check("good: C1_COMMON network passed", m["C1_COMMON"]["evidence"]["network"]["status"] == "passed")
        check("good: defensive mraid stub not dependency", m["C1_COMMON"]["evidence"]["mraid_dependency"] is False)
        check("good: portrait viewport", m["C1_COMMON"]["evidence"]["portrait_viewport"] is True)
        check("good: M1_CTA passed", m["M1_CTA"]["status"] == "passed", m["M1_CTA"]["evidence"])
        check("good: R1_RIGHTS needs_human when unmarked", m["R1_RIGHTS"]["status"] == "needs_human")
        check("good: artifact hash bound", len(r.get("artifact_sha256", "")) == 64)
        check("good: submit_ready false due rights", r["submit_ready"] is False and "R1_RIGHTS" in r["needs_human"])

        # --- negative: CTA via location.href + _blank + mraid.open
        bad_cta = GOOD.replace("window.open('https://apps.apple.com/app/id123', '_self');",
                               "location.href='https://apps.apple.com/app/id123'; window.open(x,'_blank'); mraid.open(y);")
        bcp = write(tmp, "bad_cta.html", bad_cta)
        rb = audit(bcp); mb = cmap(rb)
        check("bad CTA: M1_CTA failed", mb["M1_CTA"]["status"] == "failed", mb["M1_CTA"]["evidence"])
        kinds = [p["kind"] for p in mb["M1_CTA"]["evidence"]["bad_patterns"]]
        check("bad CTA: detects location.href/_blank (mraid.open excluded)",
              "location.href" in kinds and "mraid.open" not in kinds and
              any(o["target"] == "_blank" for o in mb["M1_CTA"]["evidence"]["bad_target_calls"]), kinds)
        check("mraid.open(void) probe counted in C1 mraid calls, not CTA",
              len(mb["C1_COMMON"]["evidence"]["mraid_calls"]) >= 1 and
              all(p["kind"] != "mraid.open" for p in mb["M1_CTA"]["evidence"]["bad_patterns"]),
              mb["C1_COMMON"]["evidence"].get("mraid_calls"))

        # --- comment stripping: http in comments must NOT fail network scan
        commented = GOOD.replace("<script>", "<!-- see https://example.com/doc for details -->\n<script>\n/* fetch('https://evil.example') documented only */")
        ccp = write(tmp, "commented.html", commented)
        rc = audit(ccp); mc = cmap(rc)
        check("comment http not counted as request", mc["C1_COMMON"]["evidence"]["network"]["status"] == "passed",
              mc["C1_COMMON"]["evidence"]["network"])

        # --- real external fetch must fail
        fetched = GOOD.replace("window.open('https://apps.apple.com/app/id123', '_self');",
                               "fetch('https://api.example.com/x'); window.open('https://apps.apple.com/app/id123','_self');")
        fcp = write(tmp, "fetched.html", fetched)
        rf = audit(fcp); mf = cmap(rf)
        check("real fetch fails C1_COMMON", mf["C1_COMMON"]["status"] == "failed", mf["C1_COMMON"]["evidence"])

        # --- alignment: library API with dynamic arg -> needs_human, not auto-failed
        libapi = GOOD.replace("window.open('https://apps.apple.com/app/id123', '_self');",
                              "var u = computeUrl(); fetch(u); window.open(cfg.store, '_self');")
        lap = write(tmp, "libapi.html", libapi)
        rl = audit(lap); ml = cmap(rl)
        check("library fetch(var) -> network needs_human (not failed)",
              ml["C1_COMMON"]["evidence"]["network"]["status"] == "needs_human",
              ml["C1_COMMON"]["evidence"]["network"])

        # --- alignment: missing viewport meta must NOT be a hard fail (needs_human)
        novp = GOOD.replace('name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no"',
                            'name="format-detection" content="telephone=no"')
        nv = write(tmp, "novp.html", novp)
        rn2 = audit(nv); mn2 = cmap(rn2)
        check("missing viewport meta -> C1 not failed by viewport alone",
              mn2["C1_COMMON"]["evidence"]["portrait_viewport"] is False and
              mn2["C1_COMMON"]["status"] != "failed",
              mn2["C1_COMMON"])

        # --- size threshold: pad over 5MB
        five_pad = 5 * 1024 * 1024
        big = GOOD + "\n<!-- padding " + ("x" * five_pad) + " -->"
        bcp2 = write(tmp, "big.html", big)
        rbig = audit(bcp2); mbig = cmap(rbig)
        check("over 5MB fails S2_SIZE", mbig["S2_SIZE"]["status"] == "failed", mbig["S2_SIZE"]["evidence"])

        # --- rights explicit deployable false
        no_rights = GOOD.replace("<script>", "<!-- deployable=false research_only -->\n<script>")
        nrp = write(tmp, "no_rights.html", no_rights)
        rn = audit(nrp); mn = cmap(rn)
        check("research_only fails R1_RIGHTS", mn["R1_RIGHTS"]["status"] == "failed", mn["R1_RIGHTS"]["evidence"])

        # --- zip: build via pack.py, then audit --mode zip
        _, pk = run_py(PACK, "pack", "--path", good, "--out", os.path.join(tmp, "good.zip"))
        check("pack ok + root index + relative", pk.get("ok") is True and pk.get("root_index") is True and pk.get("all_paths_relative") is True, pk)
        zpath = pk.get("output")
        rz = audit(zpath, mode="zip"); mz = cmap(rz)
        check("zip: Z1_INDEX passed", mz["Z1_INDEX"]["status"] == "passed", mz["Z1_INDEX"])
        check("zip: Z2_COUNT passed", mz["Z2_COUNT"]["status"] == "passed")
        check("zip: Z3_INDEX_SIZE passed", mz["Z3_INDEX_SIZE"]["status"] == "passed")
        check("zip: Z4_RELPATH passed", mz["Z4_RELPATH"]["status"] == "passed", mz["Z4_RELPATH"])
        check("zip: single-only rules not_applicable", mz["S1_EXT"]["status"] == "not_applicable" and mz["S4_DATAURI"]["status"] == "not_applicable")
        check("zip: asset extracted", pk.get("assets_extracted", 0) >= 1)

        # --- zip missing index -> pack still writes index, so test missing by bad prebuilt zip
        import zipfile
        noidx = os.path.join(tmp, "noidx.zip")
        with zipfile.ZipFile(noidx, "w") as zf:
            zf.writestr("assets/a.txt", "x")
        rni = run_py(AUDIT, "audit", "--path", noidx, "--mode", "zip")[1]
        check("zip missing index -> fail", rni.get("error") == "index_html_missing" or cmap(rni).get("Z1_INDEX", {}).get("status") == "failed", rni)

        # --- transform: only equivalence-safe rewrites (location.href / _blank).
        # mraid.open is NOT auto-rewritten (semantics differ), so use a sample
        # without it here; its detection is asserted separately above.
        fixable = GOOD.replace("window.open('https://apps.apple.com/app/id123', '_self');",
                               "location.href='https://apps.apple.com/app/id123';")
        fxp = write(tmp, "fixable.html", fixable)
        _, tr = run_py(TRANSFORM, "transform", "--path", fxp, "--out", os.path.join(tmp, "fixed.html"))
        check("transform changed", tr.get("changed") is True and len(tr.get("changes", [])) >= 1, tr)
        check("transform needs_replay", tr.get("needs_replay") is True)
        check("transform never rewrites rights", tr.get("rights_rewritten") is False)
        fixed = tr.get("output_path")
        if fixed:
            rf2 = audit(fixed); mf2 = cmap(rf2)
            check("transform output CTA now passed", mf2["M1_CTA"]["status"] == "passed", mf2["M1_CTA"]["evidence"])

        # --- report: three states, stale replay rejected, never self-declare submit_ready
        apath = os.path.join(tmp, "audit.json")
        open(apath, "w", encoding="utf-8").write(json.dumps(r, ensure_ascii=False))
        _, rep = run_py(REPORT, "report", "--audit", apath)
        check("report blocked from needs_human", rep.get("submit_ready") is False and "R1_RIGHTS" in rep.get("needs_human", []), rep)
        stale = os.path.join(tmp, "stale_replay.json")
        open(stale, "w", encoding="utf-8").write(json.dumps({"ok": True, "artifact_sha256": "0" * 64}))
        _, rep2 = run_py(REPORT, "report", "--audit", apath, "--replay", stale)
        check("report rejects stale replay hash", rep2.get("replay", {}).get("state") == "stale_hash", rep2.get("replay"))
        check("report user_accepted NOT VERIFIED", rep2.get("user_accepted") == "NOT VERIFIED")
        nohash = os.path.join(tmp, "nohash_replay.json")
        open(nohash, "w", encoding="utf-8").write(json.dumps({"ok": True}))
        _, rep3 = run_py(REPORT, "report", "--audit", apath, "--replay", nohash)
        check("report: replay without hash never binds", rep3.get("replay", {}).get("state") == "unbound_no_hash", rep3.get("replay"))
        check("report: replay hint names the artifact", r.get("artifact_path", "?") in rep3.get("replay", {}).get("command", ""))
        vp = write(tmp, "replay_current.json", json.dumps({
            "ok": True, "artifact_sha256": r["artifact_sha256"], "platform": "meta"}))
        _, wrong_platform = run_py(REPORT, "report", "--audit", apath, "--replay", vp)
        check("report: replay for wrong platform does not bind",
              wrong_platform["replay"]["state"] == "platform_mismatch")
        incomplete = write(tmp, "replay_incomplete.json", json.dumps({
            "ok": True, "artifact_sha256": r["artifact_sha256"], "platform": r["profile"]}))
        _, incomplete_rep = run_py(REPORT, "report", "--audit", apath, "--replay", incomplete)
        check("report: matching hash without check evidence does not bind",
              incomplete_rep["replay"]["state"] == "coverage_incomplete")

        _, wrong_form = run_py(AUDIT, "audit", "--path", good, "--platform", "google_ads")
        check("google audit rejects standalone HTML", "P2_PACKAGE" in wrong_form["failed"])
        relative = write(tmp, "relative.html", "<script src=js/game.js></script>"
                         "<style>body{background:url(//cdn.example.org/bg.png)}</style>")
        check("single rejects relative script and unquoted CSS URLs",
              len(cmap(audit(relative))["S3_INLINE"]["evidence"]["external_refs"]) == 2)
        resources = os.path.join(tmp, "resources.zip")
        with zipfile.ZipFile(resources, "w") as zf:
            zf.writestr("index.html", '<img src="data:image/png;base64,QQ=="><link href=ui/style.css>')
            zf.writestr("ui/style.css", "body{background:url(../image/missing.png)}")
        zip_refs = cmap(audit(resources, mode="zip"))["Z4_RELPATH"]["evidence"]
        check("zip allows inline data and checks nested CSS dependencies",
              zip_refs == {"non_relative_refs": [], "missing_assets": ["image/missing.png"]}, zip_refs)
        restricted_text = "<!-- playable-delivery:internal_research_only -->\n" + GOOD
        restricted_src = write(tmp, "restricted.html", restricted_text)
        restricted_zip = os.path.join(tmp, "restricted.zip")
        _, pkt = run_py(PACK, "pack", "--path", restricted_src, "--out", restricted_zip)
        with zipfile.ZipFile(restricted_zip) as zf:
            check("restricted ZIP-only flow keeps HTML bytes unchanged and adds no ZIP member",
                  zf.namelist() == ["index.html"] and zf.read("index.html") == restricted_text.encode()
                  and pkt.get("usage_restriction") == "internal_research_only", pkt)
        check("restricted ZIP cannot pass standalone audit",
              "R2_USAGE" in audit(restricted_zip, mode="zip")["failed"])

        nav = write(tmp, "mixed_navigation.html", '<script>button.onclick=()=>{'
                    'window.open("https://example.org/help","_blank");'
                    'window.open("https://apps.apple.com/app/id123","_blank");}</script>')
        mixed = os.path.join(tmp, "mixed_out")
        run_py(ADAPT, "adapt", "--path", nav, "--out", mixed, "--platforms", "meta")
        with open(os.path.join(mixed, "meta.html"), encoding="utf-8") as f:
            content = f.read()
        check("adapt leaves non-store navigation in the same click handler unchanged",
              'window.open("https://example.org/help","_blank")' in content and ".onCTAClick()" in content)
        asi = write(tmp, "asi.html", '<script>location.href="https://apps.apple.com/app/id123"\n'
                    'analytics.track("event");\n</script>')
        asi_out = os.path.join(tmp, "asi_fixed.html")
        run_py(TRANSFORM, "transform", "--path", asi, "--out", asi_out)
        with open(asi_out, encoding="utf-8") as f:
            content = f.read()
        check("transform does not consume following statements after a semicolon-less CTA",
              """window.open("https://apps.apple.com/app/id123", '_self');\nanalytics.track("event");""" in content)

        # --- rules catalogue
        _, rules = run_py(AUDIT, "rules")
        check("rules: 12 rules", len(rules.get("rules", [])) == 12, len(rules.get("rules", [])))
        check("rules: thresholds binary", rules["thresholds"]["five_mb"] == 5242880 and rules["thresholds"]["two_mb"] == 2097152)

        # --- toolkit: --list, budget fields, unknown command
        rc_t, tk = run_py(TOOLKIT, "--list")
        check("toolkit: 10 commands", len(tk.get("commands", {})) == 10, tk.get("commands"))
        check("toolkit: budgets published", tk.get("budget_ms") == 2700000 and tk.get("max_identical_calls") == 2)
        _, unk = run_py(TOOLKIT, "no_such_cmd")
        check("toolkit: unknown command is failure", unk.get("ok") is False and unk.get("error") == "unknown_command")

        # --- toolkit exit-code semantics (host treats nonzero as script failure)
        tk_env = {"ADCREATIVEBUDDY_SKILL_WORK_DIR": os.path.join(tmp, "work")}
        rc_v, v = run_py(TOOLKIT, "audit", "--path", good, env=tk_env, cwd=tmp)
        check("toolkit: needs_human verdict exits 0", rc_v == 0 and v.get("ok") is False and not v.get("error"), (rc_v, v.get("error")))
        rc_e, e = run_py(TOOLKIT, "audit", "--path", os.path.join(tmp, "missing.html"), env=tk_env, cwd=tmp)
        check("toolkit: tool error exits nonzero", rc_e != 0 and e.get("error") == "artifact_not_found", (rc_e, e.get("error")))
        rcs = [run_py(TOOLKIT, "platforms", env=tk_env, cwd=tmp)[0] for _ in range(3)]
        check("toolkit: read-only platforms not duplicate-blocked", rcs == [0, 0, 0], rcs)
        check("toolkit: every timeout under host default 120s",
              all(t < 120 for t in tk.get("commands", {}).values()), tk.get("commands"))

        behavior_regressions(tmp)
        adapt_regressions(tmp)
        fit_regressions(tmp)
        generic_cta_regressions(tmp)

        # --- real artifacts baseline: must be blocked (size + CTA + rights)
        for label, path in (("real1", REAL_1), ("real2", REAL_2)):
            if os.path.isfile(path):
                rr = audit(path)
                mm = cmap(rr)
                check(label + ": over size fails", mm.get("S2_SIZE", {}).get("status") == "failed", mm.get("S2_SIZE", {}).get("evidence"))
                check(label + ": CTA status is machine-valid", mm.get("M1_CTA", {}).get("status") in ("passed", "failed", "needs_human"), mm.get("M1_CTA", {}).get("status"))
                check(label + ": not submit_ready", rr.get("submit_ready") is False)
            else:
                skip(label, "historical sample not present: %s" % path)

    passed = sum(1 for c in CHECKS if c["ok"])
    failed = [c for c in CHECKS if not c["ok"]]
    report = {"ok": not failed, "checks_run": len(CHECKS), "passed": passed,
              "skipped": SKIPS, "failures": failed}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if failed:
        print("SELFTEST FAIL (%d/%d)" % (len(failed), len(CHECKS)))
        return 1
    print("SELFTEST PASS (%d checks, %d skipped)" % (len(CHECKS), len(SKIPS)))
    return 0


PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jZ1kAAAAASUVORK5CYII="
CREATIVE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width"></head>
<body><!-- deployable: true --><img src="data:image/png;base64,%s">
<div style="background:url(data:image/png;base64,%s)"></div><canvas id="c"></canvas>
<script>
function install(){ return 1; }
function boot(){ install(); if(window.mraid&&window.mraid.open){ window.mraid.open(""); } }
var STORE='https://play.google.com/store/apps/details?id=x.y';
document.getElementById('c').addEventListener('click',function(){ window.open(STORE,'_self'); });
function cb(){ if(window.FbPlayableAd){FbPlayableAd.onCTAClick();} }
</script></body></html>""" % (PNG, PNG)


def inline_js(text):
    return "\n;\n".join(re.findall(r"<script>([\s\S]*?)</script>", text))


def artifact_text(path):
    if path.endswith(".zip"):
        with zipfile.ZipFile(path) as zf:
            return zf.read("index.html").decode("utf-8"), set(zf.namelist())
    return open(path, encoding="utf-8").read(), None


def behavior_regressions(tmp):
    """Dead-code CTA anchors, packed-asset fit advice, zip file vs uncompressed size."""
    import base64
    import fit

    dead = """<!doctype html><html><head>
<meta name="viewport" content="width=device-width"></head><body><script>
console.log(function(){
  window.open('https://apps.apple.com/app/id123', '_self');
}.toString());
</script></body></html>"""
    dead_path = write(tmp, "dead_cta.html", dead)
    _, dead_cta = run_py(AUDIT, "cta", "--path", dead_path)
    check("dead console.log CTA is not a generic pass",
          dead_cta.get("check", {}).get("status") == "needs_human"
          and dead_cta["check"]["evidence"].get("dead_code_hits_ignored", 0) >= 1
          and not dead_cta["check"]["evidence"].get("compliant_calls"),
          dead_cta.get("check"))

    rc, dead_ad = run_py(ADAPT, "adapt", "--path", dead_path, "--out", os.path.join(tmp, "dead_out"),
                         "--platforms", "applovin", "--fit", "off")
    row = (dead_ad.get("results") or [{}])[0]
    body = open(os.path.join(dead_ad["out_dir"], row["file"]), encoding="utf-8").read() if dead_ad.get("out_dir") else ""
    check("adapt skips CTA inside console.log(function().toString())",
          rc == 0 and "no_cta_detected" in row.get("reasons", [])
          and "window.open('https://apps.apple.com/app/id123', '_self')" in body
          and "mraid.open(\"https://apps.apple.com/app/id123\")" not in body
          and "mraid.open('https://apps.apple.com/app/id123')" not in body,
          {"reasons": row.get("reasons"), "notes": row.get("notes")})

    both = dead.replace(
        "</script>",
        "document.body.onclick=function(){ window.open(STORE,'_self'); };\n</script>")
    both = both.replace("<script>", "<script>var STORE='https://play.google.com/store/apps/details?id=x';\n", 1)
    both_path = write(tmp, "dead_and_live.html", both)
    _, both_ad = run_py(ADAPT, "adapt", "--path", both_path, "--out", os.path.join(tmp, "both_out"),
                        "--platforms", "applovin", "--fit", "off")
    brow = (both_ad.get("results") or [{}])[0]
    bbody = open(os.path.join(both_ad["out_dir"], brow["file"]), encoding="utf-8").read()
    check("adapt rewrites the live CTA and leaves the dead one",
          "no_cta_detected" not in brow.get("reasons", [])
          and "mraid.open(STORE)" in bbody
          and "window.open('https://apps.apple.com/app/id123', '_self')" in bbody,
          brow.get("reasons"))

    ev = """<!doctype html><html><body><script>
eval(function(){ window.open('https://apps.apple.com/app/id123','_self'); }.toString());
</script></body></html>"""
    ev_path = write(tmp, "eval_cta.html", ev)
    _, ev_ad = run_py(ADAPT, "adapt", "--path", ev_path, "--out", os.path.join(tmp, "eval_out"),
                      "--platforms", "applovin", "--fit", "off")
    erow = (ev_ad.get("results") or [{}])[0]
    ebody = open(os.path.join(ev_ad["out_dir"], erow["file"]), encoding="utf-8").read()
    check("eval(function().toString()) stays a live CTA anchor",
          "no_cta_detected" not in erow.get("reasons", [])
          and "mraid.open('https://apps.apple.com/app/id123')" in ebody,
          erow.get("reasons"))

    packed_blob = base64.b64encode(b"\x00" * 2000).decode()
    hidden = """<!doctype html><html><body><script>
function BrotliDecode(x){ return x; }
console.log(function(){ mraid.open('https://apps.apple.com/app/id123'); }.toString());
var packed='%s';
</script></body></html>""" % packed_blob
    hidden_path = write(tmp, "hidden_cta.html", hidden)
    _, hid = run_py(AUDIT, "cta", "--path", hidden_path, "--platform", "applovin")
    check("encoded CTA with no live call is needs_human",
          hid.get("check", {}).get("status") == "needs_human"
          and hid["check"]["evidence"].get("reason") == "cta_not_in_cleartext",
          hid.get("check"))
    plain = hidden.replace("function BrotliDecode(x){ return x; }\n", "").replace("var packed='%s';\n" % packed_blob, "")
    plain_path = write(tmp, "dead_mraid.html", plain)
    _, plain_v = run_py(AUDIT, "cta", "--path", plain_path, "--platform", "applovin")
    check("dead mraid.open without a packed payload still fails",
          plain_v.get("check", {}).get("status") == "failed"
          and plain_v["check"]["evidence"].get("dead_code_hits_ignored", 0) >= 1,
          plain_v.get("check"))
    live_hidden = hidden.replace(
        "var packed=",
        "document.body.onclick=function(){ mraid.open('https://apps.apple.com/app/id2'); };\nvar packed=")
    live_path = write(tmp, "live_and_packed.html", live_hidden)
    _, live_v = run_py(AUDIT, "cta", "--path", live_path, "--platform", "applovin")
    check("a live mraid.open still passes beside a dead copy and a packed blob",
          live_v.get("check", {}).get("status") == "passed"
          and live_v["check"]["evidence"].get("dead_code_hits_ignored", 0) >= 1,
          live_v.get("check"))

    over = "<html><script>function BrotliDecode(){}</script><script>var p='%s';</script></html>" % packed_blob
    _text, fit_rep = fit.fit_text(over, 100, "single", False, budget_s=5)
    check("fit names packed assets instead of a bare no_compressible_images",
          fit_rep.get("reason") == "packed_assets_not_data_uri"
          and fit_rep.get("advice")
          and any(k.get("encoding") == "brotli" for k in (fit_rep.get("packed_assets") or {}).get("kinds", [])),
          {k: fit_rep.get(k) for k in ("reason", "advice", "packed_assets")})

    index = "<!doctype html><html><body><script>window.open('https://apps.apple.com/app/id1','_self');</script></body></html>"
    soft = os.path.join(tmp, "soft.zip")
    with zipfile.ZipFile(soft, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("index.html", index)
        zf.writestr("assets/pad.txt", "A" * (5 * 1024 * 1024 + 200000))
    soft_size = os.path.getsize(soft)
    gen = run_py(AUDIT, "audit", "--path", soft, "--mode", "zip")[1]
    meta = run_py(AUDIT, "audit", "--path", soft, "--mode", "zip", "--platform", "meta")[1]
    gm, mm = cmap(gen), cmap(meta)
    check("generic zip: file under cap and uncompressed over is needs_human",
          soft_size <= 5 * 1024 * 1024
          and gm["S2_SIZE"]["status"] == "needs_human"
          and gm["S2_SIZE"]["evidence"]["uncompressed_bytes"] > 5 * 1024 * 1024
          and gm["S2_SIZE"]["evidence"]["zip_file_bytes"] == soft_size
          and gm["Z2_COUNT"]["status"] == "passed"
          and gm["Z3_INDEX_SIZE"]["status"] == "passed",
          gm["S2_SIZE"])
    check("meta zip: uploaded file under 5MB passes S2",
          mm["S2_SIZE"]["status"] == "passed"
          and mm["S2_SIZE"]["evidence"]["size_measure"] == "zip_file"
          and mm["S2_SIZE"]["evidence"]["uncompressed_bytes"] > 5 * 1024 * 1024,
          mm["S2_SIZE"])

    hard = os.path.join(tmp, "hard.zip")
    with zipfile.ZipFile(hard, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("index.html", index)
        zf.writestr("assets/pad.bin", os.urandom(5 * 1024 * 1024 + 100))
    hard_meta = run_py(AUDIT, "audit", "--path", hard, "--mode", "zip", "--platform", "meta")[1]
    hard_gen = run_py(AUDIT, "audit", "--path", hard, "--mode", "zip")[1]
    check("zip file over 5MB still fails for meta and generic",
          cmap(hard_meta)["S2_SIZE"]["status"] == "failed"
          and cmap(hard_gen)["S2_SIZE"]["status"] == "failed",
          (cmap(hard_meta)["S2_SIZE"]["evidence"], cmap(hard_gen)["S2_SIZE"]["evidence"]))


def adapt_regressions(tmp):
    src = write(tmp, "creative.html", CREATIVE)
    out = os.path.join(tmp, "adapt")
    rc, res = run_py(ADAPT, "adapt", "--path", src, "--out", out, "--platforms", "all",
                     "--store-url", "https://apps.apple.com/app/id999")
    check("adapt: exit 0 and ok", rc == 0 and res.get("ok") is True, res.get("error"))
    check("adapt: --store-url honored", res.get("store_url_source") == "cli", res.get("store_url_source"))
    check("adapt: compact stdout under 16KB", len(json.dumps(res)) < 16000, len(json.dumps(res)))
    manifest = json.load(open(res["manifest_path"], encoding="utf-8"))
    results = manifest["results"]
    check("adapt: all 19 auto-export targets", len(results) == 19, len(results))
    check("adapt: never submit_ready", all(r["submit_ready"] is False for r in results))

    syntax_bad, missing_assets, def_rewritten, no_cta = [], [], [], []
    for r in results:
        text, names = artifact_text(r["output"])
        if names is not None:
            refs = set(re.findall(r"assets/\d+\.\w+", text))
            if refs - names:
                missing_assets.append((r["platform"], sorted(refs - names)))
        if "function install()" not in text:
            def_rewritten.append(r["platform"])
        if "cta_api_unverified" not in r["needs_human_reasons"] and not r["cta_rendered"]:
            no_cta.append(r["platform"])
        if NODE:
            js = os.path.join(tmp, "check_%s.js" % r["platform"])
            open(js, "w", encoding="utf-8").write(inline_js(text))
            cp = subprocess.run([NODE, "--check", js], capture_output=True, text=True, timeout=30)
            if cp.returncode:
                syntax_bad.append((r["platform"], cp.stderr.strip().splitlines()[-1:]))
    check("adapt: zip assets all present", not missing_assets, missing_assets)
    check("adapt: game's own install() definition untouched", not def_rewritten, def_rewritten)
    probe_hit = [r["platform"] for r in results
                 if 'window.mraid.open("")' not in artifact_text(r["output"])[0]
                 or "{ install();" not in artifact_text(r["output"])[0]]
    check("adapt: mraid.open(\"\") probe and game's own install() call untouched", not probe_hit, probe_hit)
    check("adapt: every known CTA mode rendered", not no_cta, no_cta)
    if NODE:
        check("adapt: inline JS parses on all targets (node --check)", not syntax_bad, syntax_bad)
    else:
        skip("adapt: node --check", "node not found (set ADCREATIVEBUDDY_NODE_BIN)")

    by = {r["platform"]: r for r in results}
    applovin = open(by["applovin"]["output"], encoding="utf-8").read()
    check("adapt: mraid.open keeps a quoted URL", 'mraid.open("https://apps.apple.com/app/id999")' in applovin,
          re.findall(r"mraid\.open\([^)]*\)", applovin)[:2])
    gtext, _ = artifact_text(by["google_ads"]["output"])
    catalog = json.load(open(os.path.join(ROOT, "references", "platforms.json"), encoding="utf-8"))["cta_api_catalog"]
    for api, url_key in (("ExitApi.exit", "exitapi.js"), ("window.openAppStore", "playable-sdk.js")):
        url = catalog.get(api, {}).get("script_url", "")
        check("matrix script_url matches injected (%s)" % url_key,
              url.endswith(url_key) and url in (gtext if api == "ExitApi.exit" else artifact_text(by["tiktok"]["output"])[0]), url)
    check("adapt: google exitapi.js official URL",
          "tpc.googlesyndication.com/pagead/gadgets/html5/api/exitapi.js" in gtext)
    ttext, _ = artifact_text(by["tiktok"]["output"])
    sdk_i, dev_i, body_i = ttext.find("playable-sdk.js"), ttext.find("function install()"), ttext.find("<body")
    check("adapt: pangle sdk inside body before first dev script", 0 <= body_i < sdk_i < dev_i, (body_i, sdk_i, dev_i))
    check("adapt: unverified CTA (bigo) is flagged, not guessed",
          "cta_api_unverified" in by["bigo"]["needs_human_reasons"] and not by["bigo"]["cta_rendered"])
    check("adapt: mintegral install() collision flagged",
          "install_name_collision" in by["mintegral"]["needs_human_reasons"], by["mintegral"]["needs_human_reasons"])
    check("adapt: yandex rebuild flagged unimplemented",
          "unimplemented:standalone_rebuild" in by["yandex"]["needs_human_reasons"], by["yandex"]["needs_human_reasons"])
    check("adapt: yandex 500KB index cap enforced", by["yandex"]["index_size_cap_bytes"] == 512000, by["yandex"]["index_size_cap_bytes"])
    check("adapt: null size cap falls back to 5MB and is flagged",
          by["kwai"]["size_cap_bytes"] == 5242880 and "size_cap_unconfirmed" in by["kwai"]["needs_human_reasons"],
          (by["kwai"]["size_cap_bytes"], by["kwai"]["needs_human_reasons"]))
    check("adapt: snapchat orientation locked portrait", (by["snapchat"]["config_json"] or {}).get("playable_orientation") == 1,
          by["snapchat"]["config_json"])
    check("adapt: bid_response emits snippet without html shell",
          all(by[p]["output"].endswith(".snippet.html") and "<html" not in open(by[p]["output"]).read().lower()
              for p in by if by[p]["delivery_mode"] == "bid_response"))

    # idempotency: adapting an adapted build again gives the same bytes
    out2 = os.path.join(tmp, "adapt2")
    run_py(ADAPT, "adapt", "--path", by["applovin"]["output"], "--out", out2, "--platforms", "applovin",
           "--store-url", "https://apps.apple.com/app/id999")
    check("adapt: re-adapt is idempotent",
          open(os.path.join(out2, "applovin.html"), "rb").read() == open(by["applovin"]["output"], "rb").read())

    # selection: dedupe + case-insensitive + delivery filter + bad input
    _, sel = run_py(ADAPT, "adapt", "--path", src, "--out", os.path.join(tmp, "sel"), "--platforms", "META,meta, Google_Ads")
    check("adapt: platform list deduped/case-insensitive",
          [x["platform"] for x in sel.get("results", [])] == ["meta", "google_ads"], sel.get("results"))
    _, bid = run_py(ADAPT, "adapt", "--path", src, "--out", os.path.join(tmp, "bid"), "--delivery", "bid_response")
    check("adapt: delivery filter bid_response -> 4", bid.get("platform_count") == 4, bid.get("platform_count"))
    _, unk = run_py(ADAPT, "adapt", "--path", src, "--platforms", "nope")
    check("adapt: unknown platform rejected", unk.get("error") == "unknown_platform")

    # platform audit profile agrees with adapt
    verdicts = {}
    for p in ("google_ads", "applovin", "tiktok", "moloco", "bigo"):
        rr = run_py(AUDIT, "audit", "--path", by[p]["output"], "--platform", p)[1]
        verdicts[p] = (rr.get("failed"), rr.get("needs_human"))
    check("audit --platform: A-level adapt outputs have no blockers",
          all(verdicts[p] == ([], []) for p in ("google_ads", "applovin", "tiktok")), verdicts)
    check("audit --platform: C-level never passes (P1_PLATFORM)",
          "P1_PLATFORM" in (verdicts["moloco"][1] or []) and "P1_PLATFORM" in (verdicts["bigo"][1] or []), verdicts)
    gen = run_py(AUDIT, "audit", "--path", by["google_ads"]["output"])[1]
    check("audit generic profile still strict on exitapi.js", "Z4_RELPATH" in (gen.get("failed") or []), gen.get("failed"))


def fit_regressions(tmp):
    """adapt must PRODUCE platform-compliant artifacts, not only detect overshoot."""
    try:
        from PIL import Image
        from io import BytesIO
        import base64
    except Exception:
        skip("fit: size fitting regressions", "Pillow not installed")
        return

    def img_uri(n, fmt="PNG"):
        buf = BytesIO()
        Image.frombytes("RGB", (n, n), os.urandom(n * n * 3)).save(buf, format=fmt)
        return "data:image/%s;base64,%s" % (fmt.lower(), base64.b64encode(buf.getvalue()).decode())

    def page(uris, audio_bytes=0):
        aud = "data:audio/mpeg;base64," + base64.b64encode(os.urandom(audio_bytes)).decode() if audio_bytes else ""
        return ('<!doctype html><html><head><meta charset="utf-8"></head><body><script>var A=[%s];var AU="%s";'
                'document.body.onclick=function(){window.open("https://play.google.com/store/apps/details?id=x","_blank")};'
                '</script></body></html>') % (",".join('"%s"' % u for u in uris), aud)

    def go(name, html, platforms, *extra):
        path = write(tmp, name + ".html", html)
        out = os.path.join(tmp, name + "_out")
        rc, res = run_py(ADAPT, "adapt", "--path", path, "--out", out, "--platforms", platforms, *extra, timeout=100)
        by = {r["platform"]: r for r in res.get("results", [])}
        man = os.path.join(out, "adapt_manifest.json")
        full = {r["platform"]: r for r in json.load(open(man))["results"]} if os.path.isfile(man) else {}
        return out, by, full

    big = page([img_uri(800), img_uri(700)])
    out, by, full = go("fit_meta", big, "meta,google_ads,yandex")
    m = by.get("meta", {})
    check("fit: Meta single HTML shrunk under 2MB cap", m.get("within_cap") is True and m.get("bytes", 9e9) <= 2097152, m)
    check("fit: Meta fit disclosed as lossy, no resize", (m.get("fit") or {}).get("lossy") is True
          and (m.get("fit") or {}).get("scaled") is False, m.get("fit"))
    check("fit: Meta artifact passes its own platform audit", full.get("meta", {}).get("audit", {}).get("failed") == [],
          full.get("meta", {}).get("audit"))
    check("fit: Meta status not blocked by size", "size_or_count_over_cap" not in m.get("reasons", []), m.get("reasons"))
    y = by.get("yandex", {})
    check("fit: Yandex zip shrunk under 3MB", y.get("within_cap") is True and y.get("bytes", 9e9) <= 3145728, y)
    check("fit: Yandex audit clean of size failures", "S2_SIZE" not in y.get("audit_failed", []), y)
    g = by.get("google_ads", {})
    check("fit: untouched when already under cap", g.get("fit") is None and g.get("within_cap") is True, g.get("fit"))
    srcsha = json.load(open(os.path.join(out, "adapt_manifest.json")))["source_sha256"]
    check("fit: source file is never modified", srcsha == __import__("hashlib").sha256(
        open(os.path.join(tmp, "fit_meta.html"), "rb").read()).hexdigest())

    _, off, _ = go("fit_off", big, "yandex", "--fit", "off")
    check("fit: --fit off keeps old detect-only behavior",
          off["yandex"]["within_cap"] is False and "size_or_count_over_cap" in off["yandex"]["reasons"]
          and "audit_failed:S2_SIZE" in off["yandex"]["reasons"], off.get("yandex"))
    _, bad, _ = go("fit_bad", big, "meta", "--fit", "bogus")
    check("fit: invalid --fit rejected", bad == {} , bad)

    # audio cannot be re-encoded: single over 2MB -> Meta falls back to its 5MB zip form
    out2, by2, full2 = go("fit_audio", page([img_uri(120, "JPEG")], 1800000), "meta")
    m2 = by2.get("meta", {})
    check("fit: audio-heavy Meta falls back to zip", m2.get("package") == "zip" and m2.get("within_cap") is True, m2)
    check("fit: zip fallback flagged for human (layout unconfirmed)",
          m2.get("status") == "needs_human" and "package_layout_unconfirmed" in m2.get("reasons", []), m2.get("reasons"))
    check("fit: zip fallback explained in notes", any("fell back" in n for n in m2.get("notes", [])), m2.get("notes"))
    leftovers = [f for f in os.listdir(out2) if f.endswith(".html")]
    check("fit: no stray single html beside the zip", not leftovers, leftovers)

    # nothing can save it: honest failure with byte breakdown, never exported
    _, by3, full3 = go("fit_hopeless", page([img_uri(120, "JPEG")], 4300000), "yandex")
    y3 = by3.get("yandex", {})
    check("fit: unfittable audio -> not within cap, not exported",
          y3.get("within_cap") is False and y3.get("status") == "needs_human", y3)
    bd = (full3.get("yandex", {}).get("fit") or {}).get("breakdown") or {}
    check("fit: failure reports audio byte share", bd.get("audio_bytes", 0) > 3000000, bd)

    # transform --compress honors --platform / --target-bytes
    t_out = os.path.join(tmp, "t_meta.html")
    _, tr = run_py(TRANSFORM, "transform", "--path", os.path.join(tmp, "fit_meta.html"), "--out", t_out,
                   "--compress", "1", "--platform", "meta", timeout=100)
    check("transform --compress --platform meta reaches 2MB",
          tr.get("compression", {}).get("within_target") is True and tr["size"]["output_bytes"] <= 2097152
          and tr["compression"].get("target_source") == "platform:meta", tr.get("compression"))
    _, tr2 = run_py(TRANSFORM, "transform", "--path", os.path.join(tmp, "fit_meta.html"),
                    "--out", os.path.join(tmp, "t_bad.html"), "--compress", "1", "--platform", "nope")
    check("transform --compress unknown platform rejected", tr2.get("error") == "invalid_compress_target", tr2)


def generic_cta_regressions(tmp):
    """通用 12 条 CTA 规则：stub 不算真实 CTA，混合 _blank 不得通过。"""
    cta_cases = (
        ("stub_only", "window.mraid = window.mraid || {open:function(u){window.open(u,'_self')}};\n"
         "document.body.onclick=function(){mraid.open('https://apps.apple.com/app/id123')};",
         "needs_human"),
        ("mixed_targets", "window.open('https://apps.apple.com/app/id123','_self');\n"
         "window.open('https://apps.apple.com/app/id123','_blank');", "failed"),
        ("comma_in_url", "window.open('https://play.google.com/store/apps/details?id=x&ref=a,b','_self');",
         "passed"),
    )
    for name, code, expected in cta_cases:
        path = write(tmp, "generic_cta_%s.html" % name,
                     "<!doctype html><html><body><script>" + code + "</script></body></html>")
        _, verdict = run_py(AUDIT, "cta", "--path", path)
        check("generic CTA %s gives %s" % (name, expected),
              verdict.get("check", {}).get("status") == expected, verdict)


if __name__ == "__main__":
    raise SystemExit(main())
