#!/usr/bin/env python3
"""Difficulty / feel / dynamics / feedback-parameter dimension.

Checks declared parameter intervals, trigger points and negative controls.
It does not decide what "fun" is; the main agent chooses values.
"""
from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from core import (atomic_write_json, emit, fail, load_json, need, parse_args,
                  read_text, resolve, sha256_file)

USAGE = {"check": "check --plan PLAN.json --out HTML [--save FILE]",
         "profile": "profile --spec SPEC.json [--save FILE]"}


def _spec(opts, plan=None):
    p = need(opts, "spec")
    if not p and plan:
        p = plan.get("spec_path")
    if not p or not os.path.isfile(p):
        return None, None
    p = os.path.abspath(p)
    return load_json(p), os.path.dirname(p)


def _dim(spec):
    for d in spec.get("dimensions", []):
        if any(k in str(d.get("id", "")).lower()
               for k in ("parameter", "difficulty", "feel", "dynamics", "feedback", "难度", "手感")):
            return d
    return None


def _number(fragment):
    # Prefer the value after `:` or `=`, so identifiers like LEVEL2 do not
    # get mistaken for the parameter value.
    m = re.search(r"[:=]\s*(-?\d+(?:\.\d+)?)", fragment)
    if m:
        return float(m.group(1))
    m = re.search(r"-?\d+(?:\.\d+)?", fragment)
    return float(m.group(0)) if m else None


def check_params(spec, out_text):
    dim = _dim(spec) or {}
    rows = []
    for p in dim.get("params", []):
        frag = str(p.get("fragment", ""))
        present = bool(frag) and frag in out_text
        if p.get("value") is not None:
            try:
                val = float(p["value"])
            except (TypeError, ValueError):
                val = None
        else:
            val = _number(frag)
        lo, hi = p.get("min"), p.get("max")
        in_range = val is not None and (lo is None or val >= lo) and (hi is None or val <= hi)
        ok = present and in_range
        rows.append({"id": p.get("id"), "ok": ok, "fragment_present": present,
                     "value": val, "min": lo, "max": hi, "unit": p.get("unit"),
                     "note": p.get("note", "")})
    return rows, dim


def cmd_check(opts, pos):
    plan_path, out = need(opts, "plan"), need(opts, "out")
    if not plan_path or not out or not os.path.isfile(out):
        return fail("missing_args", usage=USAGE["check"])
    plan = load_json(os.path.abspath(plan_path))
    spec, _ = _spec(opts, plan)
    if spec is None:
        return fail("spec_not_found")
    rows, dim = check_params(spec, read_text(out))
    controls = dim.get("negative_controls") or []
    triggers = dim.get("trigger_points") or []
    res = {"ok": bool(rows) and all(r["ok"] for r in rows), "command": "parameters.check",
           "artifact_sha256": sha256_file(out),
           "params": rows, "negative_controls": controls,
           "negative_controls_state": "declared" if controls else "not_performed",
           "trigger_points": triggers,
           "cta_target_vs_timing": "target frozen; timing is a peripheral editable",
           "tuning_authority": "main_agent",
           "note": "interval checks do not prove the game feels right"}
    save = need(opts, "save")
    if save:
        atomic_write_json(resolve(save, os.getcwd()), res)
    return emit(res, 0 if res["ok"] else 2)


def cmd_profile(opts, pos):
    spec, _ = _spec(opts)
    if spec is None:
        return fail("spec_not_found", usage=USAGE["profile"])
    rows, dim = check_params(spec, "")
    res = {"ok": True, "command": "parameters.profile",
           "declared_params": [{"id": r["id"], "min": r["min"], "max": r["max"],
                                "unit": r["unit"]} for r in rows],
           "feedback_channels": dim.get("feedback_channels") or [],
           "note": "profile is a declaration surface for volume/delay/particle/shake values"}
    save = need(opts, "save")
    if save:
        atomic_write_json(resolve(save, os.getcwd()), res)
    return emit(res)


HANDLERS = {"check": cmd_check, "profile": cmd_profile}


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
