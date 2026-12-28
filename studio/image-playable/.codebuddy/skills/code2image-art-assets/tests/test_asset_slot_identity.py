"""Sheet slot identity: the prompt order, the mask order, and the cut agree.

The reported defect was that the prompt numbered slots in declaration order while
masking re-sorted by key, so a non-alphabetical plan labelled the wrong subject.
These tests use deliberately unsorted keys, multiple states and a trailing empty
cell, and assert one identity chain end to end.
"""
import json
from pathlib import Path

import pytest
from PIL import Image

from lib.asset_runtime.contracts import compile_jobs, validate_plan
from lib.asset_runtime.masking import derive_matching


def _plan(tmp_path, assets):
    Image.new("RGB", (32, 32), (240, 200, 100)).save(tmp_path / "ref.png")
    return validate_plan({
        "schema_version": "3.0", "run_id": "slots",
        "references": [{"id": "ref", "file": "ref.png", "analysis": "warm", "license": "user_owned"}],
        "budget": {"max_assets": 20, "max_model_calls": 4, "max_delivery_bytes": 20_000_000},
        "execution": {"sheet_capacity": 6},
        "assets": assets,
    }, tmp_path)


def _sheet_png(tmp_path, slots, columns, rows, background=(255, 0, 255), size=(512, 512)):
    """Draw one solid subject per occupied slot, in row-major order."""
    image = Image.new("RGBA", size, (*background, 255))
    cell_w = size[0] // columns
    cell_h = size[1] // rows
    colors = [(20, 60, 200), (200, 60, 20), (20, 180, 60), (180, 180, 20),
              (120, 20, 180), (20, 180, 180)]
    for index in range(slots):
        row, col = divmod(index, columns)
        x0 = col * cell_w + cell_w // 5
        y0 = row * cell_h + cell_h // 5
        x1 = col * cell_w + cell_w * 4 // 5
        y1 = row * cell_h + cell_h * 4 // 5
        image.paste((*colors[index % len(colors)], 255), (x0, y0, x1, y1))
    path = tmp_path / "sheet.png"
    image.save(path)
    return path


def test_prompt_slots_follow_declaration_order_not_alphabet(tmp_path):
    """Keys arrive unsorted; the prompt must not silently sort them."""
    plan = _plan(tmp_path, [
        {"key": "z_car", "type": "sprite", "size": [64, 64], "model": {"prompt": "a car"}},
        {"key": "a_bus", "type": "sprite", "size": [64, 64], "model": {"prompt": "a bus"}},
        {"key": "m_person", "type": "sprite", "size": [64, 64], "model": {"prompt": "a person"}},
    ])
    _, sheets = compile_jobs(plan)
    sheet = sheets[0]
    assert [i["key"] for i in sheet["items"]] == ["z_car", "a_bus", "m_person"]
    # The prompt names each slot by its declared position.
    for index, key in enumerate(["z_car", "a_bus", "m_person"], start=1):
        assert f"Slot {index}, {key}" in sheet["prompt"]


def test_mask_assigns_slots_in_declared_order(tmp_path):
    """Matching must map left-to-right subjects onto the declared item order."""
    plan = _plan(tmp_path, [
        {"key": "z_car", "type": "sprite", "size": [64, 64], "model": {"prompt": "a car"}},
        {"key": "a_bus", "type": "sprite", "size": [64, 64], "model": {"prompt": "a bus"}},
        {"key": "m_person", "type": "sprite", "size": [64, 64], "model": {"prompt": "a person"}},
    ])
    _, sheets = compile_jobs(plan)
    sheet = sheets[0]
    image = _sheet_png(tmp_path, slots=3, columns=sheet["columns"], rows=sheet["rows"])
    report = derive_matching(sheet, image, tmp_path / "run")
    assert report["ok"] is True

    record = json.loads((tmp_path / "run" / "matches" / f"{sheet['id']}.json").read_text())
    # Subjects were drawn in row-major order, so keys must keep declaration order
    # -- not ['a_bus', 'm_person', 'z_car'] as an alphabetical sort would give.
    assert [i["key"] for i in record["items"]] == ["z_car", "a_bus", "m_person"]
    # Reading order: boxes must ascend by (top, left) the same way they were drawn.
    order = [(i["bbox"][1], i["bbox"][0]) for i in record["items"]]
    assert order == sorted(order)


def test_mask_geometry_approval_is_not_visual_approval(tmp_path):
    """An algorithm-derived record must say it is algorithmic."""
    plan = _plan(tmp_path, [
        {"key": "b_ball", "type": "sprite", "size": [64, 64], "model": {"prompt": "a ball"}},
    ])
    _, sheets = compile_jobs(plan)
    image = _sheet_png(tmp_path, slots=1, columns=1, rows=1)
    derive_matching(sheets[0], image, tmp_path / "run")
    record = json.loads((tmp_path / "run" / "matches" / f"{sheets[0]['id']}.json").read_text())
    assert record["reviewer"] == "algorithm"
    assert record["decision"] == "geometry_approved"
    note = record["note"].lower()
    assert "geometry" in note and "approval" in note


def test_states_of_one_key_stay_grouped_and_ordered(tmp_path):
    """Multiple states of one key must stay adjacent, in declared order."""
    plan = _plan(tmp_path, [
        {"key": "z_btn", "type": "ui", "size": [64, 64],
         "states": ["normal", "pressed"], "model": {"prompt": "a button"}},
    ])
    _, sheets = compile_jobs(plan)
    sheet = sheets[0]
    pairs = [(i["key"], i["state"]) for i in sheet["items"]]
    assert pairs == [("z_btn", "normal"), ("z_btn", "pressed")]
    prompt_slots = [line for line in sheet["prompt"].splitlines() if line.startswith("Slot ")]
    assert "Slot 1, z_btn: a button; state=normal" in prompt_slots[0]
    # Non-normal states are named by their expanded key, matching the delivered
    # asset identity rather than an ambiguous "z_btn" with a state suffix.
    assert "Slot 2, z_btn__pressed: a button; state=pressed" in prompt_slots[1]


def test_trailing_empty_cell_is_allowed(tmp_path):
    """A partially filled sheet is legal; a missing declared cell is not."""
    plan = _plan(tmp_path, [
        {"key": "b_one", "type": "sprite", "size": [64, 64], "model": {"prompt": "one"}},
        {"key": "c_two", "type": "sprite", "size": [64, 64], "model": {"prompt": "two"}},
    ])
    _, sheets = compile_jobs(plan)
    sheet = sheets[0]
    image = _sheet_png(tmp_path, slots=2, columns=sheet["columns"], rows=sheet["rows"])
    report = derive_matching(sheet, image, tmp_path / "run")
    assert report["ok"] is True
    assert report["items_written"] == 2


def test_missing_declared_subject_fails_loudly(tmp_path):
    """Fewer subjects than declared must not be silently accepted."""
    plan = _plan(tmp_path, [
        {"key": "b_one", "type": "sprite", "size": [64, 64], "model": {"prompt": "one"}},
        {"key": "c_two", "type": "sprite", "size": [64, 64], "model": {"prompt": "two"}},
    ])
    _, sheets = compile_jobs(plan)
    sheet = sheets[0]
    # Only one subject drawn for two declared items.
    image = _sheet_png(tmp_path, slots=1, columns=sheet["columns"], rows=sheet["rows"])
    with pytest.raises(Exception) as error:
        derive_matching(sheet, image, tmp_path / "run")
    assert getattr(error.value, "code", "") == "sheet_subject_count_mismatch"


def test_two_subjects_in_one_cell_are_rejected(tmp_path):
    """A collision must fail instead of guessing an assignment."""
    plan = _plan(tmp_path, [
        {"key": "b_one", "type": "sprite", "size": [64, 64], "model": {"prompt": "one"}},
        {"key": "c_two", "type": "sprite", "size": [64, 64], "model": {"prompt": "two"}},
    ])
    _, sheets = compile_jobs(plan)
    sheet = sheets[0]
    image = Image.new("RGBA", (512, 512), (255, 0, 255, 255))
    # Both subjects inside the first cell of the grid.
    image.paste((20, 60, 200, 255), (20, 20, 80, 120))
    image.paste((200, 60, 20, 255), (120, 20, 180, 120))
    path = tmp_path / "sheet.png"
    image.save(path)
    with pytest.raises(Exception) as error:
        derive_matching(sheet, path, tmp_path / "run")
    assert getattr(error.value, "code", "") == "sheet_slot_conflict"
    assert not (tmp_path / "run" / "matches" / f"{sheet['id']}.json").exists()
