"""Independent code backend tests, including actual cairosvg rasterization.

Set ASSET_CODE_BLENDER_SMOKE=1 to opt into the one real CPU Blender build.
pytest --basetemp can be set to a new directory inside this project to keep
all generated artifacts within the permitted personal project boundary.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import pytest
from PIL import Image

from lib.asset_runtime import code_backend as backend
from lib.common import ArtError, digest_file


def asset(key="button", template="ui_button", **overrides):
    value = {"key": key, "type": "ui", "size": [96, 64], "state": "normal", "pivot": [0.5, 0.5],
             "code": {"template": template, "params": {"label": "PLAY"} if template == "ui_button" else {}}}
    value.update(overrides)
    return value


def render(tmp_path, item=None, style=None):
    return backend.render_code(item or asset(), style or {}, tmp_path / "work", tmp_path / "external-cache")


def test_real_template_named_artifacts_and_external_cache(tmp_path):
    result = render(tmp_path)
    assert result["kind"] == "image"
    assert set(result["files"]) == {"image", "svg"}
    assert result["source"] == "code_render"
    assert result["cache"]["hit"] is False
    for role, path in result["files"].items():
        assert isinstance(path, Path)
        assert path.is_relative_to(tmp_path / "work")
        assert path.stem == "button"
    assert Path(result["cache"]["dir"]).is_relative_to(tmp_path / "external-cache")
    with Image.open(result["files"]["image"]) as image:
        assert image.size == (96, 64)
        assert image.mode == "RGBA"
        assert image.getchannel("A").getbbox() is not None
    assert "PLAY" in result["files"]["svg"].read_text()


def test_cross_key_cache_remaps_all_paths_and_request_metadata(tmp_path):
    one = render(tmp_path, asset("one"))
    two = render(tmp_path, asset("two", pivot=[0.2, 0.8]))
    assert two["cache"]["hit"]
    assert two["cache"]["fingerprint"] == one["cache"]["fingerprint"]
    assert two["key"] == "two" and two["pivot"] == [0.2, 0.8]
    assert all(path.stem == "two" for path in two["files"].values())
    assert digest_file(one["files"]["image"]) == digest_file(two["files"]["image"])


@pytest.mark.parametrize("template", ["ui_button", "sort_ball", "slot", "card_face"])
def test_three_template_states_actually_render_differently(tmp_path, template):
    results = [render(tmp_path, asset(template=template, state=state)) for state in ("normal", "pressed", "disabled")]
    assert len({digest_file(r["files"]["image"]) for r in results}) == 3
    assert len({r["cache"]["fingerprint"] for r in results}) == 3


def test_style_palette_and_tokens_affect_pixels(tmp_path):
    normal = render(tmp_path)
    palette = render(tmp_path, style={"palette": {"accent": "#4488EE"}})
    tokens = render(tmp_path, style={"tokens": {"corner": 1}})
    assert len({digest_file(r["files"]["image"]) for r in (normal, palette, tokens)}) == 3


@pytest.mark.parametrize("svg", [
    '<rect x="8" y="8" width="60" height="35" fill="#ff0000"/>',
    '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10" viewBox="0 0 10 10"><circle cx="5" cy="5" r="4" fill="#33AA66"/></svg>',
])
def test_safe_fragment_and_document_real_rasterization(tmp_path, svg):
    result = render(tmp_path, asset(code={"svg": svg}))
    assert result["kind"] == "image"
    with Image.open(result["files"]["image"]) as image:
        assert image.size == (96, 64)
        assert image.getchannel("A").getbbox()


@pytest.mark.parametrize("svg", [
    '<script>alert(1)</script>',
    '<image href="https://example.com/a.png"/>',
    '<rect width="10" height="10" fill="url(file:///etc/passwd)"/>',
    '<rect width="10" height="10" fill="url(  &quot;https://example.com/a&quot; )"/>',
    '<rect width="10" height="10" style="fill:red"/>',
    '<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><rect width="10" height="10"/></svg>',
    '<use href="#a"/><g id="a"><use href="#a"/></g>',
    '<!DOCTYPE x [<!ENTITY y SYSTEM "file:///etc/passwd">]><rect/>',
])
def test_unsafe_svg_rejected_before_runtime(tmp_path, svg, monkeypatch):
    monkeypatch.setattr(backend, "_renderer_context", lambda: pytest.fail("unsafe SVG reached runtime"))
    with pytest.raises(ArtError):
        render(tmp_path, asset(code={"svg": svg}))
    assert not (tmp_path / "external-cache").exists()


def test_chinese_renders_with_available_cjk_font(tmp_path):
    """A CJK-capable font is installed on this host, so Chinese must really render."""
    result = render(tmp_path, asset(code={"template": "ui_button", "params": {"label": "开始游戏"}}))
    from PIL import Image
    with Image.open(result["files"]["image"]) as im:
        alpha = im.convert("RGBA").getchannel("A")
        assert alpha.getbbox() is not None, "button rendered fully transparent"
    source = result["files"]["svg"].read_text()
    assert "开始游戏" in source


def test_chinese_missing_glyphs_are_explicitly_rejected(tmp_path, monkeypatch):
    """When no installed font covers the text, fail instead of drawing boxes."""
    monkeypatch.setattr(backend, "_renderer_context", lambda: pytest.fail("missing glyph reached runtime"))
    monkeypatch.setattr(backend, "FONT_CANDIDATES", ())
    monkeypatch.setattr(backend, "CCJK_FONT_CANDIDATES", ())
    backend._font_for_text.cache_clear()
    with pytest.raises(ArtError) as error:
        render(tmp_path, asset(code={"template": "ui_button", "params": {"label": "开始游戏"}}))
    assert error.value.code == "font_missing"
    assert not (tmp_path / "external-cache").exists()


def test_supplied_svg_font_family_forced_to_verified_font(tmp_path):
    result = render(tmp_path, asset(code={"svg": '<text x="8" y="32" font-family="Missing Font" font-size="20">ABC</text>'}))
    source = result["files"]["svg"].read_text()
    assert "DejaVu Sans" in source and "Missing Font" not in source


def test_font_missing_rejects_instead_of_silent_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "FONT_CANDIDATES", (tmp_path / "missing.ttf",))
    monkeypatch.setattr(backend, "CCJK_FONT_CANDIDATES", ())
    backend._font_for_text.cache_clear()
    with pytest.raises(ArtError) as error:
        render(tmp_path)
    assert error.value.code == "font_missing"


@pytest.mark.parametrize("damage", ["png", "svg", "metadata", "marker"])
def test_damaged_cache_detected_retained_and_regenerated(tmp_path, damage):
    one = render(tmp_path)
    cache = Path(one["cache"]["dir"])
    manifest_path = next(cache.glob("generation-*/manifest.json"))
    if damage in {"png", "svg"}:
        manifest = json.loads(manifest_path.read_text())
        role = "image" if damage == "png" else "svg"
        damaged = manifest_path.parent / manifest["artifacts"][role]["file"]
        damaged.write_bytes(b"corrupt")
    elif damage == "metadata":
        manifest_path.write_text('{}')
    else:
        manifest_path.with_name("manifest.sha256").write_text("bad hash")
    two = render(tmp_path, asset("remapped"))
    assert not two["cache"]["hit"]
    assert two["cache"]["corrupt_generations"] == 1
    assert len(list(cache.glob("generation-*"))) == 2
    assert manifest_path.exists()
    assert digest_file(one["files"]["image"]) == digest_file(two["files"]["image"])


@pytest.mark.parametrize("asset_type", ["sprite", "background"])
def test_image_asset_types(tmp_path, asset_type):
    result = render(tmp_path, asset(type=asset_type, code={"template": "crate", "params": {}}))
    assert result["kind"] == "image"
    assert set(result["files"]) == {"image", "svg"}


@pytest.mark.parametrize("style", [{"palette": {"accent": 1}}, {"tokens": {"stroke": -1}}, {"preset": "unknown"}])
def test_invalid_style_is_explicit(tmp_path, style):
    with pytest.raises(ArtError):
        render(tmp_path, style=style)


@pytest.mark.parametrize("symlink_target", ["cache", "work"])
def test_symlink_escape_rejected_without_writing_outside_root(tmp_path, symlink_target):
    outside = tmp_path / "outside"
    outside.mkdir()
    if symlink_target == "cache":
        root = tmp_path / "external-cache"
        root.mkdir()
        (root / "code_backend").symlink_to(outside, target_is_directory=True)
    else:
        root = tmp_path / "work"
        root.mkdir()
        (root / "code").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ArtError) as error:
        render(tmp_path)
    assert error.value.code == "code_path_invalid"
    assert list(outside.iterdir()) == []


def test_cache_identity_includes_source_renderer_and_font_digests(tmp_path, monkeypatch):
    one = render(tmp_path)
    source = backend._source_digest
    monkeypatch.setattr(backend, "_source_digest", lambda: {**source(), "changed_builder": "new"})
    two = render(tmp_path)
    assert one["cache"]["fingerprint"] != two["cache"]["fingerprint"]
    runtime = backend._renderer_context
    monkeypatch.setattr(backend, "_renderer_context", lambda: (runtime()[0], {**runtime()[1], "driver": "changed"}))
    three = render(tmp_path)
    assert three["cache"]["fingerprint"] != two["cache"]["fingerprint"]
    font = backend._font_context
    monkeypatch.setattr(backend, "_font_context", lambda root: (font(root)[0], "changed-font-digest"))
    four = render(tmp_path)
    assert four["cache"]["fingerprint"] != three["cache"]["fingerprint"]


@pytest.mark.parametrize("overrides", [
    {"key": "../escape"}, {"key": "bad/name"}, {"size": [64, float("nan")]},
    {"size": [64, 64.5]}, {"pivot": [2, 0]}, {"state": "unknown"},
    {"code": {"template": "not-a-template", "params": {}}},
    {"code": {"template": "ui_button", "params": {"lip": -1}}},
    {"type": []}, {"state": []}, {"code": {"template": []}},
])
def test_invalid_image_input_fails(tmp_path, overrides):
    with pytest.raises(ArtError):
        render(tmp_path, asset(**overrides))


def model_asset(key="bottle", model=None):
    return asset(key, type="model", size=[64, 64], code={"model": model or {"recipe": "bottle", "views": ["front"], "samples": 2}})


@pytest.mark.parametrize("model", [
    {"recipe": "script", "geometry": {}},
    {"recipe": "bottle", "geometry": {"radius": -1}},
    {"recipe": "bottle", "geometry": {"ignored_parameter": 2}},
    {"recipe": "bottle", "geometry": {"vertices": 10.5}},
    {"recipe": "gem", "geometry": {"scale": [1, 0, 1]}},
    {"recipe": "parts", "parts": []},
    {"parts": [{"type": "python", "code": "print(1)"}]},
    {"parts": [{"type": "box", "name": "../x"}]},
    {"parts": [{"type": "box", "name": "a"}, {"type": "sphere", "name": "a"}]},
    {"recipe": "bottle", "views": ["unknown"]},
    {"recipe": "bottle", "parts": [{"type": "sphere", "radius": float("inf")}]},
    {"recipe": []}, {"recipe": "parts", "parts": [{"type": []}]},
    {"recipe": "gem", "geometry": {"metal_color": [1, 0, 0]}},
])
def test_invalid_model_input_before_blender(tmp_path, model, monkeypatch):
    monkeypatch.setattr(backend, "find_blender", lambda *a, **k: pytest.fail("invalid model reached Blender"))
    with pytest.raises(ArtError):
        render(tmp_path, model_asset(model=model))


@pytest.mark.parametrize("recipe,geometry", [
    ("treasure_chest", {"width": 2, "depth": 1, "height": 0.8, "lid_angle": 20}),
    ("bottle", {"radius": 0.5, "neck_height": 0.6, "vertices": 16}),
    ("gem", {"radius": 0.9, "subdivisions": 2, "scale": [1, 0.8, 1.4]}),
])
def test_model_geometry_preserved_in_trusted_task(recipe, geometry):
    style = backend._style({})
    model = {"recipe": recipe, "geometry": geometry, "views": ["side"],
             "parts": [{"type": "box", "name": "label", "size": [0.3, 0.1, 0.2], "position": [0, -0.4, 0.7]}]}
    task = backend._model_task(model, [80, 64], style)
    assert all(task["geometry"][k] == v for k, v in geometry.items())
    assert task["views"] == ["front", "side"]
    assert task["parts"][0]["name"] == "label"
    assert task["width"] == 80


def test_model_cache_remapping_and_builder_fingerprint(tmp_path, monkeypatch):
    binary = tmp_path / "fake-blender"
    binary.write_text("not executed")
    monkeypatch.setattr(backend, "find_blender", lambda *a, **k: str(binary))
    monkeypatch.setattr(backend, "blender_version", lambda value: {"available": True, "version": "test"})
    calls = []
    def fake_model(task, blender, generation):
        calls.append(copy.deepcopy(task))
        blend, glb, front = generation / "asset.blend", generation / "asset.glb", generation / "asset__front.png"
        blend.write_bytes(b"BLENDER-v300" + b"test")
        glb.write_bytes(b"fake-GLB-for-adapter-cache-test")
        Image.new("RGBA", (64, 64), (255, 0, 0, 255)).save(front)
        return {"glb": glb, "blend": blend, "preview_front": front}, {"object_names": ["bottle_body"], "triangles": 12}
    monkeypatch.setattr(backend, "_render_model", fake_model)
    monkeypatch.setattr(backend, "inspect_glb", lambda path: {"meshes": 1})
    monkeypatch.setattr(backend, "glb_triangles", lambda path: 12)
    one = render(tmp_path, model_asset("a"))
    two = render(tmp_path, model_asset("b"))
    assert two["cache"]["hit"] and len(calls) == 1
    assert two["files"]["glb"].name == "b.glb"
    assert two["files"]["blend"].name == "b.blend"
    assert two["files"]["preview_front"].name == "b__front.png"
    assert two["model"] == one["model"]
    hash_func = backend._hash
    monkeypatch.setattr(backend, "_hash", lambda path: "changed-builder" if Path(path) == backend.BUILDER else hash_func(path))
    three = render(tmp_path, model_asset("c"))
    assert not three["cache"]["hit"] and len(calls) == 2


def test_empty_preview_retries_without_discarding_glb(tmp_path, monkeypatch):
    """A valid GLB must survive empty first-pass previews; retry views only."""
    binary = tmp_path / "fake-blender"
    binary.write_text("not executed")
    monkeypatch.setattr(backend, "find_blender", lambda *a, **k: str(binary))
    monkeypatch.setattr(backend, "blender_version", lambda value: {"available": True, "version": "test"})
    monkeypatch.setattr(backend, "inspect_glb", lambda path: {"meshes": 1})
    monkeypatch.setattr(backend, "glb_triangles", lambda path: 12)
    calls = []

    def fake_invoke(task, blender, generation, *, result_name="model-result.json"):
        calls.append(copy.deepcopy(task))
        if task.get("preview_only"):
            front = generation / "asset__front.png"
            Image.new("RGBA", (64, 64), (10, 200, 30, 255)).save(front)
            return {"preview_front": front}, task.get("model") or {}
        blend = generation / "asset.blend"
        glb = generation / "asset.glb"
        front = generation / "asset__front.png"
        blend.write_bytes(b"BLENDER-v300" + b"test")
        glb.write_bytes(b"fake-GLB-kept-across-preview-retry")
        front.write_bytes(b"")  # empty first preview
        model = {"object_names": ["bottle_body"], "triangles": 12,
                 "verification": {"glb_container": False}}
        return {"glb": glb, "blend": blend, "preview_front": front}, model

    monkeypatch.setattr(backend, "_invoke_builder", fake_invoke)
    # Drive _render_model directly so the retry path is exercised.
    task = backend._model_task(
        {"recipe": "bottle", "geometry": {"radius": 0.3}, "views": ["front"], "samples": 2},
        [64, 64], backend._style({}))
    generation = tmp_path / "gen"
    generation.mkdir()
    files, model = backend._render_model(task, str(binary), generation)
    assert len(calls) == 2
    assert calls[1].get("preview_only") is True
    assert files["glb"].read_bytes() == b"fake-GLB-kept-across-preview-retry"
    assert files["preview_front"].stat().st_size > 0
    assert model["glb_triangles"] == 12


def test_preview_incomplete_after_failed_retry(tmp_path, monkeypatch):
    binary = tmp_path / "fake-blender"
    binary.write_text("not executed")
    monkeypatch.setattr(backend, "inspect_glb", lambda path: {"meshes": 1})
    monkeypatch.setattr(backend, "glb_triangles", lambda path: 12)

    def always_empty(task, blender, generation, *, result_name="model-result.json"):
        blend = generation / "asset.blend"
        glb = generation / "asset.glb"
        front = generation / "asset__front.png"
        blend.write_bytes(b"BLENDER-v300" + b"test")
        glb.write_bytes(b"fake-GLB")
        front.write_bytes(b"")
        if task.get("preview_only"):
            return {"preview_front": front}, task.get("model") or {}
        return {"glb": glb, "blend": blend, "preview_front": front}, {
            "object_names": ["x"], "triangles": 12, "verification": {"glb_container": False}}

    monkeypatch.setattr(backend, "_invoke_builder", always_empty)
    task = backend._model_task(
        {"recipe": "bottle", "geometry": {"radius": 0.3}, "views": ["front"], "samples": 2},
        [64, 64], backend._style({}))
    generation = tmp_path / "gen2"
    generation.mkdir()
    with pytest.raises(ArtError) as error:
        backend._render_model(task, str(binary), generation)
    assert error.value.code == "preview_incomplete"


@pytest.mark.skipif(os.environ.get("ASSET_CODE_BLENDER_SMOKE") != "1", reason="opt-in real Blender CPU smoke")
def test_real_blender_bottle_parts_glb_blend_preview_and_cache(tmp_path):
    item = model_asset(model={"recipe": "bottle", "geometry": {"radius": 0.3, "body_height": 0.8, "vertices": 16},
                             "parts": [{"type": "box", "name": "label", "size": [0.2, 0.05, 0.2], "position": [0, -0.3, 0.4]}],
                             "views": ["front"], "samples": 2})
    one = render(tmp_path, item)
    assert set(one["files"]) == {"glb", "blend", "preview_front"}
    assert one["kind"] == "model" and not one["cache"]["hit"]
    model = one["model"]
    assert model["triangles"] == model["glb_triangles"] > 0
    assert model["up_axis"] == "Y" and model["source_up_axis"] == "Z"
    assert model["units"] == "meter" and model["unit_scale"] == 1
    assert model["bounds"]["min"][1] == pytest.approx(0, abs=1e-6)
    assert model["collider"]["size"] == model["bounds"]["size"]
    assert model["collider"]["embedded"] is False
    assert "part_label" in model["object_names"]
    assert len(model["object_names"]) == len(set(model["object_names"]))
    assert not model["verification"]["gpu"]
    assert not model["verification"]["webgl"]
    assert not model["verification"]["khronos_validator"]
    clone = copy.deepcopy(item)
    clone["key"] = "bottle_remapped"
    two = render(tmp_path, clone)
    assert two["cache"]["hit"]
    assert two["files"]["preview_front"].name == "bottle_remapped__front.png"
    assert digest_file(one["files"]["glb"]) == digest_file(two["files"]["glb"])
    assert all(path.is_relative_to(tmp_path / "work") for path in two["files"].values())
