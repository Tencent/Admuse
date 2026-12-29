"""Regression tests for six defects found by source review.

Each test names the failure mode it prevents, so a future refactor that
reintroduces one fails with an explanation rather than a silent drift.
"""
import copy
import json
from pathlib import Path

import pytest
from PIL import Image

from lib.common import ArtError, digest_file
from lib.asset_runtime.contracts import compile_jobs, validate_plan
from lib.asset_runtime.delivery import export_candidate, verify, write_manifest


# ------------------------------------------------------- 1. sheet reuse fingerprint

def test_sheet_reuse_requires_matching_input_fingerprint(tmp_path):
    """A corrected sheet must not silently return the previously cut pixels."""
    import importlib.util
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("art_under_test", root / "scripts/art.py")
    art = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(art)

    sheet = {"id": "sheet_x", "prompt": "prompt text", "size": [128, 128],
             "columns": 1, "rows": 1,
             "items": [{"key": "a", "state": "normal", "size": [64, 64],
                        "pivot": [0.5, 0.5], "type": "sprite"}]}
    run = tmp_path / "run"
    (run / "matches").mkdir(parents=True)
    image = tmp_path / "sheet.png"
    Image.new("RGBA", (128, 128), (255, 0, 255, 255)).save(image)
    (run / "matches" / "sheet_x.json").write_text(json.dumps({
        "sheet_sha256": digest_file(image), "reviewer": "vlm", "decision": "approved",
        "items": [{"key": "a", "state": "normal", "bbox": [8, 8, 120, 120], "confidence": 0.95}],
    }))

    first = art._sheet_input_fingerprint(sheet, image, run, "model-a")
    assert art._sheet_input_fingerprint(sheet, image, run, "model-a") == first

    # Changing the pixel content changes the fingerprint.
    Image.new("RGBA", (128, 128), (0, 255, 0, 255)).save(image)
    second = art._sheet_input_fingerprint(sheet, image, run, "model-a")
    assert second != first

    # Changing the matching record alone changes the fingerprint.
    Image.new("RGBA", (128, 128), (255, 0, 255, 255)).save(image)
    matching = json.loads((run / "matches" / "sheet_x.json").read_text())
    matching["items"][0]["bbox"] = [10, 10, 118, 118]
    (run / "matches" / "sheet_x.json").write_text(json.dumps(matching))
    assert art._sheet_input_fingerprint(sheet, image, run, "model-a") != first

    # Changing size, pivot, facing or the model name changes it too.
    for mutate in (
        lambda s: s["items"][0].__setitem__("size", [96, 96]),
        lambda s: s["items"][0].__setitem__("pivot", [0.2, 0.8]),
        lambda s: s["items"][0].__setitem__("facing", "left"),
    ):
        variant = json.loads(json.dumps(sheet))
        Image.new("RGBA", (128, 128), (255, 0, 255, 255)).save(image)
        matching = {"sheet_sha256": digest_file(image), "reviewer": "vlm",
                    "decision": "approved",
                    "items": [{"key": "a", "state": "normal", "bbox": [8, 8, 120, 120],
                               "confidence": 0.95}]}
        (run / "matches" / "sheet_x.json").write_text(json.dumps(matching))
        baseline = art._sheet_input_fingerprint(variant, image, run, "model-a")
        mutate(variant)
        assert art._sheet_input_fingerprint(variant, image, run, "model-a") != baseline
    assert art._sheet_input_fingerprint(sheet, image, run, "model-b") != first


def test_sheet_fingerprint_records_mask_digest(tmp_path):
    import importlib.util
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("art_under_test2", root / "scripts/art.py")
    art = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(art)

    sheet = {"id": "s", "prompt": "p", "size": [64, 64], "columns": 1, "rows": 1,
             "items": [{"key": "a", "state": "normal", "size": [32, 32],
                        "pivot": [0.5, 0.5], "type": "sprite"}]}
    run = tmp_path / "run"
    (run / "matches" / "masks").mkdir(parents=True)
    image = tmp_path / "sheet.png"
    Image.new("RGBA", (64, 64), (255, 0, 255, 255)).save(image)
    mask = run / "matches" / "masks" / "a__normal.png"
    Image.new("L", (32, 32), 255).save(mask)
    (run / "matches" / "s.json").write_text(json.dumps({
        "sheet_sha256": digest_file(image), "reviewer": "vlm", "decision": "approved",
        "items": [{"key": "a", "state": "normal", "bbox": [4, 4, 60, 60], "confidence": 0.95,
                   "mask_file": "masks/a__normal.png", "mask_sha256": digest_file(mask),
                   "mask_space": "crop"}],
    }))
    before = art._sheet_input_fingerprint(sheet, image, run, "m")
    Image.new("L", (32, 32), 128).save(mask)
    assert art._sheet_input_fingerprint(sheet, image, run, "m") != before


# ------------------------------------------------------- 2. code job reuse

def _one_ui_plan(tmp_path, label="A"):
    Image.new("RGB", (16, 16), (240, 200, 100)).save(tmp_path / "ref.png")
    return validate_plan({
        "schema_version": "3.0", "run_id": "r",
        "references": [{"id": "ref", "file": "ref.png", "analysis": "x", "license": "user_owned"}],
        "budget": {"max_assets": 4, "max_model_calls": 0, "max_delivery_bytes": 1000000},
        "style": {"preset": "flat"},
        "assets": [{"key": "a", "type": "ui", "size": [32, 32],
                    "code": {"template": "ui_button", "params": {"label": label}}}]}, tmp_path)


def _load_art():
    import importlib.util
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location(f"art_under_test_{id(object())}",
                                                  root / "scripts/art.py")
    art = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(art)
    return art


def _fake_render(tmp_path, called):
    def render(asset, style, work, cache):
        called.append(asset["key"])
        out = tmp_path / f"render-{len(called)}.png"
        Image.new("RGBA", (32, 32), (10, 200, 10, 255)).save(out)
        return {"kind": "image", "files": {"image": out, "svg": out},
                "key": asset["key"], "state": asset["state"], "pivot": asset["pivot"],
                "size": asset["size"], "source": "code_render", "provenance": {},
                "cache": {"hit": False}, "warnings": []}
    return render


def test_code_reuse_skips_work_when_fingerprint_and_file_are_unchanged(tmp_path, monkeypatch):
    """Reuse is keyed on the per-asset fingerprint plus the file hash."""
    art = _load_art()
    plan = _one_ui_plan(tmp_path)
    jobs, _ = compile_jobs(plan)
    code_jobs = [j for j in jobs if j["kind"] == "code"]

    bundle = tmp_path / "bundle"
    (bundle / "images").mkdir(parents=True)
    target = bundle / "images" / "a.png"
    Image.new("RGBA", (32, 32), (200, 100, 50, 255)).save(target)
    from lib.asset_runtime.code_backend import render_fingerprint
    fingerprint = render_fingerprint(dict(plan["assets"][0], state="normal"), plan.get("style", {}))
    write_manifest(plan, [{"key": "a", "type": "ui", "file": "images/a.png",
                           "sha256": digest_file(target),
                           "provenance": {"render_fingerprint": fingerprint}}], bundle)

    called = []
    import lib.asset_runtime.code_backend as cb
    monkeypatch.setattr(cb, "render_code", _fake_render(tmp_path, called))

    records, failures = art._render_jobs(plan, code_jobs, tmp_path / "run", bundle, reuse=True)
    assert called == []
    assert [r["key"] for r in records] == ["a"]
    assert failures == []


def test_unrelated_plan_change_keeps_unchanged_assets(tmp_path, monkeypatch):
    """Editing one asset must not re-render the others.

    The old reuse key was the whole plan digest, so a label tweak on asset A
    forced a fresh render of asset B even though B's inputs were identical.
    """
    art = _load_art()
    Image.new("RGB", (16, 16), (240, 200, 100)).save(tmp_path / "ref.png")
    base = {
        "schema_version": "3.0", "run_id": "r",
        "references": [{"id": "ref", "file": "ref.png", "analysis": "x", "license": "user_owned"}],
        "budget": {"max_assets": 8, "max_model_calls": 0, "max_delivery_bytes": 1000000},
        "style": {"preset": "flat"},
        "assets": [
            {"key": "a", "type": "ui", "size": [32, 32],
             "code": {"template": "ui_button", "params": {"label": "A"}}},
            {"key": "b", "type": "ui", "size": [32, 32],
             "code": {"template": "ui_button", "params": {"label": "B"}}},
        ]}
    old_plan = validate_plan(copy.deepcopy(base), tmp_path)
    changed = copy.deepcopy(base)
    changed["assets"][0]["code"]["params"]["label"] = "A2"
    new_plan = validate_plan(changed, tmp_path)
    assert old_plan["_digest"] != new_plan["_digest"]

    from lib.asset_runtime.code_backend import render_fingerprint
    bundle = tmp_path / "bundle"
    (bundle / "images").mkdir(parents=True)
    assets = []
    for index, item in enumerate(("a", "b")):
        target = bundle / "images" / f"{item}.png"
        Image.new("RGBA", (32, 32), (200, 100 + index, 50, 255)).save(target)
        fingerprint = render_fingerprint(dict(old_plan["assets"][index], state="normal"),
                                        old_plan.get("style", {}))
        assets.append({"key": item, "type": "ui", "file": f"images/{item}.png",
                       "sha256": digest_file(target),
                       "provenance": {"render_fingerprint": fingerprint}})
    write_manifest(old_plan, assets, bundle)

    called = []
    import lib.asset_runtime.code_backend as cb
    monkeypatch.setattr(cb, "render_code", _fake_render(tmp_path, called))
    jobs, _ = compile_jobs(new_plan)
    art._render_jobs(new_plan, [j for j in jobs if j["kind"] == "code"],
                     tmp_path / "run", bundle, reuse=True)
    assert called == ["a"], "only the edited asset should be rendered again"


def test_changed_plan_forces_code_rerender(tmp_path, monkeypatch):
    """A changed template must not be served from the previous bundle."""
    art = _load_art()
    old_plan = _one_ui_plan(tmp_path, label="A")
    new_plan = _one_ui_plan(tmp_path, label="B")
    assert old_plan["_digest"] != new_plan["_digest"]

    jobs, _ = compile_jobs(new_plan)
    code_jobs = [j for j in jobs if j["kind"] == "code"]

    bundle = tmp_path / "bundle"
    (bundle / "images").mkdir(parents=True)
    target = bundle / "images" / "a.png"
    Image.new("RGBA", (32, 32), (200, 100, 50, 255)).save(target)
    # Manifest records the OLD fingerprint for the same key.
    from lib.asset_runtime.code_backend import render_fingerprint
    old_fingerprint = render_fingerprint(dict(old_plan["assets"][0], state="normal"),
                                         old_plan.get("style", {}))
    write_manifest(old_plan, [{"key": "a", "type": "ui", "file": "images/a.png",
                               "sha256": digest_file(target),
                               "provenance": {"render_fingerprint": old_fingerprint}}], bundle)

    called = []
    import lib.asset_runtime.code_backend as cb
    monkeypatch.setattr(cb, "render_code", _fake_render(tmp_path, called))

    records, failures = art._render_jobs(new_plan, code_jobs, tmp_path / "run", bundle, reuse=True)
    assert called == ["a"], "a changed plan must be rendered again"
    assert [r["key"] for r in records] == ["a"]
    assert failures == []


def test_corrupted_output_is_rerendered(tmp_path, monkeypatch):
    art = _load_art()
    plan = _one_ui_plan(tmp_path)
    jobs, _ = compile_jobs(plan)
    code_jobs = [j for j in jobs if j["kind"] == "code"]

    bundle = tmp_path / "bundle"
    (bundle / "images").mkdir(parents=True)
    target = bundle / "images" / "a.png"
    Image.new("RGBA", (32, 32), (200, 100, 50, 255)).save(target)
    write_manifest(plan, [{"key": "a", "type": "ui", "file": "images/a.png",
                           "sha256": "0" * 64}], bundle)

    called = []
    import lib.asset_runtime.code_backend as cb
    monkeypatch.setattr(cb, "render_code", _fake_render(tmp_path, called))
    art._render_jobs(plan, code_jobs, tmp_path / "run", bundle, reuse=True)
    assert called == ["a"], "a file that no longer matches its digest must be re-rendered"


def _ref_dir(tmp_path):
    Image.new("RGB", (16, 16), (240, 200, 100)).save(tmp_path / "ref.png")
    return tmp_path


# ------------------------------------------------------- 2b. one-call delivery

def test_deliver_records_review_verifies_and_packs(tmp_path):
    """review + verify + pack must be reachable as one command."""
    from lib.asset_runtime.delivery import deliver

    plan, bundle = _bundle(tmp_path)
    report = verify(bundle, plan)
    asset = json.loads((bundle / "manifest.json").read_text())["assets"][0]
    evidence = {"reviewer": "vlm", "notes": "Saw one round red ball, edges clean.",
                "bundle_digest": report["bundle_digest"],
                "assets": [{"key": asset["key"], "sha256": asset["sha256"],
                            "viewed": True, "decision": "approved"}]}
    # No browser proof → review lands, release still refused, with a reason.
    with pytest.raises(ArtError) as error:
        deliver(bundle, tmp_path / "release", plan, evidence=evidence, runtime_proof=None)
    assert error.value.code == "release_pending"
    assert "qa" in error.value.message, "the error must say which command supplies the missing proof"
    assert (bundle / "review.json").is_file()
    assert not (tmp_path / "release").exists()


def test_deliver_rejects_an_unfilled_template(tmp_path):
    from lib.asset_runtime.delivery import deliver

    plan, bundle = _bundle(tmp_path)
    report = verify(bundle, plan)
    asset = json.loads((bundle / "manifest.json").read_text())["assets"][0]
    evidence = {"reviewer": "vlm",
                "notes": "<what you actually saw: missing parts, clipped edges, ...>",
                "bundle_digest": report["bundle_digest"],
                "assets": [{"key": asset["key"], "sha256": asset["sha256"],
                            "viewed": True, "decision": "approved"}]}
    with pytest.raises(ArtError) as error:
        deliver(bundle, tmp_path / "release", plan, evidence=evidence, runtime_proof=None)
    assert error.value.code == "review_notes_missing"


def test_deliver_zips_the_release(tmp_path):
    """One archive is what actually gets handed to a downstream engineer."""
    from lib.asset_runtime.delivery import deliver
    from lib.asset_runtime.delivery import binding as _binding

    plan, bundle = _bundle(tmp_path)
    manifest = json.loads((bundle / "manifest.json").read_text())
    digest = _binding(bundle, manifest)
    proof = {"bundle_digest": digest,
             "assets": {a["key"]: {"sha256": a["sha256"], "loaded": True, "rendered": True}
                        for a in manifest["assets"]}}
    evidence = {"reviewer": "vlm", "notes": "Ball is round, colour right, no stray pixels.",
                "bundle_digest": digest,
                "assets": [{"key": a["key"], "sha256": a["sha256"],
                            "viewed": True, "decision": "approved"} for a in manifest["assets"]]}
    result = deliver(bundle, tmp_path / "release", plan, evidence=evidence,
                     runtime_proof=proof, archive=True)
    assert result["release_approved"] is True
    assert Path(result["archive"]).is_file() and Path(result["archive"]).stat().st_size > 0


def test_pack_reports_which_evidence_is_missing(tmp_path):
    """A bare `release_pending` left the caller guessing what to run next."""
    from lib.asset_runtime.delivery import pack

    plan, bundle = _bundle(tmp_path)
    with pytest.raises(ArtError) as error:
        pack(bundle, tmp_path / "release", plan, runtime_proof=None)
    assert error.value.code == "release_pending"
    message = error.value.message
    assert "qa" in message and "review" in message


# ------------------------------------------------------- 3. QA distinguishes load from render

def test_qa_never_infers_rendered_from_loaded(tmp_path, monkeypatch):
    import lib.asset_runtime.browser_qa as qa

    bundle = tmp_path / "bundle"
    (bundle / "vendor").mkdir(parents=True)
    (bundle / "vendor" / "gltf-loader.js").write_text("export const GLTFLoader = class {};")
    (bundle / "vendor" / "three.module.js").write_text("export const Scene = class {};")
    (bundle / "models").mkdir()
    (bundle / "models" / "m.glb").write_bytes(b"glTF" + b"\0" * 16)
    write_manifest({"run_id": "r", "_digest": "d", "assets": []},
                   [{"key": "m", "type": "model", "file": "models/m.glb",
                     "sha256": digest_file(bundle / "models" / "m.glb"),
                     "model": {"bounds": {}}, "preview": None, "previews": {}}], bundle)

    monkeypatch.setattr(qa, "available_driver",
                        lambda budget=None: {"kind": "playwright_python", "browser_executable": "/usr/bin/true"})
    # Loaded but not drawn: the browser reports no painted pixels.
    monkeypatch.setattr(qa, "_run_with_python_playwright",
                        lambda url, driver, timeout: {"webgl": True, "assets": {
                            "m": {"loaded": True, "rendered": False,
                                  "render_error": "no_webgl_context"}}})
    report = qa.run_bundle_qa(bundle, {"assets": []},
                              proof_path=tmp_path / "proof.json")
    assert report["ok"] is False
    assert report["loaded_but_not_rendered"] == ["m"]
    proof = json.loads((tmp_path / "proof.json").read_text())
    assert proof["assets"]["m"]["loaded"] is True
    assert proof["assets"]["m"]["rendered"] is False


def test_qa_refuses_glb_bundle_without_three_runtime(tmp_path, monkeypatch):
    import lib.asset_runtime.browser_qa as qa

    bundle = tmp_path / "bundle"
    (bundle / "models").mkdir(parents=True)
    (bundle / "models" / "m.glb").write_bytes(b"glTF" + b"\0" * 16)
    write_manifest({"run_id": "r", "_digest": "d", "assets": []},
                   [{"key": "m", "type": "model", "file": "models/m.glb",
                     "sha256": digest_file(bundle / "models" / "m.glb"),
                     "model": {"bounds": {}}, "preview": None, "previews": {}}], bundle)
    # write_manifest ships the runtime; remove it to simulate an older or partial
    # bundle that contains GLB but cannot render it.
    (bundle / "vendor" / "three.module.js").unlink()
    monkeypatch.setattr(qa, "available_driver",
                        lambda budget=None: {"kind": "playwright_python", "browser_executable": "/usr/bin/true"})
    report = qa.run_bundle_qa(bundle, {"assets": []}, proof_path=tmp_path / "proof.json")
    assert report["ok"] is False
    assert report["code"] == "three_runtime_missing"


# ------------------------------------------------------- 4. driver detection matches execution

def test_detected_driver_is_executable_driver(tmp_path, monkeypatch):
    import lib.asset_runtime.browser_qa as qa

    # QA supports exactly one driver. Detection must report the browser binary it
    # would actually launch, or say why it cannot.
    fake = tmp_path / "chromium"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)
    monkeypatch.setattr(qa.subprocess, "run", lambda *a, **k: type(
        "P", (), {"returncode": 0, "stdout": json.dumps({"path": str(fake)}), "stderr": ""})())
    monkeypatch.setattr(qa, "_which", lambda name: name)  # playwright importable
    driver = qa.python_playwright()
    assert driver["kind"] == "playwright_python"
    assert driver["browser_executable"] == str(fake)
    assert Path(driver["browser_executable"]).is_file()


def test_missing_browser_download_is_reported_distinctly(monkeypatch):
    """A missing download and a broken driver need different fixes."""
    import lib.asset_runtime.browser_qa as qa

    monkeypatch.setattr(qa.subprocess, "run", lambda *a, **k: type(
        "P", (), {"returncode": 0, "stdout": json.dumps({"path": "/nonexistent/browser"}),
                  "stderr": ""})())
    result = qa.python_playwright()
    assert result["kind"] is None
    assert "playwright install chromium" in result["reason"]


def test_driver_startup_failure_surfaces_its_own_message(monkeypatch):
    import lib.asset_runtime.browser_qa as qa

    monkeypatch.setattr(qa.subprocess, "run", lambda *a, **k: type(
        "P", (), {"returncode": 1, "stdout": "",
                  "stderr": "error while loading shared libraries: libatomic.so.1"})())
    result = qa.python_playwright()
    assert result["kind"] is None
    assert "libatomic" in result["reason"]


# ------------------------------------------------------- 5. mask keeps interior colours

def test_mask_keeps_interior_pixels_that_resemble_background(tmp_path):
    """Purple bodywork on a magenta sheet must not be punched into a hole."""
    from lib.asset_runtime.masking import derive_matching

    background = (255, 0, 255)
    image = Image.new("RGBA", (128, 128), (*background, 255))
    # Subject body, with an interior patch whose colour is close to the backdrop.
    image.paste((20, 120, 200, 255), (24, 24, 104, 104))
    image.paste((250, 5, 250, 255), (48, 48, 80, 80))
    path = tmp_path / "sheet.png"
    image.save(path)
    sheet = {"id": "s", "columns": 1, "rows": 1,
             "items": [{"key": "car", "state": "normal"}]}
    report = derive_matching(sheet, path, tmp_path / "run", write_masks=True)
    assert report["ok"] is True
    mask_path = tmp_path / "run" / "matches" / "masks" / "car__normal.png"
    with Image.open(mask_path) as mask:
        # Centre of the interior patch must remain opaque; a global colour key
        # would have removed it.
        assert mask.getpixel((64 - 24, 64 - 24)) == 255


def test_mask_rejects_two_subjects_in_one_slot(tmp_path):
    from lib.asset_runtime.masking import derive_matching

    image = Image.new("RGBA", (256, 64), (255, 0, 255, 255))
    image.paste((20, 120, 200, 255), (8, 8, 40, 56))
    image.paste((20, 120, 200, 255), (60, 8, 92, 56))
    path = tmp_path / "sheet.png"
    image.save(path)
    sheet = {"id": "s", "columns": 2, "rows": 1,
             "items": [{"key": "a", "state": "normal"}, {"key": "b", "state": "normal"}]}
    with pytest.raises(ArtError) as error:
        derive_matching(sheet, path, tmp_path / "run")
    assert error.value.code == "sheet_slot_conflict"
    assert not (tmp_path / "run" / "matches" / "s.json").exists()


# ------------------------------------------------------- 6. candidate status is uniform

def _bundle(tmp_path):
    plan = validate_plan({
        "schema_version": "3.0", "run_id": "cand",
        "references": [{"id": "ref", "file": "ref.png", "analysis": "x", "license": "user_owned"}],
        "budget": {"max_assets": 4, "max_model_calls": 0, "max_delivery_bytes": 1000000},
        "assets": [{"key": "a", "type": "sprite", "size": [32, 32],
                    "code": {"template": "sort_ball", "params": {"color": "#F3263F"}}}]},
        _ref_dir(tmp_path))
    bundle = tmp_path / "bundle"
    (bundle / "images").mkdir(parents=True)
    canvas = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    canvas.paste((243, 38, 63, 255), (4, 4, 28, 28))
    target = bundle / "images" / "a.png"
    canvas.save(target)
    write_manifest(plan, [{"key": "a", "id": "a", "state": "normal", "type": "sprite",
                           "file": "images/a.png", "sha256": digest_file(target),
                           "bytes": target.stat().st_size, "source": "code_render",
                           "provenance": {"renderer": "code2image"},
                           "logical_size": [32, 32], "pixel_size": [32, 32],
                           "pivot": [0.5, 0.5], "alpha_bbox": [4, 4, 28, 28],
                           "trim_offset": [0, 0], "source_size": [32, 32],
                           "background_mode": "transparent"}], bundle)
    return plan, bundle


def test_candidate_export_overrides_approved_status(tmp_path):
    """An approved source bundle must not leak `approved` into a candidate."""
    plan, bundle = _bundle(tmp_path)
    # Make the source bundle look approved on disk.
    manifest = json.loads((bundle / "manifest.json").read_text())
    manifest["status"] = "approved"
    (bundle / "manifest.json").write_text(json.dumps(manifest))
    verify(bundle, plan)
    manifest = json.loads((bundle / "manifest.json").read_text())
    manifest["status"] = "approved"
    (bundle / "manifest.json").write_text(json.dumps(manifest))

    out = tmp_path / "candidate"
    result = export_candidate(bundle, out, plan, runtime_proof=None)
    assert result["status"] == "candidate"
    assert result["manifest_status"] == "candidate"
    assert result["checks_status"] == "candidate"
    assert json.loads((out / "manifest.json").read_text())["status"] == "candidate"
    checks = json.loads((out / "checks.json").read_text())
    assert checks["release_approved"] is False
    assert checks["status"] == "candidate"


# ------------------------------------------------------- 7. part presentation

def test_parts_accept_bevel_and_shading_controls():
    """Rounding and shading are what separate a blockout from a model.

    Without them every hand-built part renders as a flat-edged box, which is
    exactly why earlier 3D output looked far worse than the reference art.
    """
    import lib.asset_runtime.code_backend as cb

    style = cb._style({})
    task = cb._model_task({
        "recipe": "parts",
        "parts": [
            {"name": "hull", "type": "box", "size": [3.6, 1.3, 0.7],
             "bevel": 0.035, "bevel_segments": 3, "smooth": True},
            {"name": "glass", "type": "box", "size": [0.5, 0.05, 0.3],
             "bevel": 0.01, "smooth": False, "roughness": 0.12, "metallic": 0.1},
            {"name": "tyre", "type": "cylinder", "radius": 0.3, "depth": 0.17,
             "roughness": 0.75},
        ],
    }, [256, 256], style)

    hull, glass, tyre = task["parts"]
    assert hull["bevel"] == 0.035 and hull["bevel_segments"] == 3
    assert glass["smooth"] is False
    assert glass["roughness"] == 0.12 and glass["metallic"] == 0.1
    assert tyre["roughness"] == 0.75
    # Defaults exist so a part without presentation fields is still usable.
    assert tyre["bevel"] == 0.0 and tyre["smooth"] is True
    assert tyre["metallic"] == 0.25


def test_part_presentation_fields_are_bounded():
    import lib.asset_runtime.code_backend as cb
    from lib.common import ArtError

    style = cb._style({})
    with pytest.raises(ArtError):
        cb._model_task({"recipe": "parts", "parts": [
            {"name": "x", "type": "box", "size": [1, 1, 1], "bevel": 9.0}]}, [64, 64], style)
    with pytest.raises(ArtError):
        cb._model_task({"recipe": "parts", "parts": [
            {"name": "x", "type": "box", "size": [1, 1, 1], "roughness": 4.0}]}, [64, 64], style)


def test_geometry_can_carry_global_bevel_and_smooth():
    import lib.asset_runtime.code_backend as cb

    task = cb._model_task({
        "recipe": "parts", "geometry": {"bevel": 0.04, "smooth": True},
        "parts": [{"name": "b", "type": "box", "size": [1, 1, 1]}],
    }, [64, 64], cb._style({}))
    assert task["geometry"]["bevel"] == 0.04
    assert task["geometry"]["smooth"] is True
