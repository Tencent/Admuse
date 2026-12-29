#!/usr/bin/env python3
"""Thin entry for playable-delivery skill.

Single production entry called by run_skill_script. Every command has a timeout,
an identical-signature / total-call / global-time budget ledger, and a structured
failure with manual fallback. No command ever self-declares submit_ready.
"""
from __future__ import annotations
import hashlib
import json
import os
import shlex
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_SLUG = "playable-delivery"


def session_work_dir():
    """Session-scoped work root; env root is a directory, slug is ours."""
    env_root = os.environ.get("ADCREATIVEBUDDY_SKILL_WORK_DIR")
    if env_root:
        return os.path.abspath(os.path.join(env_root, SKILL_SLUG))
    return os.path.abspath(os.path.join(os.getcwd(), "work", SKILL_SLUG))


GLOBAL_BUDGET_MS = 45 * 60 * 1000
MAX_TOTAL_CALLS = 120
MAX_IDENTICAL_CALLS = 2

# name -> (script, timeout_s). Every timeout stays under the host's default
# run_skill_script timeout (120s), so a caller that omits `timeout` still sees
# our structured failure instead of a host kill. audit.py dispatches by first arg.
COMMANDS = {
    "rules": ("audit.py", 60),
    "audit": ("audit.py", 90),
    "cta": ("audit.py", 60),
    "network": ("audit.py", 90),
    "rights": ("audit.py", 60),
    "transform": ("transform.py", 90),
    "pack": ("pack.py", 100),
    "report": ("report.py", 60),
    "platforms": ("adapt.py", 60),
    "adapt": ("adapt.py", 100),
}
# Read-only lookups: exempt from the identical-call block (still counted).
READ_ONLY = {"rules", "platforms"}
AUDIT_SUBCOMMAND = {"rules": "rules", "audit": "audit", "cta": "cta",
                    "network": "network", "rights": "rights"}
# Multi-platform commands dispatch by first arg inside adapt.py.
SCRIPT_SUBCOMMAND = {"platforms": "platforms", "adapt": "adapt",
                     "report": "report", "transform": "transform", "pack": "pack"}
FALLBACK = ("manual_required: on timeout/signal/nonzero or budget block, "
            "the main agent must finish the step directly - run checks with smaller "
            "inputs, fix CTA写法 by hand, replace research_only assets manually, and "
            "re-verify against the current artifact hash. Never accept ok:true from a "
            "killed or nonzero-exit child.")


def emit(obj):
    """Exit code = did the TOOL work, not did the creative pass.

    A verdict (passed / failed / needs_human) is a successful run -> 0; the
    verdict lives in the JSON (`ok`, `failed`, `needs_human`, `submit_ready`).
    Only tool-level errors (bad input, timeout, crash, budget block) carry an
    `error` field -> 1, so the host does not count a needs_human verdict as a
    script failure.
    """
    print(json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str))
    if not isinstance(obj, dict):
        return 1
    return 1 if obj.get("error") else 0


def failure(name, error, timeout, elapsed, **extra):
    out = {"ok": False, "command": name, "error": error,
           "timeout_s": timeout, "elapsed_ms": elapsed,
           "manual_fallback_required": True, "fallback": FALLBACK}
    out.update(extra)
    return out


def ledger_path(override=None):
    configured = override or os.environ.get("P2P_LEDGER")
    if configured:
        return os.path.abspath(configured)
    return os.path.join(session_work_dir(), "call_ledger.jsonl")


def load_ledger(path):
    rows = []
    if os.path.isfile(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except Exception:
                    pass
    return rows


def append_ledger(path, row):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")


def file_digest(p):
    try:
        if os.path.isfile(p):
            return hashlib.sha256(open(p, "rb").read()).hexdigest()
    except Exception:
        pass
    return None


def call_signature(name, args):
    parts = [name]
    for a in args:
        d = file_digest(a)
        parts.append(d if d else str(a))
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]


def budget_block(name, sig, ledger, timeout):
    elapsed = sum(int(r.get("elapsed_ms", 0)) for r in ledger)
    total = len(ledger)
    identical = sum(1 for r in ledger if r.get("signature") == sig)
    if elapsed + timeout * 1000 > GLOBAL_BUDGET_MS:
        return failure(name, "global_budget_exceeded", timeout, 0,
                       elapsed_ms_before=elapsed, budget_ms=GLOBAL_BUDGET_MS)
    if total >= MAX_TOTAL_CALLS:
        return failure(name, "call_count_budget_exceeded", timeout, 0,
                       total_calls=total, max_calls=MAX_TOTAL_CALLS)
    if name not in READ_ONLY and identical >= MAX_IDENTICAL_CALLS:
        return failure(name, "duplicate_call_blocked", timeout, 0,
                       signature=sig, identical_calls=identical,
                       max_identical=MAX_IDENTICAL_CALLS)
    return None


def last_json(output):
    lines = [l for l in (output or "").splitlines() if l.strip()]
    if not lines:
        return None
    try:
        return json.loads(lines[-1])
    except Exception:
        return None


def kill_process_group(proc):
    try:
        if os.name == "posix":
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        else:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def strip_internal(argv):
    out, ledger_opt = [], None
    for a in argv:
        if a.startswith("--ledger="):
            ledger_opt = a[len("--ledger="):]
            continue
        if a.startswith("--budget-ms=") or a.startswith("--max-calls=") or a.startswith("--max-identical="):
            continue
        out.append(a)
    return out, ledger_opt


def run(name, args, ledger_opt=None):
    script, timeout = COMMANDS[name]
    path = os.path.join(HERE, script)
    cmd = [sys.executable, path]
    if script == "audit.py":
        cmd.append(AUDIT_SUBCOMMAND[name])
    elif name in SCRIPT_SUBCOMMAND:
        cmd.append(SCRIPT_SUBCOMMAND[name])
    cmd += list(args)
    lp = ledger_path(ledger_opt)
    ledger = load_ledger(lp)
    sig = call_signature(name, [str(a) for a in args])
    blocked = budget_block(name, sig, ledger, timeout)
    if blocked:
        append_ledger(lp, {"ts": time.time(), "name": name, "signature": sig,
                           "ok": False, "error": blocked["error"], "elapsed_ms": 0})
        return emit(blocked)
    started = time.monotonic()
    rc, out_s, err_s = None, "", ""
    try:
        p = subprocess.Popen(cmd, cwd=os.getcwd(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, start_new_session=(os.name == "posix"))
        try:
            out_s, err_s = p.communicate(timeout=timeout)
            rc = p.returncode
        except subprocess.TimeoutExpired:
            kill_process_group(p)
            try:
                out_s, err_s = p.communicate(timeout=5)
            except Exception:
                pass
            rc = None
            out_s = (out_s or "") + "\n" + json.dumps(
                {"ok": False, "error": "timeout", "detail": "command_timeout"}, ensure_ascii=False)
    except FileNotFoundError as e:
        return emit(failure(name, "interpreter_not_found", timeout,
                            int((time.monotonic() - started) * 1000), detail=str(e)))
    elapsed = int((time.monotonic() - started) * 1000)
    last = last_json(out_s)
    result = last if isinstance(last, dict) else None
    # A killed / signal / nonzero-exit child is a failure even if it printed ok:true.
    if rc is None:
        result = failure(name, "command_timeout", timeout, elapsed, stderr_tail=err_s[-400:])
    elif rc < 0:
        result = failure(name, "signal_exit", timeout, elapsed, signal=-rc, stderr_tail=err_s[-400:])
    elif rc > 0 and (result is None or result.get("ok") is True):
        result = failure(name, "child_nonzero_exit", timeout, elapsed,
                         exit_code=rc, child=result, stderr_tail=err_s[-400:])
    if not isinstance(result, dict):
        result = failure(name, "no_json_output", timeout, elapsed, stderr_tail=err_s[-400:])
    result.setdefault("command", name)
    result.setdefault("elapsed_ms", elapsed)
    result.setdefault("timeout_s", timeout)
    append_ledger(lp, {"ts": time.time(), "name": name, "signature": sig,
                       "ok": result.get("ok") is True, "error": result.get("error"),
                       "elapsed_ms": elapsed, "exit_code": rc})
    timing = os.path.join(os.path.dirname(lp), "build_timing.json")
    try:
        os.makedirs(os.path.dirname(lp), exist_ok=True)
        rows = load_ledger(lp)
        summary = {"total_calls": len(rows), "elapsed_ms": sum(int(r.get("elapsed_ms", 0)) for r in rows),
                   "last": {"name": name, "signature": sig, "elapsed_ms": elapsed, "ok": result.get("ok") is True}}
        with open(timing, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
    except Exception:
        pass
    return emit(result)


def main():
    argv, ledger_opt = strip_internal(sys.argv[1:])
    if not argv or argv[0] in ("-h", "--help", "help", "--list", "list"):
        return emit({"ok": True, "commands": {k: v[1] for k, v in COMMANDS.items()},
                     "budget_ms": GLOBAL_BUDGET_MS, "max_total_calls": MAX_TOTAL_CALLS,
                     "max_identical_calls": MAX_IDENTICAL_CALLS})
    name = argv[0]
    if name not in COMMANDS:
        return emit(failure(name, "unknown_command", 0, 0, available=sorted(COMMANDS)))
    return run(name, argv[1:], ledger_opt)


if __name__ == "__main__":
    raise SystemExit(main())
