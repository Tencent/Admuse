#!/usr/bin/env python3
"""Typed, thin command entry for playable-to-playable.

No embedded source bundle and no runtime unpacking. Each registered command is
launched in an isolated subprocess with the correct interpreter, so Python and
Node tools both work and no sys.path / sys.modules / SystemExit leaks between
commands.

    python3 scripts/toolkit.py <command> [args...]
    python3 scripts/toolkit.py --list

Platform usage:
    run_skill_script(skill="playable-to-playable", script="toolkit.py",
                     args=["<command>", ...], timeout=<see TIMEOUT_GUIDE>)

Only `skill`, `script`, `args`, `timeout`, `cwd` are legal on run_skill_script;
this tool never expects `env` or `command`. An internal ledger is written to
`work/playable-to-playable/call_ledger.jsonl` under the caller's cwd to enforce a session budget.
"""
from __future__ import annotations
import hashlib, json, os, shlex, signal, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))

# command -> (module, kind, default_timeout_s, summary)
# Timeout values are mirrored in references/SETUP.md; keep both in sync.
# kind: "py" (sys.executable) | "mjs" (node)
COMMANDS = {
    "doctor":       ("core.py",         "py",  60,  "environment preflight (reports, never installs)"),
    "proposal":     ("core.py",         "py",  60,  "persist the pending proposal for the single confirmation point"),
    "plan":         ("core.py",         "py",  60,  "validate/derive a change plan from a spec"),
    "apply":        ("core.py",         "py",  90,  "apply a change plan atomically"),
    "replay":       ("core.py",         "py",  90,  "replay plan forward exactly; inverse not performed"),
    "verify":       ("core.py",         "py",  90,  "freeze contract + declared-change verification"),
    "evidence":     ("core.py",         "py",  60,  "bind / check evidence against the current artifact"),
    "report":       ("core.py",         "py",  60,  "build a delivery report with separated states"),
    "contract":     ("core.py",         "py",  60,  "check frozen assets (CTA target / mute) strictly"),
    "guard":        ("guard.py",        "py",  60,  "static regression vs original: new external refs/APIs/emoji, size (report-mandatory)"),
    "static-gates": ("core.py",         "py", 280,  "replay + verify + contract + guard, with four independent JSON results"),
    "hash":         ("core.py",         "py",  30,  "sha256 of files"),
    "assets":       ("assets.py",       "py",  90,  "image/audio assets: probe, register, rebuild, check, audio, audio-survey, audio-sources, audio-import, audio-render, from-bundle, compare, audio-health"),
    "instances":    ("instances.py",    "py",  90,  "board/seed instances: validate, solvability hook, diversity"),
    "parameters":   ("parameters.py",   "py",  60,  "difficulty / feel / dynamics / feedback parameters"),
    "flow":         ("flow.py",         "py",  60,  "screens, stages, pacing, retry branches"),
    "guide":        ("guide.py",        "py",  60,  "tutorial modality, timing, reinforcement"),
    "presentation": ("presentation.py", "py",  60,  "copy / locale / layout / placement variants; optional presentation visual, route, audio"),
    "browser":      ("browser.mjs",     "mjs", 180, "screenshot / replay / anim / CTA / audio / qa / story observation"),
}

# Historical script-name aliases were removed: every production call uses the
# registered command names. Only the local test script is explicitly blocked.
BLOCKED_ENTRIES = {"selftest.py"}

MANUAL_FALLBACK = (
    "manual_required: locate the failing stage by input hash; repair that input "
    "or use a bounded small-sample diagnostic; retry at most once; otherwise "
    "the main agent completes the deterministic step manually and marks the "
    "machine check failed/not_performed. Never self-declare user acceptance."
)
TERMINATE_GRACE_S = 3
GLOBAL_BUDGET_MS = 45 * 60 * 1000
MAX_TOTAL_CALLS = 120
MAX_IDENTICAL_CALLS = 2
MAX_DELIVERY_RUNS = 2
MAX_HASH_BYTES = 32 * 1024 * 1024


def _emit(obj, code=0):
    print(json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str))
    return code


def _kill_process_group(proc):
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
            return
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass


def _failure(name, error, timeout, elapsed_ms, **extra):
    result = {"ok": False, "error": error, "command": name,
              "timeout_s": timeout, "elapsed_ms": elapsed_ms,
              "manual_fallback_required": True, "fallback": MANUAL_FALLBACK}
    result.update(extra)
    return result


def _timed_out_result(name, timeout, elapsed_ms):
    return _failure(name, "command_timeout", timeout, elapsed_ms)


def _signal_exit_result(name, timeout, elapsed_ms, sig):
    return _failure(name, "signal_exit", timeout, elapsed_ms,
                    returncode=None, signal=sig)


def _interpreter(kind):
    if kind == "py":
        return [sys.executable]
    import shutil
    node = os.environ.get("ADCREATIVEBUDDY_NODE_BIN") or shutil.which("node")
    if not node:
        return None
    parts = shlex.split(node)
    if not parts or not os.path.isfile(parts[0]):
        return None
    return parts


def _ledger_path():
    configured = os.environ.get("P2P_LEDGER")
    if configured:
        return os.path.abspath(configured)
    base = os.environ.get("ADCREATIVEBUDDY_SKILL_WORK_DIR") or os.path.join(os.getcwd(), "work")
    return os.path.abspath(os.path.join(base, "playable-to-playable", "call_ledger.jsonl"))


def _load_ledger(path):
    if not os.path.isfile(path):
        return []
    rows = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        continue
    except OSError:
        return []
    return rows


def _append_ledger(path, row):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False, separators=(",", ":"), default=str) + "\n")
    summary = {
        "ok": True, "command": "call_ledger.summary", "calls": len(_load_ledger(path)),
        "total_elapsed_ms": sum(int(r.get("elapsed_ms") or 0) for r in _load_ledger(path)),
        "budget_ms": GLOBAL_BUDGET_MS, "max_total_calls": MAX_TOTAL_CALLS,
        "max_identical_calls": MAX_IDENTICAL_CALLS,
        "ledger": path,
    }
    timing = os.path.join(os.path.dirname(path), "build_timing.json")
    try:
        with open(timing, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def _file_digest(path):
    try:
        if not os.path.isfile(path) or os.path.getsize(path) > MAX_HASH_BYTES:
            return None
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _call_signature(name, args):
    parts = [name]
    for a in args:
        d = _file_digest(a)
        parts.append({"sha256": d} if d else str(a))
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _budget_block(name, sig, timeout, timeout_s, ledger_path, defer_duplicate=False):
    rows = _load_ledger(ledger_path)
    elapsed = sum(int(r.get("elapsed_ms") or 0) for r in rows)
    identical = sum(1 for r in rows if r.get("signature") == sig)
    if elapsed + timeout_s * 1000 > GLOBAL_BUDGET_MS:
        return _failure(name, "global_budget_exceeded", timeout, 0,
                        total_elapsed_ms=elapsed, budget_ms=GLOBAL_BUDGET_MS)
    if len(rows) >= MAX_TOTAL_CALLS:
        return _failure(name, "call_count_budget_exceeded", timeout, 0,
                        calls=len(rows), max_calls=MAX_TOTAL_CALLS)
    if identical >= MAX_IDENTICAL_CALLS and not defer_duplicate:
        return _failure(name, "duplicate_call_blocked", timeout, 0,
                        signature=sig, identical_calls=identical,
                        max_identical_calls=MAX_IDENTICAL_CALLS)
    return None


def _browser_delivery(args):
    """Validate formal delivery before Node can launch; standalone observations remain usable."""
    from core import binding, checked_plan, guard_outputs, load_json, need, parse_args, plan_inputs

    if not args or "--help" in args or "-h" in args:
        return None
    command = args[0]
    opts, _ = parse_args(args[1:])
    if opts.get("profile") != "delivery":
        return None
    for alias, canonical in (("html", "file"), ("save", "out")):
        if alias in opts and canonical in opts and opts[alias] != opts[canonical]:
            raise ValueError("conflicting_flag_alias")
        if alias in opts:
            opts.setdefault(canonical, opts[alias])
    plan_path, guard_path, html = (need(opts, k) for k in ("plan", "guard", "file"))
    if command not in {"qa", "story", "replay", "cta", "audio", "screenshot", "anim"}:
        raise ValueError("invalid_delivery_command")
    if not plan_path or not guard_path or not html or opts.get("url"):
        raise ValueError("delivery_requires_plan_guard_and_file")
    plan = checked_plan(plan_path)
    current = binding(plan, html)
    if current["artifact_sha256"] != plan["expected_artifact_sha256"]:
        raise ValueError("delivery_artifact_mismatch")
    if not os.path.isfile(guard_path):
        raise ValueError("delivery_guard_not_current")
    guard = load_json(guard_path)
    if (not isinstance(guard, dict) or guard.get("command") != "guard"
            or guard.get("ok") is not True or guard.get("status") != "passed"
            or guard.get("requires_human_review")
            or any(guard.get(k) != v for k, v in current.items())):
        raise ValueError("delivery_guard_not_current")
    if command in {"qa", "story"}:
        source = need(opts, "source" if command == "qa" else "baseline_file")
        if (not source or not os.path.isfile(source)
                or not os.path.samefile(source, plan["source_path"])):
            raise ValueError("delivery_source_not_bound_to_plan")
    if command == "cta":
        frozen = plan["frozen"]["cta"]
        allowed = (frozen.get("urls") or []) + (frozen.get("package_names") or [])
        if need(opts, "expect") not in allowed or not need(opts, "events") or not need(opts, "report_out"):
            raise ValueError("delivery_requires_frozen_cta_expect_events_and_report")
    guard_outputs([opts[k] for k in ("out", "trajectory_out", "report_out") if need(opts, k)],
                  plan_inputs(plan, plan_path) + [guard_path, html, need(opts, "events"), need(opts, "baseline")])
    proposal = None
    if command == "qa":
        if not need(opts, "baseline") or not need(opts, "report_out") or str(opts.get("idle_ms", "15000")) != "15000":
            raise ValueError("delivery_requires_baseline_report_and_default_idle")
        # A re-created plan may have a new timestamp and output hash, but it
        # still spends the two attempts of the same confirmed proposal.
        proposal = plan["proposal_sha256"]
        if (len(proposal) != 64 or any(c not in "0123456789abcdef" for c in proposal)):
            raise ValueError("invalid_proposal_hash")
    return current, proposal


def _last_json(output):
    for line in reversed([x.strip() for x in output.splitlines() if x.strip()]):
        if line.startswith("@@EVENT"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _strip_internal_args(argv):
    ledger = None
    budget = None
    max_calls = None
    max_identical = None
    rest = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--ledger", "--budget-ms", "--max-calls", "--max-identical") and i + 1 < len(argv):
            value = argv[i + 1]
            if a == "--ledger":
                ledger = value
            elif a == "--budget-ms" and value.isdigit():
                budget = int(value)
            elif a == "--max-calls" and value.isdigit():
                max_calls = int(value)
            elif a == "--max-identical" and value.isdigit():
                max_identical = int(value)
            i += 2
            continue
        rest.append(a)
        i += 1
    return rest, ledger, budget, max_calls, max_identical


def main(argv=None):
    global GLOBAL_BUDGET_MS, MAX_TOTAL_CALLS, MAX_IDENTICAL_CALLS
    argv, ledger_opt, budget_opt, max_calls_opt, max_identical_opt = _strip_internal_args(
        list(sys.argv[1:] if argv is None else argv))
    if budget_opt is not None:
        GLOBAL_BUDGET_MS = budget_opt
    if max_calls_opt is not None:
        MAX_TOTAL_CALLS = max_calls_opt
    if max_identical_opt is not None:
        MAX_IDENTICAL_CALLS = max_identical_opt
    if not argv or argv[0] in ("-h", "--help", "list", "--list"):
        return _emit({
            "ok": True,
            "commands": {k: {"module": v[0], "kind": v[1], "timeout_s": v[2],
                             "manual_fallback_required": True, "help": v[3]}
                         for k, v in COMMANDS.items()},
            "usage": "python3 toolkit.py <command> [args...]",
            "note": "run_skill_script args are strings; no env/command fields. "
                    "Always pass timeout >= timeout_s from the registry.",
            "budget_ms": GLOBAL_BUDGET_MS, "max_total_calls": MAX_TOTAL_CALLS,
            "max_identical_calls": MAX_IDENTICAL_CALLS,
            "fallback": MANUAL_FALLBACK,
        })
    requested = argv[0]
    if requested in BLOCKED_ENTRIES:
        return _emit({"ok": False, "error": "test_entries_are_not_production_commands",
                      "command": requested, "manual_fallback_required": False}, 2)
    name = requested
    if name not in COMMANDS:
        return _emit({"ok": False, "error": "unknown_command", "name": requested,
                      "available": sorted(COMMANDS), "manual_fallback_required": False}, 2)
    module, kind, timeout, _ = COMMANDS[name]
    sig = _call_signature(name, argv[1:])
    ledger_path = ledger_opt or _ledger_path()
    baseline_call = False
    if name == "browser" and argv[1:2] == ["qa"]:
        from core import parse_args
        baseline_call = parse_args(argv[2:])[0].get("profile") == "baseline"
    blocked = _budget_block(name, sig, timeout, timeout, ledger_path, defer_duplicate=baseline_call)
    if blocked:
        return _emit(blocked, 4)
    started = time.monotonic()
    interp = _interpreter(kind)
    if interp is None:
        out = _failure(name, "interpreter_unavailable", timeout,
                       int((time.monotonic() - started) * 1000), needed=kind)
        _append_ledger(ledger_path, {"ts": time.time(), "command": name,
                       "signature": sig, "elapsed_ms": out["elapsed_ms"], "ok": False,
                       "error": out["error"]})
        return _emit(out, 3)
    target = os.path.join(HERE, module)
    if not os.path.isfile(target):
        out = _failure(name, "module_missing", timeout,
                       int((time.monotonic() - started) * 1000), module=target)
        _append_ledger(ledger_path, {"ts": time.time(), "command": name,
                       "signature": sig, "elapsed_ms": out["elapsed_ms"], "ok": False,
                       "error": out["error"]})
        return _emit(out, 3)
    launch_env = None
    if name == "browser":
        try:
            if baseline_call:
                spent = sum(1 for row in _load_ledger(ledger_path) if row.get("signature") == sig
                            and row.get("baseline_cache") != "hit" and row.get("error") != "duplicate_call_blocked")
                launch_env = {**os.environ, "P2P_BASELINE_REBUILD_BLOCKED":
                              "1" if spent >= MAX_IDENTICAL_CALLS else "0"}
            delivery = _browser_delivery(argv[1:])
            if delivery:
                current, proposal = delivery
                launch_env = {**os.environ, "P2P_BROWSER_DELIVERY_BINDING": json.dumps(current)}
                if proposal:
                    launch_env["P2P_BROWSER_DELIVERY_ATTEMPTS"] = json.dumps({
                        "directory": os.path.join(os.path.dirname(os.path.abspath(ledger_path)),
                                                  "delivery_attempts", proposal),
                        "limit": MAX_DELIVERY_RUNS, "signature": sig, "proposal": proposal})
        except (ValueError, KeyError, TypeError, OSError) as exc:
            label = str(exc)
            return _emit(_failure(name, label if label.isidentifier() else "delivery_preflight_failed",
                                  timeout, int((time.monotonic() - started) * 1000)), 2)
    call = interp + [target] + ([name] if module == "core.py" else []) + argv[1:]
    try:
        popen_kw = {"start_new_session": True} if os.name == "posix" else {
            "creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
        proc = subprocess.Popen(call, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=launch_env,
                                text=True, errors="replace", **popen_kw)
    except OSError as e:
        out = _failure(name, "exec_failed", timeout,
                       int((time.monotonic() - started) * 1000), detail=str(e))
        _append_ledger(ledger_path, {"ts": time.time(), "command": name,
                       "signature": sig, "elapsed_ms": out["elapsed_ms"], "ok": False,
                       "error": out["error"]})
        return _emit(out, 3)
    try:
        output, _ = proc.communicate(timeout=timeout)
        rc = proc.returncode
    except subprocess.TimeoutExpired:
        _kill_process_group(proc)
        try:
            output, _ = proc.communicate(timeout=TERMINATE_GRACE_S)
        except subprocess.TimeoutExpired:
            output = ""
        rc = proc.returncode or 137
        if output:
            print(output, end="" if output.endswith("\n") else "\n")
        out = _timed_out_result(name, timeout, int((time.monotonic() - started) * 1000))
        _append_ledger(ledger_path, {"ts": time.time(), "command": name,
                       "signature": sig, "elapsed_ms": out["elapsed_ms"], "ok": False,
                       "error": out["error"], "rc": rc})
        return _emit(out, 4)
    if output:
        print(output, end="" if output.endswith("\n") else "\n")
    elapsed_ms = int((time.monotonic() - started) * 1000)
    last = _last_json(output or "")
    if rc < 0:
        out = _signal_exit_result(name, timeout, elapsed_ms, -rc)
        _append_ledger(ledger_path, {"ts": time.time(), "command": name,
                       "signature": sig, "elapsed_ms": elapsed_ms, "ok": False,
                       "error": out["error"]})
        return _emit(out, 4)
    error = None if (last or {}).get("ok") is not False else str(last.get("error") or "child_check_failed")
    if rc > 0 and (last is None or last.get("ok") is True):
        out = _failure(name, "child_nonzero_exit", timeout, elapsed_ms,
                       returncode=rc, last_line_ok=(last or {}).get("ok"))
        _append_ledger(ledger_path, {"ts": time.time(), "command": name,
                       "signature": sig, "elapsed_ms": elapsed_ms, "ok": False,
                       "error": out["error"], "rc": rc})
        return _emit(out, rc if rc < 128 else 2)
    _append_ledger(ledger_path, {"ts": time.time(), "command": name,
                   "signature": sig, "elapsed_ms": elapsed_ms, "ok": rc == 0 and error is None,
                   "error": error, "rc": rc,
                   **({"baseline_cache": (last or {}).get("baseline_cache")} if baseline_call else {})})
    return int(rc)


if __name__ == "__main__":
    raise SystemExit(main())
