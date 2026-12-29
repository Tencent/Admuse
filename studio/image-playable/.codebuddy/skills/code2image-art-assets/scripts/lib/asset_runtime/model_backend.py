"""Review-gated sheet extraction: turn Agent-generated sheets into bundle assets.

This module never calls an image API. The Agent produces the sheet with
`image_generate`; this code validates the matching record, crops, mattes and
publishes each asset. Returned dimensions are observed facts, not a reason to
discard a paid image: the caller passes real size when cutting.

Matching boxes use half-open sheet coordinates. Optional masks must have exactly
sheet or crop dimensions and a digest; masks are never silently resized. Optional
``shared_scale`` is a positive scalar or a mapping from item key to pixels/pixel.
Otherwise states of the same key use one computed scale. Optional source_pivot
uses crop pixel coordinates. Subject extraction requires genuine transparent
edges before any output padding. Opaque backgrounds are explicitly exempt.
"""
from __future__ import annotations

import hashlib
import importlib
import io
import json
import math
import os
import re
import warnings
from pathlib import Path

from PIL import Image, ImageChops

from ..common import ArtError, canonical_json, digest_bytes, digest_file

MAX_IMAGE_BYTES = 24 * 1024 * 1024
MAX_IMAGE_PIXELS = 16 * 1024 * 1024
MAX_MATCHING_BYTES = 1024 * 1024
MAX_PROMPT_BYTES = 128 * 1024
MIN_CONFIDENCE = 0.90
_SHA = re.compile(r"^[0-9a-f]{64}$")
_OPAQUE_TYPES = {"background", "opaque_background"}


def _fail(code: str, message: str):
    raise ArtError(code, message)


def _number(value, *, positive=False):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and (not positive or value > 0))


def _size(value, label):
    if (not isinstance(value, (list, tuple)) or len(value) != 2
            or any(not isinstance(v, int) or isinstance(v, bool) or v <= 0 for v in value)
            or value[0] * value[1] > MAX_IMAGE_PIXELS):
        _fail("sheet_invalid", f"{label} must be positive integer [width,height] within the pixel limit")
    return tuple(value)


def _pivot(value, label):
    if (not isinstance(value, (list, tuple)) or len(value) != 2
            or any(not _number(v) or not 0 <= v <= 1 for v in value)):
        _fail("sheet_invalid", f"{label} must be normalized [x,y] in [0,1]")
    return list(value)


def _validate_sheet(sheet):
    if not isinstance(sheet, dict):
        _fail("sheet_invalid", "sheet must be an object")
    required = {"id", "prompt", "size", "columns", "rows", "items"}
    if not required <= sheet.keys():
        _fail("sheet_invalid", "Missing sheet fields: " + ", ".join(sorted(required - sheet.keys())))
    sheet.setdefault("reference_mode", "text_analysis")
    if not isinstance(sheet["id"], str) or not sheet["id"].strip():
        _fail("sheet_invalid", "sheet.id must be a nonempty string")
    if not isinstance(sheet["prompt"], str) or not sheet["prompt"].strip():
        _fail("sheet_invalid", "sheet.prompt must be nonempty")
    if len(sheet["prompt"].encode("utf-8")) > MAX_PROMPT_BYTES:
        _fail("model_request_too_large", "Prompt exceeds the byte limit")
    _size(sheet["size"], "sheet.size")
    for name in ("columns", "rows"):
        if not isinstance(sheet[name], int) or isinstance(sheet[name], bool) or sheet[name] <= 0:
            _fail("sheet_invalid", f"sheet.{name} must be a positive integer")
    if not isinstance(sheet["reference_mode"], str) or sheet["reference_mode"] not in {"text_analysis", "image_conditioned"}:
        _fail("sheet_invalid", "Unsupported reference_mode")
    items = sheet["items"]
    if not isinstance(items, list) or not items or len(items) > sheet["columns"] * sheet["rows"]:
        _fail("sheet_invalid", "items must be nonempty and fit the declared grid")
    seen, groups = set(), {}
    for item in items:
        required_item = {"key", "state", "size", "pivot", "type"}
        if not isinstance(item, dict) or not required_item <= item.keys():
            _fail("sheet_invalid", "Each item requires key,state,size,pivot,type")
        if any(not isinstance(item[n], str) or not item[n].strip() for n in ("key", "state", "type")):
            _fail("sheet_invalid", "Item key,state,type must be nonempty strings")
        pair = (item["key"], item["state"])
        if pair in seen:
            _fail("sheet_invalid", "Duplicate key/state in sheet")
        seen.add(pair)
        size = _size(item["size"], "item.size")
        pivot = _pivot(item["pivot"], "item.pivot")
        contract = (size, tuple(pivot), item["type"])
        if item["key"] in groups and groups[item["key"]] != contract:
            _fail("sheet_state_contract_invalid", "States of one key require identical size, pivot, and type")
        groups[item["key"]] = contract
    for owner in (sheet,):
        if any(name in owner for name in ("fixture", "fixture_mode", "offline")):
            _fail("model_provider_invalid", "Production fixture switches are unsupported")
    return items


def _png(image):
    stream = io.BytesIO()
    image.save(stream, "PNG")
    return stream.getvalue()


def _open_image(raw):
    if not raw or len(raw) > MAX_IMAGE_BYTES:
        _fail("model_image_too_large", "Image is empty or exceeds the byte limit")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw)) as image:
                if image.width * image.height > MAX_IMAGE_PIXELS or getattr(image, "n_frames", 1) != 1:
                    _fail("model_image_invalid", "Image must be single-frame and within the pixel limit")
                if image.format not in {"PNG", "JPEG", "WEBP"}:
                    _fail("model_image_invalid", "Supported actual formats are PNG, JPEG, and WEBP")
                fmt = image.format
                image.load()
                return image.convert("RGBA"), fmt
    except ArtError:
        raise
    except Exception:
        _fail("model_image_invalid", "Bytes are not a supported decodable image")


def _publish(path, data):
    """Publish a new file without overwriting any older output."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("xb") as stream:
            stream.write(data)
    except FileExistsError:
        _fail("model_output_exists", "Output already exists; use a new work directory instead of regenerating")
    except OSError:
        _fail("model_output_write_failed", "Unable to write model output")


def _review(message):
    _fail("sheet_review_required", message)


def _load_matching(path):
    try:
        if path.stat().st_size > MAX_MATCHING_BYTES:
            _review("Matching JSON exceeds the byte limit")
        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    _review("Duplicate JSON field in matching")
                result[key] = value
            return result
        result = json.loads(path.read_bytes(), object_pairs_hook=unique_object)
    except (OSError, ValueError, UnicodeError):
        _review("A readable, valid matching JSON is required")
    if not isinstance(result, dict):
        _review("Matching must be an object")
    return result


def _valid_sha(value):
    return isinstance(value, str) and bool(_SHA.fullmatch(value)) and value != "0" * 64


def _validate_matching(matching, items, sheet_hash, dimensions):
    # `algorithm` is allowed because derived boxes are geometry evidence, not art
    # approval: the record says so explicitly, and visual approval still requires
    # a separate review bound to the rendered pixels.
    if (matching.get("sheet_sha256") != sheet_hash or not isinstance(matching.get("reviewer"), str)
            or matching.get("reviewer") not in {"vlm", "human", "algorithm"}
            or matching.get("decision") not in {"approved", "geometry_approved"}):
        _review("Matching requires an approved review bound to the exact sheet SHA-256")
    records = matching.get("items")
    if not isinstance(records, list) or len(records) != len(items):
        _review("Matching must cover every sheet item exactly once")
    expected = {(i["key"], i["state"]) for i in items}
    seen, by_pair = set(), {}
    for record in records:
        if not isinstance(record, dict) or not {"key", "state", "bbox", "confidence"} <= record.keys():
            _review("Each matching item needs key,state,bbox,confidence")
        if not isinstance(record["key"], str) or not isinstance(record["state"], str):
            _review("Matching key/state must be strings")
        pair = (record["key"], record["state"])
        if pair not in expected or pair in seen:
            _review("Matching includes unknown or duplicate key/state")
        seen.add(pair)
        bbox = record["bbox"]
        if (not isinstance(bbox, list) or len(bbox) != 4
                or any(not isinstance(v, int) or isinstance(v, bool) for v in bbox)
                or not 0 <= bbox[0] < bbox[2] <= dimensions[0]
                or not 0 <= bbox[1] < bbox[3] <= dimensions[1]):
            _review("Crop bbox must be positive, integral, half-open, and inside the sheet")
        confidence = record["confidence"]
        if not _number(confidence) or not MIN_CONFIDENCE <= confidence <= 1:
            _review("Every matching item requires confidence >= 0.90 and <= 1")
        if "mask_file" in record:
            if not isinstance(record["mask_file"], str) or not record["mask_file"] or not _valid_sha(record.get("mask_sha256")):
                _review("Explicit masks require a local mask_file and a real mask_sha256")
        elif "mask_sha256" in record or "mask_space" in record:
            _review("Mask hash/space requires mask_file")
        by_pair[pair] = record
    boxes = [r["bbox"] for r in records]
    for index, a in enumerate(boxes):
        for b in boxes[index + 1:]:
            if max(a[0], b[0]) < min(a[2], b[2]) and max(a[1], b[1]) < min(a[3], b[3]):
                _review("Matching crop boxes must not overlap")
    scale = matching.get("shared_scale")
    if scale is not None:
        values = scale.values() if isinstance(scale, dict) else [scale]
        if isinstance(scale, dict) and (not scale or not set(scale) <= {i["key"] for i in items}):
            _review("shared_scale mapping must use known item keys")
        if any(not _number(v, positive=True) for v in values):
            _review("shared_scale must be positive finite pixels per source pixel")
    return by_pair


def _edge_max(alpha):
    w, h = alpha.size
    return max(alpha.crop(box).getextrema()[1] for box in ((0, 0, w, 1), (0, h - 1, w, h), (0, 0, 1, h), (w - 1, 0, w, h)))


def _check_alpha(image):
    alpha = image.getchannel("A")
    if not alpha.getbbox() or alpha.getextrema()[0] == 255:
        _fail("sheet_mask_invalid", "Subject alpha must contain both visible pixels and real transparent pixels")
    if _edge_max(alpha) != 0:
        _fail("sheet_alpha_boundary_invalid", "Subject crop has nontransparent edges; review a wider crop or a genuine mask")
    return alpha.getbbox()


def _check_background(original, masked):
    # Conservative uniform-corner background check. A reviewed mask must not
    # simply preserve an opaque rectangular background inside added padding.
    rgb = original.convert("RGB")
    w, h = rgb.size
    corners = [rgb.getpixel(p) for p in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))]
    bg = corners[0]
    if not all(max(abs(c[j] - bg[j]) for j in range(3)) <= 8 for c in corners):
        return {"method": "uniform_corner_color", "decision": "inconclusive"}
    sample = masked.copy()
    sample.thumbnail((256, 256), Image.Resampling.NEAREST)
    visible = residual = 0
    for p in getattr(sample, "get_flattened_data", sample.getdata)():
        if p[3] >= 32:
            visible += 1
            if max(abs(p[j] - bg[j]) for j in range(3)) <= 8:
                residual += 1
    ratio = residual / max(1, visible)
    if ratio > 0.10:
        _fail("sheet_background_remaining", "Uniform source background remains in subject alpha; a real cutout is required")
    return {"method": "uniform_corner_color", "decision": "passed", "color": list(bg), "residual_fraction": ratio}


def _decontaminate_edges(masked, background_check):
    """Remove a known uniform matte from semitransparent boundary RGB.

    Native alpha is never modified. Inconclusive backgrounds remain untouched
    and are truthfully recorded, rather than guessed from a single pixel.
    """
    bg = background_check.get("color")
    if bg is None:
        return masked, {"method": "none", "decision": "inconclusive"}
    result = masked.copy()
    pixels, affected = result.load(), 0
    for y in range(result.height):
        for x in range(result.width):
            p = pixels[x, y]
            alpha = p[3]
            if 0 < alpha < 255:
                channels = [max(0, min(255, round((p[c] * 255 - bg[c] * (255 - alpha)) / alpha))) for c in range(3)]
                pixels[x, y] = (*channels, alpha)
                affected += 1
            elif alpha == 0:
                pixels[x, y] = (0, 0, 0, 0)
    return result, {"method": "uniform_matte_alpha_unmix", "background_rgb": bg, "affected_pixels": affected}


def _explicit_mask(record, matching_path, image_size, bbox):
    path = Path(record["mask_file"])
    if not path.is_absolute():
        path = matching_path.parent / path
    try:
        if path.stat().st_size > MAX_IMAGE_BYTES:
            _review("Mask exceeds the image byte limit")
        raw = path.read_bytes()
    except OSError:
        _review("Approved mask file is missing or unreadable")
    if digest_bytes(raw) != record["mask_sha256"]:
        _review("Approved mask SHA-256 does not match")
    mask_image, _ = _open_image(raw)
    # Preserve grayscale luminance for L/RGB masks. For RGBA with meaningful
    # alpha, use that alpha instead of treating RGB colors as coverage.
    with Image.open(io.BytesIO(raw)) as source:
        mask = source.getchannel("A") if "A" in source.getbands() and source.getchannel("A").getextrema()[0] < 255 else source.convert("L")
    crop_size = (bbox[2] - bbox[0], bbox[3] - bbox[1])
    space = record.get("mask_space")
    if space is None:
        space = "sheet" if mask.size == image_size else "crop" if mask.size == crop_size else None
    if not isinstance(space, str) or space not in {"sheet", "crop"} or mask.size != (image_size if space == "sheet" else crop_size):
        _review("Mask must match declared sheet/crop dimensions exactly; resizing is forbidden")
    if space == "sheet":
        mask = mask.crop(bbox)
    return mask, {"mask_source": "reviewed_explicit_mask", "mask_sha256": digest_bytes(raw),
                  "mask_space": space, "mask_original_size": list(mask_image.size),
                  "mask_crop_sha256": digest_bytes(_png(mask))}


def _remove_background(image, sheet):
    """Use rembg ONNX only with an explicitly supplied, already local model.

    u2net_custom reads a model_path without its downloader. No installation,
    model acquisition, or production mock fallback is performed here.
    """
    value = sheet.get("rembg_model_path")
    if not isinstance(value, (str, Path)) or not Path(value).is_file() or Path(value).suffix.lower() != ".onnx":
        _fail("rembg_missing", "Opaque subject requires a reviewed mask or rembg with an approved local rembg_model_path (.onnx)")
    try:
        rembg = importlib.import_module("rembg")
        importlib.import_module("onnxruntime")
    except ImportError:
        _fail("rembg_missing", "rembg and ONNX Runtime are required; no models or packages are installed automatically")
    try:
        session = rembg.new_session("u2net_custom", model_path=str(value), providers=["CPUExecutionProvider"])
        result = rembg.remove(image, session=session)
        if not isinstance(result, Image.Image) or result.size != image.size:
            _fail("sheet_mask_invalid", "rembg must preserve crop space exactly")
        return result.convert("RGBA"), {"mask_source": "rembg_onnx", "rembg_model_sha256": digest_file(Path(value))}
    except ArtError:
        raise
    except Exception:
        _fail("rembg_failed", "Local rembg ONNX inference failed; no paid generation retry was attempted")


def _prepare_crop(item, record, image, matching_path, sheet):
    bbox = record["bbox"]
    crop = image.crop(bbox)
    original = crop.copy()
    detail = {"sheet_bbox": list(bbox), "crop_sha256": digest_bytes(_png(crop))}
    opaque = item["type"] in _OPAQUE_TYPES
    if opaque:
        if "mask_file" in record or crop.getchannel("A").getextrema()[0] != 255:
            _fail("sheet_background_invalid", "Opaque background requires opaque pixels and no subject mask")
        detail.update(mask_source="none", background_mode="opaque")
        trim = (0, 0, crop.width, crop.height)
    else:
        if "mask_file" in record:
            mask, mask_detail = _explicit_mask(record, matching_path, image.size, bbox)
            crop.putalpha(ImageChops.multiply(crop.getchannel("A"), mask))
            detail.update(mask_detail)
        elif crop.getchannel("A").getextrema()[0] < 255:
            detail.update(mask_source="native_alpha", mask_space="crop")
        else:
            crop, mask_detail = _remove_background(crop, sheet)
            detail.update(mask_detail)
        trim = _check_alpha(crop)  # check BEFORE trimming/padding
        if detail["mask_source"] != "native_alpha":
            detail["background_check"] = _check_background(original, crop)
            crop, detail["background_decontamination"] = _decontaminate_edges(crop, detail["background_check"])
        else:
            detail["background_check"] = {"method": "native_alpha", "decision": "passed"}
            detail["background_decontamination"] = {"method": "none", "decision": "native_alpha_preserved"}
        detail["cutout_sha256"] = digest_bytes(_png(crop))
        detail.update(background_mode="transparent", source_alpha_bbox=list(trim), source_edge_alpha_max=0,
                      transformed_mask_sha256=digest_bytes(_png(crop.getchannel("A"))))
    trimmed = crop.crop(trim)
    detail.update(trim_bbox=list(trim), trim_offset=list(trim[:2]), trimmed_crop_sha256=digest_bytes(_png(trimmed)))
    target = tuple(item["size"])
    margin = 0 if opaque else 1
    if not opaque and min(target) < 3:
        _fail("sheet_size_invalid", "Subject output requires room for a transparent boundary")
    fit = min((target[0] - 2 * margin) / trimmed.width, (target[1] - 2 * margin) / trimmed.height)
    anchor = record.get("source_pivot")
    if anchor is not None:
        if (not isinstance(anchor, list) or len(anchor) != 2 or any(not _number(v) for v in anchor)
                or not 0 <= anchor[0] <= crop.width or not 0 <= anchor[1] <= crop.height):
            _review("source_pivot must be [x,y] in crop pixel space")
        # Target pivot is logical sheet geometry. Constrain both sides of the
        # authored source anchor to fit at precisely that target anchor.
        for axis in (0, 1):
            left = anchor[axis] - trim[axis]
            right = trim[axis + 2] - anchor[axis]
            available_left = target[axis] * item["pivot"][axis] - margin
            available_right = target[axis] * (1 - item["pivot"][axis]) - margin
            for extent, available in ((left, available_left), (right, available_right)):
                if extent > 0:
                    fit = min(fit, available / extent)
        if fit <= 0:
            _review("source_pivot cannot fit the requested logical pivot with transparent edges")
    return {"item": item, "record": record, "trimmed": trimmed, "detail": detail, "fit": fit,
            "margin": margin, "source_pivot": anchor}


def extract_sheet(sheet: dict, generated: dict, matching_path: Path, work_dir: Path) -> list[dict]:
    """Extract only after full approved matching; missing review is pending.

    This function never calls generate_sheet or a model API. Validation is
    completed for every item before any delivery file is published.
    """
    items = _validate_sheet(sheet)
    if not isinstance(generated, dict) or generated.get("kind") != "sheet":
        _review("A generated sheet artifact is required")
    files = generated.get("files")
    metadata = generated.get("metadata")
    if (not isinstance(files, dict) or not isinstance(files.get("sheet"), (str, Path))
            or not isinstance(metadata, dict)
            or metadata.get("api_called") is not True
            or any(not _valid_sha(metadata.get(name)) for name in ("image_sha256", "prompt_sha256", "response_sha256", "source_image_sha256"))):
        _review("Generated artifact requires api_called=true and real sheet, prompt, response, and source-image SHA-256 digests")
    path = Path(files["sheet"])
    try:
        if path.stat().st_size > MAX_IMAGE_BYTES:
            _review("Sheet exceeds the byte limit")
        raw = path.read_bytes()
    except OSError:
        _review("Generated sheet is missing or unreadable")
    sheet_hash = digest_bytes(raw)
    if sheet_hash != metadata["image_sha256"]:
        _review("Generated sheet SHA-256 changed")
    image, fmt = _open_image(raw)
    if fmt != "PNG":
        _review("Generated sheet must be an actual PNG")
    actual_size = list(image.size)
    requested_size = list(sheet["size"])
    size_warning = None
    if actual_size != requested_size:
        # The provider may return a fixed canvas regardless of the request. The
        # matching bbox is authored in real pixel space, so crop with the actual
        # size and report the deviation instead of failing after money was spent.
        sheet = {**sheet, "size": actual_size}
        size_warning = "requested_size_rejected_by_provider"
    matching_path = Path(matching_path)
    matching = _load_matching(matching_path)
    by_pair = _validate_matching(matching, items, sheet_hash, image.size)
    prepared = [_prepare_crop(i, by_pair[(i["key"], i["state"])], image, matching_path, sheet) for i in items]
    group_fit = {}
    for entry in prepared:
        key = entry["item"]["key"]
        group_fit[key] = min(group_fit.get(key, math.inf), entry["fit"])
    requested_scale = matching.get("shared_scale")
    outputs = []
    matching_hash = digest_bytes(canonical_json(matching).encode("utf-8"))
    for entry in prepared:
        item, record, trimmed = entry["item"], entry["record"], entry["trimmed"]
        key = item["key"]
        scale = requested_scale.get(key, group_fit[key]) if isinstance(requested_scale, dict) else requested_scale
        scale = group_fit[key] if scale is None else scale
        if scale > group_fit[key] + 1e-9:
            _review("Approved shared_scale would clip a state or violate its transparent boundary")
        dimensions = (max(1, math.floor(trimmed.width * scale + 1e-9)), max(1, math.floor(trimmed.height * scale + 1e-9)))
        resized = trimmed.resize(dimensions, Image.Resampling.LANCZOS)
        target, pivot, margin = tuple(item["size"]), item["pivot"], entry["margin"]
        if entry["source_pivot"] is None:
            offset = tuple(margin + round((target[a] - 2 * margin - dimensions[a]) * pivot[a]) for a in (0, 1))
        else:
            trim_bbox = entry["detail"]["trim_bbox"]
            offset = tuple(round(target[a] * pivot[a] - (entry["source_pivot"][a] - trim_bbox[a]) * scale) for a in (0, 1))
        if any(offset[a] < margin or offset[a] + dimensions[a] > target[a] - margin for a in (0, 1)):
            _review("Crop transform would clip source pixels or alpha boundary")
        opaque = item["type"] in _OPAQUE_TYPES
        if opaque:
            # Backgrounds fill their requested viewport, with truthful separate
            # x/y scale rather than pretending they use subject shared scaling.
            if requested_scale is not None and (not isinstance(requested_scale, dict) or key in requested_scale):
                _review("shared_scale is a subject-state feature; backgrounds use explicit viewport resizing")
            canvas = trimmed.resize(target, Image.Resampling.LANCZOS)
            offset, dimensions = (0, 0), target
            transform_scale = [target[0] / trimmed.width, target[1] / trimmed.height]
        else:
            canvas = Image.new("RGBA", target, (0, 0, 0, 0))
            canvas.alpha_composite(resized, offset)
            _check_alpha(canvas)
            transform_scale = [dimensions[0] / trimmed.width, dimensions[1] / trimmed.height]
        transform = {"sheet_bbox": record["bbox"], "trim_bbox": entry["detail"]["trim_bbox"],
                     "nominal_shared_scale": scale, "actual_scale_xy": transform_scale,
                     "translation": list(offset), "source_pivot": entry["source_pivot"],
                     "logical_output_pivot": list(pivot), "output_size": list(target), "resampling": "LANCZOS"}
        png = _png(canvas)
        name = "item-" + digest_bytes(canonical_json([sheet["id"], key, item["state"]]).encode("utf-8"))[:24] + ".png"
        output = Path(work_dir) / "extracted" / name
        if output.exists():
            _fail("model_output_exists", "An extracted output exists; use a new delivery work directory")
        provenance = {"source": "image_model", "sheet_sha256": sheet_hash, "matching_sha256": matching_hash,
                      "reviewer": matching["reviewer"], "review_decision": "approved", "confidence": record["confidence"],
                      **entry["detail"], "transform": transform,
                      "crop_transform_sha256": digest_bytes(canonical_json(transform).encode("utf-8")),
                      "image_sha256": digest_bytes(png), "alpha_bbox": list(canvas.getchannel("A").getbbox()),
                      "output_edge_alpha_max": _edge_max(canvas.getchannel("A")),
                      "output_mask_sha256": digest_bytes(_png(canvas.getchannel("A"))),
                      "shared_scale": scale if not opaque else None,
                      "requested_sheet_size": requested_size,
                      "actual_sheet_size": actual_size,
                      **({"size_warning": size_warning} if size_warning else {}),
                      "image_model": {"api_called": True,
                                      **{n: metadata[n] for n in ("prompt_sha256", "response_sha256", "source_image_sha256")},
                                      **{n: metadata[n] for n in ("prompt_source", "model", "reference_mode")
                                         if isinstance(metadata.get(n), str) and metadata[n].strip() and metadata[n] != "unknown"}}}
        outputs.append(({"key": key, "state": item["state"], "type": item["type"], "size": list(target),
                         "pivot": list(pivot), "files": {"image": output}, "provenance": provenance}, png))
    for result, png in outputs:
        _publish(result["files"]["image"], png)
    return [result for result, _ in outputs]
