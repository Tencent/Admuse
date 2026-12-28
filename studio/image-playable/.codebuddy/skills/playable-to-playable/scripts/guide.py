#!/usr/bin/env python3
"""Tutorial / guidance-strategy dimension (previously under-estimated).

The main agent decides modality and timing. This module checks that the
declared strategy actually landed in the artifact and that the strategy
surface is fully described, without imposing a fixed recipe.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from core import (atomic_write_json, emit, fail, load_json, need, parse_args,
                  read_text, resolve, sha256_file)

USAGE = {"check": "check --spec SPEC.json --out HTML [--save FILE]",
         "profile": "profile --spec SPEC.json [--save FILE]"}
SURFACE = ("modality", "timing", "repeat_limit", "first_error_reinforcement",
           "skip_policy")


def _spec_opts(opts):
    p = need(opts, "spec")
    if not p or not os.path.isfile(p):
        return None, None
    p = os.path.abspath(p)
    return load_json(p), os.path.dirname(p)


def _dim(spec):
    for d in spec.get("dimensions", []):
        if any(k in str(d.get("id", "")).lower()
               for k in ("guide", "tutorial", "onboard", "引导", "提示")):
            return d
    return None


def cmd_check(opts, pos):
    spec, _ = _spec_opts(opts)
    out = need(opts, "out")
    if spec is None or not out or not os.path.isfile(out):
        return fail("missing_args", usage=USAGE["check"])
    dim = _dim(spec) or {}
    text = read_text(out)
    rows = []
    for c in dim.get("checks") or []:
        frag = c.get("fragment")
        present = (frag in text) if isinstance(frag, str) and frag else None
        rows.append({"id": c.get("id"), "present": present,
                     "verdict": c.get("verdict", "main_agent"),
                     "ok": present is True})
    surface = {k: ("declared" if k in dim else "not_declared") for k in SURFACE}
    res = {"ok": bool(rows) and all(r["ok"] for r in rows), "command": "guide.check",
           "artifact_sha256": sha256_file(out),
           "checks": rows, "strategy_surface": surface,
           "authority": "main_agent",
           "note": "guidance strategy is a dimension, not a fixed funnel; declarations may be omitted"}
    save = need(opts, "save")
    if save:
        atomic_write_json(resolve(save, os.getcwd()), res)
    return emit(res, 0 if res["ok"] else 2)


def cmd_profile(opts, pos):
    spec, _ = _spec_opts(opts)
    if spec is None:
        return fail("missing_args", usage=USAGE["profile"])
    dim = _dim(spec) or {}
    res = {"ok": True, "command": "guide.profile", "declared": dim,
           "common_approaches": [
               "modal_hint_before_first_input", "inline_ghost_hand",
               "first_error_reinforcement", "repeat_with_decay", "skippable_after_n_attempts"],
           "note": "common approaches only; the main agent may merge, split or skip them"}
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
