#!/usr/bin/env python3
"""Board / question-instance / random-seed dimension.

Reproducibility is layered: saved instances and parameters can rebuild an
identical artifact; a fresh call to a generative model is not promised to be
byte-identical. Solvability is a hook, never a silent assumption.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from core import (BUSINESS_FAILURE_FALLBACK, atomic_write_json, checked_plan, emit,
                  fail, load_json, need, parse_args, read_text, resolve, sha256_file,
                  guard_outputs, plan_inputs)

USAGE = {
    "validate": "validate --plan PLAN.json --out HTML [--save FILE]",
    "solvability": "solvability --spec SPEC.json [--solver CMD] [--save FILE]",
    "diversity": "diversity --spec SPEC.json [--save FILE]",
}


def _spec(opts, plan=None):
    p = need(opts, "spec")
    if not p and plan:
        p = plan.get("spec_path")
    if not p or not os.path.isfile(p):
        return None, None
    p = os.path.abspath(p)
    return load_json(p), os.path.dirname(p)


def _dim(spec, names=("instance", "instances", "题面", "seed", "board")):
    for d in spec.get("dimensions", []):
        if any(n in str(d.get("id", "")).lower() for n in names):
            return d
    return None


def _fingerprint(path, pattern):
    text = read_text(path)
    if pattern:
        m = re.search(pattern, text, re.M)
        if not m:
            return None
        return hashlib.sha256(m.group(0).encode("utf-8", "surrogateescape")).hexdigest()
    return hashlib.sha256(text[:4096].encode("utf-8", "surrogateescape")).hexdigest()


def cmd_validate(opts, pos):
    plan_path, out = need(opts, "plan"), need(opts, "out")
    if not plan_path or not out or not os.path.isfile(out):
        return fail("missing_args", usage=USAGE["validate"])
    plan_path = os.path.abspath(plan_path)
    plan = checked_plan(plan_path)
    spec, spec_dir = _spec(opts, plan)
    if not spec or (need(opts, "spec") and os.path.realpath(need(opts, "spec")) != os.path.realpath(plan["spec_path"])):
        return fail("spec_not_bound_to_plan")
    dim = _dim(spec)
    fp_pattern = (dim or {}).get("fingerprint_regex")
    fp = _fingerprint(out, fp_pattern)
    instance_changes = [c["id"] for c in plan["changes"] if c["dimension"] == (dim or {}).get("id")]
    rows = [{"id": c, "declared": True} for c in instance_changes]
    res = {"ok": fp is not None and sha256_file(out) == plan["expected_artifact_sha256"],
           "command": "instances.validate", "artifact_sha256": sha256_file(out),
           "opening_fingerprint": fp, "fingerprint_source": fp_pattern or "first_4096_bytes",
           "fingerprint_kind": "instance" if fp_pattern else "html_prefix_proxy",
           "instance_changes": rows,
           "seed_reproducibility": "declared_by_spec" if (dim or {}).get("seed") is not None else "not_declared",
           "note": "fingerprint is a proxy; solvability and semantics need their own evidence"}
    save = need(opts, "save")
    if save:
        target = resolve(save, os.getcwd())
        guard_outputs([target], plan_inputs(plan, plan_path) + [out])
        atomic_write_json(target, res)
    return emit(res, 0 if res["ok"] else 2)


def cmd_solvability(opts, pos):
    spec, spec_dir = _spec(opts)
    if spec is None:
        return fail("spec_not_found", usage=USAGE["solvability"])
    dim = _dim(spec) or {}
    cmd = need(opts, "solver") or dim.get("solver_command")
    if not cmd:
        res = {"ok": False, "command": "instances.solvability", "proof": False,
               "status": "not_performed",
               "error": "solver_not_declared", "timeout_s": None, "elapsed_ms": 0,
               "manual_fallback_required": True, "fallback": BUSINESS_FAILURE_FALLBACK,
               "note": "no solver declared; solvability is NOT assumed or auto-passed"}
    else:
        solver_timeout = 75
        started = time.monotonic()
        try:
            cp = subprocess.run(shlex.split(cmd), cwd=spec_dir, capture_output=True,
                                text=True, timeout=solver_timeout, shell=False)
            elapsed = int((time.monotonic() - started) * 1000)
            try:
                answer = json.loads(cp.stdout)
            except (ValueError, TypeError):
                answer = None
            declared = isinstance(answer, dict) and answer.get("solvable") is True
            res = {"ok": cp.returncode == 0, "command": "instances.solvability",
                   "proof": False, "status": "solver_executed" if cp.returncode == 0 else "failed",
                   "solver_claims_solvable": declared, "solution": answer.get("solution") if declared else None,
                   "independent_solution_validation": "not_performed",
                   "returncode": cp.returncode, "stdout_tail": cp.stdout[-800:],
                   "stderr_tail": cp.stderr[-400:], "timeout_s": solver_timeout,
                   "elapsed_ms": elapsed}
            if cp.returncode != 0:
                res.update({"error": "solver_failed", "manual_fallback_required": True,
                            "fallback": BUSINESS_FAILURE_FALLBACK})
        except (subprocess.TimeoutExpired, OSError, ValueError) as e:
            is_timeout = isinstance(e, subprocess.TimeoutExpired)
            res = {"ok": False, "command": "instances.solvability", "proof": False,
                   "status": "failed", "detail": str(e),
                   "error": "solver_timeout" if is_timeout else "solver_failed",
                   "timeout_s": solver_timeout if is_timeout else None,
                   "elapsed_ms": int((time.monotonic() - started) * 1000),
                   "manual_fallback_required": True,
                   "fallback": BUSINESS_FAILURE_FALLBACK}
    save = need(opts, "save")
    if save:
        atomic_write_json(resolve(save, os.getcwd()), res)
    return emit(res, 0 if res["ok"] else 2)


def cmd_diversity(opts, pos):
    spec, spec_dir = _spec(opts)
    if spec is None:
        return fail("spec_not_found", usage=USAGE["diversity"])
    dim = _dim(spec) or {}
    pattern = dim.get("fingerprint_regex")
    rows, seen = [], {}
    for o in spec.get("outputs", []):
        p = resolve(o.get("file"), spec_dir)
        if not p or not os.path.isfile(p):
            rows.append({"id": o.get("id"), "status": "missing_file", "file": p})
            continue
        fp = _fingerprint(p, pattern)
        rows.append({"id": o.get("id"), "file": p, "fingerprint": fp,
                     "dimension_values": o.get("dimension_values", {})})
        seen.setdefault(fp, []).append(o.get("id"))
    dup = {k: v for k, v in seen.items() if k and len(v) > 1}
    proxy_only = not bool(pattern)
    missing_files = any(r.get("status") == "missing_file" for r in rows)
    missing_fingerprints = [r.get("id") for r in rows if r.get("fingerprint") is None]
    res = {"ok": bool(rows) and not missing_files and not missing_fingerprints
           and (proxy_only or not dup), "missing_fingerprints": missing_fingerprints,
           "command": "instances.diversity", "outputs": rows,
           "duplicate_opening_fingerprints": dup, "proxy_only": proxy_only,
           "reproducibility": "saved_instances_rebuild_exactly; fresh_model_calls_not_byte_promised",
           "note": "without a fingerprint_regex the first-4KB proxy cannot veto the main agent; "
                   "duplicates are reported but not judged; see QA.md"}
    save = need(opts, "save")
    if save:
        atomic_write_json(resolve(save, os.getcwd()), res)
    return emit(res, 0 if res["ok"] else 2)


HANDLERS = {"validate": cmd_validate, "solvability": cmd_solvability,
            "diversity": cmd_diversity}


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
