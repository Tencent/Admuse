"""Trusted Blender builders for Stage 2 parametric 3D assets.

This script executes only fixed builders selected by a validated plan. It does
not evaluate caller Python, load arbitrary add-ons, access the network, or
follow paths outside its output directory.
"""
from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path

from mathutils import Vector

import bpy


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _clear_scene() -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)


def _material(name: str, color: tuple[float, float, float], metallic: float, roughness: float):
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    bsdf = material.node_tree.nodes.get("Principled BSDF")
    if bsdf is not None:
        bsdf.inputs["Base Color"].default_value = (*color, 1.0)
        bsdf.inputs["Metallic"].default_value = metallic
        bsdf.inputs["Roughness"].default_value = roughness
    return material


def _assign(obj, material) -> None:
    obj.data.materials.append(material)


def _cube(name, location, scale, material):
    bpy.ops.mesh.primitive_cube_add(size=1, location=location)
    obj = bpy.context.active_object
    obj.name = name
    obj.scale = scale
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    if material:
        _assign(obj, material)
    return obj


def _add_uv(obj) -> None:
    if not obj.data.uv_layers:
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.uv.smart_project(island_margin=0.02)
        bpy.ops.object.mode_set(mode="OBJECT")


def build_treasure_chest(params: dict):
    color = params.get("color", [0.55, 0.30, 0.12])
    wood = _material("chest_wood", tuple(float(x) for x in color), 0.0, 0.65)
    metal = _material("chest_metal", (0.85, 0.62, 0.18), 0.75, 0.30)
    base = _cube("chest_base", (0, 0, 0.35), (1.4, 0.9, 0.7), wood)
    lid = _cube("chest_lid", (0, 0, 0.80), (1.45, 0.94, 0.20), wood)
    lid.rotation_euler[1] = math.radians(-8)
    for x in (-0.52, 0.52):
        _cube("chest_band", (x, 0, 0.46), (0.08, 0.96, 0.86), metal)
    lock = _cube("chest_lock", (0, -0.47, 0.48), (0.24, 0.08, 0.28), metal)
    return [base, lid, lock]


def build_bottle(params: dict):
    color = params.get("color", [0.20, 0.55, 0.85])
    glass = _material("bottle_glass", tuple(float(x) for x in color), 0.0, 0.18)
    cap = _material("bottle_cap", (0.16, 0.18, 0.20), 0.4, 0.4)
    bpy.ops.mesh.primitive_cylinder_add(vertices=32, radius=0.36, depth=1.1, location=(0, 0, 0.55))
    body = bpy.context.active_object
    body.name = "bottle_body"
    _assign(body, glass)
    bpy.ops.mesh.primitive_cylinder_add(vertices=32, radius=0.14, depth=0.42, location=(0, 0, 1.28))
    neck = bpy.context.active_object
    neck.name = "bottle_neck"
    _assign(neck, glass)
    bpy.ops.mesh.primitive_cylinder_add(vertices=32, radius=0.17, depth=0.14, location=(0, 0, 1.54))
    lid = bpy.context.active_object
    lid.name = "bottle_cap"
    _assign(lid, cap)
    return [body, neck, lid]


def build_gem(params: dict):
    color = params.get("color", [0.25, 0.65, 0.95])
    gem = _material("gem", tuple(float(x) for x in color), 0.1, 0.12)
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=1, radius=0.72, location=(0, 0, 0.72))
    obj = bpy.context.active_object
    obj.name = "gem"
    obj.scale = (1.0, 0.78, 1.2)
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    _assign(obj, gem)
    return [obj]


BUILDERS = {
    "treasure_chest": build_treasure_chest,
    "bottle": build_bottle,
    "gem": build_gem,
}


def _scene_setup(width: int, height: int, samples: int) -> None:
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = samples
    scene.render.resolution_x = width
    scene.render.resolution_y = height
    scene.render.resolution_percentage = 100
    scene.render.film_transparent = True
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    bpy.ops.object.light_add(type="AREA", location=(2.5, -3.0, 4.5))
    bpy.context.active_object.data.energy = 450
    bpy.ops.object.camera_add(location=(3.0, -4.0, 2.8))
    camera = bpy.context.active_object
    direction = Vector((0.0, 0.0, 0.7)) - camera.location
    camera.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    scene.camera = camera


def _render_views(scene, out_dir: Path, stem: str, views: list[str], width: int, height: int, samples: int):
    camera = scene.camera
    outputs = []
    angles = {"front": 0.0, "side": math.pi / 2, "back": math.pi, "three_quarter": math.pi / 4}
    for view in views:
        angle = angles.get(view)
        if angle is None:
            raise RuntimeError(f"unknown camera view: {view}")
        radius = 5.2
        camera.location = (radius * math.sin(angle), -radius * math.cos(angle), 2.8)
        direction = Vector((0.0, 0.0, 0.7)) - camera.location
        camera.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
        path = out_dir / f"{stem}__{view}.png"
        scene.render.filepath = str(path)
        bpy.ops.render.render(write_still=True)
        outputs.append({"file": path.name, "bytes": path.stat().st_size, "sha256": _digest(path), "view": view})
    return outputs


def run(task_path: Path, result_path: Path) -> None:
    task = json.loads(task_path.read_text(encoding="utf-8"))
    out_dir = Path(task["out_dir"]).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    builder_name = task["recipe"]
    if builder_name not in BUILDERS:
        raise RuntimeError(f"unknown 3D recipe: {builder_name}")
    views = task.get("views") or ["front", "three_quarter", "side"]
    if len(views) > 4:
        raise RuntimeError("too many render views")
    width = int(task.get("width", 256))
    height = int(task.get("height", 256))
    samples = int(task.get("samples", 8))
    stem = str(task.get("stem") or builder_name)
    if not all(8 <= v <= 1024 for v in (width, height)) or not 1 <= samples <= 64:
        raise RuntimeError("render settings out of range")

    _clear_scene()
    objects = BUILDERS[builder_name](task.get("params") or {})
    for obj in objects:
        _add_uv(obj)
    _scene_setup(width, height, samples)

    blend = out_dir / f"{stem}.blend"
    glb = out_dir / f"{stem}.glb"
    bpy.ops.wm.save_as_mainfile(filepath=str(blend))
    bpy.ops.export_scene.gltf(filepath=str(glb), export_format="GLB")
    outputs = [
        {"file": blend.name, "bytes": blend.stat().st_size, "sha256": _digest(blend)},
        {"file": glb.name, "bytes": glb.stat().st_size, "sha256": _digest(glb)},
    ]
    outputs.extend(_render_views(bpy.context.scene, out_dir, stem, views, width, height, samples))

    meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    result = {
        "ok": True,
        "blender": bpy.app.version_string,
        "recipe": builder_name,
        "mesh": {
            "objects": len(meshes),
            "vertices": sum(len(o.data.vertices) for o in meshes),
            "polygons": sum(len(o.data.polygons) for o in meshes),
            "uv_layers": sum(len(o.data.uv_layers) for o in meshes),
            "materials": sum(len(o.data.materials) for o in meshes),
        },
        "outputs": outputs,
    }
    result_path.write_text(json.dumps(result, indent=2), encoding="utf-8")


def main() -> None:
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else sys.argv[1:]
    if len(argv) != 2:
        raise SystemExit("usage: blender ... --python stage2_3d.py -- <task.json> <result.json>")
    try:
        run(Path(argv[0]), Path(argv[1]))
    except Exception as exc:
        Path(argv[1]).write_text(json.dumps({"ok": False, "error": str(exc)}), encoding="utf-8")
        raise


if __name__ == "__main__":
    main()
