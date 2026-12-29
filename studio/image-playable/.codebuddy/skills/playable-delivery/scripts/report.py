#!/usr/bin/env python3
"""Three-state delivery report. Never self-declares submit_ready.

Aggregates an audit.json (and optional transform/pack result), adds needs_replay,
and verifies any supplied replay evidence is bound to the CURRENT artifact hash.
"""
from __future__ import annotations
import hashlib
import json
import os
import sys
from pathlib import Path

from handoff import RESTRICTION, digest

FALLBACK = (
    "submit_ready requires passed on all applicable machine checks AND no needs_human. "
    "If a browser replay is required, have the main agent generate a replay JSON with "
    "host-available browser tooling or the network's own preview tool, then re-run "
    "report with --replay pointing to that JSON (it must carry a matching artifact_sha256). "
    "Never treat main-agent attestation as tool acceptance."
)


def emit(obj, code=0):
    print(json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str))
    return code


def fail(error, **extra):
    out = {"ok": False, "error": error, "manual_fallback_required": True, "fallback": FALLBACK}
    out.update(extra)
    return out


def sha(data):
    return hashlib.sha256(data).hexdigest()


def replay_cmd(artifact, plan="screenshot,replay,anim,cta,audio"):
    return (
        "Generate a replay JSON with host-available browser tooling or the network's own "
        "preview tool for artifact %s (plan: %s), then call run_skill_script "
        "playable-delivery/toolkit.py with args ['report','--audit',<audit.json>,"
        "'--replay',<replay.json>]. The replay JSON must carry artifact_sha256 "
        "matching the current artifact, and passed, file-backed checks for "
        "gameplay, assets, mute, CTA and destination on the audited profile." % (artifact, plan)
    )


def cmd_report(opts):
    audit_path = opts.get("audit") or (opts.get("_pos") or [None])[0]
    if not audit_path or not os.path.isfile(audit_path):
        return fail("audit_json_not_found", path=audit_path, hint="run `audit` first")
    audit = json.load(open(audit_path, encoding="utf-8"))
    artifact = audit.get("artifact_sha256")
    actual_path = Path(audit.get("artifact_path") or "")
    supplied = opts.get("artifact")
    actual = Path(supplied) if supplied else actual_path
    current = actual.is_file() and bool(artifact) and digest(actual) == artifact
    checks = audit.get("checks", [])
    applicable = [c for c in checks if c.get("status") != "not_applicable"]
    failed = [c["id"] for c in applicable if c.get("status") == "failed"]
    needs = [c["id"] for c in applicable if c.get("status") == "needs_human"]
    passed = [c["id"] for c in applicable if c.get("status") == "passed"]
    # Recheck the restrictions carried by the actual bytes, even if a stale
    # or manually summarized audit omitted the corresponding check.
    from audit import cmd_audit
    profile = audit.get("profile")
    manifest = audit.get("rights_manifest")
    manifest_path = None
    if manifest:
        candidate = Path(manifest.get("path") or "")
        if not candidate.is_file() or digest(candidate) != manifest.get("sha256"):
            failed.append("rights_manifest_missing_or_changed")
        else:
            manifest_path = str(candidate)
    if current and profile:
        fresh = cmd_audit({"path": str(actual), "mode": audit.get("mode"),
                           "manifest": manifest_path,
                           "platform": None if profile == "generic_union" else profile})
        failed += [c for c in fresh.get("failed", []) if c not in failed]
        needs += [c for c in fresh.get("needs_human", []) if c not in needs]
        if fresh.get("error"):
            failed.append("current_audit_invalid")
    else:
        failed.append("audit_artifact_missing_or_changed")
        fresh = {}
    if (audit.get("command") != "audit" or not {"R1_RIGHTS", "P2_PACKAGE", "R2_USAGE"}
            <= {c.get("id") for c in checks}
            or any(c.get("status") not in {"passed", "failed", "needs_human", "not_applicable"} for c in checks)):
        failed.append("audit_incomplete")
    usage = fresh.get("usage_restriction") or audit.get("usage_restriction")
    if usage == RESTRICTION and "R2_USAGE" not in failed:
        failed.append("R2_USAGE")

    replay = opts.get("replay")
    replay_state, replay_ev = "not_run", None
    if replay:
        if not os.path.isfile(replay):
            return fail("replay_json_not_found", path=replay)
        r = json.load(open(replay, encoding="utf-8"))
        rsha = r.get("artifact_sha256") or (r.get("evidence") or {}).get("artifact_sha256")
        # Fail closed: evidence without a hash cannot be bound to this artifact.
        if not rsha or not artifact:
            replay_state = "unbound_no_hash"
        elif rsha != artifact:
            replay_state = "stale_hash"
        elif not current:
            replay_state = "stale_artifact"
        elif r.get("ok") is not True:
            replay_state = "failed"
        elif not profile or r.get("platform") != profile:
            replay_state = "platform_mismatch"
        else:
            covered = r.get("checks") or {}
            required = {"gameplay", "assets", "mute", "cta", "destination"}
            replay_state = "bound"
            for name in sorted(required):
                check = covered.get(name) or {}
                record = check.get("evidence") or {}
                ref = Path(replay).resolve().parent / (record.get("path") or "")
                if (check.get("status") != "passed" or not ref.is_file()
                        or ref.resolve() == Path(replay).resolve()
                        or digest(ref) != record.get("sha256")):
                    replay_state = "coverage_incomplete"
                    break
            destination = covered.get("destination") or {}
            if replay_state == "bound" and (not destination.get("expected")
                    or destination.get("observed") != destination["expected"]):
                replay_state = "destination_unverified"
        replay_ev = {"ok": r.get("ok"), "artifact_sha256": rsha,
                     "expected_artifact_sha256": artifact}

    submit_ready = not failed and not needs and "R1_RIGHTS" in passed and replay_state == "bound"
    artifact_ref = opts.get("artifact") or audit.get("artifact_path") or "<artifact>"
    out = {
        "ok": not failed and not needs, "command": "report",
        "artifact_sha256": artifact, "artifact_path": audit.get("artifact_path"),
        "mode": audit.get("mode"), "profile": audit.get("profile"),
        "usage_restriction": usage,
        "checks": [{"id": c.get("id"), "status": c.get("status")} for c in checks],
        "passed": passed, "failed": failed, "needs_human": needs,
        "blocked": failed + needs,
        "replay": {"state": replay_state, "evidence": replay_ev,
                   "command": replay_cmd(artifact_ref)},
        "needs_replay": replay_state != "bound",
        "submit_ready": submit_ready,
        "user_accepted": "NOT VERIFIED",
        "manual_fallback_required": not submit_ready,
        "fallback": FALLBACK,
    }
    return out


def parse(argv):
    opts, pos = {}, []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("--") and i + 1 < len(argv) and not argv[i+1].startswith("--"):
            opts[a[2:].replace("-", "_")] = argv[i+1]; i += 2
        else:
            pos.append(a); i += 1
    opts["_pos"] = pos
    return opts


def main():
    argv = sys.argv[1:]
    if not argv or argv[0] in ("-h", "--help"):
        return emit({"ok": True, "command": "report", "help": "report --audit <audit.json> [--replay <replay.json>]"})
    if argv[0] != "report":
        return emit(fail("unknown_command", name=argv[0]), 2)
    try:
        return emit(cmd_report(parse(argv[1:])))
    except Exception as e:
        return emit(fail("internal_error", detail=str(e)), 3)


if __name__ == "__main__":
    raise SystemExit(main())
