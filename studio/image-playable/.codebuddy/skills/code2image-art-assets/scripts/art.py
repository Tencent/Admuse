#!/usr/bin/env python3
"""Host entry points. Every subcommand prints one JSON envelope on the last line.

Design notes for the AdCreativeBuddy host:

- The main Agent owns creative decisions and calls `image_generate` itself; this
  script never talks to an image API. `assets` receives files the Agent already
  produced, and `build` only renders code-chain assets.
- Scripts run through `run_skill_script`, so paths come from
  ADCREATIVEBUDDY_SESSION_WORKSPACE / ADCREATIVEBUDDY_SKILL_DIR rather than argparse guesses.
- Progress lines use the `@@EVENT` protocol the host renders in its timeline.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

SKILL_ROOT = Path(os.environ.get("ADCREATIVEBUDDY_SKILL_DIR") or Path(__file__).resolve().parents[1])
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

# Single source of truth for the reported version; keep _meta.json in sync.
SKILL_VERSION = "4.0.0"

from lib.asset_runtime.contracts import asset_key, compile_jobs, load_plan  # noqa: E402
from lib.asset_runtime.delivery import build_atlas, build_contact_sheet, model_record, image_record, write_manifest  # noqa: E402
from lib.common import ArtError, atomic_copy, digest_file, load_json, write_json  # noqa: E402


def emit(event: dict) -> None:
    print("@@EVENT " + json.dumps(event, ensure_ascii=False), flush=True)


def stage(label: str, index: int, total: int, title: str, status: str = "start") -> None:
    emit({"type": "skill_stage", "label": label, "stage": index, "total": total,
          "title": title, "status": status})


def finish(payload: dict, code: int = 0) -> int:
    print(json.dumps(payload, ensure_ascii=False, default=str), flush=True)
    return code


def workspace() -> Path:
    raw = os.environ.get("ADCREATIVEBUDDY_SESSION_WORKSPACE") or os.getcwd()
    return Path(raw).resolve()


def inside(root: Path, value: str) -> Path:
    path = (root / value).resolve()
    if not path.is_relative_to(root):
        raise ArtError("path_invalid", f"Path escapes the session workspace: {value}")
    return path


# ---------------------------------------------------------------- doctor

def cmd_doctor(args) -> int:
    """Report each capability separately, using the same probes the real paths use.

    Grouping matters: a missing Blender must not imply 2D is broken, and a
    missing browser must be visible without trying to run a paid generation.
    """
    from lib.asset_runtime.code_backend import CCJK_FONT_CANDIDATES, FONT_CANDIDATES

    fonts = [str(p) for p in list(FONT_CANDIDATES) + list(CCJK_FONT_CANDIDATES) if p.is_file()]
    try:
        import cairosvg
        renderer = {"available": True, "version": getattr(cairosvg, "__version__", "unknown")}
    except ImportError as exc:
        renderer = {"available": False, "error": str(exc), "fix": "pip install cairosvg"}
    from lib.backends.blender_probe import diagnose
    from lib.asset_runtime.browser_qa import available_driver
    blender = diagnose()
    browser = available_driver()
    jsonschema_ok = True
    try:
        import jsonschema  # noqa: F401
    except ImportError:
        jsonschema_ok = False
    validator = SKILL_ROOT / "scripts" / "validate_asset_glb.cjs"
    environments = {
        "python_deps": {"cairosvg": renderer["available"], "jsonschema": jsonschema_ok,
                        "fonts": bool(fonts)},
        "browser": {"available": browser.get("kind") is not None,
                    "driver": browser.get("kind"), "reason": browser.get("reason")},
        "blender": {"available": blender["available"], "resolved": blender["resolved"],
                    "reason": blender["hint"]},
        "glb_validator": {"available": validator.is_file() and
                          (SKILL_ROOT / "node_modules" / "gltf-validator").is_dir()},
        "node": {"available": bool(__import__("shutil").which("node"))},
    }
    return finish({
        "ok": renderer["available"] and jsonschema_ok,
        "version": SKILL_VERSION,
        "skill_root": str(SKILL_ROOT),
        "workspace": str(workspace()),
        "python": sys.version.split()[0],
        "svg_renderer": renderer,
        "cjk_font_available": any("Droid" in f or "CJK" in f or "wqy" in f for f in fonts),
        "blender": blender["resolved"],
        "blender_available": blender["available"],
        "blender_diagnostics": blender["checks"],
        "blender_hint": blender["hint"],
        "blender_slow_storage": blender["checks"].get("on_network_filesystem"),
        "browser_available": browser.get("kind") is not None,
        "browser_driver": browser.get("kind"),
        "browser_reason": browser.get("reason"),
        "environments": environments,
        "chains": (["code2image", "image_model", "model_3d"] if blender["available"]
                   else ["code2image", "image_model"]),
        "note": ("Only Blender-gated 3D is affected by a missing Blender; 2D chains and qa are "
                 "independent. Availability is not visual or production approval."),
    })


def _capability_report(plan) -> dict:
    """Decide whether paid generation may start at all.

    Two rules matter here:

    1. A missing optional capability must not block an unrelated chain: no
       Blender still allows 2D, and no browser still allows building art.
    2. A missing capability that the plan actually needs must be reported
       *before* any paid image call, so a run cannot spend money and then quietly
       deliver sheets as if they were finished assets.
    """
    from lib.asset_runtime.browser_qa import available_driver
    from lib.backends.blender_probe import find_blender, _launches

    needs_models = any(a.get("type") == "model" for a in plan.get("assets", []))
    needs_sheets = any(a.get("chain") == "image_model" for a in plan.get("assets", []))

    blender_path = find_blender(verify_launch=True) if needs_models else None
    blender = {"required": needs_models, "available": bool(blender_path),
               "path": blender_path}
    if needs_models and not blender_path:
        blender["reason"] = "Blender is required for type=model but cannot be started"

    try:
        import cairosvg  # noqa: F401
        svg_ok = True
    except ImportError:
        svg_ok = False
    deps = {"cairo_svg": svg_ok,
            "required": any(a.get("chain") == "code2image" for a in plan.get("assets", []))}

    browser = available_driver(budget=25)
    browser_report = {"required_for_release": True,
                      "available": browser.get("kind") is not None,
                      "reason": browser.get("reason"),
                      "note": "QA needs a browser; without it only a marked candidate can ship"}

    blockers = []
    if needs_models and not blender_path:
        blockers.append({"code": "blender_missing", "message": blender["reason"],
                         "fix": "Set ASSET_BLENDER_PATH, or drop the type=model assets."})
    if deps["required"] and not svg_ok:
        blockers.append({"code": "cairosvg_missing",
                         "message": "code2image assets cannot be rendered",
                         "fix": "pip install cairosvg"})
    return {
        "ok": not blockers,
        "blockers": blockers,
        "blender": blender,
        "python_deps": deps,
        "browser": browser_report,
        "matting": {
            "required": needs_sheets,
            "note": ("Sheets must reach real alpha: prefer native alpha, else a flat "
                     "background plus `mask --write-masks`. A sheet is an intermediate "
                     "artifact, never a deliverable."),
        },
    }


def cmd_precheck(args) -> int:
    """Answer 'can this plan run here?' without spending anything."""
    plan = load_plan(inside(workspace(), args.plan))
    report = _capability_report(plan)
    return finish(report, 0 if report["ok"] else 2)


# ---------------------------------------------------------------- validate

def cmd_validate(args) -> int:
    plan = load_plan(inside(workspace(), args.plan))
    jobs, sheets = compile_jobs(plan)
    # Grouping is (type, size, sheet_group). Different sizes can never share a
    # sheet, which silently multiplies paid calls; surface that before paying.
    breakdown = []
    for sheet in sheets:
        types = sorted({i["type"] for i in sheet["items"]})
        sizes = sorted({tuple(i["size"]) for i in sheet["items"]})
        groups = sorted({(i.get("model") or {}).get("sheet_group", "default") for i in sheet["items"]})
        breakdown.append({
            "sheet_id": sheet["id"],
            "items": [asset_key(i) for i in sheet["items"]],
            "types": types,
            "sizes": [list(s) for s in sizes],
            "sheet_groups": groups,
        })
    size_clusters = {}
    for sheet in breakdown:
        for size in sheet["sizes"]:
            size_clusters.setdefault(tuple(size), 0)
            size_clusters[tuple(size)] += 1
    warnings = []
    if len(size_clusters) > 1:
        detail = ", ".join(f"{list(k)}x{v}" for k, v in sorted(size_clusters.items()))
        warnings.append(
            f"Assets with different sizes cannot share a sheet ({detail}). "
            f"Each distinct size costs one model call. To cut cost, give related "
            f"assets the same size, or raise budget.max_model_calls.")
    # A provider may ignore the requested canvas entirely. If a previous run saw a
    # different real size, say so now instead of after paying for another sheet.
    observed = (plan.get("image_model") or {}).get("sheet_size")
    if observed and sheets:
        requested = sheets[0]["size"]
        if list(observed) != list(requested):
            warnings.append(
                f"This provider was observed returning {list(observed)}, but the plan requests "
                f"{list(requested)}. Matching boxes are authored in real pixel space, so set "
                f"execution.sheet_size to the observed size to avoid a cut that has to be redone.")
    # 3D dominates wall time: each model is its own Blender process. Say so here,
    # before the caller waits through a render that cannot fit one call's budget.
    from lib.backends.blender_probe import find_blender
    model_jobs = [j for j in jobs if j["asset"]["type"] == "model"]
    chain_pairs = [(j["asset"]["key"], j["asset"]["chain"]) for j in jobs]
    if model_jobs:
        warnings.append(
            f"{len(model_jobs)} 3D asset(s) route to model_3d. Each one runs a separate "
            f"Blender process (~4-5 min each on this shared disk). Keep 1-2 per `run`, "
            f"lower model.samples, and set render/run timeout to 300.")
        if not find_blender(verify_launch=True):
            warnings.append("Blender is not resolvable or cannot start; these assets will "
                            "fail with blender_missing. Run `doctor` for the exact reason.")
    return finish({
        "ok": True,
        "plan_digest": plan["_digest"],
        "assets": sum(len(a.get("states", ["normal"])) for a in plan["assets"]),
        "code_jobs": sum(1 for j in jobs if j["kind"] == "code"),
        "model_jobs": len(model_jobs),
        "model_sheets": len(sheets),
        "chains": sorted({chain for _, chain in chain_pairs}),
        "model_call_budget": plan["budget"]["max_model_calls"],
        "sheet_breakdown": breakdown,
        "warnings": warnings,
        "grouping_rule": "One sheet per (type, size, sheet_group). Same size is required to share a sheet.",
        "next": "Run `run` next; it renders code assets and writes sheet prompts.",
    })


# ---------------------------------------------------------------- prepare

def _write_sheet_requests(plan, sheets, run):
    """Emit one request file per sheet. Fast: no rendering, no API calls."""
    pending = []
    for sheet in sheets:
        sheet_dir = run / "sheets" / sheet["id"]
        sheet_dir.mkdir(parents=True, exist_ok=True)
        write_json(sheet_dir / "request.json", sheet)
        pending.append({
            "sheet_id": sheet["id"],
            "request_path": str(sheet_dir / "request.json"),
            "output_path": str(sheet_dir / "sheet.png"),
            "prompt": sheet["prompt"],
            "columns": sheet["columns"], "rows": sheet["rows"],
            "items": [{"key": i["key"], "state": i["state"]} for i in sheet["items"]],
            "instruction": "Call image_generate with this prompt, save the result to output_path, then run the assets command.",
        })
    return pending


def cmd_prepare(args) -> int:
    """Validate and write sheet requests. Returns in milliseconds so the caller
    can start image_generate before paying for code rendering."""
    plan_path = inside(workspace(), args.plan)
    plan = load_plan(plan_path)
    jobs, sheets = compile_jobs(plan)
    run = inside(workspace(), args.run) if args.run else workspace() / "runs" / plan["run_id"]
    run.mkdir(parents=True, exist_ok=True)
    pending = _write_sheet_requests(plan, sheets, run)
    code_jobs = sum(1 for j in jobs if j["kind"] == "code")
    write_json(run / "prepare.json", {"plan_digest": plan["_digest"], "pending_sheets": pending,
                                      "code_jobs": code_jobs})
    report = {
        "ok": True,
        "run": str(run),
        "plan_digest": plan["_digest"],
        "code_jobs": code_jobs,
        "pending_sheets": pending,
        "parallel_hint": (
            "Run `render` and `image_generate` in the SAME turn; they do not depend on each other."
            if pending and code_jobs else
            "Only one chain is active; run it directly."
        ),
        "next": ("Same turn: image_generate each sheet AND run the render command. "
                 "Then assets, then finalize."
                 if pending else "Run the render command, then finalize."),
    }
    return finish(report)


def _render_jobs(plan, code_jobs, run, bundle, reuse=True, warnings=None):
    """Render code-chain jobs concurrently, returning (records, failures).

    Reuse is per asset, keyed on the render fingerprint (template/SVG params,
    resolved style, size, state, pivot, renderer and source digests). Keying on
    the whole plan digest re-drew every untouched asset the moment one unrelated
    text label changed, which dominated the cost of a small edit.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from lib.asset_runtime.code_backend import render_code, render_fingerprint
    from lib.backends.blender_probe import find_blender

    style = plan.get("style", {})
    existing = {}
    manifest_path = bundle / "manifest.json"
    if reuse and manifest_path.is_file():
        for asset in load_json(manifest_path).get("assets", []):
            path = bundle / asset.get("file", "")
            if asset.get("type") != "model" and path.is_file() and digest_file(path) == asset.get("sha256"):
                existing[asset["key"]] = asset
            elif asset.get("type") == "model" and path.is_file() and digest_file(path) == asset.get("sha256"):
                existing[asset["key"]] = asset

    # Blender is a single heavyweight process per asset and dominates wall time;
    # running several in parallel on a shared disk only thrashes I/O. 2D renders
    # stay concurrent, 3D jobs are serialized behind one worker.
    workers = max(1, int(plan.get("execution", {}).get("code_workers", 2)))
    warnings = warnings if warnings is not None else []
    blender_available = True if any(job["asset"]["type"] == "model" for job in code_jobs) else None
    if blender_available:
        blender_available = bool(find_blender())

    def fingerprint(asset):
        # An asset whose fingerprint cannot be computed must not be silently
        # treated as unchanged; the error propagates to that job.
        return render_fingerprint(asset, style)

    def reusable(job):
        asset = job["asset"]
        kept = existing.get(asset_key(asset))
        if kept is None:
            return None
        recorded = (kept.get("provenance") or {}).get("render_fingerprint")
        try:
            current = fingerprint(asset)
        except ArtError:
            return None
        if recorded == current:
            return kept
        if asset["type"] == "model" and not blender_available:
            # Without Blender a re-render is impossible. Keeping the recorded
            # GLB beats failing the run; the difference is reported instead.
            warnings.append({"code": "reused_without_blender", "key": asset["key"],
                             "message": "Blender is unavailable; kept the previously rendered GLB"})
            return kept
        return None

    def work(job):
        asset = job["asset"]
        rendered = render_code(asset, style, run / "work" / job["id"], run / "cache")
        record = (model_record(asset, rendered, bundle) if asset["type"] == "model"
                  else image_record(asset, rendered, bundle))
        chain = asset.get("chain") or ("model_3d" if asset["type"] == "model" else "code2image")
        record["provenance"] = {**record.get("provenance", {}), "chain": chain,
                               "render_fingerprint": (rendered.get("cache") or {}).get("fingerprint")}
        if asset["type"] == "model":
            # Downstream cannot load a GLB without the loader; record whether the
            # bundle actually carries one, rather than assuming it does.
            record["provenance"]["gltf_loader_vendored"] = (bundle / "vendor" / "gltf-loader.js").is_file()
        return record

    records, failures, reused = [], [], []
    pending_jobs = []
    for job in code_jobs:
        kept = reusable(job)
        if kept is not None:
            reused.append(kept)
        else:
            pending_jobs.append(job)

    # Split the *pending* jobs, not the pre-filter list: submitting the original
    # lists re-rendered every reused asset, so "reused" only suppressed nothing
    # and progress could report more drops than the total.
    model_jobs = [job for job in pending_jobs if job["asset"]["type"] == "model"]
    image_jobs = [job for job in pending_jobs if job["asset"]["type"] != "model"]

    done = 0
    total = len(pending_jobs)
    with ThreadPoolExecutor(max_workers=workers) as pool, ThreadPoolExecutor(max_workers=1) as blender_pool:
        futures = {pool.submit(work, job): job for job in image_jobs}
        futures.update({blender_pool.submit(work, job): job for job in model_jobs})
        for future in as_completed(futures):
            job = futures[future]
            done += 1
            emit({"type": "skill_progress", "done": done, "total": total,
                  "label": f"{job['asset']['key']} ({job['asset']['type']})"})
            try:
                records.append(future.result())
            except ArtError as exc:
                failures.append({"job": job["id"], "code": exc.code, "message": exc.message})
            except Exception as exc:  # noqa: BLE001 - surface unknown renderer errors
                failures.append({"job": job["id"], "code": "render_error", "message": str(exc)[:500]})
    if reused:
        emit({"type": "skill_progress", "done": total, "total": total,
              "label": f"{len(reused)} code asset(s) reused from the existing bundle"})
    for warning in warnings:
        emit({"type": "skill_warning", **warning})
    return records + reused, failures


# ---------------------------------------------------------------- render

def cmd_render(args) -> int:
    """Render only code-chain assets. Safe to run while sheets are generating."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from lib.asset_runtime.code_backend import render_code

    plan_path = inside(workspace(), args.plan)
    plan = load_plan(plan_path)
    jobs, _ = compile_jobs(plan)
    run = inside(workspace(), args.run) if args.run else workspace() / "runs" / plan["run_id"]
    bundle = run / "bundle"
    bundle.mkdir(parents=True, exist_ok=True)
    code_jobs = [j for j in jobs if j["kind"] == "code"]
    workers = max(1, int(plan.get("execution", {}).get("code_workers", 2)))
    stage("[1/2] 代码资产", 1, 2, "render")

    records, failures = _render_jobs(plan, code_jobs, run, bundle, reuse=args.reuse_renders)
    stage("[1/2] 代码资产", 1, 2, "render", "done")

    stage("[2/2] 写清单", 2, 2, "manifest")
    _merge_manifest(plan, bundle, records)
    stage("[2/2] 写清单", 2, 2, "manifest", "done")
    return finish({"ok": not failures, "run": str(run), "bundle": str(bundle),
                   "rendered": len(records), "workers": workers, "failures": failures,
                   "next": "Run assets for any pending sheets, then finalize."},
                  0 if not failures else 2)


def _merge_manifest(plan, bundle, new_records):
    """Add or replace records by key, then rewrite the manifest.

    Deduplicates the merged list as well: a reused record and a freshly cut one
    can arrive in the same batch, and writing both produced two entries for one
    key, which then broke coverage checks.
    """
    path = bundle / "manifest.json"
    existing = load_json(path)["assets"] if path.is_file() else []
    fresh = {}
    for record in new_records:
        fresh[record["key"]] = record
    merged = {asset["key"]: asset for asset in existing if asset["key"] not in fresh}
    merged.update(fresh)
    return write_manifest(plan, list(merged.values()), bundle)

# ---------------------------------------------------------------- assets

def cmd_assets(args) -> int:
    """Wrap Agent-generated sheet images: crop, matte, normalize, publish."""
    run = inside(workspace(), args.run)
    plan = load_plan(inside(workspace(), args.plan))
    model_name = _sheet_model_name(args, plan)
    _, sheets = compile_jobs(plan)
    bundle = run / "bundle"
    bundle.mkdir(parents=True, exist_ok=True)
    total = len(args.sheet) or 1
    records, failures = [], []
    for index, spec in enumerate(args.sheet, 1):
        sheet_id = spec.split("=", 1)[0]
        stage(f"[{index}/{total}] 切图", index, total, sheet_id)
        added, sheet_failures = _ingest_one(plan, sheets, run, bundle, spec,
                                            args.transport, model_name)
        records.extend(added)
        failures.extend(sheet_failures)
        stage(f"[{index}/{total}] 切图", index, total, sheet_id, "done")
    if records:
        _merge_manifest(plan, bundle, records)
    _record_sheet_sizes(run, records)
    return finish({"ok": not failures, "run": str(run), "bundle": str(bundle),
                   "added": len(records), "failures": failures,
                   "status": "candidate" if not failures else "failed"}, 0 if not failures else 2)


# ---------------------------------------------------------------- run

def cmd_run(args) -> int:
    """One-shot pipeline: prepare → render → assets → finalize.

    Chains prepare → render → assets → finalize so the host pays script startup
    once instead of four times. Sheets still need the Agent's `image_generate`,
    so pass `--sheet` after generating them; omit it on the first pass to get
    the prompts.
    """
    plan_path = inside(workspace(), args.plan)
    plan = load_plan(plan_path)
    jobs, sheets = compile_jobs(plan)
    run_dir = inside(workspace(), args.run) if args.run else workspace() / "runs" / plan["run_id"]
    run_dir.mkdir(parents=True, exist_ok=True)
    bundle = run_dir / "bundle"
    bundle.mkdir(parents=True, exist_ok=True)
    pending = _write_sheet_requests(plan, sheets, run_dir)

    # Capability gate runs before any rendering or paid image work, for every
    # plan shape. Checking it only in the "waiting for images" branch let a
    # 3D-only plan reach the renderer and fail there instead of up front.
    capability = _capability_report(plan)
    if not capability["ok"]:
        report = {"ok": False, "stage": "blocked", "run": str(run_dir), "bundle": str(bundle),
                  "plan_digest": plan["_digest"], "pending_sheets": pending,
                  "failures": capability["blockers"], "capabilities": capability,
                  "next": "Do not start paid generation or rendering: fix the blockers above first."}
        write_json(run_dir / "run-report.json", report)
        return finish(report, 2)

    if pending and not args.sheet:
        # Hand back prompts and stop, so the caller can generate images without
        # paying for renders it may have to redo. This state is normal, not a
        # failure: exit 0 because every required capability is present.
        stage("[1/2] 待生图", 1, 2, "prepare", "done")
        report = {"ok": True, "stage": "awaiting_images",
                  "run": str(run_dir), "bundle": str(bundle),
                  "plan_digest": plan["_digest"], "pending_sheets": pending,
                  "failures": [], "capabilities": capability,
                  "next": ("Call image_generate for each sheet, save to its output_path, then re-run "
                           "this command with --sheet SHEET_ID=PATH --model <model name>.")}
        write_json(run_dir / "run-report.json", report)
        return finish(report, 0)

    model_name = _sheet_model_name(args, plan) if args.sheet else None
    code_jobs = [j for j in jobs if j["kind"] == "code"]
    stage("[1/3] 代码资产", 1, 3, "render")
    records, failures = _render_jobs(plan, code_jobs, run_dir, bundle, reuse=args.reuse_renders)
    stage("[1/3] 代码资产", 1, 3, "render", "done")
    _merge_manifest(plan, bundle, records)

    stage("[2/3] 切图入库", 2, 3, "assets")
    if args.sheet:
        failures.extend(_ingest_sheets(plan, sheets, run_dir, bundle, args.sheet, args.transport, model_name))
    stage("[2/3] 切图入库", 2, 3, "assets", "done")

    stage("[3/3] 合并", 3, 3, "finalize")
    manifest = load_json(bundle / "manifest.json") if (bundle / "manifest.json").is_file() else {"assets": []}
    expected = {a["key"] for a in plan["assets"]}
    present = {a["key"] for a in manifest["assets"]}
    missing = sorted(expected - present)
    missing += sorted({f"{a['key']}__{s}" for a in plan["assets"]
                       for s in a.get("states", []) if s != "normal"} - present)
    if plan.get("target", {}).get("atlas") and manifest["assets"]:
        try:
            manifest = build_atlas(bundle, manifest, plan["target"].get("atlas_max_size", 2048))
        except ArtError as exc:
            failures.append({"code": exc.code, "message": exc.message})
    # One labelled sheet lets the caller review every asset in a single
    # vision_analyze call instead of one call per file. A review aid must never
    # fail an otherwise complete bundle: report it as a warning instead.
    contact, warnings = None, []
    if manifest["assets"]:
        try:
            built = build_contact_sheet(bundle, manifest)
            contact = built["path"] if built else None
            if built and built["skipped"]:
                warnings.append({"code": "contact_sheet_partial",
                                 "skipped": built["skipped"],
                                 "message": "some assets could not be drawn into the review sheet"})
        except (OSError, ValueError) as exc:
            warnings.append({"code": "contact_sheet_failed", "message": str(exc)[:300],
                             "hint": "review the per-asset PNGs directly; the bundle is still valid"})
    stage("[3/3] 合并", 3, 3, "finalize", "done")

    report = {
        "ok": not failures and not missing, "stage": "built",
        "run": str(run_dir), "bundle": str(bundle), "plan_digest": plan["_digest"],
        "assets": len(manifest["assets"]), "missing": missing, "failures": failures,
        "warnings": warnings,
        "contact_sheet": str(contact) if contact else None,
        "status": "failed" if (failures or missing) else "candidate",
        "release_approved": False,
        "next": ("Review contact_sheet in ONE vision_analyze call, then record the review with "
                 "`review --evidence`, then run qa for browser proof, then pack"),
    }
    write_json(run_dir / "run-report.json", report)
    return finish(report, 0 if report["ok"] else 2)


def _sheet_model_name(args, plan) -> str:
    """Resolve the image model identity that provenance must record.

    `verify` requires `provenance.image_model.model`, so ingesting a sheet without
    it produced assets that could never pass, and the only way out was hand-editing
    the manifest. Fail here with an actionable message instead.
    """
    explicit = getattr(args, "model", None) or os.environ.get("ASSET_IMAGE_MODEL", "").strip()
    declared = (plan.get("image_model") or {}).get("model")
    value = (explicit or declared or "").strip()
    if not value:
        raise ArtError(
            "model_identity_missing",
            "Pass --model <image model name> (or set ASSET_IMAGE_MODEL, or plan.image_model.model) "
            "so the manifest can record which model produced the pixels; verify rejects "
            "image_model assets without it.",
        )
    return value


def _ingest_one(plan, sheets, run_dir, bundle, spec, transport, model_name):
    """Cut one generated sheet into bundle images. Returns (records, failures).

    Both `run --sheet` and `assets --sheet` go through here so provenance,
    matching requirements, and the recorded model identity can never differ
    between the two entry points.
    """
    from lib.asset_runtime.model_backend import extract_sheet

    if "=" not in spec:
        return [], [{"code": "sheet_arg_invalid", "message": f"Expected SHEET_ID=PNG, got {spec!r}"}]
    sheet_id, image_rel = spec.split("=", 1)
    by_id = {s["id"]: s for s in sheets}
    sheet = by_id.get(sheet_id)
    if sheet is None:
        return [], [{"sheet_id": sheet_id, "code": "sheet_unknown", "message": "Not part of this plan"}]
    image = inside(workspace(), image_rel)
    if not image.is_file():
        return [], [{"sheet_id": sheet_id, "code": "sheet_missing", "message": str(image)}]
    digest = digest_file(image)
    already = {asset["key"]: asset for asset in
               (load_json(bundle / "manifest.json").get("assets", [])
                if (bundle / "manifest.json").is_file() else [])}
    targets = [asset_key(item) for item in sheet["items"]]
    # Reuse only when every input that shapes the cut is unchanged. Checking the
    # old output's hash alone was wrong: a corrected sheet, a rewritten matching
    # record or a new mask would all be ignored, so a fixed generation still
    # delivered the old pixels.
    fingerprint = _sheet_input_fingerprint(sheet, image, run_dir, model_name)
    reused, stale = [], []
    for key in targets:
        record = already.get(key)
        path = bundle / (record or {}).get("file", "")
        same_inputs = (record or {}).get("provenance", {}).get("input_fingerprint") == fingerprint
        if record and same_inputs and path.is_file() and digest_file(path) == record.get("sha256"):
            reused.append(record)
        elif record:
            stale.append(key)
    if targets and len(reused) == len(targets):
        return reused, []
    # Provenance must name the prompt that was actually sent. If the caller
    # supplies it, hash that; otherwise hash the plan prompt but record that the
    # sent prompt was not attested, so the digest is never mistaken for proof.
    sent_prompt = Path(str(image) + ".prompt.txt")
    if sent_prompt.is_file():
        prompt_sha, prompt_source = digest_file(sent_prompt), "attested_file"
    else:
        prompt_sha = __import__("hashlib").sha256(sheet["prompt"].encode("utf-8")).hexdigest()
        prompt_source = "plan_prompt_unattested"
    generated = {"kind": "sheet", "files": {"sheet": image},
                 "metadata": {"api_called": True, "transport": transport, "model": model_name,
                              "image_sha256": digest, "prompt_sha256": prompt_sha,
                              "prompt_source": prompt_source,
                              "response_sha256": digest, "source_image_sha256": digest,
                              "size": list(sheet["size"])}}
    matching = run_dir / "matches" / f"{sheet_id}.json"
    # A re-cut must not collide with the previous cut's files. Keying the work
    # directory on the input fingerprint means a corrected sheet or mask gets a
    # clean directory, while an unchanged re-run is caught by the reuse check
    # before reaching this point.
    work_dir = run_dir / "work" / f"{sheet_id}-{fingerprint[:12]}"
    try:
        extracted = extract_sheet(sheet, generated, matching, work_dir)
    except ArtError as exc:
        return [], [{"sheet_id": sheet_id, "code": exc.code, "message": exc.message,
                     "matching_path": str(matching)}]
    records = []
    for item in extracted:
        record = image_record(next(i for i in sheet["items"]
                                   if i["key"] == item["key"] and i["state"] == item["state"]),
                              item, bundle)
        record["source"] = "image_model"
        record["provenance"] = {**record.get("provenance", {}), "chain": "image_model",
                                "agent_generated": True, "transport": transport,
                                "input_fingerprint": fingerprint}
        records.append(record)
    return records, []


def _sheet_input_fingerprint(sheet, image, run_dir, model_name) -> str:
    """Hash every input that can change a cut, not just the generated pixels.

    Covers the sheet bytes, the matching record (and any mask it references), the
    per-item geometry the cut depends on (size, pivot, facing, state), and the
    attested prompt/model identity. Two runs with the same fingerprint must
    produce byte-identical assets; anything else forces a re-cut.
    """
    from lib.common import canonical_json

    matching_path = run_dir / "matches" / f"{sheet['id']}.json"
    parts = {
        "sheet_sha256": digest_file(image),
        "sheet_size": list(sheet["size"]),
        "columns": sheet["columns"],
        "rows": sheet["rows"],
        "model": model_name,
        "prompt_sha256": digest_file(Path(str(image) + ".prompt.txt"))
        if Path(str(image) + ".prompt.txt").is_file() else None,
        "plan_prompt_sha256": __import__("hashlib").sha256(sheet["prompt"].encode("utf-8")).hexdigest(),
        "items": sorted(
            ({"key": i["key"], "state": i["state"], "size": list(i["size"]),
              "pivot": list(i["pivot"]), "type": i["type"],
              "facing": i.get("facing")} for i in sheet["items"]),
            key=lambda i: (i["key"], i["state"])),
    }
    if matching_path.is_file():
        parts["matching_sha256"] = digest_file(matching_path)
        try:
            matching = load_json(matching_path)
        except (OSError, ValueError):
            matching = {}
        masks = {}
        for item in matching.get("items") or []:
            mask = item.get("mask_file")
            if not mask:
                continue
            path = Path(mask)
            if not path.is_absolute():
                path = matching_path.parent / path
            masks[f"{item.get('key')}/{item.get('state')}"] = (
                digest_file(path) if path.is_file() else "missing")
        parts["masks"] = masks
    else:
        parts["matching_sha256"] = None
    return __import__("hashlib").sha256(canonical_json(parts).encode("utf-8")).hexdigest()


def _record_sheet_sizes(run_dir, records):
    """Persist the real canvas each sheet came back at.

    A provider that ignores the requested size would otherwise force a re-cut on
    every run, because the matching boxes live in the provider's real pixel space.
    """
    observations = {}
    path = run_dir / "sheet-sizes.json"
    if path.is_file():
        observations = load_json(path)
    changed = False
    for record in records:
        provenance = record.get("provenance") or {}
        actual = provenance.get("actual_sheet_size")
        if not actual:
            continue
        key = provenance.get("sheet_sha256") or record["key"]
        observations[key] = {"requested": provenance.get("requested_sheet_size"),
                             "actual": actual,
                             "warning": provenance.get("size_warning")}
        changed = True
    if changed:
        write_json(path, observations)
    return observations


def _ingest_sheets(plan, sheets, run_dir, bundle, specs, transport, model_name):
    """Crop every generated sheet into the bundle. Returns failures."""
    failures, records = [], []
    for spec in specs:
        added, sheet_failures = _ingest_one(plan, sheets, run_dir, bundle, spec, transport, model_name)
        records.extend(added)
        failures.extend(sheet_failures)
    if records:
        _merge_manifest(plan, bundle, records)
    _record_sheet_sizes(run_dir, records)
    return failures


# ---------------------------------------------------------------- finalize

def cmd_finalize(args) -> int:
    """Build the atlas and confirm both chains landed, after prepare+render+assets."""
    plan_path = inside(workspace(), args.plan)
    plan = load_plan(plan_path)
    jobs, sheets = compile_jobs(plan)
    run = inside(workspace(), args.run) if args.run else workspace() / "runs" / plan["run_id"]
    bundle = inside(workspace(), args.bundle) if args.bundle else run / "bundle"
    manifest_path = bundle / "manifest.json"
    if not manifest_path.is_file():
        raise ArtError("manifest_missing", "Run render and assets before finalize")
    manifest = load_json(manifest_path)
    expected = {a["key"] for a in plan["assets"]}
    present = {a["key"] for a in manifest["assets"]}
    missing = sorted(expected - present)
    stateful = {f"{a['key']}__{s}" for a in plan["assets"] for s in a.get("states", []) if s != "normal"}
    missing += sorted(stateful - present)
    failures = []
    if plan.get("target", {}).get("atlas"):
        try:
            manifest = build_atlas(bundle, manifest, plan["target"].get("atlas_max_size", 2048))
        except ArtError as exc:
            failures.append({"code": exc.code, "message": exc.message})
    report = {
        "ok": not failures and not missing,
        "run": str(run), "bundle": str(bundle), "plan_digest": plan["_digest"],
        "assets": len(manifest["assets"]), "missing": missing,
        "pending_sheets": len(sheets), "failures": failures,
        "status": "failed" if (failures or missing) else "candidate",
        "release_approved": False,
        "next": "Run verify with browser proof, then pack when visual review passes",
    }
    write_json(run / "finalize-report.json", report)
    return finish(report, 0 if report["ok"] else 2)


# ---------------------------------------------------------------- review

def cmd_review(args) -> int:
    """Record a real visual review, or emit the skeleton to fill in.

    Without this command the only way to pass the gate was to hand-write
    bundle/review.json, which let an agent assert "I looked at it" with no
    structure. `--template` prints the exact per-asset entries that must be
    inspected, bound to the current bundle digest.
    """
    from lib.asset_runtime.delivery import binding, write_visual_review

    plan = load_plan(inside(workspace(), args.plan))
    bundle = inside(workspace(), args.bundle)
    manifest = load_json(bundle / "manifest.json")
    current = binding(bundle, manifest)
    if args.template:
        return finish({
            "ok": True,
            "stage": "review_template",
            "bundle": str(bundle),
            "bundle_digest": current,
            "contact_sheet": str(bundle / "contact-sheet.png"),
            "instruction": ("Look at contact-sheet.png once with vision_analyze, then fill every "
                            "decision below and pass the file to --evidence."),
                "evidence": {
                "reviewer": "vlm",
                "notes": "<what you actually saw: missing parts, clipped edges, wrong palette, ...>",
                "bundle_digest": current,
                "assets": [{"key": a["key"], "sha256": a["sha256"], "viewed": True,
                            **({"purpose": a["purpose"]} if a.get("purpose") else {}),
                            "decision": "approved"} for a in manifest["assets"]],
            },
        })
    evidence = load_json(inside(workspace(), args.evidence))
    record = write_visual_review(bundle, plan, evidence)
    return finish({"ok": record["decision"] == "approved", "stage": "reviewed",
                   "bundle": str(bundle), "decision": record["decision"],
                   "next": "Run qa for browser proof, then pack."},
                  0 if record["decision"] == "approved" else 2)


# ---------------------------------------------------------------- qa

def cmd_qa(args) -> int:
    """Produce browser runtime proof for every asset, or explain what is missing.

    The skill demanded real browser evidence but shipped no runner, so each run
    invented its own Playwright script. This drives the bundle through an actual
    browser when one is available and writes the proof file `verify` consumes.
    """
    from lib.asset_runtime.browser_qa import run_bundle_qa

    plan = load_plan(inside(workspace(), args.plan))
    bundle = inside(workspace(), args.bundle)
    report = run_bundle_qa(bundle, plan, proof_path=inside(workspace(), args.proof),
                           serve=not args.no_serve, timeout=args.timeout)
    return finish(report, 0 if report["ok"] else 2)


# ---------------------------------------------------------------- mask

def cmd_mask(args) -> int:
    """Derive per-item crop boxes and masks from a generated sheet.

    `matches/<sheet>.json` is required before cutting, but the skill only warned
    "do not eyeball the boxes" without providing the tool. This samples the real
    background colour, finds connected components, and writes an approved-with-
    review-pending box list that a reviewer then confirms with one look.
    """
    from lib.asset_runtime.masking import derive_matching

    plan = load_plan(inside(workspace(), args.plan))
    _, sheets = compile_jobs(plan)
    by_id = {sheet["id"]: sheet for sheet in sheets}
    sheet = by_id.get(args.sheet_id)
    if sheet is None:
        raise ArtError("sheet_unknown", f"{args.sheet_id} is not part of this plan")
    run = inside(workspace(), args.run)
    image = inside(workspace(), args.image)
    report = derive_matching(sheet, image, run,
                             tolerance=args.tolerance, write_masks=args.write_masks)
    return finish(report, 0 if report["ok"] else 2)


# ---------------------------------------------------------------- verify / pack

DEFAULT_VALIDATOR = SKILL_ROOT / "scripts" / "validate_asset_glb.cjs"


def _validator(args):
    """Use the bundled Khronos wrapper unless the caller overrides it.

    Every 3D asset is validated by default; making it opt-in meant GLBs shipped
    with `khronos_validator_missing` and downstream could not tell why the
    model failed to load.
    """
    explicit = getattr(args, "validator", None)
    if explicit:
        return explicit
    return str(DEFAULT_VALIDATOR) if DEFAULT_VALIDATOR.is_file() else None


def cmd_verify(args) -> int:
    from lib.asset_runtime.delivery import verify
    plan = load_plan(inside(workspace(), args.plan))
    bundle = inside(workspace(), args.bundle)
    proof = load_json(inside(workspace(), args.proof)) if args.proof else None
    report = verify(bundle, plan, runtime_proof=proof, validator=_validator(args))
    return finish(report, 0 if report["technical_pass"] else 2)


def cmd_pack(args) -> int:
    from lib.asset_runtime.delivery import pack
    plan = load_plan(inside(workspace(), args.plan))
    bundle = inside(workspace(), args.bundle)
    proof = load_json(inside(workspace(), args.proof)) if args.proof else None
    out = inside(workspace(), args.out)
    if args.candidate:
        # A finished bundle that only lacks browser/visual proof still has to be
        # deliverable; refusing outright left callers with nothing to hand over.
        return finish(pack_candidate(bundle, out, plan, runtime_proof=proof, validator=_validator(args)),
                      0)
    return finish(pack(bundle, out, plan, runtime_proof=proof,
                       validator=_validator(args), archive=args.zip))


def pack_candidate(bundle, destination, plan, *, runtime_proof, validator=None):
    """Export an explicitly unapproved candidate package.

    Copies the bundle with a marker so nobody mistakes it for approved art.
    """
    from lib.asset_runtime.delivery import export_candidate
    return export_candidate(bundle, destination, plan, runtime_proof=runtime_proof,
                            validator=validator)


def cmd_deliver(args) -> int:
    """Record review, verify and pack in one call, optionally zipping the result."""
    from lib.asset_runtime.delivery import deliver
    plan = load_plan(inside(workspace(), args.plan))
    bundle = inside(workspace(), args.bundle)
    evidence = load_json(inside(workspace(), args.evidence))
    proof = load_json(inside(workspace(), args.proof)) if args.proof else None
    result = deliver(bundle, inside(workspace(), args.out), plan,
                     evidence=evidence, runtime_proof=proof,
                     validator=_validator(args), archive=args.zip)
    return finish(result)


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="art.py")
    sub = root.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor").set_defaults(func=cmd_doctor)

    precheck = sub.add_parser("precheck", help="Check capabilities before any paid call")
    precheck.add_argument("--plan", required=True)
    precheck.set_defaults(func=cmd_precheck)

    validate = sub.add_parser("validate")
    validate.add_argument("--plan", required=True)
    validate.set_defaults(func=cmd_validate)

    # `prepare` / `assets` / `finalize` remain for recovery of an interrupted
    # run; the default entry is `run`, which chains them in one call.
    prepare = sub.add_parser("prepare", help="(recovery) write sheet requests only")
    prepare.add_argument("--plan", required=True)
    prepare.add_argument("--run")
    prepare.set_defaults(func=cmd_prepare)

    render = sub.add_parser("render")
    render.add_argument("--plan", required=True)
    render.add_argument("--run")
    render.add_argument("--no-reuse-renders", dest="reuse_renders", action="store_false")
    render.set_defaults(func=cmd_render, reuse_renders=True)

    finalize = sub.add_parser("finalize", help="(recovery) merge chains and check coverage")
    finalize.add_argument("--plan", required=True)
    finalize.add_argument("--run")
    finalize.add_argument("--bundle")
    finalize.set_defaults(func=cmd_finalize)

    run_cmd = sub.add_parser("run", help="Default: prepare+render+assets+finalize")
    run_cmd.add_argument("--plan", required=True)
    run_cmd.add_argument("--run")
    run_cmd.add_argument("--sheet", action="append", default=[], metavar="SHEET_ID=PNG")
    run_cmd.add_argument("--transport", default="image_generate")
    run_cmd.add_argument("--model", default=None,
                         help="Image model name recorded in provenance (or set ASSET_IMAGE_MODEL)")
    run_cmd.add_argument("--no-reuse-renders", dest="reuse_renders", action="store_false",
                         help="Re-render code assets even when the bundle already holds identical files")
    run_cmd.set_defaults(func=cmd_run, reuse_renders=True)

    assets = sub.add_parser("assets", help="(recovery) ingest sheets only")
    assets.add_argument("--plan", required=True)
    assets.add_argument("--run", required=True)
    assets.add_argument("--sheet", action="append", default=[], metavar="SHEET_ID=PNG")
    assets.add_argument("--model", default=None,
                        help="Image model name recorded in provenance (or set ASSET_IMAGE_MODEL)")
    assets.add_argument("--transport", default="image_generate",
                        help="How the pixels reached this workspace; recorded verbatim in provenance")
    assets.set_defaults(func=cmd_assets)

    verify = sub.add_parser("verify")
    verify.add_argument("--plan", required=True)
    verify.add_argument("--bundle", required=True)
    verify.add_argument("--proof")
    verify.add_argument("--validator")
    verify.set_defaults(func=cmd_verify)

    pack = sub.add_parser("pack")
    pack.add_argument("--plan", required=True)
    pack.add_argument("--bundle", required=True)
    pack.add_argument("--out", required=True)
    pack.add_argument("--proof")
    pack.add_argument("--validator")
    pack.add_argument("--zip", action="store_true", help="Also write <out>.zip for handoff")
    pack.add_argument("--candidate", action="store_true",
                      help="Export a package explicitly marked unapproved (no browser/visual proof)")
    pack.set_defaults(func=cmd_pack)

    review = sub.add_parser("review", help="Record the visual review, or print the skeleton")
    review.add_argument("--plan", required=True)
    review.add_argument("--bundle", required=True)
    review.add_argument("--evidence", help="Filled review evidence JSON")
    review.add_argument("--template", action="store_true", help="Print the evidence skeleton for this bundle")
    review.set_defaults(func=cmd_review)

    deliver_cmd = sub.add_parser("deliver", help="Record review, verify and pack (optionally zip) in one call")
    deliver_cmd.add_argument("--plan", required=True)
    deliver_cmd.add_argument("--bundle", required=True)
    deliver_cmd.add_argument("--evidence", required=True, help="Filled review evidence JSON")
    deliver_cmd.add_argument("--proof", help="Browser proof from `qa`; required for full approval")
    deliver_cmd.add_argument("--out", required=True)
    deliver_cmd.add_argument("--validator")
    deliver_cmd.add_argument("--zip", action="store_true", help="Also write <out>.zip for handoff")
    deliver_cmd.set_defaults(func=cmd_deliver)

    qa = sub.add_parser("qa", help="Drive the bundle through a real browser and write runtime proof")
    qa.add_argument("--plan", required=True)
    qa.add_argument("--bundle", required=True)
    qa.add_argument("--proof", required=True, help="Where to write the runtime proof JSON")
    qa.add_argument("--timeout", type=int, default=90,
                    help="Total budget in seconds for driver probe, launch, load, draw and teardown")
    qa.add_argument("--no-serve", action="store_true", help="Use file:// instead of a local HTTP server")
    qa.set_defaults(func=cmd_qa)

    mask = sub.add_parser("mask", help="Derive crop boxes/masks for a generated sheet")
    mask.add_argument("--plan", required=True)
    mask.add_argument("--run", required=True)
    mask.add_argument("--sheet-id", required=True)
    mask.add_argument("--image", required=True, help="The generated sheet PNG in the workspace")
    mask.add_argument("--tolerance", type=int, default=18)
    mask.add_argument("--write-masks", action="store_true",
                      help="Also write per-item alpha masks for subjects that keep their background")
    mask.set_defaults(func=cmd_mask)
    return root


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        return args.func(args)
    except ArtError as exc:
        return finish({"ok": False, "code": exc.code, "message": exc.message}, 2)
    except (OSError, ValueError, KeyError) as exc:
        return finish({"ok": False, "code": "runtime_error", "message": str(exc)[:1000]}, 2)


if __name__ == "__main__":
    raise SystemExit(main())
