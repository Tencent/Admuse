#!/usr/bin/env python3
"""Shared substrate for the dimension-derivation skill.

Everything here is about *facts*: plan integrity, declared edits, frozen-kernel
checks, replay, evidence binding and report states. It deliberately does not
judge aesthetics, choose dimensions, or prove gameplay semantics.

    python3 core.py <subcommand> [--key value ...] [positional ...]

Subcommands: doctor proposal plan apply replay verify contract static-gates evidence report hash

All commands print one single-line JSON object as their last stdout line so the
platform runner can parse it. Progress, if any, goes to @@EVENT lines.
"""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import mimetypes
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone

SKILL_VERSION = "4.3.10"
SCHEMA_VERSION = "4.0"
HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_SLUG = "playable-to-playable"
DATA_URI_RE = re.compile(r"data:(image|audio|video)/([A-Za-z0-9.+-]+);base64,([A-Za-z0-9+/=]+)")


def _skill_root(env_key: str, fallback: str) -> str:
    base = os.environ.get(env_key) or os.path.join(os.getcwd(), fallback)
    return os.path.join(base, SKILL_SLUG)


def _default_work_dir() -> str:
    return _skill_root("ADCREATIVEBUDDY_SKILL_WORK_DIR", "work")


def _default_output_dir() -> str:
    return _skill_root("ADCREATIVEBUDDY_SKILL_OUTPUT_DIR", "outputs")

REVERSIBLE_KINDS = {"text", "json_path", "asset", "data_uri"}
EVIDENCE_ONLY_KINDS = {"resource_hash"}
OPAQUE_KINDS = {"generated", "algorithm", "manual"}
CHANGE_KINDS = REVERSIBLE_KINDS | EVIDENCE_ONLY_KINDS | OPAQUE_KINDS

USAGE = {
    "doctor": "doctor [--run-dir DIR]",
    "proposal": "proposal --spec SPEC.json [--save FILE]",
    "plan": "plan --spec SPEC.json [--source SRC.html] [--out-dir DIR] [--plan-out FILE]",
    "apply": "apply --plan PLAN.json [--out OUT.html] [--run-dir DIR]",
    "replay": "replay --plan PLAN.json --out OUT.html [--save FILE]",
    "verify": "verify --plan PLAN.json --out OUT.html [--save FILE]",
    "contract": "contract --plan PLAN.json --out OUT.html [--source SRC.html] [--save FILE]",
    "static-gates": "static-gates --plan PLAN.json --out OUT.html [--run-dir DIR]",
    "evidence": "evidence bind|check --plan PLAN.json --out OUT.html --evidence FILE ... "
                "(bind: --checks FILE [--presentation-dir DIR])",
    "report": ("report --plan PLAN.json --out OUT.html [--run-dir DIR] [state files: "
               "--replay --verify --contract --evidence_check --guard]"),
    "hash": "hash FILE [FILE ...]",
}


# --------------------------------------------------------------------------- io
def emit(obj, code=0):
    if code != 0 and isinstance(obj, dict) and obj.get("ok") is False:
        obj = failure_fields(obj.get("error", "check_failed"), **{k: v for k, v in obj.items()
                                                                  if k not in ("ok", "error")})
    line = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)
    # read_text uses surrogateescape; a lone surrogate must not break stdout.
    print(line.encode("utf-8", "backslashreplace").decode("utf-8"))
    return code


BUSINESS_FAILURE_FALLBACK = (
    "manual_required: read the structured error, repair the named input or path, "
    "retry at most once, then have the main agent complete deterministic steps and "
    "mark machine evidence failed/not_performed; never self-declare user acceptance"
)


def failure_fields(error, **extra):
    fields = {"ok": False, "error": error, "timeout_s": None, "elapsed_ms": None,
              "manual_fallback_required": True, "fallback": BUSINESS_FAILURE_FALLBACK}
    fields.update(extra)
    return fields


def fail(msg, code=2, **extra):
    return emit(failure_fields(msg, **extra), code)


def stage(label, n=1, total=1):
    print("@@EVENT " + json.dumps(
        {"type": "skill_stage", "label": label, "stage": n, "total": total,
         "status": "start"}, ensure_ascii=False, separators=(",", ":")))


def parse_args(argv):
    opts, pos = {}, []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("--"):
            key = a[2:].replace("-", "_")
            if i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                opts[key] = argv[i + 1]
                i += 2
            else:
                opts[key] = True
                i += 1
        else:
            pos.append(a)
            i += 1
    return opts, pos


def need(opts, key, default=None):
    v = opts.get(key, default)
    if v is None or v is True:
        return None
    return v


def read_text(path):
    with open(path, "r", encoding="utf-8", errors="surrogateescape", newline="") as f:
        return f.read()


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def atomic_write_text(path, text):
    path = os.path.abspath(path)
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".p2p-", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return path


def atomic_write_json(path, obj):
    return atomic_write_text(path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def load_json(path):
    return json.loads(read_text(path))


def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve(path, base):
    if not path:
        return None
    if os.path.isabs(path):
        return os.path.normpath(path)
    return os.path.normpath(os.path.join(base, path))


def canonical_hash(obj):
    return sha256_bytes(json.dumps(obj, ensure_ascii=False, sort_keys=True,
                                   separators=(",", ":"), default=str).encode("utf-8"))


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def file_record(path):
    path = os.path.abspath(path)
    return {"path": path, "sha256": sha256_file(path)}


def records_changed(records):
    return [r.get("path") for r in records if not r.get("path")
            or not os.path.isfile(r["path"])
            or sha256_file(r["path"]) != r.get("sha256")]


def tool_hash():
    paths = [os.path.join(HERE, n) for n in sorted(os.listdir(HERE))
             if n.endswith((".py", ".mjs"))]
    req = os.path.join(os.path.dirname(HERE), "requirements.txt")
    if os.path.isfile(req):
        paths.append(req)
    return canonical_hash({os.path.basename(p): sha256_file(p) for p in paths})


def guard_outputs(targets, inputs):
    def same(a, b):
        return os.path.realpath(a) == os.path.realpath(b) or (
            os.path.exists(a) and os.path.exists(b) and os.path.samefile(a, b))
    for i, target in enumerate(targets):
        for other in list(inputs) + list(targets[:i]):
            if other and same(target, other):
                raise ValueError("path_collision:%s:%s" % (target, other))


def plan_inputs(plan, plan_path):
    return [plan_path, plan["source_path"], plan["spec_path"]] + [
        r["path"] for r in plan.get("input_files", [])]


def checked_plan(path, *, plan=None, with_rebuild=False):
    if plan is None:
        plan = load_json(path)
    digest = canonical_hash({k: v for k, v in plan.items() if k != "plan_sha256"})
    if digest != plan.get("plan_sha256"):
        raise ValueError("plan_integrity_mismatch")
    for key in ("source", "spec"):
        p = plan.get(key + "_path")
        if not p or not os.path.isfile(p) or sha256_file(p) != plan.get(key + "_sha256"):
            raise ValueError(key + "_changed_since_plan")
    if "input_files" not in plan or "expected_artifact_sha256" not in plan:
        raise ValueError("legacy_plan_requires_replan")
    bad = records_changed(plan["input_files"])
    if bad:
        raise ValueError("plan_input_changed:%s" % bad)
    source_text = read_text(plan["source_path"])
    if sha256_bytes(source_text.encode("utf-8", "surrogateescape")) != plan["source_sha256"]:
        raise ValueError("source_changed_since_plan")
    rebuilt, receipts, errors = apply_changes(source_text, plan["changes"], os.path.dirname(os.path.abspath(path)))
    if errors or sha256_bytes(rebuilt.encode("utf-8", "surrogateescape")) != plan["expected_artifact_sha256"]:
        raise ValueError("plan_rebuild_changed:%s" % errors)
    return (plan, source_text, rebuilt, receipts) if with_rebuild else plan


def binding(plan, out):
    return {"artifact_sha256": sha256_file(out), "plan_sha256": plan["plan_sha256"],
            "source_sha256": plan["source_sha256"], "spec_sha256": plan["spec_sha256"],
            "tool_sha256": tool_hash()}


def save_result(save, result, plan, plan_path, out, extra_inputs=()):
    if save:
        target = resolve(save, os.path.dirname(os.path.abspath(plan_path)))
        guard_outputs([target], plan_inputs(plan, plan_path) + [out] + list(extra_inputs))
        atomic_write_json(target, result)


def env_info():
    return {
        "python": platform.python_version(),
        "python_executable": sys.executable,
        "node": shutil.which("node"),
        "pillow_available": importlib.util.find_spec("PIL") is not None,
        "skill_version": SKILL_VERSION,
        "schema_version": SCHEMA_VERSION,
    }


def browser_runtime():
    """Report the Node browser layer. Creates the temp dir Playwright uses and
    resolves playwright-core. Does not install anything."""
    info = {"playwright_core": None, "playwright": None,
            "browser_tmpdir": os.environ.get("TMPDIR") or tempfile.gettempdir(),
            "browser_tmpdir_ready": False}
    bases = [info["browser_tmpdir"], "/tmp/.runtime"]
    ready = True
    for base in bases:
        try:
            os.makedirs(base, exist_ok=True)
        except OSError:
            ready = False
    info["browser_tmpdir_ready"] = ready and all(os.path.isdir(base) for base in bases)
    node = shutil.which("node")
    if not node:
        return info
    script = (
        "const fs=require('fs');"
        "let core=null,full=null;"
        "try{core=require.resolve('playwright-core')}catch(e){}"
        "try{full=require.resolve('playwright')}catch(e){}"
        "process.stdout.write(JSON.stringify({playwright_core:core,playwright:full}))"
    )
    try:
        done = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=8)
        if done.returncode == 0 and done.stdout.strip():
            info.update(json.loads(done.stdout))
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        pass
    return info


# ------------------------------------------------------------------- spec/plan
def expand_bulk_assets(spec, spec_dir):
    """Expand a bulk asset declaration into standard per-URI asset changes.

    A bulk change declares kind=asset|data_uri and bulk={dir, mapping} where
    mapping is an explicit [{file, index}, ...] list. A legacy single-file
    {pattern, target_uri_list} declaration is also supported. Plan-time
    expansion produces ordinary per-URI changes with individually hashed files.
    This adapter only addresses data URIs, not members of embedded game packs.
    Returns (expanded_spec, errors).
    """
    errors = []
    out = dict(spec)
    dims = spec.get("dimensions")
    if not isinstance(dims, list):
        return out, errors
    new_dims = []
    for dim in dims:
        if not isinstance(dim, dict):
            new_dims.append(dim)
            continue
        changes = dim.get("changes")
        if not isinstance(changes, list):
            new_dims.append(dim)
            continue
        expanded = []
        for ch in changes:
            bulk = ch.get("bulk") if isinstance(ch, dict) else None
            if not isinstance(bulk, dict) or ch.get("kind") not in ("asset", "data_uri"):
                expanded.append(ch)
                continue
            base_dir = bulk.get("dir")
            mapping = bulk.get("mapping")
            if not isinstance(base_dir, str) or not base_dir.strip():
                errors.append("bulk_asset_incomplete:%s" % ch.get("id", "?"))
                continue
            folder = os.path.realpath(resolve(base_dir, spec_dir))
            if not os.path.isdir(folder):
                errors.append("bulk_asset_dir_missing:%s" % ch.get("id", "?"))
                continue
            if mapping is None:
                pattern, targets = bulk.get("pattern"), bulk.get("target_uri_list")
                if not isinstance(pattern, str) or not isinstance(targets, list):
                    errors.append("bulk_asset_mapping_required:%s" % ch.get("id", "?"))
                    continue
                suffixes = tuple(s.strip().lower() for s in pattern.split(",") if s.strip())
                files = sorted(f for f in os.listdir(folder) if suffixes and
                               f.lower().endswith(suffixes) and os.path.isfile(os.path.join(folder, f)))
                if len(files) != len(targets) or not files:
                    errors.append("bulk_asset_count_mismatch:%s:%d_vs_%d" %
                                  (ch.get("id", "?"), len(files), len(targets)))
                    continue
                if len(files) > 1:
                    errors.append("bulk_asset_explicit_mapping_required:%s" % ch.get("id", "?"))
                    continue
                mapping = [{"file": files[0], "index": targets[0]}]
            if not isinstance(mapping, list) or not mapping:
                errors.append("bulk_asset_mapping_required:%s" % ch.get("id", "?"))
                continue
            for n, entry in enumerate(mapping):
                if not isinstance(entry, dict):
                    errors.append("bulk_asset_bad_mapping:%s/%d" % (ch.get("id", "?"), n))
                    continue
                fn, idx = entry.get("file"), entry.get("index")
                if (not isinstance(fn, str) or not fn or os.path.basename(fn) != fn
                        or not isinstance(idx, int) or isinstance(idx, bool) or idx < 0):
                    errors.append("bulk_asset_bad_mapping:%s/%d" % (ch.get("id", "?"), n))
                    continue
                path = os.path.join(folder, fn)
                if not os.path.isfile(path) or os.path.dirname(os.path.realpath(path)) != folder:
                    errors.append("bulk_asset_file_missing_or_outside:%s/%d" % (ch.get("id", "?"), n))
                    continue
                one = {k: v for k, v in ch.items() if k != "bulk"}
                one["id"] = "%s_b%d" % (ch.get("id") or dim.get("id", "bulk"), n)
                one["index"] = idx
                one["file"] = path
                one.pop("replace_with", None)
                expanded.append(one)
        nd = dict(dim)
        nd["changes"] = expanded
        new_dims.append(nd)
    out["dimensions"] = new_dims
    return out, errors


def validate_spec(spec, spec_dir):
    """Return (errors, flattened_changes). No aesthetic or capability gating."""
    errors = []
    conf = spec.get("confirmed")
    if not isinstance(conf, dict):
        errors.append("missing_confirmed")
    else:
        if conf.get("status") != "approved":
            errors.append("plan_not_user_approved")
        if conf.get("by") not in ("user", "operator"):
            errors.append("confirmation_actor_missing")
        if not isinstance(conf.get("evidence"), str) or not conf["evidence"].strip():
            errors.append("confirmation_evidence_missing")
        # Platform ask_user_question auto-defaults the first option on timeout.
        # An auto-default is NOT user consent.
        if conf.get("timed_out") or conf.get("auto_default"):
            errors.append("timeout_auto_default_is_not_consent")

    frozen = spec.get("frozen")
    if not isinstance(frozen, dict):
        errors.append("missing_frozen_kernel")
    else:
        cta = frozen.get("cta")
        if not isinstance(cta, dict) or not (
            [x for x in (cta.get("urls") or []) if isinstance(x, str) and x.strip()]
            or [x for x in (cta.get("package_names") or []) if isinstance(x, str) and x.strip()]
        ):
            errors.append("cta_target_not_declared")
        if not isinstance(frozen.get("mute"), dict) or not frozen["mute"].get("fragment"):
            errors.append("mute_gate_not_declared")
        wl = frozen.get("win_lose")
        if not isinstance(wl, dict) or not (wl.get("fragment") or wl.get("declared_unchanged") is True):
            errors.append("win_lose_structure_not_declared")
        # Semantic attestations are advisory only: they never replace the literal
        # CTA / mute / win-lose declarations required above. Validate that the
        # optional evidence_ref is a non-empty string; file binding is done by
        # evidence bind/check when the ref is registered as a file-type check.
        sem = frozen.get("semantic")
        if sem is not None:
            if not isinstance(sem, dict) or sem.get("kind") not in ("semantic", None):
                errors.append("frozen_semantic_must_be_object")
            else:
                ref = sem.get("evidence_ref")
                if ref is not None and (not isinstance(ref, str) or not ref.strip()):
                    errors.append("frozen_semantic_bad_evidence_ref")
                desc = sem.get("description")
                if desc is not None and not isinstance(desc, str):
                    errors.append("frozen_semantic_bad_description")

    if not isinstance(spec.get("outputs", []), list):
        errors.append("outputs_must_be_list")
    dims = spec.get("dimensions")
    if not isinstance(dims, list) or not dims:
        errors.append("no_dimension_selected")
        dims = []

    flat, seen = [], {}
    for di, dim in enumerate(dims):
        if not isinstance(dim, dict) or not dim.get("id"):
            errors.append("dimension_missing_id:%s" % di)
            continue
        if not str(dim.get("intent", "")).strip():
            errors.append("dimension_missing_intent:%s" % dim["id"])
        changes = dim.get("changes")
        if not isinstance(changes, list):
            errors.append("dimension_missing_changes:%s" % dim["id"])
            continue
        if not changes and not str(dim.get("note", "")).strip():
            errors.append("empty_dimension_without_note:%s" % dim["id"])
        for ci, ch in enumerate(changes):
            if not isinstance(ch, dict) or ch.get("kind") not in CHANGE_KINDS:
                errors.append("bad_change_kind:%s/%s" % (dim["id"], ci))
                continue
            kind = ch["kind"]
            item = dict(ch)
            item["id"] = str(ch.get("id") or "%s_c%d" % (dim["id"], ci))
            item["dimension"] = dim["id"]
            if kind == "text":
                if not isinstance(ch.get("find"), str) or not ch["find"]:
                    errors.append("text_missing_find:%s" % item["id"])
                if "replace" not in ch:
                    errors.append("text_missing_replace:%s" % item["id"])
                elif not isinstance(ch["replace"], str):
                    errors.append("text_replace_must_be_string:%s" % item["id"])
                item["expect"] = int(ch.get("expect", 1))
                if item["expect"] < 1:
                    errors.append("text_expect_must_be_positive:%s" % item["id"])
                key = ("text", ch.get("find"))
            elif kind in ("asset", "data_uri"):
                if not isinstance(ch.get("index"), int) or ch["index"] < 0:
                    errors.append("asset_missing_index:%s" % item["id"])
                if not (ch.get("file") or ch.get("replace_with")):
                    errors.append("asset_missing_source:%s" % item["id"])
                if ch.get("file") and not os.path.isfile(resolve(ch["file"], spec_dir)):
                    errors.append("asset_file_missing:%s" % item["id"])
                key = ("asset", ch.get("index"))
            elif kind == "json_path":
                for f in ("container_find", "path"):
                    if not ch.get(f):
                        errors.append("json_path_missing_%s:%s" % (f, item["id"]))
                if "old" not in ch or "new" not in ch:
                    errors.append("json_path_missing_old_new:%s" % item["id"])
                if ch.get("container_find"):
                    try:
                        raw = (base64.b64decode(ch["container_find"]).decode("utf-8")
                               if ch.get("container_kind") == "base64" else ch["container_find"])
                        json.loads(raw)
                    except (ValueError, UnicodeDecodeError, TypeError):
                        errors.append("json_path_container_not_json:%s" % item["id"])
                key = ("json_path", ch.get("container_find"), ch.get("path"))
            elif kind == "resource_hash":
                rec = ch.get("record")
                if not isinstance(rec, dict) or not (rec.get("before") and rec.get("after")):
                    errors.append("resource_hash_missing_record:%s" % item["id"])
                key = ("resource_hash", (rec or {}).get("member") or item["id"])
            else:  # opaque
                if not (ch.get("result_file") or ch.get("content")):
                    errors.append("opaque_missing_result:%s" % item["id"])
                if ch.get("result_file") and not os.path.isfile(resolve(ch["result_file"], spec_dir)):
                    errors.append("opaque_result_file_missing:%s" % item["id"])
                if not str(ch.get("note", "")).strip():
                    errors.append("opaque_missing_note:%s" % item["id"])
                key = ("opaque",)
            if key in seen and ch.get("after_change") != seen[key]:
                errors.append("conflicting_change:%s<->%s" % (seen[key], item["id"]))
            if item["id"] in {c["id"] for c in flat}:
                errors.append("duplicate_change_id:%s" % item["id"])
            if ch.get("after_change") and ch["after_change"] not in {c["id"] for c in flat}:
                errors.append("after_change_not_prior:%s" % item["id"])
            seen[key] = item["id"]
            flat.append(item)

    opaque = [c for c in flat if c["kind"] in OPAQUE_KINDS]
    if len(opaque) > 1:
        errors.append("multiple_opaque_changes_not_supported")
    if opaque and any(c["kind"] in REVERSIBLE_KINDS for c in flat):
        errors.append("mixed_opaque_and_reversible_not_supported")
    guard = frozen_guard_fragments(spec)
    for c in flat:
        if c["kind"] == "text" and any(
                g in str(c.get("find", "")) and g not in str(c.get("replace", ""))
                for g in guard):
            errors.append("frozen_fragment_overwritten:%s" % c["id"])
        if "expected_fragments" in c and not (
                isinstance(c["expected_fragments"], list) and all(
                    isinstance(value, str) and value.strip() for value in c["expected_fragments"])):
            errors.append("expected_fragments_invalid:%s" % c["id"])
    return errors, flat


def frozen_guard_fragments(spec):
    """Fragments that must survive in every artifact: CTA targets, mute, win/lose."""
    fz = spec.get("frozen") or {}
    guard = []
    cta = fz.get("cta") or {}
    if isinstance(cta, dict):
        guard += [x for x in (cta.get("urls") or []) if isinstance(x, str) and x.strip()]
    for key in ("mute", "win_lose", "core_mechanic"):
        v = fz.get(key)
        if isinstance(v, dict) and isinstance(v.get("fragment"), str) and v["fragment"]:
            guard.append(v["fragment"])
    return [g for g in dict.fromkeys(guard) if g]


def _approval_change(change, guards, legacy_exact):
    """Drop output registration that is produced after the user approves the scope."""
    if not isinstance(change, dict):
        return change
    item = {k: v for k, v in change.items() if k not in ("result_file", "content")}
    fragments = item.get("expected_fragments")
    if isinstance(fragments, list):
        extra = [fragment for fragment in fragments if not
                 (isinstance(fragment, str) and fragment in guards)]
        if legacy_exact:
            if fragments and not extra:
                item.pop("expected_fragments")
        elif extra:
            item["expected_fragments"] = extra
        else:
            item.pop("expected_fragments")
    return item


def proposal_payload(spec, spec_dir=None, *, legacy_survey=False, legacy_registration=False,
                     legacy_exact=False, source_sha=None):
    """Bind the declared scope, not a diagnostic sidecar or generated-file path."""
    excluded = {"confirmed"} if legacy_survey else {"confirmed", "audio_survey"}
    payload = {k: v for k, v in spec.items() if k not in excluded}
    source = spec.get("source")
    if spec_dir is not None and isinstance(source, dict):
        path = resolve(source.get("path"), spec_dir)
        payload["source_sha256"] = (source_sha if source_sha is not None else
                                    sha256_file(path) if path and os.path.isfile(path) else None)
    if legacy_registration or not isinstance(payload.get("dimensions"), list):
        return payload
    guards = set(frozen_guard_fragments(spec))
    if not legacy_exact:
        frozen = spec.get("frozen") or {}
        if isinstance(frozen, dict):
            cta = frozen.get("cta")
            for values in (frozen.get("extra_fragments"),
                           cta.get("package_names") if isinstance(cta, dict) else None):
                if isinstance(values, list):
                    guards.update(x for x in values if isinstance(x, str) and x.strip())
    dimensions = []
    for dim in payload["dimensions"]:
        if isinstance(dim, dict) and isinstance(dim.get("changes"), list):
            dim = dict(dim)
            dim["changes"] = [_approval_change(change, guards, legacy_exact) for change in dim["changes"]]
        dimensions.append(dim)
    payload["dimensions"] = dimensions
    return payload


def proposal_hash(spec, spec_dir=None, **kwargs):
    return canonical_hash(proposal_payload(spec, spec_dir, **kwargs))


def valid_qa_scope(spec):
    qa = spec.get("playable_qa")
    return ("playable_qa" not in spec or (isinstance(qa, dict) and set(qa) == {"target"}
                                         and qa.get("target") in ("source", "derived")))


def qa_scope_text(spec):
    qa = spec.get("playable_qa")
    if not qa:
        return ""
    return "；另对%s运行 playable-qa 并输出录屏与独立报告" % (
        "原版" if qa["target"] == "source" else "最终衍生版")


PRESENTATION_CHECKS = ("presentation.visual", "presentation.route", "presentation.audio")
PRESENTATION_BEDS = {"keep": "保留原背景乐", "replace": "替换原背景乐",
                     "add": "新增连续背景乐", "omit": "明确不要背景乐"}
_ASSET_LIST = re.compile(r"\.(png|jpe?g|webp|mp3|wav|ogg|html|json)\b|(?:^|\s)(?:\.\.?/|/|[A-Z]:\\)", re.I)


def presentation_layer_errors(spec):
    """Optional presentation mode. Absent means the general default is unchanged."""
    if "presentation_layer" not in spec:
        return []
    layer = spec.get("presentation_layer")
    if not isinstance(layer, dict) or set(layer) != {"reads", "surfaces", "events", "bed"}:
        return ["presentation_layer_invalid"]
    errors = []
    for key in ("reads", "surfaces", "events"):
        text = layer.get(key)
        if not isinstance(text, str) or not text.strip() or len(text.strip()) > 160:
            errors.append("presentation_layer_incomplete:%s" % key)
        elif _ASSET_LIST.search(text):
            errors.append("presentation_layer_contains_asset_list:%s" % key)
    if not isinstance(layer.get("bed"), str) or layer["bed"] not in PRESENTATION_BEDS:
        errors.append("presentation_layer_bed_invalid")
    return errors


def presentation_sentence(spec):
    if presentation_layer_errors(spec) or "presentation_layer" not in spec:
        return ""
    layer = spec["presentation_layer"]
    return ("表现层只换这些：玩家要读「%s」；主画面改「%s」；在原事件「%s」上换反馈；背景乐：%s。"
            "逐张素材不在这次确认里。" % (
                layer["reads"].strip(), layer["surfaces"].strip(), layer["events"].strip(),
                PRESENTATION_BEDS[layer["bed"]]))


def confirmation_prompt(spec, fingerprint=""):
    tail = "（方案指纹 %s）" % fingerprint if fingerprint else ""
    return ("我分析完你的需求和原始试玩，计划衍生这些维度：%s；内核冻结（核心机制/胜负结构/"
            "CTA 目标/静音门）不变，外围按上述思路改造%s。%s是否同意？不同意请给新要求。%s"
            % ("、".join("%s(%s)" % (d.get("id"), d.get("intent", ""))
                        for d in spec.get("dimensions", []) if isinstance(d, dict)),
               qa_scope_text(spec), presentation_sentence(spec), tail))


_AUDIO_WORK = re.compile(
    r"声音|音频|音色|音效|配乐|音乐|背景乐|音量|音轨|"
    r"(?<![a-z])(?:audio|bgm|sfx|sound(?:track|s)?|music|volume)(?![a-z])", re.I)


def is_audio_dimension(dim):
    if not isinstance(dim, dict):
        return False
    if isinstance(dim.get("audio"), dict) or _AUDIO_WORK.search(str(dim.get("id") or "")):
        return True
    changes = dim.get("changes")
    if isinstance(changes, list) and any(
            isinstance(ch, dict) and (str(ch.get("mime", "")).lower().startswith("audio/")
                or str(ch.get("replace_with", ""))[:11].lower() == "data:audio/"
                or re.search(r"\.(?:mp3|wav|ogg|m4a|aac|flac)$", str(ch.get("file", "")), re.I))
            for ch in changes):
        return True
    for key in ("intent", "note"):
        for clause in re.split(r"[，。；,;\n]+|但是|但|不过|\bbut\b", str(dim.get(key) or ""), flags=re.I):
            if re.search(r"不改|不换|不动|不变|不要改|原样保留|保留原|"
                         r"\b(?:unchanged|untouched|do not change|keep (?:the )?original|"
                         r"keep [^,;]+ as is|retain (?:the )?(?:original )?(?:bgm|music|audio|sfx)|"
                         r"no (?:audio|bgm|sfx|sound) changes)\b", clause, re.I):
                continue
            if _AUDIO_WORK.search(clause):
                return True
    return False


def needs_audio_survey(spec):
    """Sound work in any genre. The frozen mute gate alone does not count."""
    if "presentation_layer" in spec:
        return True
    dims = spec.get("dimensions")
    return isinstance(dims, list) and any(is_audio_dimension(dim) for dim in dims)


def audio_survey_path(spec, spec_dir):
    rel = spec.get("audio_survey")
    return resolve(rel, spec_dir) if isinstance(rel, str) else None


def audio_survey_errors(spec, spec_dir, source_sha):
    if not needs_audio_survey(spec):
        return []
    path = audio_survey_path(spec, spec_dir)
    if not path or not os.path.isfile(path):
        return ["audio_survey_required"]
    try:
        data = load_json(path)
    except (OSError, ValueError, UnicodeError):
        return ["audio_survey_unreadable"]
    if (not isinstance(data, dict) or data.get("command") != "assets.audio-survey"
            or data.get("ok") is not True or data.get("html_visible_only") is not True
            or "classified_bed" not in data or data["classified_bed"] is not None
            or not source_sha or data.get("source_sha256") != source_sha):
        return ["audio_survey_stale"]
    return []


def proposal_preflight(spec, spec_dir=None, source_sha=None):
    """Check plan prerequisites that do not require generated files or approval."""
    errors = []
    if not valid_qa_scope(spec):
        errors.append("invalid_playable_qa_scope")
    source = spec.get("source")
    declared = source.get("path") if isinstance(source, dict) else None
    source_path = resolve(declared, spec_dir) if spec_dir is not None and isinstance(declared, str) else None
    if not source_path or not os.path.isfile(source_path):
        errors.append("source_not_found_before_confirmation")
    frozen = spec.get("frozen")
    if not isinstance(frozen, dict):
        errors.append("missing_frozen_kernel")
    else:
        cta = frozen.get("cta")
        if not isinstance(cta, dict) or not any(
                isinstance(x, str) and x.strip()
                for key in ("urls", "package_names") for x in
                (cta.get(key) if isinstance(cta.get(key), list) else [])):
            errors.append("cta_target_not_declared")
        mute = frozen.get("mute")
        if not isinstance(mute, dict) or not isinstance(mute.get("fragment"), str) or not mute["fragment"]:
            errors.append("mute_gate_not_declared")
        win = frozen.get("win_lose")
        if not isinstance(win, dict) or not (win.get("fragment") or win.get("declared_unchanged") is True):
            errors.append("win_lose_structure_not_declared")
    dims = spec.get("dimensions")
    if not isinstance(dims, list) or not dims:
        errors.append("no_dimension_selected")
    else:
        for i, dim in enumerate(dims):
            if not isinstance(dim, dict) or not dim.get("id") or not str(dim.get("intent", "")).strip():
                errors.append("dimension_missing_id_or_intent:%d" % i)
            elif not isinstance(dim.get("changes"), list):
                errors.append("dimension_missing_changes:%s" % dim["id"])
            elif not dim["changes"] and not str(dim.get("note", "")).strip():
                errors.append("empty_dimension_without_note:%s" % dim["id"])
    if isinstance(frozen, dict) and source_path and os.path.isfile(source_path) and not errors:
        # Report missing witnesses before approval, without printing opaque source bytes.
        original = check_contract(frozen, read_text(source_path))
        errors.extend("frozen_witness_not_in_source:" + item["id"] for item in original["items"]
                      if item.get("out_count") == 0)
    errors.extend(presentation_layer_errors(spec))
    if spec_dir is not None:
        errors.extend(audio_survey_errors(spec, spec_dir, source_sha))
    return errors


def cmd_proposal(opts, pos):
    """Persist the pending proposal so a timed-out ask_user_question can resume."""
    spec_path = need(opts, "spec") or (pos[0] if pos else None)
    if not spec_path or not os.path.isfile(spec_path):
        return fail("spec_not_found", spec=spec_path)
    spec_path = os.path.abspath(spec_path)
    spec_dir = os.path.dirname(spec_path)
    spec = load_json(spec_path)
    if not isinstance(spec, dict):
        return fail("spec_invalid", errors=["spec_must_be_object"])
    declared_source = spec.get("source")
    source_rel = declared_source.get("path") if isinstance(declared_source, dict) else None
    source_path = resolve(source_rel, spec_dir) if isinstance(source_rel, str) else None
    source_sha = sha256_file(source_path) if source_path and os.path.isfile(source_path) else None
    preflight_errors = proposal_preflight(spec, spec_dir, source_sha)
    if preflight_errors:
        return fail("proposal_preflight_failed", errors=preflight_errors)
    h = proposal_hash(spec, spec_dir, source_sha=source_sha)
    dims = [d.get("id") for d in spec.get("dimensions", []) if isinstance(d, dict)]
    prompt = confirmation_prompt(spec, h[:12])
    save = os.path.abspath(need(opts, "save") or os.path.join(spec_dir, "pending_confirmation.json"))
    guard_outputs([save], [spec_path, source_path, audio_survey_path(spec, spec_dir)] +
                  [resolve(ch.get(key), spec_dir) for d in spec.get("dimensions", [])
                   for ch in d.get("changes", []) if isinstance(ch, dict)
                   for key in ("file", "result_file") if ch.get(key)])
    doc = {"ok": True, "command": "proposal", "state": "awaiting_user",
           "created_at": now(), "proposal_sha256": h,
           "spec_path": spec_path, "spec_sha256": sha256_file(spec_path),
           "dimensions": dims, "confirmation_prompt": prompt,
           "timeout_policy": "If the host does not enforce a question timeout <=60s, "
                             "or a card was already used this turn, output the prompt in chat and end the turn. "
                             "Timeout or automatic default is NOT consent.",
           "resume": "on explicit approval of the SAME proposal set confirmed="
                     "{status:approved,by:user,evidence:<chat quote>,timed_out:false,"
                     "auto_default:false,proposal_sha256:<this hash>} then run plan"}
    atomic_write_json(save, doc)
    return emit({"ok": True, "command": "proposal", "state": "awaiting_user",
                 "proposal": save, "proposal_sha256": h, "dimensions": dims,
                 "confirmation_prompt": prompt})


def cmd_plan(opts, pos):
    spec_path = need(opts, "spec") or (pos[0] if pos else None)
    if not spec_path or not os.path.isfile(spec_path):
        return fail("spec_not_found", spec=spec_path)
    spec_path = os.path.abspath(spec_path)
    spec_dir = os.path.dirname(spec_path)
    spec = load_json(spec_path)
    if not isinstance(spec, dict):
        return fail("spec_invalid", errors=["spec_must_be_object"])
    if not valid_qa_scope(spec):
        return fail("invalid_playable_qa_scope")
    layer_errors = presentation_layer_errors(spec)
    if layer_errors:
        return fail("spec_invalid", errors=layer_errors)
    declared_source = spec.get("source")
    source_rel = declared_source.get("path") if isinstance(declared_source, dict) else None
    source_path = resolve(source_rel, spec_dir) if isinstance(source_rel, str) else None
    actual_source = need(opts, "source") or source_path
    if not actual_source or not os.path.isfile(actual_source):
        return fail("source_not_found", source=actual_source)
    source = os.path.abspath(actual_source)
    source_sha = sha256_file(source)
    proposal_source_sha = (source_sha if source_path and os.path.isfile(source_path)
                           and os.path.samefile(source, source_path)
                           else sha256_file(source_path) if source_path and os.path.isfile(source_path) else None)
    survey_errors = audio_survey_errors(spec, spec_dir, source_sha)
    if survey_errors:
        return fail("spec_invalid", errors=survey_errors)
    ph = proposal_hash(spec, spec_dir, source_sha=proposal_source_sha)
    confirmed = spec.get("confirmed")
    declared_ph = confirmed.get("proposal_sha256") if isinstance(confirmed, dict) else None
    confirmation_binding = "text_only"
    if declared_ph:
        accepted = {ph}
        for legacy_survey in ([False, True] if "audio_survey" in spec else [False]):
            for legacy_flags in ({"legacy_registration": True}, {"legacy_exact": True}):
                accepted.add(proposal_hash(spec, spec_dir, legacy_survey=legacy_survey,
                                           source_sha=proposal_source_sha, **legacy_flags))
            if legacy_survey:
                accepted.add(proposal_hash(spec, spec_dir, legacy_survey=True,
                                           source_sha=proposal_source_sha))
        if declared_ph not in accepted:
            return fail("proposal_drift", expected=ph, declared=declared_ph,
                        hint="return to the single confirmation point; re-run proposal")
        if source_sha != proposal_source_sha:
            return fail("source_changed_since_proposal", source=source)
        ph = declared_ph  # Preserve existing delivery-attempt accounting for the approved fingerprint.
        confirmation_binding = "proposal_hash"
    # Expand bulk asset declarations into standard per-URI changes before validation.
    # The bound spec/proposal hashes stay tied to the original declaration file;
    # expansion is a deterministic derivation of it.
    spec, bulk_errors = expand_bulk_assets(spec, spec_dir)
    if bulk_errors:
        return fail("spec_invalid", errors=bulk_errors)
    errors, changes = validate_spec(spec, spec_dir)
    if errors:
        return fail("spec_invalid", errors=errors)

    out_dir = os.path.abspath(need(opts, "out_dir") or _default_work_dir())
    plan_out = os.path.abspath(need(opts, "plan_out") or os.path.join(out_dir, "plan.json"))

    plan = {
        "schema_version": SCHEMA_VERSION,
        "skill_version": SKILL_VERSION,
        "created_at": now(),
        "spec_path": spec_path,
        "spec_sha256": sha256_file(spec_path),
        "source_path": source,
        "source_sha256": source_sha,
        "frozen": spec["frozen"],
        "user_request": spec.get("user_request", ""),
        "confirmed": spec["confirmed"],
        "proposal_sha256": ph,
        "confirmation_binding": confirmation_binding,
        "dimensions": [{"id": d["id"], "intent": d["intent"],
                        "note": d.get("note", ""), "method": d.get("method", "")}
                       for d in spec["dimensions"]],
        "outputs": spec.get("outputs", []),
        "changes": changes,
        "opaque": any(c["kind"] in OPAQUE_KINDS for c in changes),
        "confirmation_prompt": confirmation_prompt(spec),
    }
    inputs = []
    if needs_audio_survey(spec):
        survey = audio_survey_path(spec, spec_dir)
        if survey:
            p = os.path.abspath(survey)
            plan["audio_survey"] = file_record(p)
            inputs.append(p)
    for ch in changes:
        for key in ("file", "result_file"):
            if ch.get(key):
                p = os.path.abspath(resolve(ch[key], spec_dir))
                ch[key] = p
                inputs.append(p)
    for p in spec.get("input_files", []):
        inputs.append(os.path.abspath(resolve(p, spec_dir)))
    plan["input_files"] = [file_record(p) for p in sorted(set(inputs))]
    required = spec.get("required_checks", ["contract", "replay"])
    if not isinstance(required, list) or not required or not all(
            isinstance(x, str) and x for x in required):
        return fail("bad_required_checks")
    if "presentation_layer" in spec:
        required = list(required)
        for item in PRESENTATION_CHECKS:
            if item not in required:
                required.append(item)
    plan["required_checks"] = required
    rebuilt, _, build_errors = rebuild_from_plan(plan, spec_dir)
    if build_errors:
        return fail("plan_rebuild_failed", errors=build_errors)
    if plan["opaque"]:
        frozen_result = check_contract(plan["frozen"], rebuilt, read_text(source))
        # Preserve the legacy declared-unchanged path as unverified, never as pass.
        lost = [item["id"] for item in frozen_result["items"] if not item["ok"] and
                item.get("reason") != "declared_unchanged_without_fragment_needs_user_evidence"]
        if lost:
            return fail("opaque_frozen_contract_failed", items=lost)
    plan["expected_artifact_sha256"] = sha256_bytes(rebuilt.encode("utf-8", "surrogateescape"))
    guard_outputs([plan_out], [source, spec_path, audio_survey_path(spec, spec_dir)] + inputs)
    plan["plan_sha256"] = canonical_hash({k: v for k, v in plan.items() if k != "plan_sha256"})
    atomic_write_json(plan_out, plan)
    return emit({"ok": True, "command": "plan", "plan": plan_out,
                 "plan_sha256": plan["plan_sha256"], "source_sha256": plan["source_sha256"],
                 "proposal_sha256": ph, "confirmation_binding": confirmation_binding,
                 "dimensions": [d["id"] for d in plan["dimensions"]],
                 "change_count": len(changes), "opaque": plan["opaque"]})


# -------------------------------------------------------------------- apply
def _set_json_path(obj, path, old, new):
    parts = str(path).split(".")
    cur = obj
    for p in parts[:-1]:
        cur = cur[int(p)] if isinstance(cur, list) else cur[p]
    last = parts[-1]
    key = int(last) if isinstance(cur, list) else last
    if cur[key] != old:
        return False
    cur[key] = new
    return True


def _new_data_uri(ch, plan_dir):
    if ch.get("replace_with"):
        return ch["replace_with"], "declared_string"
    p = resolve(ch["file"], plan_dir)
    raw = read_bytes(p)
    mime = ch.get("mime") or mimetypes.guess_type(p)[0] or "image/png"
    return "data:%s;base64,%s" % (mime, base64.b64encode(raw).decode("ascii")), p


def apply_changes(source_text, changes, plan_dir):
    """Return (text, receipts, errors)."""
    text, receipts, errors = source_text, [], []
    opaque = [c for c in changes if c["kind"] in OPAQUE_KINDS]
    if opaque:
        ch = opaque[0]
        result = (ch["content"] if ch.get("content") is not None
                  else read_text(resolve(ch["result_file"], plan_dir)))
        for other in changes:
            if other["kind"] == "resource_hash":
                receipts.append({"id": other["id"], "kind": "resource_hash",
                                 "status": "recorded", "record": other["record"]})
        receipts.append({"id": ch["id"], "kind": ch["kind"], "status": "opaque_applied",
                         "note": ch.get("note", ""),
                         "result_file": resolve(ch.get("result_file"), plan_dir),
                         "before_sha256": sha256_bytes(source_text.encode("utf-8", "surrogateescape")),
                         "after_sha256": sha256_bytes(result.encode("utf-8", "surrogateescape"))})
        return result, receipts, errors

    for ch in changes:
        rid = ch["id"]
        if ch["kind"] == "text":
            cnt = text.count(ch["find"])
            if cnt != ch.get("expect", 1):
                errors.append({"id": rid, "error": "expect_mismatch",
                               "expected": ch.get("expect", 1), "found": cnt})
                continue
            text = text.replace(ch["find"], ch["replace"])
            receipts.append({"id": rid, "kind": "text", "status": "applied",
                             "find_sha256": sha256_bytes(ch["find"].encode("utf-8")),
                             "replace_sha256": sha256_bytes(str(ch["replace"]).encode("utf-8")),
                             "occurrences": cnt})
        elif ch["kind"] in ("asset", "data_uri"):
            matches = list(DATA_URI_RE.finditer(text))
            idx = ch["index"]
            if idx >= len(matches):
                errors.append({"id": rid, "error": "asset_index_out_of_range",
                               "index": idx, "available": len(matches)})
                continue
            m = matches[idx]
            try:
                new_uri, source = _new_data_uri(ch, plan_dir)
            except OSError as e:
                errors.append({"id": rid, "error": "asset_unreadable", "detail": str(e)})
                continue
            before_raw = base64.b64decode(m.group(3) + "=" * (-len(m.group(3)) % 4))
            after_b64 = new_uri.split("base64,", 1)[-1]
            try:
                after_raw = base64.b64decode(after_b64 + "=" * (-len(after_b64) % 4))
            except (ValueError, TypeError):
                # `replace_with` may be an arbitrary string, not a data URI.
                after_raw = new_uri.encode("utf-8", "surrogateescape")
            text = text[:m.start()] + new_uri + text[m.end():]
            receipts.append({"id": rid, "kind": ch["kind"], "status": "applied",
                             "index": idx, "source": source,
                             "before_sha256": sha256_bytes(before_raw),
                             "after_sha256": sha256_bytes(after_raw),
                             "before_uri": m.group(0)})
        elif ch["kind"] == "json_path":
            container = ch["container_find"]
            if text.count(container) != 1:
                errors.append({"id": rid, "error": "container_not_unique",
                               "count": text.count(container)})
                continue
            is_b64 = ch.get("container_kind") == "base64"
            try:
                raw = base64.b64decode(container).decode("utf-8") if is_b64 else container
                obj = json.loads(raw)
                if not _set_json_path(obj, ch["path"], ch["old"], ch["new"]):
                    errors.append({"id": rid, "error": "json_path_old_mismatch"})
                    continue
                new_raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
                new_container = base64.b64encode(new_raw.encode("utf-8")).decode("ascii") if is_b64 else new_raw
            except (ValueError, KeyError, IndexError, TypeError) as e:
                errors.append({"id": rid, "error": "json_path_failed", "detail": str(e)})
                continue
            text = text.replace(container, new_container, 1)
            receipts.append({"id": rid, "kind": "json_path", "status": "applied",
                             "path": ch["path"], "before_container": container,
                             "after_container": new_container})
        elif ch["kind"] == "resource_hash":
            receipts.append({"id": rid, "kind": "resource_hash", "status": "recorded",
                             "record": ch["record"]})
    return text, receipts, errors


def cmd_apply(opts, pos):
    plan_path = need(opts, "plan") or (pos[0] if pos else None)
    if not plan_path or not os.path.isfile(plan_path):
        return fail("plan_not_found", plan=plan_path)
    plan_path = os.path.abspath(plan_path)
    plan_dir = os.path.dirname(plan_path)
    plan = checked_plan(plan_path)
    src = plan["source_path"]
    out = os.path.abspath(need(opts, "out") or os.path.join(_default_output_dir(), "derived.html"))
    run_dir = os.path.abspath(need(opts, "run_dir") or _default_work_dir())
    receipt_path = os.path.join(run_dir, "apply_receipt.json")
    guard_outputs([out, receipt_path], plan_inputs(plan, plan_path))
    text, receipts, errors = rebuild_from_plan(plan, plan_dir)
    if errors:
        return fail("apply_failed", errors=errors)
    if sha256_bytes(text.encode("utf-8", "surrogateescape")) != plan["expected_artifact_sha256"]:
        return fail("expected_artifact_mismatch")
    atomic_write_text(out, text)
    receipt = {"ok": True, "created_at": now(), "plan": plan_path,
               "plan_sha256": plan["plan_sha256"], "source_sha256": plan["source_sha256"],
               "out": out, "out_sha256": sha256_file(out),
               "opaque": plan.get("opaque", False), "receipts": receipts}
    atomic_write_json(os.path.join(run_dir, "apply_receipt.json"), receipt)
    return emit({"ok": True, "command": "apply", "out": out,
                 "out_sha256": receipt["out_sha256"], "applied": len(receipts),
                 "opaque": plan.get("opaque", False), "receipt": os.path.join(run_dir, "apply_receipt.json")})


def rebuild_from_plan(plan, plan_dir):
    return apply_changes(read_text(plan["source_path"]), plan["changes"], plan_dir)


def cmd_replay(opts, pos):
    plan_path = need(opts, "plan")
    out = need(opts, "out")
    if not plan_path or not out:
        return fail("missing_args", usage=USAGE["replay"])
    plan = checked_plan(os.path.abspath(plan_path))
    plan_dir = os.path.dirname(os.path.abspath(plan_path))
    out_text = read_text(out)
    rebuilt, _, errors = rebuild_from_plan(plan, plan_dir)
    if errors:
        return fail("replay_rebuild_failed", errors=errors)
    result = replay_result(plan, out_text, rebuilt, binding(plan, out))
    save_result(need(opts, "save"), result, plan, plan_path, out)
    return emit(result, 0 if result["ok"] else 2)


def replay_result(plan, out_text, rebuilt, current):
    forward = rebuilt == out_text
    non_reversible = [c["id"] for c in plan["changes"] if c["kind"] in OPAQUE_KINDS | EVIDENCE_ONLY_KINDS]
    return {"ok": forward, "command": "replay",
            "forward_byte_exact": forward, "reverse_byte_exact": None,
            "non_reversible": non_reversible, "semantic_proof": False, **current,
            "note": "exact forward rebuild; independent inverse not performed; gameplay semantics not proven"}


# ------------------------------------------------------------------- contract
def check_contract(frozen, out_text, source_text=None):
    items = []

    def frag(label, value, required=True):
        if not isinstance(value, str) or not value:
            if required:
                items.append({"id": label, "ok": False, "reason": "not_declared"})
            return
        oc = out_text.count(value)
        sc = source_text.count(value) if source_text is not None else None
        ok = oc > 0 and (sc is None or oc == sc)
        items.append({"id": label, "ok": ok, "out_count": oc,
                      "source_count": sc, "fragment_sha256": sha256_bytes(value.encode("utf-8"))})

    cta = frozen.get("cta") or {}
    for i, u in enumerate(cta.get("urls") or []):
        frag("cta_url_%d" % i, u)
    for i, p in enumerate(cta.get("package_names") or []):
        frag("cta_package_%d" % i, p)
    frag("mute_gate", (frozen.get("mute") or {}).get("fragment"))
    wl = frozen.get("win_lose") or {}
    if wl.get("fragment"):
        frag("win_lose_structure", wl["fragment"])
    else:
        items.append({"id": "win_lose_structure", "ok": False,
                      "reason": "declared_unchanged_without_fragment_needs_user_evidence"})
    if (frozen.get("core_mechanic") or {}).get("fragment"):
        frag("core_mechanic", frozen["core_mechanic"]["fragment"])
    for i, f in enumerate(frozen.get("extra_fragments") or []):
        frag("extra_%d" % i, f)
    cta_items = [x for x in items if x["id"].startswith("cta_")]
    mute_items = [x for x in items if x["id"] == "mute_gate"]
    # A semantic attestation is displayed as a main-agent judgement. It is never
    # folded into `ok` or the literal freeze flags: those stay byte-based only.
    sem = frozen.get("semantic")
    attestations = []
    if isinstance(sem, dict) and sem.get("description"):
        attestations.append({
            "id": "frozen_semantic",
            "description": sem.get("description"),
            "status": "main_agent_attested",
            "evidence_ref": sem.get("evidence_ref"),
            "literal_match": None,
            "auto_pass": False,
        })
    return {"ok": all(x["ok"] for x in items), "items": items,
            "semantic_attestations": attestations,
            "cta_target_frozen": bool(cta_items) and all(x["ok"] for x in cta_items),
            "mute_gate_frozen": bool(mute_items) and all(x["ok"] for x in mute_items)}


def cmd_contract(opts, pos):
    plan_path = need(opts, "plan")
    out = need(opts, "out")
    if not plan_path or not out:
        return fail("missing_args", usage=USAGE["contract"])
    plan = checked_plan(os.path.abspath(plan_path))
    plan_dir = os.path.dirname(os.path.abspath(plan_path))
    src = need(opts, "source") or plan["source_path"]
    if not os.path.isfile(src) or not os.path.samefile(src, plan["source_path"]):
        return fail("source_not_bound_to_plan")
    source_text = read_text(src)
    res = check_contract(plan["frozen"], read_text(out), source_text)
    res.update({"command": "contract", **binding(plan, out)})
    save_result(need(opts, "save"), res, plan, plan_path, out, [src])
    return emit(res, 0 if res["ok"] else 2)


# --------------------------------------------------------------------- verify
def cmd_verify(opts, pos):
    plan_path = need(opts, "plan")
    out = need(opts, "out")
    if not plan_path or not out:
        return fail("missing_args", usage=USAGE["verify"])
    plan = checked_plan(os.path.abspath(plan_path))
    plan_dir = os.path.dirname(os.path.abspath(plan_path))
    out_text = read_text(out)
    src_text = read_text(plan["source_path"])
    contract = check_contract(plan["frozen"], out_text, src_text)

    rebuilt, receipts, errors = rebuild_from_plan(plan, plan_dir)
    res = verify_result(plan, out_text, contract, rebuilt, receipts, errors, binding(plan, out))
    save_result(need(opts, "save"), res, plan, plan_path, out)
    return emit(res, 0 if res["ok"] else 2)


def verify_result(plan, out_text, contract, rebuilt, receipts, errors, current):
    declared = [{"id": c["id"], "kind": c["kind"],
                 "ok": any(r["id"] == c["id"] for r in receipts)}
                for c in plan["changes"]]
    problems = list(errors) + ["change_not_applied:%s" % d["id"]
                               for d in declared if not d["ok"]]
    undeclared_diff = rebuilt != out_text or current["artifact_sha256"] != plan["expected_artifact_sha256"]
    diff_scope = "exact_forward_rebuild_whole_file"

    return {"ok": contract["ok"] and not problems and not undeclared_diff,
           "command": "verify", **current, "frozen_kernel": contract,
           "declared_changes": declared, "problems": problems,
           "undeclared_diff": undeclared_diff, "diff_scope": diff_scope,
           "semantic_proof": False,
           "note": "exact declared artifact + frozen fragments; gameplay semantics not proven"}


def cmd_static_gates(opts, pos):
    """Run the same four gates with one checked plan and exact forward rebuild."""
    plan_path, out = need(opts, "plan"), need(opts, "out")
    if not plan_path or not out or pos or set(opts) - {"plan", "out", "run_dir"}:
        return fail("invalid_static_gate_args", usage=USAGE["static-gates"])
    from guard import guard_result

    plan_path = os.path.abspath(plan_path)
    plan_file_sha = sha256_file(plan_path)
    plan = load_json(plan_path)
    run_dir = os.path.abspath(need(opts, "run_dir") or _default_work_dir())
    paths = {name: os.path.join(run_dir, name + ".json")
             for name in ("replay", "verify", "contract", "guard")}
    guard_outputs(list(paths.values()), plan_inputs(plan, plan_path) + [out])
    try:
        previous_guard = load_json(paths["guard"])
    except (OSError, ValueError):
        previous_guard = None
    for name, path in paths.items():
        # A terminated run must not silently pick up a previous passing file.
        atomic_write_json(path, {"ok": False, "command": name, "status": "not_performed"})
    if not os.path.isfile(out):
        return fail("artifact_not_found", path=os.path.abspath(out))
    started = time.monotonic()
    stage("static gates: validate plan and rebuild")
    plan, source_text, rebuilt, receipts = checked_plan(plan_path, plan=plan, with_rebuild=True)
    out_text = read_text(out)
    out_bytes = out_text.encode("utf-8", "surrogateescape")
    current = binding(plan, out)
    if sha256_bytes(out_bytes) != current["artifact_sha256"]:
        return fail("static_inputs_changed")
    contract = check_contract(plan["frozen"], out_text, source_text)
    results = {
        "replay": replay_result(plan, out_text, rebuilt, current),
        "verify": verify_result(plan, out_text, contract, rebuilt, receipts, [], current),
        "contract": {**contract, "command": "contract", **current},
        "guard": guard_result({}, source_text, out_text, len(source_text.encode("utf-8", "surrogateescape")),
                              len(out_bytes), current, previous=previous_guard,
                              cta_urls=plan["frozen"]["cta"].get("urls") or ()),
    }
    if (sha256_file(plan_path) != plan_file_sha or binding(plan, out) != current
            or sha256_file(plan["source_path"]) != plan["source_sha256"]
            or sha256_file(plan["spec_path"]) != plan["spec_sha256"]
            or records_changed(plan["input_files"])):
        return fail("static_inputs_changed")
    states = {}
    for name, res in results.items():
        atomic_write_json(paths[name], res)
        states[name] = {"path": paths[name], "status": res.get("status", "passed" if res["ok"] else "failed")}
    passed = all(row["status"] == "passed" for row in states.values())
    return emit({"ok": passed, "command": "static-gates", "states": states, **current,
                 "elapsed_ms": int((time.monotonic() - started) * 1000),
                 **({} if passed else {"error": "static_gates_not_passed"})}, 0 if passed else 2)


# ------------------------------------------------------------------- evidence
ARTIFACT_DEPENDENT_COMMANDS = {
    "assets.check", "assets.compare", "flow.paths", "guide.check", "instances.validate",
    "parameters.check", "presentation.check", "guard",
    "browser.screenshot", "browser.replay", "browser.anim", "browser.cta",
    "browser.audio", "browser.qa", "browser.story",
} | set(PRESENTATION_CHECKS)


def machine_evidence_failure(path, artifact_sha256, current=None):
    """Reject a passing checklist item backed by a failed/stale JSON check."""
    if not path.lower().endswith(".json"):
        return None
    try:
        check = load_json(path)
    except (OSError, ValueError, UnicodeError):
        return "invalid_check_json"
    if not isinstance(check, dict) or ("ok" not in check and "status" not in check):
        return "unverified_check_result"
    if (check.get("profile") in ("iterate", "baseline")
            or str(check.get("schema", "")).startswith("playable-qa-")):
        return "observation_not_gate_evidence"
    if check.get("profile") == "delivery" and current is not None and check.get("bound_to") != current:
        return "stale_check_result"
    if check.get("ok") is False or check.get("status") in ("failed", "not_performed", "draft"):
        return "failed_check_result"
    if check.get("command") == "browser.cta" and (
            check.get("profile") != "delivery"
            or check.get("cta_navigation") not in ("same_page", "host_controlled")):
        return "observation_not_gate_evidence"
    if check.get("ok") is not True and check.get("status") not in ("passed", "checks_passed_pending_user_acceptance"):
        return "unverified_check_result"
    if check.get("artifact_sha256") is not None and check["artifact_sha256"] != artifact_sha256:
        return "stale_check_result"
    if check.get("command") in PRESENTATION_CHECKS:
        refs = check.get("review_inputs")
        if (not isinstance(refs, list) or not refs
                or not all(isinstance(r, dict) and isinstance(r.get("path"), str)
                           and isinstance(r.get("sha256"), str) for r in refs)):
            return "unverified_check_result"
        if (current and any(check.get(k) != v for k, v in current.items())) or records_changed(refs):
            return "stale_check_result"
    if check.get("command") in ARTIFACT_DEPENDENT_COMMANDS and not check.get("artifact_sha256"):
        return "unverified_check_result"
    # V4 asset handoff: a static-PNG bundle with no approved review must not
    # prop up a passed check. This is an evidence-level gate, not a change to
    # the three-state/report thresholds.
    if check.get("requires_human_review") is True:
        return "needs_human_review"
    return None


def has_required_machine_evidence(check_id, refs, current):
    for ref in refs:
        path = ref.get("path")
        if not path or not path.lower().endswith(".json") or not os.path.isfile(path):
            continue
        try:
            result = load_json(path)
        except (ValueError, OSError):
            continue
        if (isinstance(result, dict) and result.get("ok") is True
                and result.get("command") == check_id
                and result.get("artifact_sha256") == current["artifact_sha256"]
                and (check_id not in {"contract", "replay", *PRESENTATION_CHECKS}
                     or result.get("plan_sha256") == current["plan_sha256"])):
            return True
    return False


def cmd_evidence(opts, pos):
    action = pos[0] if pos else None
    plan_path = need(opts, "plan")
    out = need(opts, "out")
    ev_path = need(opts, "evidence")
    if action not in ("bind", "check") or not plan_path or not out or not ev_path:
        return fail("missing_args", usage=USAGE["evidence"])
    plan_path = os.path.abspath(plan_path)
    plan_dir = os.path.dirname(plan_path)
    ev_path = os.path.abspath(resolve(ev_path, plan_dir))
    plan = checked_plan(plan_path)
    spec_path = plan["spec_path"]
    current = binding(plan, out)
    if action == "bind" and current["artifact_sha256"] != plan["expected_artifact_sha256"]:
        return fail("artifact_changed_since_plan")
    if action == "bind" and read_text(out) != rebuild_from_plan(plan, plan_dir)[0]:
        return fail("artifact_not_exact_plan_rebuild")

    if action == "bind":
        checks_path = need(opts, "checks")
        if not checks_path:
            return fail("checks_required", usage=USAGE["evidence"])
        checks = load_json(os.path.abspath(resolve(checks_path, plan_dir)))
        if not isinstance(checks, list) or not checks:
            return fail("empty_checklist")
        base = os.path.dirname(os.path.abspath(resolve(checks_path, plan_dir)))
        guard_outputs([ev_path], plan_inputs(plan, plan_path) + [out, os.path.abspath(resolve(checks_path, plan_dir))])
        presentation_dir = need(opts, "presentation_dir")
        presentation_pending = {}
        if presentation_dir:
            directory = os.path.abspath(resolve(presentation_dir, plan_dir))
            for name in PRESENTATION_CHECKS:
                if name not in plan["required_checks"]:
                    continue
                existing = [i for i, c in enumerate(checks) if isinstance(c, dict) and c.get("id") == name]
                if len(existing) > 1 or (existing and checks[existing[0]].get("status") != "not_performed"):
                    continue
                path = os.path.join(directory, name + ".json")
                reason = "review_result_missing"
                if os.path.isfile(path):
                    reason = machine_evidence_failure(path, current["artifact_sha256"], current)
                    if not reason and not has_required_machine_evidence(name, [{"path": path}], current):
                        reason = "review_result_command_mismatch"
                if reason:
                    presentation_pending[name] = reason
                    continue
                item = {"id": name, "status": "passed", "evidence": [path]}
                if existing:
                    checks[existing[0]] = item
                else:
                    checks.append(item)
        bound, missing, seen_ids = [], [], set()
        for c in checks:
            if not isinstance(c, dict) or not c.get("id") or not c.get("status"):
                return fail("bad_check_item", item=c)
            if c["status"] not in ("passed", "failed", "not_performed"):
                return fail("bad_check_status", item=c)
            if c["id"] in seen_ids:
                return fail("duplicate_check_id", id=c["id"])
            seen_ids.add(c["id"])
            refs = []
            for r in (c.get("evidence") or []):
                if isinstance(r, dict):
                    refs.append({"inline": True, "sha256": canonical_hash(r)})
                    continue
                p = os.path.abspath(resolve(str(r), base))
                if not os.path.isfile(p):
                    missing.append(p)
                    continue
                refs.append({"path": p, "sha256": sha256_file(p)})
            if c["status"] == "passed" and not any("path" in r for r in refs):
                return fail("passed_check_requires_file_evidence", id=c["id"])
            if c["status"] == "passed":
                for ref in refs:
                    if ref.get("path"):
                        reason = machine_evidence_failure(ref["path"], current["artifact_sha256"], current)
                        if reason:
                            return fail(reason, id=c["id"], evidence=ref["path"])
                if (c["id"] in plan["required_checks"]
                        and not has_required_machine_evidence(c["id"], refs, current)):
                    return fail("required_check_without_matching_machine_evidence", id=c["id"])
            bound.append({"id": c["id"], "status": c["status"], "refs": refs,
                          "required": c["id"] in plan["required_checks"],
                          "note": c.get("note", "")})
        if missing:
            return fail("evidence_file_missing", files=missing)
        spec_dir = os.path.dirname(spec_path)
        assets = []
        for ch in plan["changes"]:
            if ch["kind"] in ("asset", "data_uri") and ch.get("file"):
                p = resolve(ch["file"], spec_dir)
                assets.append({"id": ch["id"], "path": p, "sha256": sha256_file(p)})
        matrix_path = need(opts, "outputs")
        matrix = (load_json(os.path.abspath(resolve(matrix_path, plan_dir)))
                  if matrix_path else (load_json(spec_path).get("outputs") or []))
        outputs = []
        for o in matrix:
            p = resolve(o.get("file"), spec_dir)
            if p and os.path.isfile(p):
                outputs.append({"id": o.get("id"), "file": p, "sha256": sha256_file(p),
                                "dimension_values": o.get("dimension_values", {})})
            else:
                outputs.append({"id": o.get("id"), "file": p, "sha256": None})
        traj = need(opts, "trajectory")
        traj_rec = None
        if traj:
            tp = os.path.abspath(resolve(traj, plan_dir))
            if not os.path.isfile(tp):
                return fail("evidence_file_missing", files=[tp])
            try:
                traj_obj = load_json(tp)
            except (ValueError, UnicodeError):
                return fail("invalid_trajectory_json", files=[tp])
            if not isinstance(traj_obj, dict) or traj_obj.get("artifact_sha256") != current["artifact_sha256"]:
                return fail("trajectory_artifact_mismatch", files=[tp])
            if traj_obj.get("profile") == "iterate":
                return fail("observation_not_gate_evidence", files=[tp])
            if traj_obj.get("profile") == "delivery" and traj_obj.get("bound_to") != current:
                return fail("delivery_trajectory_binding_mismatch", files=[tp])
            traj_rec = {"path": tp, "sha256": sha256_file(tp)}
        guard_outputs([ev_path], [matrix_path and resolve(matrix_path, plan_dir),
                                  traj_rec and traj_rec["path"]] +
                      [r["path"] for c in bound for r in c["refs"] if r.get("path")] +
                      [o["file"] for o in outputs if o.get("file")])
        ev = {"ok": True, "created_at": now(), "bound_to": current,
              "source_sha256": plan["source_sha256"], "assets": assets,
              "checks": bound, "outputs": outputs, "trajectory": traj_rec,
              "env": env_info(), "user_accepted": "NOT VERIFIED"}
        atomic_write_json(ev_path, ev)
        return emit({"ok": True, "command": "evidence.bind", "evidence": ev_path,
                     "checks": len(bound), "bound_to": current,
                     "presentation_pending": presentation_pending,
                     "note": "evidence is bound to the current artifact hash"})

    # check
    ev = load_json(ev_path)
    stale = [k for k, v in current.items()
             if v is not None and (ev.get("bound_to") or {}).get(k) != v]
    if ev.get("user_accepted") not in (None, False, "NOT VERIFIED") and not ev.get("user_statement"):
        return fail("acceptance_cannot_be_self_declared")
    bad_refs = [r.get("path") for c in ev.get("checks", [])
                for r in c.get("refs", []) if r.get("path") and
                (not os.path.isfile(r["path"]) or sha256_file(r["path"]) != r.get("sha256"))]
    bad_assets = records_changed(ev.get("assets") or [])
    trajectory = ev.get("trajectory")
    bad_trajectory = bool(trajectory and records_changed([trajectory]))
    statuses = {c.get("id"): c.get("status") for c in ev.get("checks", [])}
    bad_check_results = [{"id": c.get("id"), "path": r["path"], "reason": reason}
                         for c in ev.get("checks", []) if c.get("status") == "passed"
                         for r in c.get("refs", []) if r.get("path") and os.path.isfile(r["path"])
                         if (reason := machine_evidence_failure(r["path"], current["artifact_sha256"], current))]
    missing_required = [x for x in plan["required_checks"] if not any(
        c.get("id") == x and c.get("status") == "passed"
        and has_required_machine_evidence(x, c.get("refs", []), current)
        for c in ev.get("checks", []))]
    bad_outputs = []
    for o in ev.get("outputs") or []:
        p = resolve(o.get("file"), os.path.dirname(ev_path))
        if not p or not os.path.isfile(p) or sha256_file(p) != o.get("sha256"):
            bad_outputs.append(o.get("file"))
    report_path = need(opts, "report")
    stale_report = False
    if report_path:
        rp = os.path.abspath(resolve(report_path, os.path.dirname(ev_path)))
        if os.path.isfile(rp):
            report = load_json(rp)
            stale_report = (report.get("artifact_sha256") != current["artifact_sha256"] or
                            report.get("plan_sha256") != current["plan_sha256"] or
                            report.get("status") != "checks_passed_pending_user_acceptance" or
                            not report.get("checks_passed") or not report.get("build_ok"))
        else:
            stale_report = True
    ok = (not stale and not bad_outputs and not bad_refs and not bad_assets
          and not bad_check_results and not bad_trajectory and not missing_required
          and not stale_report and bool(statuses) and "failed" not in statuses.values())
    reference_records = [r for c in ev.get("checks", []) for r in c.get("refs", []) if r.get("path")]
    review_inputs = []
    if ok:
        for ref in (r for c in ev.get("checks", []) if c.get("status") == "passed"
                    for r in c.get("refs", []) if r.get("path")):
            if ref["path"].lower().endswith(".json"):
                check_result = load_json(ref["path"])
                if isinstance(check_result, dict) and check_result.get("command") in PRESENTATION_CHECKS:
                    review_inputs.extend(check_result["review_inputs"])
    res = {"ok": ok, "command": "evidence.check", "current": current,
           "stale": stale, "bad_outputs": bad_outputs, "bad_refs": bad_refs,
           "bad_assets": bad_assets, "bad_check_results": bad_check_results,
           "bad_trajectory": bad_trajectory,
           "missing_required": missing_required, "stale_report": stale_report,
           "checks": [{"id": c["id"], "status": c["status"],
                       "required": c["id"] in plan["required_checks"]} for c in ev.get("checks", [])],
           "user_accepted": "NOT VERIFIED", "evidence_file": ev_path,
           "evidence_sha256": sha256_file(ev_path),
           "reference_records": reference_records + review_inputs + ev.get("assets", []) +
                                ([trajectory] if trajectory else []) +
                                [{"path": o["file"], "sha256": o["sha256"]}
                                 for o in ev.get("outputs", []) if o.get("file")]}
    res.update(current)
    save_result(need(opts, "save"), res, plan, plan_path, out,
                [ev_path] + [ref["path"] for ref in reference_records + review_inputs])
    return emit(res, 0 if ok else 2)


# --------------------------------------------------------------------- report
def cmd_report(opts, pos):
    plan_path = need(opts, "plan")
    out = need(opts, "out")
    if not plan_path or not out:
        return fail("missing_args", usage=USAGE["report"])
    plan_path = os.path.abspath(plan_path)
    # A missing --plan path cannot prove that no plan or other evidence exists:
    # the caller may simply have mistyped its path. Fail closed without asserting
    # the agent intentionally bypassed the toolkit or that checks never ran.
    if not os.path.isfile(plan_path):
        if not os.path.isfile(os.path.abspath(out)):
            return fail("artifact_not_found")
        res = {"ok": False, "command": "report", "status": "draft",
               "toolkit_bypassed": None, "evidence_chain_state": "not_checked",
               "build_ok": False, "checks_passed": False,
               "blocking_reasons": ["plan_not_found_at_path"],
               "plan_path": plan_path,
               "artifact_sha256": sha256_file(os.path.abspath(out)),
               "states": {"replay": "unknown", "verify": "unknown",
                          "contract": "unknown", "evidence_check": "unknown",
                          "guard": "unknown"},
               "user_accepted": "NOT VERIFIED",
               "note": "no plan at supplied path; provide the actual plan to verify this artifact"}
        return emit(res, 2)
    plan = checked_plan(plan_path)
    plan_dir = os.path.dirname(plan_path)
    run_dir = os.path.abspath(need(opts, "run_dir") or _default_work_dir())
    current = binding(plan, out)
    report_md = os.path.join(run_dir, "GATE_REPORT.md")
    report_json = os.path.join(run_dir, "report.json")
    state_paths = [os.path.abspath(resolve(need(opts, key) or
                   os.path.join(run_dir, name + ".json"), plan_dir))
                   for name, key in (("replay", "replay"), ("verify", "verify"),
                                     ("contract", "contract"), ("evidence_check", "evidence_check"),
                                     ("guard", "guard"))]
    guard_outputs([report_md, report_json], plan_inputs(plan, plan_path) + [out,
                  os.path.join(run_dir, "apply_receipt.json")] + state_paths)

    def state(name, key):
        p = need(opts, key) or os.path.join(run_dir, "%s.json" % name)
        p = os.path.abspath(resolve(p, plan_dir))
        return load_json(p) if os.path.isfile(p) else None

    replay = state("replay", "replay")
    verify = state("verify", "verify")
    contract = state("contract", "contract")
    evcheck = state("evidence_check", "evidence_check")
    if isinstance(evcheck, dict):
        deps = [evcheck.get("evidence_file")]
        deps += [r.get("path") for r in evcheck.get("reference_records") or [] if isinstance(r, dict)]
        guard_outputs([report_md, report_json], [p for p in deps if isinstance(p, str) and p])
    guard = state("guard", "guard")
    if guard is not None and guard.get("command") != "guard":
        guard = {"ok": False, "command": guard.get("command"), "status": "invalid"}
    receipt_path = os.path.join(run_dir, "apply_receipt.json")
    receipt = load_json(receipt_path) if os.path.isfile(receipt_path) else None
    artifact = current["artifact_sha256"]
    build_ok = bool(receipt and receipt.get("ok") and receipt.get("out_sha256") == artifact
                    and receipt.get("plan_sha256") == plan["plan_sha256"]
                    and artifact == plan["expected_artifact_sha256"]
                    and replay and replay.get("ok") and replay.get("forward_byte_exact"))
    # guard (static regression vs the original) is a mandatory state since 4.2.0.
    states = {"replay": replay, "verify": verify, "contract": contract,
              "evidence_check": evcheck, "guard": guard}
    ev_checks = (evcheck or {}).get("checks", [])
    failed_checks = [c["id"] for c in ev_checks if c.get("status") == "failed"]
    passed_checks = sum(1 for c in ev_checks if c.get("status") == "passed")
    missing_required = [x for x in plan["required_checks"] if not any(
        c.get("id") == x and c.get("status") == "passed" for c in ev_checks)]
    blocking = []
    if not build_ok:
        blocking.append("build_or_replay_not_current")
    if any(not s or s.get("ok") is not True or s.get("command") != name.replace("_", ".")
           or any(s.get(k) != v for k, v in current.items()) for name, s in states.items()):
        blocking.append("state_missing_failed_or_stale")
    if guard is None or guard.get("status") == "not_performed":
        blocking.append("guard_not_performed")
    elif guard.get("status") == "invalid":
        blocking.append("guard_result_invalid")
    elif guard.get("ok") is not True or guard.get("status") == "failed":
        blocking.append("guard_failed")
    elif guard.get("requires_human_review") or guard.get("status") != "passed":
        blocking.append("guard_needs_human")
    if evcheck and (not evcheck.get("evidence_file") or
                    not os.path.isfile(evcheck["evidence_file"]) or
                    sha256_file(evcheck["evidence_file"]) != evcheck.get("evidence_sha256") or
                    records_changed(evcheck.get("reference_records", []))):
        blocking.append("evidence_or_reference_changed")
    if failed_checks or missing_required:
        blocking.append("checklist_failed_or_required_not_passed")
    if not passed_checks:
        blocking.append("checklist_has_no_passed_items")
    checks_passed = not blocking
    status = "checks_passed_pending_user_acceptance" if (build_ok and checks_passed) else "draft"
    # Dimensions registered with no changes carry no machine evidence. Surface
    # them as unverified rather than silently implying the dimension was proven.
    changed_dims = {c.get("dimension") for c in plan.get("changes", [])
                    if isinstance(c, dict) and c.get("dimension")}
    unverified_dimensions = [d.get("id") for d in plan.get("dimensions", [])
                             if isinstance(d, dict) and d.get("id") not in changed_dims]
    res = {"ok": True, "command": "report", "status": status,
           "build_ok": build_ok, "checks_passed": checks_passed,
           "failed_checks": failed_checks, "missing_required": missing_required, "blocking_reasons": blocking,
           "checks_summary": {"passed": passed_checks,
                              "failed": len(failed_checks),
                              "total": len(ev_checks)},
           "confirmation_binding": plan.get("confirmation_binding", "text_only"),
           "unverified_dimensions": unverified_dimensions,
           "semantic_attestations": (contract or {}).get("semantic_attestations", []),
           "semantic_proof_note": "semantic attestations are advisory; literal checks decide ok",
           "states": {name: "performed" if row and row.get("status") != "not_performed" else "not_performed"
                      for name, row in states.items()},
           "guard_status": (guard or {}).get("status", "not_performed"),
           "guard_needs_human": [x.get("id") for x in (guard or {}).get("needs_human", [])],
           "guard_warnings": [x.get("id") for x in (guard or {}).get("warnings", [])],
           "user_accepted": "NOT VERIFIED", "artifact_sha256": artifact,
           "plan_sha256": plan["plan_sha256"], "created_at": now(),
           "semantic_proof": False}
    res["report"] = os.path.join(run_dir, "GATE_REPORT.md")
    res["report_json"] = os.path.join(run_dir, "report.json")
    res["usage_restriction"] = "internal_research_only"
    requested_delivery = load_json(plan["spec_path"]).get("delivery")
    if build_ok and checks_passed and requested_delivery is not None:
        if (not isinstance(requested_delivery, dict)
                or requested_delivery.get("action") not in {"adapt", "pack"}
                or any(not isinstance(requested_delivery.get(key), list)
                       or not all(isinstance(item, str) and item for item in requested_delivery[key])
                       for key in ("platforms", "forms"))
                or not requested_delivery["forms"]
                or set(requested_delivery["forms"]) - {"single", "zip", "snippet"}
                or (requested_delivery["action"] == "pack" and (
                    requested_delivery["forms"] != ["zip"] or len(requested_delivery["platforms"]) > 1))
                or (requested_delivery["action"] == "adapt" and not requested_delivery["platforms"])
                or plan.get("confirmation_binding") != "proposal_hash"):
            return fail("delivery_requires_bound_proposal_and_explicit_scope")
        evidence = load_json(evcheck["evidence_file"])
        paths = (plan_inputs(plan, plan_path) + state_paths + [receipt_path, evcheck["evidence_file"]]
                 + [r["path"] for r in evcheck.get("reference_records", []) if r.get("path")]
                 + [r["path"] for c in evidence.get("checks", []) for r in c.get("refs", []) if r.get("path")])
        res["delivery_handoff"] = {
            "schema": "p2p-delivery-v1", "scope": requested_delivery,
            "cta": plan["frozen"]["cta"], "binding": current,
            "artifact_path": os.path.abspath(out),
            "inputs": [{"path": p, "sha256": sha256_file(p)} for p in dict.fromkeys(paths)],
        }
    rows = "\n".join("| %s | %s |" % (k, v) for k, v in res["states"].items())
    md = ("# 衍生交付报告\n\n"
          "- status: `%s`\n- build_ok: `%s`\n- checks_passed: `%s`\n"
          "- user_accepted: `NOT VERIFIED`（仅用户可判，AI 不自判）\n"
          "- artifact_sha256: `%s`\n- plan_sha256: `%s`\n"
          "- dimensions: %s\n\n| 检查 | 状态 |\n|---|---|\n%s\n\n"
          "构建成功 / 自动检查通过 / 用户验收是三件事，本报告只覆盖前两件；"
          "自动检查不证明玩法语义正确，也不代替真机通关与用户验收。\n"
          % (status, build_ok, checks_passed, artifact, plan["plan_sha256"],
             "、".join(d["id"] for d in plan["dimensions"]), rows))
    if unverified_dimensions:
        md += "\n- unverified_dimensions: `%s`（仅 note、无 changes，无机器证据）\n" % ", ".join(unverified_dimensions)
    if failed_checks:
        md += "\n- failed_checks: `%s`\n" % ", ".join(failed_checks)
    if blocking:
        md += "- blocking_reasons: `%s`\n" % ", ".join(blocking)
    md += "- guard_status: `%s`\n" % res["guard_status"]
    if res["guard_needs_human"]:
        md += "- guard_needs_human: `%s`（需用户原话确认后用 guard --accept 记录）\n" % ", ".join(res["guard_needs_human"])
    if res["guard_warnings"]:
        md += "- guard_warnings: `%s`（交付渠道判定，衍生不判失败）\n" % ", ".join(res["guard_warnings"])
    md += "- confirmation_binding: `%s`\n" % res["confirmation_binding"]
    atomic_write_text(os.path.join(run_dir, "GATE_REPORT.md"), md)
    atomic_write_json(os.path.join(run_dir, "report.json"), res)
    return emit(res)


# ----------------------------------------------------------------------- misc
def cmd_hash(opts, pos):
    files = [p for p in pos if os.path.isfile(p)]
    if not files:
        return fail("no_files", usage=USAGE["hash"])
    return emit({"ok": True, "command": "hash",
                 "files": [{"path": os.path.abspath(p), "bytes": os.path.getsize(p),
                            "sha256": sha256_file(p)} for p in files]})


def cmd_doctor(opts, pos):
    run_dir = os.path.abspath(need(opts, "run_dir") or _default_work_dir())
    info = env_info()
    runtime = browser_runtime()
    py_ok = tuple(int(x) for x in platform.python_version_tuple()[:2]) >= (3, 10)
    info.update({"python_ok": py_ok, "writable": os.access(run_dir, os.W_OK),
                 "run_dir": run_dir, "node_playwright": runtime["playwright_core"] or "missing",
                 "installs_performed": False, **runtime,
                 "custom_script_require": "playwright-core" if runtime["playwright_core"] else None})
    next_actions = []
    if not py_ok:
        next_actions.append("Python >= 3.10 required; requirements.txt cannot upgrade the interpreter itself")
    if not info["pillow_available"]:
        next_actions.append("Python deps: platform runner installs requirements.txt into a per-skill venv")
    if not info["node"]:
        next_actions.append("Node/Playwright is a separate optional layer for browser observation; python commands still work")
    elif not runtime["playwright_core"]:
        next_actions.append("playwright-core is not resolvable from Node; do not search for the separate playwright package")
    elif not runtime["playwright"]:
        next_actions.append("require('playwright') is absent; custom scripts must require('playwright-core')")
    if not runtime["browser_tmpdir_ready"]:
        next_actions.append("the browser temp directory could not be created")
    info["next_actions"] = next_actions
    return emit({"ok": True, "command": "doctor", **info})


HANDLERS = {
    "doctor": cmd_doctor, "proposal": cmd_proposal, "plan": cmd_plan, "apply": cmd_apply,
    "replay": cmd_replay, "verify": cmd_verify, "contract": cmd_contract,
    "static-gates": cmd_static_gates,
    "evidence": cmd_evidence, "report": cmd_report, "hash": cmd_hash,
}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        return emit({"ok": True, "usage": USAGE, "skill_version": SKILL_VERSION,
                     "note": "dimension selection and aesthetics belong to the main agent"})
    cmd, rest = argv[0], argv[1:]
    if "--help" in rest or "-h" in rest:
        return emit({"ok": True, "usage": {cmd: USAGE.get(cmd)}, "skill_version": SKILL_VERSION})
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
    except Exception as e:  # always keep the last line parseable JSON
        if os.environ.get("P2P_DEBUG"):
            raise
        return fail("exception", command=cmd, type=type(e).__name__, detail=str(e))


if __name__ == "__main__":
    raise SystemExit(main())
