"""Sheet extraction tests: crop, matte, and refuse unapproved matching.

This module is the only sheet code left in the skill. It never calls an image
API — the Agent produces the sheet — so tests here cover extraction contracts
only: reviewed matching, half-open boxes, mask validation, alpha boundaries.
"""
from __future__ import annotations

import copy
import io
import json

import pytest
from PIL import Image, ImageDraw

from lib.asset_runtime import model_backend as backend
from lib.common import ArtError, digest_bytes, digest_file


@pytest.fixture
def sheet():
    return {"id": "hero-sheet", "prompt": "A red character in two states", "size": [64, 32],
            "columns": 2, "rows": 1, "reference_mode": "text_analysis", "items": [
                {"key": "hero", "state": "idle", "type": "sprite", "size": [32, 32], "pivot": [0.5, 0.5]},
                {"key": "hero", "state": "run", "type": "sprite", "size": [32, 32], "pivot": [0.5, 0.5]}]}


def image_bytes(image, fmt="PNG"):
    out = io.BytesIO()
    image.save(out, fmt)
    return out.getvalue()


def subject_image(opaque=False):
    image = Image.new("RGBA" if not opaque else "RGB", (64, 32), (255, 255, 255, 0) if not opaque else "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((8, 8, 23, 23), fill=(255, 40, 20, 255) if not opaque else (255, 40, 20))
    draw.rectangle((40, 6, 55, 25), fill=(255, 40, 20, 255) if not opaque else (255, 40, 20))
    return image


def generated_file(tmp_path, image):
    path = tmp_path / "sheet.png"
    path.write_bytes(image_bytes(image))
    return {"kind": "sheet", "files": {"sheet": path}, "metadata": {"image_sha256": digest_file(path),
            "source_image_sha256": digest_file(path), "api_called": True,
            "model": "test-model", "prompt_sha256": digest_bytes(b"actual prompt"),
            "response_sha256": digest_bytes(b"actual response")}}


def matching_file(tmp_path, generated, **extra):
    value = {"sheet_sha256": generated["metadata"]["image_sha256"], "reviewer": "human", "decision": "approved",
             "items": [{"key": "hero", "state": "idle", "bbox": [0, 0, 32, 32], "confidence": 0.99},
                       {"key": "hero", "state": "run", "bbox": [32, 0, 64, 32], "confidence": 0.99}], **extra}
    path = tmp_path / "matching.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    return path, value


def assert_error(code, function, *args, **kwargs):
    with pytest.raises(ArtError) as error:
        function(*args, **kwargs)
    assert error.value.code == code
    assert "test-secret-never-persist" not in str(error.value)
    return error.value


def test_extract_native_alpha_unified_scale_pivot_and_hashes(sheet, tmp_path):
    generated = generated_file(tmp_path, subject_image())
    matching, _ = matching_file(tmp_path, generated)
    results = backend.extract_sheet(sheet, generated, matching, tmp_path)
    assert [(r["key"], r["state"]) for r in results] == [("hero", "idle"), ("hero", "run")]
    assert results[0]["provenance"]["shared_scale"] == results[1]["provenance"]["shared_scale"] == 1.5
    for result in results:
        assert result["size"] == [32, 32] and result["pivot"] == [0.5, 0.5]
        with Image.open(result["files"]["image"]) as image:
            assert image.size == (32, 32) and backend._edge_max(image.getchannel("A")) == 0
        provenance = result["provenance"]
        assert provenance["mask_source"] == "native_alpha"
        assert provenance["image_sha256"] == digest_file(result["files"]["image"])
        assert provenance["image_model"]["api_called"] is True
        assert provenance["image_model"]["source_image_sha256"] == generated["metadata"]["source_image_sha256"]
        assert "unknown" not in provenance["image_model"].values()
        for name in ("sheet_sha256", "matching_sha256", "crop_sha256", "crop_transform_sha256",
                     "transformed_mask_sha256", "output_mask_sha256"):
            assert backend._valid_sha(provenance[name])
    assert_error("model_output_exists", backend.extract_sheet, sheet, generated, matching, tmp_path)


@pytest.mark.parametrize("mutation", ["missing", "duplicate", "unknown", "not_approved", "bad_reviewer",
                                     "stale_hash", "confidence", "nan", "bool_confidence",
                                     "missing_bbox", "overlap"])
def test_matching_full_review_is_strict(sheet, tmp_path, mutation):
    generated = generated_file(tmp_path, subject_image())
    path, value = matching_file(tmp_path, generated)
    if mutation == "missing": value["items"].pop()
    elif mutation == "duplicate": value["items"][1] = copy.deepcopy(value["items"][0])
    elif mutation == "unknown": value["items"][1]["key"] = "unknown"
    elif mutation == "not_approved": value["decision"] = "pending"
    elif mutation == "bad_reviewer": value["reviewer"] = "detector"
    elif mutation == "stale_hash": value["sheet_sha256"] = "0" * 64
    elif mutation == "confidence": value["items"][1]["confidence"] = 0.89
    elif mutation == "nan": value["items"][1]["confidence"] = float("nan")
    elif mutation == "bool_confidence": value["items"][1]["confidence"] = True
    elif mutation == "missing_bbox": del value["items"][1]["bbox"]
    elif mutation == "overlap": value["items"][1]["bbox"] = [16, 0, 64, 32]
    path.write_text(json.dumps(value))
    assert_error("sheet_review_required", backend.extract_sheet, sheet, generated, path, tmp_path)
    assert not (tmp_path / "extracted").exists()


@pytest.mark.parametrize("bbox", [[-1, 0, 32, 32], [0, 0, 65, 32], [0, 0, 32, 33], [0, 0, 0, 32],
                                  [32, 0, 0, 32], [0.5, 0, 32, 32], [True, 0, 32, 32], [0, 0, 32]])
def test_crop_bounds(sheet, tmp_path, bbox):
    generated = generated_file(tmp_path, subject_image())
    path, value = matching_file(tmp_path, generated)
    value["items"][0]["bbox"] = bbox
    path.write_text(json.dumps(value))
    assert_error("sheet_review_required", backend.extract_sheet, sheet, generated, path, tmp_path)


def test_duplicate_json_fields_are_rejected(sheet, tmp_path):
    generated = generated_file(tmp_path, subject_image())
    path = tmp_path / "matching.json"
    path.write_text('{"decision":"pending","decision":"approved"}')
    assert_error("sheet_review_required", backend.extract_sheet, sheet, generated, path, tmp_path)


def test_changed_sheet_is_rejected(sheet, tmp_path):
    generated = generated_file(tmp_path, subject_image())
    matching, _ = matching_file(tmp_path, generated)
    generated["files"]["sheet"].write_bytes(image_bytes(subject_image(opaque=True)))
    assert_error("sheet_review_required", backend.extract_sheet, sheet, generated, matching, tmp_path)


def mask_matching(tmp_path, generated, full_sheet=False):
    path, value = matching_file(tmp_path, generated)
    for index, record in enumerate(value["items"]):
        mask = subject_image().getchannel("A") if full_sheet else subject_image().getchannel("A").crop(record["bbox"])
        mask_path = tmp_path / f"mask-{index}.png"
        mask.save(mask_path)
        record.update(mask_file=mask_path.name, mask_sha256=digest_file(mask_path),
                      mask_space="sheet" if full_sheet else "crop")
    path.write_text(json.dumps(value))
    return path, value


@pytest.mark.parametrize("full_sheet", [False, True])
def test_opaque_subject_with_approved_mask(sheet, tmp_path, full_sheet):
    generated = generated_file(tmp_path, subject_image(opaque=True))
    path, _ = mask_matching(tmp_path, generated, full_sheet=full_sheet)
    results = backend.extract_sheet(sheet, generated, path, tmp_path)
    for result in results:
        provenance = result["provenance"]
        assert provenance["mask_source"] == "reviewed_explicit_mask"
        assert provenance["background_check"]["decision"] == "passed"
        assert provenance["output_edge_alpha_max"] == 0
        assert provenance["mask_space"] == ("sheet" if full_sheet else "crop")


@pytest.mark.parametrize("failure", ["missing_file", "missing_hash", "wrong_hash", "wrong_size",
                                     "wrong_space", "empty", "fully_opaque"])
def test_mask_validation(sheet, tmp_path, failure):
    generated = generated_file(tmp_path, subject_image(opaque=True))
    path, value = mask_matching(tmp_path, generated)
    record = value["items"][0]
    code = "sheet_review_required"
    if failure == "missing_file": record["mask_file"] = "missing.png"
    elif failure == "missing_hash": del record["mask_sha256"]
    elif failure == "wrong_hash": record["mask_sha256"] = "a" * 64
    else:
        mask_path = tmp_path / record["mask_file"]
        if failure == "wrong_size": Image.new("L", (16, 16), 255).save(mask_path)
        elif failure == "wrong_space": record["mask_space"] = "sheet"
        elif failure == "empty":
            Image.new("L", (32, 32), 0).save(mask_path)
            code = "sheet_mask_invalid"
        elif failure == "fully_opaque":
            Image.new("L", (32, 32), 255).save(mask_path)
            code = "sheet_mask_invalid"
        record["mask_sha256"] = digest_file(mask_path)
    path.write_text(json.dumps(value))
    assert_error(code, backend.extract_sheet, sheet, generated, path, tmp_path)
    assert not (tmp_path / "extracted").exists()


def test_alpha_mask_intersects_original_alpha(sheet, tmp_path):
    generated = generated_file(tmp_path, subject_image())
    path, value = mask_matching(tmp_path, generated)
    # A mask covering transparent sheet pixels must not invent visible pixels.
    opaque = Image.new("L", (32, 32), 255)
    mask_path = tmp_path / "full.png"
    opaque.save(mask_path)
    value["items"][0].update(mask_file=mask_path.name, mask_sha256=digest_file(mask_path))
    path.write_text(json.dumps(value))
    results = backend.extract_sheet(sheet, generated, path, tmp_path)
    with Image.open(results[0]["files"]["image"]) as image:
        assert backend._edge_max(image.getchannel("A")) == 0


def test_opaque_subject_missing_rembg_is_explicit(sheet, tmp_path, monkeypatch):
    monkeypatch.setattr(backend.importlib, "import_module",
                        lambda name: (_ for _ in ()).throw(ImportError(name)))
    generated = generated_file(tmp_path, subject_image(opaque=True))
    path, _ = matching_file(tmp_path, generated)
    assert_error("rembg_missing", backend.extract_sheet, sheet, generated, path, tmp_path)


def test_background_is_allowed_opaque(sheet, tmp_path):
    """A background has no subject to matte, so opaque pixels are correct."""
    background_sheet = copy.deepcopy(sheet)
    background_sheet["items"] = [{"key": "bg", "state": "normal", "type": "background",
                                  "size": [64, 32], "pivot": [0.5, 0.5]}]
    generated = generated_file(tmp_path, subject_image(opaque=True))
    path, value = matching_file(tmp_path, generated)
    value["items"] = [{"key": "bg", "state": "normal", "bbox": [0, 0, 64, 32], "confidence": 0.99}]
    path.write_text(json.dumps(value))
    results = backend.extract_sheet(background_sheet, generated, path, tmp_path)
    assert results[0]["provenance"]["background_mode"] == "opaque"
    assert results[0]["provenance"]["mask_source"] == "none"


@pytest.mark.parametrize("name", ["image_sha256", "source_image_sha256", "prompt_sha256", "response_sha256"])
def test_extraction_requires_real_generation_digests(sheet, tmp_path, name):
    generated = generated_file(tmp_path, subject_image())
    generated["metadata"][name] = "0" * 64
    path, _ = matching_file(tmp_path, generated)
    assert_error("sheet_review_required", backend.extract_sheet, sheet, generated, path, tmp_path)


def test_extraction_requires_api_called(sheet, tmp_path):
    generated = generated_file(tmp_path, subject_image())
    generated["metadata"]["api_called"] = False
    path, _ = matching_file(tmp_path, generated)
    assert_error("sheet_review_required", backend.extract_sheet, sheet, generated, path, tmp_path)


def test_observed_sheet_size_uses_actual_coordinates(sheet, tmp_path):
    """A provider returning a different canvas must still cut correctly."""
    wide = Image.new("RGBA", (128, 32), (255, 255, 255, 0))
    draw = ImageDraw.Draw(wide)
    draw.rectangle((8, 8, 23, 23), fill=(255, 40, 20, 255))
    draw.rectangle((72, 6, 87, 25), fill=(255, 40, 20, 255))
    generated = generated_file(tmp_path, wide)
    path, value = matching_file(tmp_path, generated)
    value["items"] = [{"key": "hero", "state": "idle", "bbox": [0, 0, 32, 32], "confidence": 0.99},
                      {"key": "hero", "state": "run", "bbox": [64, 0, 96, 32], "confidence": 0.99}]
    path.write_text(json.dumps(value))
    results = backend.extract_sheet(sheet, generated, path, tmp_path)
    assert [r["size"] for r in results] == [[32, 32], [32, 32]]
    assert results[0]["provenance"]["actual_sheet_size"] == [128, 32]
