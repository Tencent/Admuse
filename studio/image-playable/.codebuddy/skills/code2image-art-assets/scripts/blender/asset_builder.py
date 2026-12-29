"""Trusted JSON-only model builder for the independent code backend.

Invoked by Blender, never as caller-provided Python. Reuses trusted material,
mesh and CPU scene helpers without modifying the legacy stage2 script.
Objects and filenames are key-independent for cross-asset cache reuse.
"""
from __future__ import annotations

import importlib.util
import json
import math
import sys
from pathlib import Path

import bpy
from mathutils import Vector

_SPEC = importlib.util.spec_from_file_location("trusted_stage2_helpers", Path(__file__).with_name("stage2_3d.py"))
_HELPERS = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_HELPERS)


def _material(name, color, geometry, metallic=0.0, roughness=0.5):
    return _HELPERS._material(name, tuple(color), geometry.get("metallic", metallic), geometry.get("roughness", roughness))


def _smooth_material(name, color, geometry, metallic=0.25, roughness=0.35):
    """A low-roughness material so renders read as plastic rather than chalk.

    Flat diffuse-only materials made every low-poly asset look washed out; a
    little specular response is what makes a primitive-built model read as a
    finished object instead of a blockout.
    """
    material = _material(name, color, geometry, metallic=metallic, roughness=roughness)
    try:
        bsdf = material.node_tree.nodes.get("Principled BSDF")
        if bsdf is not None:
            # Clearcoat exists in Blender 4.x; guard for older builds.
            for socket in ("Coat Weight", "Clearcoat"):
                if socket in bsdf.inputs:
                    bsdf.inputs[socket].default_value = 0.15
                    break
    except (AttributeError, TypeError):
        pass
    return material


def _bevel(obj, width, segments=2):
    """Round the edges of a mesh so a box stops reading as a box."""
    if width <= 0:
        return obj
    modifier = obj.modifiers.new(name="bevel", type="BEVEL")
    modifier.width = width
    modifier.segments = max(1, int(segments))
    # Clamp keeps small parts from self-intersecting when the bevel is large
    # relative to the face.
    modifier.limit_method = "ANGLE"
    modifier.angle_limit = math.radians(40)
    return obj


def _shade_smooth(obj):
    for polygon in obj.data.polygons:
        polygon.use_smooth = True
    return obj


def _box(name, location, size, material, bevel=0.0, bevel_segments=2, smooth=False):
    obj = _HELPERS._cube(name, location, size, material)
    if bevel > 0:
        _bevel(obj, bevel, bevel_segments)
    if smooth:
        _shade_smooth(obj)
    return obj


def _cylinder(name, location, radius, depth, material, vertices=24, smooth=True, bevel=0.0):
    bpy.ops.mesh.primitive_cylinder_add(vertices=vertices, radius=radius, depth=depth, location=location)
    obj = bpy.context.active_object
    obj.name = name
    _HELPERS._assign(obj, material)
    if bevel > 0:
        _bevel(obj, bevel, 2)
    if smooth:
        _shade_smooth(obj)
    return obj


def _build_recipe(recipe, geometry):
    color = geometry["color"]
    base = _material("asset_surface", color, geometry)
    trim = _material("asset_trim", geometry.get("metal_color", [0.85, 0.62, 0.18]), geometry, metallic=0.65, roughness=0.3)
    objects = []
    if recipe == "treasure_chest":
        w, d, h = (geometry.get(k, v) for k, v in (("width", 1.4), ("depth", 0.9), ("height", 0.7)))
        lid_h = geometry.get("lid_height", 0.2)
        # Solid simplified prop; there is no claim of a hollow/hinged interior.
        objects.append(_box("chest_base", (0, 0, h / 2), (w, d, h), base))
        lid = _box("chest_lid", (0, 0, h + lid_h / 2), (w * 1.035, d * 1.045, lid_h), base)
        lid.rotation_euler[0] = math.radians(geometry.get("lid_angle", 0))
        objects.append(lid)
        band = geometry.get("band_width", min(w * 0.06, 0.08))
        for name, sign in (("chest_band_left", -1), ("chest_band_right", 1)):
            objects.append(_box(name, (sign * w * 0.37, 0, (h + lid_h) / 2),
                                (band, d * 1.07, h + lid_h), trim))
        objects.append(_box("chest_lock", (0, -d * 0.53, h * 0.65), (w * 0.17, d * 0.09, h * 0.4), trim))
    elif recipe == "bottle":
        radius = geometry.get("radius", 0.36)
        h = geometry.get("body_height", 1.1)
        nr = geometry.get("neck_radius", radius * 0.39)
        nh = geometry.get("neck_height", 0.42)
        ch = geometry.get("cap_height", 0.14)
        vertices = int(geometry.get("vertices", 24))
        objects.append(_cylinder("bottle_body", (0, 0, h / 2), radius, h, base, vertices))
        objects.append(_cylinder("bottle_neck", (0, 0, h + nh / 2), nr, nh, base, vertices))
        objects.append(_cylinder("bottle_cap", (0, 0, h + nh + ch / 2), nr * 1.2, ch, trim, vertices))
    elif recipe == "gem":
        radius = geometry.get("radius", 0.72)
        bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=int(geometry.get("subdivisions", 1)), radius=radius)
        obj = bpy.context.active_object
        obj.name = "gem_body"
        _HELPERS._assign(obj, base)
        objects.append(obj)
    elif recipe != "parts":
        raise ValueError("unsupported recipe")
    return objects


def _build_parts(parts, geometry, default_bevel=0.0, default_smooth=True):
    objects = []
    for part in parts:
        name = "part_" + part["name"]
        material = _smooth_material("material_" + name, part["color"], geometry,
                                    metallic=part.get("metallic", geometry.get("metallic", 0.25)),
                                    roughness=part.get("roughness", geometry.get("roughness", 0.35)))
        position = part["position"]
        # Per-part overrides let one model mix rounded bodywork with sharp glass.
        bevel = part.get("bevel", default_bevel)
        smooth = part.get("smooth", default_smooth)
        if part["type"] == "box":
            obj = _box(name, position, part["size"], material,
                       bevel=bevel, bevel_segments=part.get("bevel_segments", 2), smooth=False)
            if smooth and bevel > 0:
                # A beveled box reads as rounded only with smooth normals on the
                # bevel faces; smooth the whole mesh and rely on the bevel to
                # keep silhouette edges.
                _shade_smooth(obj)
        elif part["type"] == "cylinder":
            obj = _cylinder(name, position, part["radius"], part["depth"], material,
                            part["vertices"], smooth=smooth, bevel=bevel)
        elif part["type"] == "sphere":
            bpy.ops.mesh.primitive_uv_sphere_add(segments=part["vertices"], ring_count=max(4, part["vertices"] // 2),
                                                radius=part["radius"], location=position)
            obj = bpy.context.active_object
            obj.name = name
            _HELPERS._assign(obj, material)
            if smooth:
                _shade_smooth(obj)
        else:
            raise ValueError("unsupported primitive")
        obj.rotation_euler = tuple(math.radians(v) for v in part["rotation"])
        obj["primitive_kind"] = part["type"]
        obj["stable_part_name"] = part["name"]
        objects.append(obj)
    return objects


def _vertices(objects):
    bpy.context.view_layer.update()
    graph = bpy.context.evaluated_depsgraph_get()
    vertices = []
    triangles = 0
    for obj in objects:
        evaluated = obj.evaluated_get(graph)
        mesh = evaluated.to_mesh()
        try:
            mesh.calc_loop_triangles()
            triangles += len(mesh.loop_triangles)
            vertices.extend(evaluated.matrix_world @ v.co for v in mesh.vertices)
        finally:
            evaluated.to_mesh_clear()
    return vertices, triangles


def _bounds(points):
    minimum = [min(p[axis] for p in points) for axis in range(3)]
    maximum = [max(p[axis] for p in points) for axis in range(3)]
    return {"min": minimum, "max": maximum,
            "size": [maximum[a] - minimum[a] for a in range(3)],
            "center": [(maximum[a] + minimum[a]) / 2 for a in range(3)]}


def _round_values(value):
    if isinstance(value, float):
        return round(value, 7)
    if isinstance(value, dict):
        return {k: _round_values(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_round_values(v) for v in value]
    return value


def _render_views(out_dir, views, bounds):
    scene = bpy.context.scene
    camera = scene.camera
    camera.data.type = "ORTHO"
    center = Vector(bounds["center"])
    # Fit a bounding sphere so arbitrary rotation and tall/wide outputs cannot
    # crop the actual mesh. Includes 12% image-space margin.
    radius = Vector(bounds["size"]).length / 2
    aspect = scene.render.resolution_x / scene.render.resolution_y
    camera.data.ortho_scale = max(0.05, radius * 2.24 * max(aspect, 1 / aspect))
    distance = max(radius * 4, 2)
    camera.data.clip_end = max(1000, distance * 10)
    light = next(o for o in scene.objects if o.type == "LIGHT")
    light.location = center + Vector((distance * 0.5, -distance * 0.7, distance))
    light.data.energy = max(100, distance * distance * 35)
    light.data.size = max(radius * 2, 1)
    files = {}
    angles = {"front": 0, "side": math.pi / 2, "back": math.pi, "three_quarter": math.pi / 4}
    for view in views:
        angle = angles[view]
        elevation = 0.35 if view == "three_quarter" else 0.0
        camera.location = center + Vector((distance * math.sin(angle), -distance * math.cos(angle), distance * elevation))
        camera.rotation_euler = (center - camera.location).to_track_quat("-Z", "Y").to_euler()
        path = out_dir / f"asset__{view}.png"
        scene.render.filepath = str(path)
        bpy.ops.render.render(write_still=True)
        files["preview_" + view] = path.name
    return files


def _mesh_objects():
    return [o for o in bpy.context.scene.objects if o.type == "MESH"]


def _preview_only(task, out_dir, result_path):
    """Re-render failed camera views from a saved .blend; keep the existing GLB.

    Used when the first build exported a valid container but one or more preview
    PNGs came back empty. Geometry is not rebuilt.
    """
    blend = Path(task["blend"]).resolve()
    if not blend.is_file():
        raise ValueError("preview_only requires an existing .blend")
    bpy.ops.wm.open_mainfile(filepath=str(blend))
    objects = _mesh_objects()
    if not objects:
        raise ValueError("preview_only blend has no mesh objects")
    points, _ = _vertices(objects)
    source_bounds = _bounds(points)
    scene = bpy.context.scene
    scene.render.resolution_x = task["width"]
    scene.render.resolution_y = task["height"]
    scene.cycles.samples = task["samples"]
    files = _render_views(out_dir, task["views"], source_bounds)
    # Echo the caller-supplied model metadata; geometry was not recomputed.
    model = task.get("model") or {}
    result_path.write_text(json.dumps({"ok": True, "files": files, "model": model}, indent=2), encoding="utf-8")


def run(task_path, result_path):
    task = json.loads(task_path.read_text(encoding="utf-8"))
    out_dir = Path(task["out_dir"]).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    # Parent backend validates all task values. Recheck executable-data boundary
    # here as defense in depth when this trusted script is invoked directly.
    if not 8 <= task["width"] <= 2048 or not 8 <= task["height"] <= 2048 or not 1 <= task["samples"] <= 64:
        raise ValueError("invalid render settings")
    if not task["views"] or len(task["views"]) > 4 or any(v not in {"front", "side", "back", "three_quarter"} for v in task["views"]):
        raise ValueError("invalid views")
    if task.get("preview_only"):
        _preview_only(task, out_dir, result_path)
        return
    if task["recipe"] not in {"treasure_chest", "bottle", "gem", "parts"}:
        raise ValueError("unknown recipe")
    _HELPERS._clear_scene()
    geometry = task["geometry"]
    objects = _build_recipe(task["recipe"], geometry) + _build_parts(
        task["parts"], geometry,
        default_bevel=float(geometry.get("bevel", 0.0)),
        default_smooth=bool(geometry.get("smooth", True)))
    if not objects:
        raise ValueError("no geometry")
    scale = geometry.get("scale", [1, 1, 1])
    for obj in objects:
        # Uniform/nonuniform global scale affects part placement and shape.
        obj.location = [obj.location[a] * scale[a] for a in range(3)]
        obj.scale = [obj.scale[a] * scale[a] for a in range(3)]
    # Bevel is a modifier. Apply it before measuring, UV-mapping and exporting:
    # otherwise the evaluated mesh (used for bounds and triangle counts) contains
    # the bevel while the exported GLB does not, and the two counts disagree.
    for obj in objects:
        if obj.modifiers:
            bpy.ops.object.select_all(action="DESELECT")
            obj.select_set(True)
            bpy.context.view_layer.objects.active = obj
            for modifier in list(obj.modifiers):
                try:
                    bpy.ops.object.modifier_apply(modifier=modifier.name)
                except RuntimeError:
                    # A modifier that cannot be applied (e.g. zero-size face) is
                    # dropped rather than failing the whole asset.
                    obj.modifiers.remove(modifier)
    points, _ = _vertices(objects)
    before = _bounds(points)
    shift = Vector((-before["center"][0], -before["center"][1], -before["min"][2]))
    for obj in objects:
        obj.location += shift
        obj["units"] = "meter"
        obj["source_up_axis"] = "Z"
        obj["origin_contract"] = "ground_center"
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        _HELPERS._add_uv(obj)
    points, triangles = _vertices(objects)
    source_bounds = _bounds(points)
    gltf_bounds = _bounds([Vector((p.x, p.z, -p.y)) for p in points])
    if triangles > 100000:
        raise ValueError("geometry exceeds the 100000-triangle safety limit")
    _HELPERS._scene_setup(task["width"], task["height"], task["samples"])
    scene = bpy.context.scene
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.scale_length = 1.0
    scene.cycles.device = "CPU"
    scene.render.threads_mode = "FIXED"
    scene.render.threads = 4
    if scene.world is None:
        scene.world = bpy.data.worlds.new("asset_world")
    scene.world.use_nodes = True
    background = scene.world.node_tree.nodes.get("Background")
    background.inputs["Color"].default_value = (0.16, 0.16, 0.16, 1.0)
    background.inputs["Strength"].default_value = 0.5
    model = _round_values({
        "recipe": task["recipe"], "geometry": geometry,
        "object_names": [o.name for o in objects], "objects": len(objects),
        "vertices": len(points), "triangles": triangles,
        "bounds": gltf_bounds, "bounds_space": "glTF Y-up, meters",
        "source_bounds": source_bounds, "source_up_axis": "Z", "up_axis": "Y", "units": "meter",
        "unit_scale": 1.0, "origin": "ground_center", "origin_position": [0.0, 0.0, 0.0],
        "collider": {"kind": "box", "size": gltf_bounds["size"], "offset": gltf_bounds["center"],
                     "space": "glTF Y-up, meters", "source": "evaluated_visual_bounds", "embedded": False},
        "uv_layers": sum(len(o.data.uv_layers) for o in objects),
        "materials": sorted({m.name for o in objects for m in o.data.materials}),
        "runtime": {"blender": bpy.app.version_string, "render_engine": "Cycles", "device": "CPU"},
        "verification": {"evaluated_mesh": True, "glb_container": False,
                         "khronos_validator": False, "webgl": False, "gpu": False, "glb_reimport": False},
        "notes": ["Solid simplified geometry; no hollow chest or transmissive bottle interior.",
                  "Collider is separate metadata, not an embedded physics object.",
                  "No generated LOD chain, rig, animation, or independent Khronos/WebGL/GPU validation."],
    })
    bpy.ops.object.select_all(action="DESELECT")
    for obj in objects:
        obj.select_set(True)
    # Excludes camera/light from GLB, exports stable names and custom metadata.
    glb = out_dir / "asset.glb"
    bpy.ops.export_scene.gltf(filepath=str(glb), export_format="GLB", use_selection=True,
                              export_yup=True, export_extras=True, export_cameras=False, export_lights=False)
    files = {"glb": glb.name}
    files.update(_render_views(out_dir, task["views"], source_bounds))
    blend = out_dir / "asset.blend"
    scene.render.filepath = "//asset_preview.png"
    bpy.ops.wm.save_as_mainfile(filepath=str(blend), relative_remap=True)
    files["blend"] = blend.name
    result_path.write_text(json.dumps({"ok": True, "files": files, "model": model}, indent=2), encoding="utf-8")


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    if len(argv) != 2:
        raise SystemExit("usage: Blender --python asset_builder.py -- <task.json> <result.json>")
    try:
        run(Path(argv[0]), Path(argv[1]))
    except Exception as exc:
        Path(argv[1]).write_text(json.dumps({"ok": False, "error": str(exc)}), encoding="utf-8")
        raise


if __name__ == "__main__":
    main()
