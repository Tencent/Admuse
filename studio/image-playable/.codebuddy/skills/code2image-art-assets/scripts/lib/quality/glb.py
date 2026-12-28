"""Basic GLB container and JSON-chunk checks without Blender.

Khronos glTF Validator remains the authoritative format validator once the
optional dependency is available. This module catches malformed headers and
obvious JSON/binary chunk inconsistencies for local smoke tests.
"""
from __future__ import annotations

import json
import struct
from pathlib import Path

from ..common import ArtError


def inspect_glb(path: Path) -> dict:
    data = path.read_bytes()
    if len(data) < 20:
        raise ArtError("glb_invalid", "GLB is too short for a 12-byte header and JSON chunk")
    magic, version, length = struct.unpack_from("<4sII", data, 0)
    if magic != b"glTF" or version != 2 or length != len(data):
        raise ArtError("glb_invalid", "Invalid GLB magic, version, or declared length")
    offset = 12
    chunks = []
    while offset < len(data):
        if offset + 8 > len(data):
            raise ArtError("glb_invalid", "Truncated GLB chunk header")
        chunk_length, chunk_type = struct.unpack_from("<I4s", data, offset)
        offset += 8
        end = offset + chunk_length
        if chunk_length % 4 or end > len(data):
            raise ArtError("glb_invalid", "Invalid GLB chunk length or padding")
        chunks.append({"type": chunk_type, "length": chunk_length, "offset": offset})
        offset = end
    if not chunks or chunks[0]["type"] != b"JSON":
        raise ArtError("glb_invalid", "GLB must start with a JSON chunk")
    json_chunk = data[chunks[0]["offset"]:chunks[0]["offset"] + chunks[0]["length"]]
    try:
        document = json.loads(json_chunk.rstrip(b" \t\r\n\x00").decode("utf-8"))
    except Exception as exc:
        raise ArtError("glb_invalid", f"Cannot parse GLB JSON chunk: {exc}")
    asset = document.get("asset") or {}
    if asset.get("version") != "2.0":
        raise ArtError("glb_invalid", "GLB asset.version must be 2.0")
    meshes = document.get("meshes") or []
    materials = document.get("materials") or []
    buffer_views = document.get("bufferViews") or []
    for index, view in enumerate(buffer_views):
        start = int(view.get("byteOffset", 0)) + chunks[1]["offset"] if len(chunks) > 1 else -1
        if start >= 0 and start + int(view.get("byteLength", 0)) > len(data):
            raise ArtError("glb_invalid", f"bufferViews[{index}] points outside the binary chunk")
    return {
        "bytes": len(data),
        "asset": asset,
        "meshes": len(meshes),
        "materials": len(materials),
        "accessors": len(document.get("accessors") or []),
        "images": len(document.get("images") or []),
        "extensions_used": document.get("extensionsUsed") or [],
        "chunks": [{"type": c["type"].decode("ascii", "replace"), "length": c["length"]} for c in chunks],
    }
