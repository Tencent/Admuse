"""LOD and collider contract helpers for Stage 4 3D delivery."""
from __future__ import annotations

import json
import struct
from pathlib import Path

from ..common import ArtError

TRIANGLE_LIMITS = {"LOD0": 10000, "LOD1": 5000, "LOD2": 2000}


def lod_budget(name: str, triangles: int) -> dict:
    if name not in TRIANGLE_LIMITS:
        raise ArtError("lod_invalid", f"unknown LOD name: {name}")
    if not 1 <= triangles <= TRIANGLE_LIMITS[name]:
        raise ArtError("lod_invalid", f"{name} triangle count out of range")
    return {"name": name, "triangles": triangles, "limit": TRIANGLE_LIMITS[name]}


def collider(kind: str, size: list[float], offset: list[float] | None = None) -> dict:
    if kind not in {"box", "sphere", "capsule"}:
        raise ArtError("collider_invalid", f"unknown collider: {kind}")
    required = 1 if kind == "sphere" else 3
    if not isinstance(size, list) or len(size) != required or any(float(v) <= 0 for v in size):
        raise ArtError("collider_invalid", f"{kind} size must contain {required} positive numbers")
    offset = offset or [0.0] * 3
    if not isinstance(offset, list) or len(offset) != 3:
        raise ArtError("collider_invalid", "offset must be [x,y,z]")
    return {"kind": kind, "size": [float(v) for v in size], "offset": [float(v) for v in offset]}


def glb_triangles(path: Path) -> int:
    data = path.read_bytes()
    if len(data) < 20 or data[:4] != b"glTF":
        raise ArtError("glb_invalid", "not a GLB container")
    json_len, json_type = struct.unpack_from("<I4s", data, 12)
    if json_type != b"JSON":
        raise ArtError("glb_invalid", "GLB must start with a JSON chunk")
    document = json.loads(data[20:20 + json_len].rstrip(b" \t\r\n\x00").decode("utf-8"))
    triangles = 0
    for mesh in document.get("meshes") or []:
        for primitive in mesh.get("primitives") or []:
            mode = int(primitive.get("mode", 4))
            if mode != 4:
                continue
            indices = primitive.get("indices")
            if indices is None:
                accessor = document["accessors"][primitive["attributes"]["POSITION"]]
                count = int(accessor["count"])
            else:
                count = int(document["accessors"][indices]["count"])
            triangles += count // 3
    return triangles


def model_contract(path: Path, recipes: dict) -> dict:
    result = {"schema_version": "1.0", "models": []}
    for recipe, info in recipes.items():
        glb = path / f"{recipe}.glb"
        triangles = glb_triangles(glb)
        lod = lod_budget("LOD0", triangles)
        result["models"].append({
            "recipe": recipe,
            "glb": glb.name,
            "lod0": lod,
            "collider": collider(info.get("collider", "box"), info.get("collider_size", [1.0, 1.0, 1.0])),
            "coordinate_system": "Blender Z-up source; glTF Y-up export",
            "notes": ["Collider is separate from the visual mesh.", "Hidden surfaces are recipe defaults."],
        })
    return result
