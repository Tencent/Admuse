#!/usr/bin/env python3
"""Copy / locale / layout / placement-adaptation dimension.

Visual style fit is a subjective judgement owned by the main agent (with
optional proxy metrics from assets.py) and separately accepted by the user.
This module only checks declared fragments and the completeness of the
adaptation surface.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from core import (PRESENTATION_BEDS, atomic_write_json, binding, checked_plan, emit, fail,
                  file_record, guard_outputs, load_json, need, parse_args, plan_inputs,
                  read_text, records_changed, resolve, sha256_file)

USAGE = {"check": "check --spec SPEC.json --out HTML [--save FILE]",
         "variants": "variants --spec SPEC.json [--save FILE]",
         "prepare": ("prepare --plan PLAN.json --out HTML --save REVIEW.json "
                     "[--story JSON] [--route JSON] [--audio JSON] [--source-audio JSON]"),
         "visual": "visual --plan PLAN.json --out HTML --record REVIEW.json [--save FILE]",
         "route": "route --plan PLAN.json --out HTML --record REVIEW.json [--save FILE]",
         "audio": "audio --plan PLAN.json --out HTML --record REVIEW.json [--save FILE]"}
VISUAL_STATES = ("opening", "selected", "hint", "error", "feedback_before", "feedback_after")
ROUTE_EVIDENCE = ("browser.replay",)
ACTIVE_INPUTS = {"tap", "click", "hold", "drag", "key"}
SURFACE = ("source_language", "target_language", "conversion_requested",
           "semantic_keys", "rtl", "font_fallback", "safe_area",
           "orientation", "end_card_layout", "dpr_or_performance_profile")
LANGUAGE_POLICY = ("visible copy language stays identical to the original unless "
                   "the user explicitly requests conversion; conversion must be "
                   "complete across all strings and visually reviewed")


def _spec_opts(opts):
    p = need(opts, "spec")
    if not p or not os.path.isfile(p):
        return None, None
    p = os.path.abspath(p)
    return load_json(p), os.path.dirname(p)


def _dim(spec):
    for d in spec.get("dimensions", []):
        if any(k in str(d.get("id", "")).lower()
               for k in ("presentation", "copy", "locale", "layout", "placement",
                         "文案", "本地化", "适配", "投放")):
            return d
    return None


def cmd_check(opts, pos):
    spec, _ = _spec_opts(opts)
    out = need(opts, "out")
    if spec is None or not out or not os.path.isfile(out):
        return fail("missing_args", usage=USAGE["check"])
    dim = _dim(spec)
    if dim is None:
        return fail("presentation_dimension_missing")
    converting = dim.get("conversion_requested", False)
    if not isinstance(converting, bool):
        return fail("conversion_requested_must_be_boolean")
    lk = dim.get("locale_keys")
    if converting and not all(isinstance(dim.get(k), str) and dim[k].strip()
                              for k in ("source_language", "target_language")):
        return fail("conversion_languages_required")
    if lk is not None:
        required = ("source", "target") if converting else ("source",)
        if not isinstance(lk, dict) or any(
            not isinstance(lk.get(side), list) or not lk[side] or
            any(not isinstance(key, str) or not key.strip() for key in lk[side])
            for side in required):
            return fail("locale_keys_incomplete")
    elif converting:
        return fail("locale_keys_incomplete")
    text = read_text(out)
    rows = []
    for c in dim.get("checks") or []:
        frag = c.get("fragment")
        present = (frag in text) if isinstance(frag, str) and frag else None
        rows.append({"id": c.get("id"), "present": present,
                     "verdict": c.get("verdict", "main_agent"),
                     "ok": present is True})
    # Declared locale-key completeness. The main agent lists the exact keys in
    # spec (source/target); the tool only counts their literal presence in the
    # artifact. It does NOT auto-discover keys in HTML/Cocos/base64 containers and
    # does not judge fonts or truncation (no renderer here => that would be fake green).
    locale_rows = []
    lk = dim.get("locale_keys")
    if isinstance(lk, dict):
        converting = bool(dim.get("conversion_requested"))
        # No conversion: language must stay as the source. Only source keys are
        # required present; target keys are irrelevant and must NOT gate ok.
        # With conversion: target keys must be present and source keys absent.
        required_side = "target" if converting else "source"
        keys = lk.get(required_side)
        if isinstance(keys, list):
            for i, key in enumerate(keys):
                if not isinstance(key, str) or not key:
                    continue
                cnt = text.count(key)
                locale_rows.append({"id": "locale_%s_%d" % (required_side, i),
                                    "side": required_side, "key": key, "count": cnt,
                                    "present": cnt > 0, "ok": cnt > 0,
                                    "reason": None if cnt > 0 else
                                    ("target_text_missing_after_conversion" if converting
                                     else "source_text_missing_no_conversion_requested")})
        if converting and isinstance(lk.get("source"), list):
            for i, key in enumerate(lk["source"]):
                if isinstance(key, str) and key and key in text:
                    locale_rows.append({"id": "locale_residual_%d" % i, "side": "source",
                                        "key": key, "count": text.count(key),
                                        "present": True, "ok": False,
                                        "reason": "source_text_remains_after_conversion"})
        if locale_rows:
            rows.extend(locale_rows)
    surface = {k: ("declared" if k in dim else "not_declared") for k in SURFACE}
    language = {
        "source_language": dim.get("source_language"),
        "target_language": dim.get("target_language"),
        "conversion_requested": dim.get("conversion_requested", False),
        "policy": LANGUAGE_POLICY,
        "locale_keys_declared": bool(isinstance(lk, dict) and lk.get("source")),
        "key_completeness": "declared_set_present_count_only_not_semantic",
        "completeness_and_layout": "main_agent_visual_review",
        "font_and_truncation": "file_evidence_only; verdict=main_agent; no auto_pass (no renderer here)",
        "auto_pass": False,
    }
    res = {"ok": bool(rows) and all(r["ok"] for r in rows),
           "command": "presentation.check", "performed": bool(rows),
           "checks": rows, "adaptation_surface": surface, "language_policy": language,
           "artifact_sha256": sha256_file(out),
           "style_fit": {"judge": "main_agent", "proxy": "assets register style_proxy",
                         "user_acceptance": "separate_state", "auto_pass": False},
           "note": "only declared literal checks; visible copy, fonts, layout and full locale coverage require independent review"}
    save = need(opts, "save")
    if save:
        target = resolve(save, os.getcwd())
        try:
            guard_outputs([target], [out, need(opts, "spec")])
        except ValueError as exc:
            return fail("path_collision", detail=str(exc))
        atomic_write_json(target, res)
    return emit(res, 0 if res["ok"] else 2)


def cmd_variants(opts, pos):
    spec, spec_dir = _spec_opts(opts)
    if spec is None:
        return fail("missing_args", usage=USAGE["variants"])
    rows = []
    for o in spec.get("outputs") or []:
        p = resolve(o.get("file"), spec_dir)
        rows.append({"id": o.get("id"), "file": p, "exists": bool(p and os.path.isfile(p)),
                     "dimension_values": o.get("dimension_values", {})})
    res = {"ok": bool(rows) and all(r["exists"] for r in rows), "command": "presentation.variants",
           "outputs": rows,
           "note": "outputs matrix is the regression surface for placement variants; see QA.md"}
    save = need(opts, "save")
    if save:
        target = os.path.abspath(resolve(save, os.getcwd()))
        try:
            guard_outputs([target], [os.path.abspath(need(opts, "spec"))] +
                          [r["file"] for r in rows if r.get("file")])
        except ValueError as exc:
            return fail("path_collision", detail=str(exc))
        atomic_write_json(target, res)
    return emit(res, 0 if res["ok"] else 2)


def _image_size(path):
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        with Image.open(path) as image:
            image.load()
            return image.size
    except (OSError, ValueError):
        return None


def _image_changed(original, derived, region=None):
    from PIL import Image, ImageChops
    with Image.open(original) as a, Image.open(derived) as b:
        a, b = a.convert("RGB"), b.convert("RGB")
        if region is not None:
            if (not isinstance(region, list) or len(region) != 4 or
                    any(type(v) is not int for v in region)):
                raise ValueError("presentation_region_invalid")
            x, y, w, h = region
            if x < 0 or y < 0 or min(w, h) <= 0 or x + w > a.width or y + h > a.height:
                raise ValueError("presentation_region_invalid")
            a, b = a.crop((x, y, x + w, y + h)), b.crop((x, y, x + w, y + h))
        return ImageChops.difference(a, b).getbbox() is not None


def cmd_prepare(opts, pos):
    """Make one reviewer record from current receipts, without assigning verdicts."""
    plan_path, out, save = (need(opts, key) for key in ("plan", "out", "save"))
    if not all((plan_path, out, save)):
        return fail("missing_args", usage=USAGE["prepare"])
    plan = checked_plan(os.path.abspath(plan_path))
    current = binding(plan, out)
    if current["artifact_sha256"] != plan["expected_artifact_sha256"]:
        return fail("artifact_changed_since_plan")
    if not isinstance(load_json(plan["spec_path"]).get("presentation_layer"), dict):
        return fail("presentation_layer_required")
    refs = {}
    paths = {key: os.path.abspath(need(opts, key)) if need(opts, key) else None
             for key in ("story", "route", "audio", "source_audio")}
    source_audio = paths["source_audio"]
    for key, command in (("story", "browser.story"), ("route", "browser.replay"), ("audio", "browser.audio")):
        if paths[key]:
            _delivery_evidence(paths[key], save, current, (command,), refs)
    if source_audio:
        _source_evidence(source_audio, save, current, "browser.audio", refs)
    guard_outputs([save], plan_inputs(plan, plan_path) + [out, *refs])
    if os.path.exists(save):
        return fail("presentation_review_already_exists", record=save)
    route = paths["route"]
    review = {"schema": "p2p-presentation-review-v1", "bound_to": current,
              "reviews": {
                  "visual": {"evidence": paths["story"], "change_basis": None, "states": []},
                  "route": {"win": {"evidence": route, "step": None},
                            "fail_retry": {"failure": {"evidence": route, "step": None},
                                           "retry": {"evidence": route, "step": None}},
                            "cta": {"evidence": route, "step": None}},
                  "audio": {"evidence": paths["audio"], "source_evidence": source_audio,
                            "feedback_step": None, "bed_review": {}},
              }}
    atomic_write_json(save, review)
    return emit({"ok": True, "command": "presentation.prepare", "record": os.path.abspath(save),
                 "missing_receipts": [key for key, value in paths.items() if not value],
                 "review_required": True})


def _bound_plan(opts, kind):
    plan_path, out, record = need(opts, "plan"), need(opts, "out"), need(opts, "record")
    if not plan_path or not out or not record or not all(os.path.isfile(p) for p in (plan_path, out, record)):
        return None
    plan_path, out, record = (os.path.abspath(p) for p in (plan_path, out, record))
    plan = checked_plan(plan_path)
    spec = load_json(plan["spec_path"])
    layer = spec.get("presentation_layer") if isinstance(spec, dict) else None
    if not isinstance(layer, dict):
        raise ValueError("presentation_layer_required")
    if sha256_file(out) != plan["expected_artifact_sha256"]:
        raise ValueError("artifact_changed_since_plan")
    review_file = file_record(record)
    review = load_json(record)
    if not isinstance(review, dict):
        raise ValueError("review_record_invalid")
    if review.get("schema") == "p2p-presentation-review-v1":
        if review.get("bound_to") != binding(plan, out):
            raise ValueError("presentation_review_stale")
        sections = review.get("reviews")
        review = sections.get(kind) if isinstance(sections, dict) else None
        if not isinstance(review, dict):
            raise ValueError("review_record_invalid")
    return plan, plan_path, out, record, layer, review, {record: review_file}


def _review_path(value, record):
    return resolve(value, os.path.dirname(record)) if isinstance(value, str) else None


def _record_file(path, refs, expected=None):
    if not path or not os.path.isfile(path) or not os.path.getsize(path):
        raise ValueError("review_evidence_missing")
    row = file_record(path)
    if expected is not None and row["sha256"] != expected:
        raise ValueError("review_evidence_changed")
    refs[row["path"]] = row
    return row


def _delivery_evidence(value, record, current, commands, refs):
    path = _review_path(value, record)
    _record_file(path, refs)
    evidence = load_json(path)
    if (not isinstance(evidence, dict) or evidence.get("ok") is not True
            or evidence.get("profile") != "delivery" or evidence.get("command") not in commands
            or evidence.get("artifact_sha256") != current["artifact_sha256"]
            or evidence.get("bound_to") != current or evidence.get("requires_human_review")):
        raise ValueError("review_evidence_not_delivery")
    return evidence


def _source_evidence(value, record, current, command, refs):
    path = _review_path(value, record)
    _record_file(path, refs)
    row = load_json(path)
    if (not isinstance(row, dict) or row.get("ok") is not True or row.get("command") != command
            or row.get("artifact_sha256") != current["source_sha256"]):
        raise ValueError("presentation_source_evidence_mismatch")
    return row


def _has_played(observations):
    return isinstance(observations, list) and any(
        isinstance(o, dict) and o.get("input_type") in ACTIVE_INPUTS for o in observations)


def _recorded_audio(value, record, evidence, current, review, refs):
    """Validate the clip behind a manual listening judgement, not audibility."""
    manifest_path = _review_path(value, record)
    _record_file(manifest_path, refs)
    manifest = load_json(manifest_path)
    if (not isinstance(manifest, dict) or manifest.get("schema") != "p2p-audio-recording-v1"
            or manifest.get("bound_to") != current or manifest.get("event_sha256") != evidence.get("event_sha256")):
        raise ValueError("presentation_audio_recording_invalid")
    media = manifest.get("media")
    if not isinstance(media, dict) or not media.get("sha256"):
        raise ValueError("presentation_audio_recording_invalid")
    path = _review_path(media.get("path"), manifest_path)
    _record_file(path, refs, media["sha256"])
    from assets import _ffmpeg
    ffmpeg = _ffmpeg()
    if not ffmpeg:
        raise ValueError("ffmpeg_missing")
    for key in ("feedback", "mute"):
        item = review.get(key)
        if (not isinstance(item, list) or len(item) != 2 or any(type(v) is not int for v in item)
                or not 0 <= item[0] < item[1] <= 180000 or not 50 <= item[1] - item[0] <= 8000):
            raise ValueError("presentation_audio_window_invalid")
        length = (item[1] - item[0]) / 1000
        try:
            p = subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-ss", str(item[0] / 1000),
                                "-i", path, "-map", "0:a:0", "-t", str(length),
                                "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
                               capture_output=True, timeout=10)
        except subprocess.TimeoutExpired as exc:
            raise ValueError("presentation_audio_recording_timeout") from exc
        if p.returncode != 0 or len(p.stdout) < length * 16000 - 640:
            raise ValueError("presentation_audio_recording_invalid")


def _save_review(opts, plan, plan_path, out, res, refs):
    res["review_inputs"] = list(refs.values())
    if records_changed(res["review_inputs"]):
        return fail("review_evidence_changed")
    save = need(opts, "save")
    if save:
        target = os.path.abspath(resolve(save, os.getcwd()))
        guard_outputs([target], plan_inputs(plan, plan_path) + [out, *refs])
        atomic_write_json(target, res)
    return emit(res, 0 if res["ok"] else 2)


def cmd_visual(opts, pos):
    try:
        bound = _bound_plan(opts, "visual")
    except ValueError as exc:
        code = str(exc).split(":", 1)[0]
        return fail(code if code.isidentifier() else "presentation_review_failed", detail=str(exc))
    if bound is None:
        return fail("missing_args", usage=USAGE["visual"])
    plan, plan_path, out, record, layer, review, refs = bound
    current = binding(plan, out)
    basis = review.get("change_basis")
    if basis in ("loading_only", "reencode_only", "unused_only"):
        return fail("presentation_change_not_in_play", change_basis=basis)
    preserve = basis == "declared_visual_preservation" and bool(
        re.match(r"^(?:保留|不改|保持|keep\b|preserve\b|unchanged\b)", layer["surfaces"].strip(), re.I))
    if (basis != "declared_objects_in_play" and not preserve) or review.get("pass_basis") in (
            "replacement_ratio", "cc.color", "keyword"):
        return fail("presentation_false_gate", change_basis=basis, pass_basis=review.get("pass_basis"))
    states = review.get("states")
    if not isinstance(states, list) or not states:
        return fail("presentation_states_missing")
    story = _delivery_evidence(review.get("evidence"), record, current, ("browser.story",), refs)
    pairs = story.get("pairs")
    if (story.get("baseline_artifact_sha256") != plan["source_sha256"]
            or story.get("frame_count_mismatch") is not False or not isinstance(pairs, list)):
        return fail("presentation_frames_not_aligned")
    rows, problems, seen, used_pairs, frame_pairs = [], [], set(), set(), set()
    changed = False
    for state in states:
        if not isinstance(state, dict) or state.get("id") not in VISUAL_STATES:
            return fail("presentation_state_invalid", state=state.get("id") if isinstance(state, dict) else None)
        if state["id"] in seen:
            return fail("presentation_duplicate_state", state=state["id"])
        seen.add(state["id"])
        if state.get("applicable") is False:
            if not isinstance(state.get("reason"), str) or not state["reason"].strip():
                return fail("presentation_state_reason_required", state=state["id"])
            rows.append({"id": state["id"], "applicable": False, "reason": state["reason"]})
            continue
        index = state.get("pair")
        if (type(index) is not int or not 0 <= index < len(pairs) or index in used_pairs
                or (state["id"] == "opening") != (index == 0)):
            return fail("presentation_frames_not_aligned", state=state["id"])
        used_pairs.add(index)
        pair = pairs[index]
        files = []
        for side in ("original", "derived"):
            frame = pair.get(side) if isinstance(pair, dict) else None
            if not isinstance(frame, dict) or not frame.get("sha256"):
                return fail("presentation_crop_missing", state=state["id"])
            files.append(_record_file(_review_path(frame.get("path"), record), refs, frame["sha256"]))
        sizes = [_image_size(file["path"]) for file in files]
        if any(size is None for size in sizes):
            return fail("image_size_unverified", state=state["id"])
        if sizes[0] != sizes[1]:
            return fail("presentation_frames_not_aligned", state=state["id"])
        if min(sizes[0]) < 320:
            problems.append({"id": state["id"], "reason": "crop_too_small"})
        frame_key = tuple(file["sha256"] for file in files)
        if frame_key in frame_pairs and not preserve:
            problems.append({"id": state["id"], "reason": "duplicate_frame_pair"})
        frame_pairs.add(frame_key)
        focus = state.get("focus")
        alignment = state.get("alignment")
        if focus not in ("reads", "surfaces", "events") or not isinstance(alignment, str) or not alignment.strip():
            return fail("presentation_review_scope_missing", state=state["id"])
        local_change = _image_changed(files[0]["path"], files[1]["path"], state.get("region"))
        changed |= local_change
        if (state.get("glyphs"), state.get("occlusion"), state.get("truncation")) != (
                "readable", "clear", "none"):
            problems.append({"id": state["id"], "reason": "readability_blocked"})
        rows.append({"id": state["id"], "applicable": True, "pair": index, "shorter_frame_side": min(sizes[0]),
                     "focus": focus, "declared_target": layer[focus], "alignment": alignment,
                     "region": state.get("region"), "different_pixels_in_region": local_change,
                     "contrast": state.get("contrast") if isinstance(state.get("contrast"), (int, float)) else None})
    if 0 not in used_pairs or len(used_pairs) < 2:
        return fail("presentation_states_incomplete", states=[row["id"] for row in rows])
    if not changed and not preserve:
        problems.append({"reason": "no_visible_in_play_change"})
    res = {"ok": not problems, "command": "presentation.visual",
           "artifact_sha256": sha256_file(out), "plan_sha256": plan["plan_sha256"],
           **current, "states": rows, "problems": problems,
           "change_basis": basis, "contrast_decides_pass": False,
           "note": "Aligned native frames; zoom on the declared readable area. Reviewer attestation, not OCR. "
                   "Contrast is recorded and does not decide the result. "
                   "A loading page, re-encode, or unused asset is not a visible change."}
    return _save_review(opts, plan, plan_path, out, res, refs)


def cmd_route(opts, pos):
    try:
        bound = _bound_plan(opts, "route")
    except ValueError as exc:
        code = str(exc).split(":", 1)[0]
        return fail(code if code.isidentifier() else "presentation_review_failed", detail=str(exc))
    if bound is None:
        return fail("missing_args", usage=USAGE["route"])
    plan, plan_path, out, record, _layer, review, refs = bound
    current = binding(plan, out)

    def replay(item, commands=ROUTE_EVIDENCE):
        result = _delivery_evidence(item.get("evidence"), record, current, commands, refs)
        observed = result.get("observations")
        step = item.get("step")
        if (not isinstance(observed, list) or type(step) is not int or not 0 <= step < len(observed)
                or not isinstance(observed[step], dict)
                or not isinstance(observed[step].get("input_type"), str)):
            raise ValueError("presentation_route_not_replayed")
        screenshot = observed[step].get("screenshot") or (result.get("screenshot") if step == len(observed) - 1 else None)
        if not isinstance(screenshot, dict) or not screenshot.get("sha256"):
            raise ValueError("presentation_route_not_replayed")
        frame = _record_file(_review_path(screenshot.get("path"), record), refs, screenshot["sha256"])
        return result, observed[step], frame

    def outcome(item):
        result, step, frame = replay(item)
        if not _has_played(result["observations"][:item["step"] + 1]):
            raise ValueError("presentation_route_not_replayed")
        state = step.get("observed_playable_state")
        if "expected_state" in item and item["expected_state"] is not None:
            before = result.get("opening_state")
            if state != item["expected_state"] or state == before:
                raise ValueError("presentation_route_outcome_not_observed")
        else:
            opening = result.get("opening")
            description = item.get("outcome_note")
            if (not isinstance(opening, dict) or not opening.get("sha256")
                    or not isinstance(description, str) or not description.strip()):
                raise ValueError("presentation_route_outcome_not_observed")
            original = _record_file(_review_path(opening.get("path"), record), refs, opening["sha256"])
            if original["sha256"] == frame["sha256"]:
                raise ValueError("presentation_route_outcome_not_observed")
        return frame, state
    rows = {}
    for key in ("win", "fail_retry"):
        item = review.get(key)
        if not isinstance(item, dict):
            return fail("presentation_route_incomplete", item=key)
        if item.get("applicable") is False:
            if not isinstance(item.get("reason"), str) or not item["reason"].strip():
                return fail("presentation_state_reason_required", state=key)
            source = _source_evidence(item.get("source_evidence"), record, current, "browser.replay", refs)
            if not _has_played(source.get("observations")):
                return fail("presentation_route_source_not_exercised", item=key)
            rows[key] = {"applicable": False, "reason": item["reason"]}
            continue
        if item.get("observed") is not True or not isinstance(item.get("condition"), str) or not item["condition"].strip():
            return fail("presentation_route_not_replayed", item=key)
        if key == "fail_retry":
            failure, retry = item.get("failure"), item.get("retry")
            if not all(isinstance(part, dict) for part in (failure, retry)):
                return fail("presentation_route_incomplete", item=key)
            failed_frame, failed_state = outcome(failure)
            retry_frame, retry_state = outcome(retry)
            if failed_frame["sha256"] == retry_frame["sha256"] and failed_state == retry_state:
                return fail("presentation_route_outcome_not_observed", item=key)
            steps = {"failure_step": failure["step"], "retry_step": retry["step"]}
        else:
            outcome(item)
            steps = {"step": item["step"]}
        rows[key] = {"applicable": True, "observed": True, "condition": item["condition"], **steps}
    cta = review.get("cta")
    if (not isinstance(cta, dict) or cta.get("target_unchanged") is not True
            or cta.get("control_observed") is not True
            or not isinstance(cta.get("condition"), str) or not cta["condition"].strip()):
        return fail("presentation_cta_not_replayed")
    cta_result, cta_step, _ = replay(cta, ("browser.replay", "browser.cta"))
    if cta_result["command"] == "browser.cta":
        frozen_cta = plan["frozen"]["cta"]
        allowed = [x for key in ("urls", "package_names") for x in (frozen_cta.get(key) or [])]
        if (cta_step.get("cta_target_matched") is not True
                or cta_step.get("cta_navigation") not in ("same_page", "host_controlled")
                or cta_result.get("cta_navigation") not in ("same_page", "host_controlled")
                or cta_result.get("expected_target") not in allowed
                or not _has_played(cta_result["observations"][:cta["step"] + 1])):
            return fail("presentation_cta_not_replayed")
    elif not (cta.get("selector") and cta_result.get("selector") == cta["selector"]
              and cta_result.get("control_visible") is True
              and cta["step"] == len(cta_result["observations"]) - 1):
        try:
            outcome(cta)
        except ValueError:
            return fail("presentation_cta_not_replayed")
    res = {"ok": True, "command": "presentation.route",
           "artifact_sha256": sha256_file(out), "plan_sha256": plan["plan_sha256"],
           **current, "paths": rows,
           "cta_condition": cta["condition"], "store_auto_open_required": False,
           "evidence_command": cta_result["command"],
           "note": "Per-path replay and screenshot support the reviewer's judgement, not automatic gameplay proof."}
    return _save_review(opts, plan, plan_path, out, res, refs)


def cmd_audio(opts, pos):
    try:
        bound = _bound_plan(opts, "audio")
    except ValueError as exc:
        code = str(exc).split(":", 1)[0]
        return fail(code if code.isidentifier() else "presentation_review_failed", detail=str(exc))
    if bound is None:
        return fail("missing_args", usage=USAGE["audio"])
    plan, plan_path, out, record, layer, review, refs = bound
    current = binding(plan, out)
    if review.get("evidence_kind") == "registration":
        return fail("presentation_audio_not_playback")
    evidence = _delivery_evidence(review.get("evidence"), record, current, ("browser.audio",), refs)
    observations = evidence.get("observations")
    if not _has_played(observations):
        return fail("presentation_audio_not_observed")
    source = _source_evidence(review.get("source_evidence"), record, current, "browser.audio", refs)
    same_events = bool(evidence.get("event_sha256") and source.get("event_sha256") == evidence["event_sha256"])
    aligned_events = bool(evidence.get("comparison_sha256") and
                          source.get("comparison_sha256") == evidence["comparison_sha256"])
    if (not _has_played(source.get("observations")) or not evidence.get("event_sha256")
            or not (same_events or aligned_events)
            or not isinstance(evidence.get("audio_surface"), dict)
            or source.get("audio_surface") != evidence["audio_surface"]):
        return fail("presentation_audio_source_not_comparable")
    if (evidence.get("sound_before_input_observed") is not False
            and source.get("sound_before_input_observed") is not True):
        return fail("presentation_audio_before_input")
    def noted(row):
        return isinstance(row, dict) and isinstance(row.get("note"), str) and bool(row["note"].strip())
    def signal(index, key="audio_activity_observed"):
        return (type(index) is int and 0 <= index < len(observations)
                and isinstance(observations[index], dict)
                and observations[index].get(key) is True)
    bed = review.get("bed_review")
    expected = {"keep": ("present", "present"), "replace": ("present", "present"),
                "add": ("absent", "present"), "omit": (None, "absent")}[layer["bed"]]
    if (not noted(bed) or bed.get("original") not in ("present", "absent")
            or (expected[0] is not None and bed["original"] != expected[0])
            or bed.get("derived") != expected[1]):
        return fail("presentation_bed_not_reviewed")
    feedback = review.get("feedback_event")
    silent = review.get("source_silent") is True
    if not isinstance(feedback, str) or not feedback.strip():
        return fail("presentation_feedback_event_required")
    if silent:
        if (layer["bed"] != "omit" or bed["original"] != "absent"
                or source.get("audio_activity_observed") is not False
                or source.get("sound_before_input_observed") is not False
                or evidence.get("audio_activity_observed") is not False
                or evidence.get("sound_before_input_observed") is not False or not noted(review.get("mute_review"))):
            return fail("presentation_audio_not_observed")
    else:
        if review.get("feedback_masked") is not False:
            return fail("presentation_audio_not_playback")
        manual = bool(review.get("recording"))
        if manual:
            if not noted(review.get("mute_review")):
                return fail("presentation_audio_recording_invalid")
            _recorded_audio(review["recording"], record, evidence, current, review["mute_review"], refs)
        if ((not signal(review.get("feedback_step"), "feedback_trigger_observed")
             or evidence.get("mute_gate_observed") is not True
             or (expected[1] == "present" and (not signal(bed.get("step"))
                 or bed.get("step") == review.get("feedback_step")))) and not manual):
            return fail("presentation_audio_not_observed")
    res = {"ok": True, "command": "presentation.audio",
           "artifact_sha256": sha256_file(out), "plan_sha256": plan["plan_sha256"],
           **current, "bed": layer["bed"],
           "bed_label": PRESENTATION_BEDS[layer["bed"]], "feedback_event": review["feedback_event"],
           "registration_is_playback": False,
           "bed_review": bed, "feedback_step": review.get("feedback_step"),
           "source_silent": silent,
           "audio_evidence_kind": ("silent_source_review" if silent else
                                   "recording_review" if manual else "browser_telemetry_and_listening_review"),
           "note": "Listening and bed identity are reviewer judgements. AudioContext/flag changes "
                   "or an asset ledger alone are not playback evidence."}
    return _save_review(opts, plan, plan_path, out, res, refs)


HANDLERS = {"check": cmd_check, "variants": cmd_variants, "prepare": cmd_prepare,
            "visual": cmd_visual, "route": cmd_route, "audio": cmd_audio}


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
