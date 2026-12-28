#!/usr/bin/env python3
"""Flow / screen-state-machine / pacing dimension.

A state machine is recovered by BOTH code reading (collect) and behavioural
recording (browser.mjs), then declared as a LOCAL graph (graph) and replayed
along normal / failure / retry / end / CTA paths (paths). No full automatic
reverse engineering is promised.
"""
from __future__ import annotations

import os
import re
import sys
from collections import deque

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from core import (atomic_write_json, emit, fail, guard_outputs, load_json, need,
                  parse_args, read_text, resolve, sha256_file)

USAGE = {
    "collect": "collect --html FILE [--save FILE]",
    "graph": "graph --spec SPEC.json [--save FILE]",
    "paths": "paths --spec SPEC.json --out CURRENT.html --trajectory FILE [--save FILE]",
    "pacing": "pacing --spec SPEC.json [--save FILE]",
}


def _spec(opts):
    p = need(opts, "spec")
    if not p or not os.path.isfile(p):
        return None, None
    p = os.path.abspath(p)
    return load_json(p), os.path.dirname(p)


def cmd_collect(opts, pos):
    p = need(opts, "html") or (pos[0] if pos else None)
    if not p or not os.path.isfile(p):
        return fail("html_not_found", usage=USAGE["collect"])
    text = read_text(p)
    pat = re.compile(
        r"(?:state|screen|phase|stage|scene)\s*[:=]\s*['\"]([A-Za-z0-9_\-]{2,40})['\"]|"
        r"(?:setState|goto|showScreen)\s*\(\s*['\"]([A-Za-z0-9_\-]{2,40})['\"]",
        re.I)
    found = []
    for m in pat.finditer(text):
        name = m.group(1) or m.group(2)
        if name not in found:
            found.append(name)
    res = {"ok": True, "command": "flow.collect", "html": os.path.abspath(p),
           "candidates": found[:80], "candidate_count": len(found),
           "note": "code-side candidates only; confirm with behavioural recording, do not treat as a complete state machine"}
    save = need(opts, "save")
    if save:
        target = resolve(save, os.getcwd())
        guard_outputs([target], [p])
        atomic_write_json(target, res)
    return emit(res)


def cmd_graph(opts, pos):
    spec, _ = _spec(opts)
    if spec is None:
        return fail("spec_not_found", usage=USAGE["graph"])
    g = spec.get("state_graph") or {}
    nodes, edges = g.get("nodes") or [], g.get("edges") or []
    entry, exits = g.get("entry"), g.get("exits") or []
    problems = []
    if not nodes or not edges or not entry:
        problems.append("graph_incomplete")
    adj = {}
    for e in edges:
        adj.setdefault(e.get("from"), []).append(e.get("to"))
    seen, q = set(), deque([entry])
    while q:
        n = q.popleft()
        if n in seen:
            continue
        seen.add(n)
        q.extend(adj.get(n, []))
    unreachable = [x for x in exits if x not in seen]
    if unreachable:
        problems.append("exit_unreachable:%s" % ",".join(map(str, unreachable)))
    cta_path = g.get("cta_path") or []
    for a, b in zip(cta_path, cta_path[1:]):
        if b not in adj.get(a, []):
            problems.append("cta_edge_missing:%s->%s" % (a, b))
    required = [x for x in ("normal", "failure", "retry", "end", "cta") if g.get("paths", {}).get(x)]
    res = {"ok": not problems, "command": "flow.graph", "problems": problems,
           "declared_nodes": len(nodes), "declared_edges": len(edges),
           "reachable_nodes": len(seen), "declared_paths": required,
           "note": "local graph declaration + reachability; not a claim of full automatic state-machine recovery"}
    save = need(opts, "save")
    if save:
        atomic_write_json(resolve(save, os.getcwd()), res)
    return emit(res, 0 if res["ok"] else 2)


def _subseq(seq, events):
    it = iter(events)
    return all(any(x == e for x in it) for e in seq)


def cmd_paths(opts, pos):
    spec, spec_dir = _spec(opts)
    if spec is None:
        return fail("spec_not_found", usage=USAGE["paths"])
    tp = need(opts, "trajectory")
    if not tp or not os.path.isfile(resolve(tp, spec_dir)):
        return fail("trajectory_not_found", usage=USAGE["paths"])
    out = need(opts, "out")
    if not out or not os.path.isfile(out):
        return fail("current_artifact_required")
    traj = load_json(resolve(tp, spec_dir))
    if not isinstance(traj, dict) or traj.get("artifact_sha256") != sha256_file(out):
        return fail("trajectory_artifact_mismatch")
    if traj.get("profile") == "iterate":
        return fail("observation_not_gate_evidence")
    observations = traj.get("observations", [])
    events = [e.get("observed_playable_state") for e in observations if isinstance(e, dict)
              and e.get("observed_playable_state") is not None]
    paths = (spec.get("state_graph") or {}).get("paths") or {}
    if not events or not paths:
        return fail("observed_states_required", note="input labels are not observed states")
    rows = []
    for name, seq in paths.items():
        ok = isinstance(seq, list) and _subseq(seq, events)
        rows.append({"path": name, "matched": ok, "expected": seq})
    res = {"ok": all(r["matched"] for r in rows), "command": "flow.paths",
           "artifact_sha256": sha256_file(out),
           "event_count": len(events), "rows": rows,
           "note": "path matching proves the recorded trajectory followed the declared order"}
    save = need(opts, "save")
    if save:
        atomic_write_json(resolve(save, os.getcwd()), res)
    return emit(res, 0 if res["ok"] else 2)


# In-house practitioner heuristics. Evidence level D: orientation only, never
# part of ok. A derivative keeps the original's pacing unless the confirmed
# intent changes it ("do not invent"). No external skill or asset dependency.
PACING_REFERENCE = {
    "evidence_level": "D",
    "source": "in-house D-level heuristics; advisory only, no external dependency",
    "understand_verb_s": 2,
    "first_payoff_s": [10, 25],
    "total_s": [35, 45],
    "idle_to_endcard_s": 10,
    "hint_hand_after_idle_s": 2.5,
    "result_text_min_s": 1.5,
    "sfx_max_per_s": 3,
}


def cmd_pacing(opts, pos):
    spec, _ = _spec(opts)
    if spec is None:
        return fail("spec_not_found", usage=USAGE["pacing"])
    stages = (spec.get("flow") or {}).get("stages") or []
    budget = (spec.get("flow") or {}).get("budget_ms")
    total = sum(int(s.get("duration_ms", 0)) for s in stages)
    over = budget is not None and total > int(budget)
    lo, hi = PACING_REFERENCE["total_s"]
    res = {"ok": bool(stages) and not over, "command": "flow.pacing", "total_ms": total,
           "budget_ms": budget, "over_budget": over,
           "stages": [{"id": s.get("id"), "duration_ms": s.get("duration_ms")} for s in stages],
           "reference": PACING_REFERENCE,
           "reference_observations": {
               "total_outside_reference": bool(stages) and not (lo * 1000 <= total <= hi * 1000)},
           "reference_note": "D-level heuristics for orientation only; never affects ok. "
                             "Keep the original's pacing unless the confirmed intent changes it.",
           "note": "pacing is a declared budget; real timing still needs browser observation"}
    save = need(opts, "save")
    if save:
        atomic_write_json(resolve(save, os.getcwd()), res)
    return emit(res)


HANDLERS = {"collect": cmd_collect, "graph": cmd_graph, "paths": cmd_paths,
            "pacing": cmd_pacing}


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
