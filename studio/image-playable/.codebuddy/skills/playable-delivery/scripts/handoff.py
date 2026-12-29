"""Verify an upstream derivation report without importing the derivation skill."""
import hashlib
import json
import os
from pathlib import Path

RESTRICTION = "internal_research_only"
MARKER = "<!-- playable-delivery:internal_research_only -->"


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def validate(opts, source, raw, action, platforms=(), forms=(), outputs=()):
    workspace = Path(os.environ.get("ADCREATIVEBUDDY_SESSION_WORKSPACE") or os.getcwd()).resolve()
    source_path = Path(source).resolve()
    handoff = opts.get("handoff")
    if not handoff:
        if "playable-to-playable" in source_path.parts or opts.get("source_kind") == "derived":
            raise ValueError("derived_source_requires_handoff")
        return None

    def workspace_file(name):
        path = Path(name).resolve(strict=True)
        if not path.is_relative_to(workspace) or not path.is_file():
            raise ValueError("handoff_file_outside_workspace")
        return path

    path = workspace_file(handoff)
    with path.open("rb") as stream:
        report_bytes = stream.read(1024 * 1024 + 1)
    if len(report_bytes) > 1024 * 1024:
        raise ValueError("handoff_report_too_large")
    report = json.loads(report_bytes)
    entry = report.get("delivery_handoff") or {}
    binding = entry.get("binding") or {}
    current = hashlib.sha256(raw).hexdigest()
    if (entry.get("schema") != "p2p-delivery-v1" or report.get("command") != "report"
            or report.get("status") != "checks_passed_pending_user_acceptance"
            or report.get("build_ok") is not True or report.get("checks_passed") is not True
            or report.get("guard_status") != "passed" or report.get("blocking_reasons") != []
            or report.get("usage_restriction") != RESTRICTION):
        raise ValueError("handoff_upstream_not_passed")
    if (workspace_file(entry["artifact_path"]) != source_path
            or binding.get("artifact_sha256") != current or report.get("artifact_sha256") != current
            or binding.get("plan_sha256") != report.get("plan_sha256")
            or binding.get("source_sha256") == current):
        raise ValueError("handoff_artifact_mismatch")
    scope = entry["scope"]
    allowed_platforms = scope.get("platforms", [])
    allowed_forms = scope.get("forms", [])
    if (scope.get("action") != action or not isinstance(allowed_platforms, list)
            or not isinstance(allowed_forms, list) or set(platforms) != set(allowed_platforms)
            or not set(forms) <= set(allowed_forms)):
        raise ValueError("handoff_scope_mismatch")
    if opts.get("store_url"):
        raise ValueError("handoff_disallows_cta_override")
    inputs = entry.get("inputs") or []
    if not inputs:
        raise ValueError("handoff_inputs_missing")
    protected = {source_path, path}
    for record in inputs:
        ref = workspace_file(record["path"])
        if digest(ref) != record["sha256"]:
            raise ValueError("handoff_evidence_stale")
        protected.add(ref)
    for name in outputs:
        output = Path(name).resolve()
        if output in protected or (output.exists() and any(output.samefile(ref) for ref in protected)):
            raise ValueError("output_overwrites_handoff_input")
    return {"schema": entry["schema"], "report_sha256": hashlib.sha256(report_bytes).hexdigest(),
            "artifact_sha256": current, "usage_restriction": RESTRICTION, "cta": entry["cta"]}
