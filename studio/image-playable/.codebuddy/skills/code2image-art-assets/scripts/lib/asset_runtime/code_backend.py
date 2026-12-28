"""Independent, content-addressed code rendering backend (no legacy CLI).

Only trusted templates and JSON geometry are executed. Cache entries are
immutable generations; a corrupt generation is retained and never reused.
All exported artifact paths belong to the supplied work directory, and the
cache is exclusively under the caller's cache_dir.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import struct
import subprocess
import uuid
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path

from PIL import Image

from ..common import ArtError, SKILL_ROOT, canonical_json, digest_file, hex_to_rgb
from ..pipeline import build_svg
from ..spec import Variant, check_svg_document, check_svg_fragment
from ..validation import validate_template_params
from ..backends.blender_probe import find_blender, blender_version, _environment
from ..quality.glb import inspect_glb
from ..quality.model_contract import glb_triangles

BACKEND_VERSION = "code-backend-1"
BUILDER = SKILL_ROOT / "scripts/blender/asset_builder.py"
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")
VIEWS = {"front", "side", "back", "three_quarter"}


def _font_dirs() -> list[Path]:
    """Font search roots, host-provided first.

    Standard system font directories are included because they are conventional
    locations, not host-specific guesses, and a miss still fails loudly with
    `font_glyph_missing`. `ASSET_FONT_DIR` / `ASSET_FONT_PATH` let a host point at
    its own fonts without editing this file.
    """
    roots: list[Path] = []
    explicit_file = os.environ.get("ASSET_FONT_PATH", "").strip()
    if explicit_file:
        roots.append(Path(explicit_file))
    for value in os.environ.get("ASSET_FONT_DIR", "").split(os.pathsep):
        value = value.strip()
        if value:
            roots.append(Path(value) / "DejaVuSans.ttf")
    roots.append(SKILL_ROOT / "assets" / "fonts")
    return roots


FONT_CANDIDATES = tuple(_font_dirs()) + (
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    Path("/usr/share/fonts/dejavu/DejaVuSans.ttf"),
    Path("/usr/share/fonts/google-droid/DroidSansFallback.ttf"),
)
# Fonts are probed in order: the first file containing every required glyph
# wins, so CJK text uses the fallback font instead of silently rendering tofu.
CCJK_FONT_CANDIDATES = tuple(
    Path(os.environ["ASSET_FONT_PATH"])
    for _ in (0,) if os.environ.get("ASSET_FONT_PATH", "").strip()
) + (
    Path("/usr/share/fonts/google-droid/DroidSansFallback.ttf"),
    Path("/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf"),
    Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
    Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
)


def _error(code, message):
    raise ArtError(code, message)


def _number(value, low, high, name, integer=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _error("code_invalid", f"{name} must be a number")
    if not math.isfinite(value) or not low <= value <= high or (integer and int(value) != value):
        _error("code_invalid", f"{name} must be in [{low}, {high}]" + (" (integer)" if integer else ""))
    return int(value) if integer else float(value)


def _vector(value, n, low, high, name):
    if not isinstance(value, (list, tuple)) or len(value) != n:
        _error("code_invalid", f"{name} must contain {n} numbers")
    return [_number(v, low, high, name) for v in value]


def _name(value, name):
    if not isinstance(value, str) or not NAME.fullmatch(value) or value in {".", ".."}:
        _error("code_invalid", f"{name} must be a safe artifact name (letters, digits, _, -, .)")
    return value


def _style(style):
    if not isinstance(style, dict):
        _error("style_invalid", "style must be an object")
    styles = json.loads((SKILL_ROOT / "assets/styles.json").read_text(encoding="utf-8"))
    preset_name = style.get("preset", "soft_casual")
    if not isinstance(preset_name, str) or preset_name not in styles:
        _error("style_unknown", f"Unknown style preset: {preset_name!r}")
    preset = styles[preset_name]
    palette, tokens = dict(preset["palette"]), dict(preset["tokens"])
    for section, base in (("palette", palette), ("tokens", tokens)):
        overrides = style.get(section) or {}
        if not isinstance(overrides, dict) or set(overrides) - set(base):
            _error("style_invalid", f"Unknown or invalid {section} overrides")
        for key, value in overrides.items():
            if section == "palette":
                if not isinstance(value, str):
                    _error("style_invalid", f"palette.{key} must be #RRGGBB")
                hex_to_rgb(value)
            else:
                _number(value, 0, 128, f"tokens.{key}")
                if key in {"shadow_opacity", "gradient"}:
                    _number(value, 0, 1, f"tokens.{key}")
        base.update(overrides)
    return {"preset": preset_name, "palette": palette, "tokens": tokens}


def _safe_svg(svg):
    """Extend the old allowlist to root attributes and ALL URL references.

    Nested SVG roots, external resources, CSS, and use expansion are rejected.
    This backend deliberately excludes SVG <use> to prevent expansion attacks.
    """
    check_svg_document(svg)
    root = ET.fromstring(svg)
    ids = {n.attrib["id"] for n in root.iter() if "id" in n.attrib}
    for node in root.iter():
        if node.tag.split("}")[-1] in {"use", "style"}:
            _error("svg_forbidden", "SVG use/style elements are unsupported by the safe backend")
        for attr, value in node.attrib.items():
            name = attr.split("}")[-1].lower()
            if name.startswith("on") or name in {"style", "base"}:
                _error("svg_forbidden", f"Unsafe SVG attribute: {name}")
            if name == "href" and (not value.startswith("#") or value[1:] not in ids):
                _error("svg_external", "Only existing local fragment references are allowed")
            if "javascript:" in value.lower() or "\\" in value:
                _error("svg_forbidden", f"Unsafe SVG value: {name}")
            urls = re.findall(r"url\s*\((.*?)\)", value, flags=re.I)
            if re.search(r"url\s*\(", value, flags=re.I) and not urls:
                _error("svg_forbidden", "Malformed SVG URL")
            for url in urls:
                url = url.strip().strip("\"'")
                if not url.startswith("#") or url[1:] not in ids:
                    _error("svg_external", f"External/unresolved SVG URL: {url[:64]}")
    return root


@lru_cache(maxsize=32)
def _file_hash(path, size, mtime_ns):
    # Stat inputs invalidate the memoization when runtime bytes change.
    return digest_file(Path(path))


def _hash(path):
    path = Path(path)
    stat = path.stat()
    return _file_hash(str(path), stat.st_size, stat.st_mtime_ns)


def _glyph_present(data, codepoint):
    """Read Unicode cmap formats 4/12 without an optional font dependency."""
    count = struct.unpack_from(">H", data, 4)[0]
    cmap = None
    for index in range(count):
        tag, _, offset, _ = struct.unpack_from(">4sIII", data, 12 + index * 16)
        if tag == b"cmap":
            cmap = offset
            break
    if cmap is None:
        return False
    records = struct.unpack_from(">H", data, cmap + 2)[0]
    for index in range(records):
        platform, encoding, offset = struct.unpack_from(">HHI", data, cmap + 4 + index * 8)
        if platform != 0 and not (platform == 3 and encoding in {1, 10}):
            continue
        start = cmap + offset
        fmt = struct.unpack_from(">H", data, start)[0]
        if fmt == 12:
            groups = struct.unpack_from(">I", data, start + 12)[0]
            for group in range(groups):
                first, last, glyph = struct.unpack_from(">III", data, start + 16 + group * 12)
                if first <= codepoint <= last:
                    return glyph + codepoint - first != 0
        if fmt == 4 and codepoint <= 0xFFFF:
            segments = struct.unpack_from(">H", data, start + 6)[0] // 2
            ends = start + 14
            starts = ends + 2 * segments + 2
            deltas = starts + 2 * segments
            offsets = deltas + 2 * segments
            for seg in range(segments):
                end = struct.unpack_from(">H", data, ends + 2 * seg)[0]
                first = struct.unpack_from(">H", data, starts + 2 * seg)[0]
                if first <= codepoint <= end:
                    delta = struct.unpack_from(">h", data, deltas + 2 * seg)[0]
                    offset = struct.unpack_from(">H", data, offsets + 2 * seg)[0]
                    if offset == 0:
                        return (codepoint + delta) % 65536 != 0
                    glyph = struct.unpack_from(">H", data, offsets + 2 * seg + offset + 2 * (codepoint - first))[0]
                    return glyph != 0 and (glyph + delta) % 65536 != 0
    return False


@lru_cache(maxsize=8)
def _font_for_text(needed: tuple):
    """Pick the font covering `needed` codepoints. Cached per character set."""
    candidates = list(FONT_CANDIDATES) + list(CCJK_FONT_CANDIDATES)
    font, missing = None, []
    for candidate in candidates:
        if not candidate.is_file():
            continue
        data = candidate.read_bytes()
        try:
            absent = [c for c in needed if not _glyph_present(data, ord(c))]
        except (ValueError, struct.error, IndexError):
            continue
        if not absent:
            return candidate, ()
        if font is None or len(absent) < len(missing):
            font, missing = candidate, absent
    return font, tuple(missing)


def _font_context(root):
    text = "".join("".join(n.itertext()) for n in root.iter() if n.tag.split("}")[-1] == "text")
    needed = tuple(sorted({c for c in text if not c.isspace()}))
    font, missing = _font_for_text(needed)
    if font is None:
        _error("font_missing", "No usable TrueType font found; cannot verify glyph coverage")
    if missing:
        examples = " ".join(f"{c}(U+{ord(c):04X})" for c in missing[:12])
        _error("font_glyph_missing",
               f"No installed font covers these glyphs: {examples}. "
               f"Install a CJK font such as Noto Sans CJK, WQY Zen Hei or Droid Sans Fallback. "
               f"Refusing to render boxes instead of characters.")
    family = _font_family(font)
    for node in root.iter():
        if node.tag.split("}")[-1] in {"text", "tspan"}:
            node.set("font-family", family)
    return font, _hash(font)


def _font_family(path: Path) -> str:
    """Read the family name so cairosvg can select the verified font file."""
    try:
        from PIL import ImageFont
        return ImageFont.truetype(str(path), 12).getname()[0]
    except Exception:
        return "DejaVu Sans"


@lru_cache(maxsize=1)
def _renderer_context():
    """Fingerprint the pure-Python rasterizer once per process.

    Hashing the whole cairosvg/cairocffi package takes ~40s on a shared disk;
    the package cannot change while the process runs, so cache it.
    """
    try:
        import cairosvg
    except ImportError:
        _error("cairosvg_missing", "pip install cairosvg (pure-Python SVG rasterizer used by this host)")
    import cairocffi
    return "cairosvg", {"version": getattr(cairosvg, "__version__", "unknown"),
                        "cairosvg_path": str(Path(cairosvg.__file__).parent),
                        "cairocffi_path": str(Path(cairocffi.__file__).parent),
                        "driver": hashlib.sha256(b"cairosvg-svg2png").hexdigest()}


@lru_cache(maxsize=1)
def _source_digest():
    """Fingerprint the code-generation sources once per process."""
    paths = [Path(__file__), SKILL_ROOT / "assets/styles.json"]
    paths.extend(SKILL_ROOT / "scripts/lib" / name for name in
                 ("templates.py", "pipeline.py", "svgkit.py", "spec.py", "validation.py", "common.py"))
    return {str(p.relative_to(SKILL_ROOT)): _hash(p) for p in paths}


def _model_task(model, size, resolved_style):
    if not isinstance(model, dict):
        _error("model_invalid", "code.model must be an object")
    if set(model) - {"recipe", "geometry", "views", "parts", "samples"}:
        _error("model_invalid", "Unknown code.model fields")
    recipe = model.get("recipe", "parts" if model.get("parts") else None)
    if not isinstance(recipe, str) or recipe not in {"treasure_chest", "bottle", "gem", "parts"}:
        _error("model_invalid", "recipe must be treasure_chest, bottle, gem, or parts")
    geometry = model.get("geometry") or {}
    if not isinstance(geometry, dict):
        _error("model_invalid", "geometry must be an object")
    rules = {
        "treasure_chest": {"width": (0.05, 20), "depth": (0.05, 20), "height": (0.05, 20),
                           "lid_height": (0.01, 5), "lid_angle": (-60, 60), "band_width": (0.005, 1)},
        "bottle": {"radius": (0.02, 5), "body_height": (0.05, 20), "neck_radius": (0.01, 5),
                   "neck_height": (0.01, 10), "cap_height": (0.01, 5), "vertices": (8, 64)},
        "gem": {"radius": (0.02, 10), "subdivisions": (1, 3)}, "parts": {},
    }[recipe]
    allowed = set(rules) | {"color", "roughness", "metallic", "scale", "bevel", "smooth"}
    if recipe in {"treasure_chest", "bottle"}:
        allowed.add("metal_color")
    if set(geometry) - allowed:
        _error("model_invalid", f"Unknown {recipe} geometry fields: {sorted(set(geometry) - allowed)}")
    geometry = dict(geometry)
    for key, value in geometry.items():
        if key in rules:
            _number(value, *rules[key], f"geometry.{key}", integer=key in {"vertices", "subdivisions"})
        elif key in {"color", "metal_color"}:
            geometry[key] = _vector(value, 3, 0, 1, f"geometry.{key}")
        elif key == "scale":
            geometry[key] = _vector(value, 3, 0.05, 20, "geometry.scale")
        elif key == "bevel":
            geometry[key] = _number(value, 0.0, 0.5, "geometry.bevel")
        elif key == "smooth":
            geometry[key] = bool(value)
        else:
            _number(value, 0, 1, f"geometry.{key}")
    if "color" not in geometry:
        geometry["color"] = [c / 255 for c in hex_to_rgb(resolved_style["palette"]["accent"])]
    parts = model.get("parts") or []
    if not isinstance(parts, list) or len(parts) > 64 or (recipe == "parts" and not parts):
        _error("model_invalid", "parts must be a list of at most 64 primitives (nonempty for recipe=parts)")
    normalized = []
    names = set()
    for index, part in enumerate(parts):
        if not isinstance(part, dict) or set(part) - {
                "name", "type", "size", "radius", "depth", "position", "rotation", "color", "vertices",
                # Presentation knobs: a box with no bevel and flat shading is what
                # made hand-built parts look like a blockout.
                "bevel", "bevel_segments", "smooth", "metallic", "roughness"}:
            _error("model_invalid", f"Invalid fields in parts[{index}]")
        kind = part.get("type")
        if not isinstance(kind, str) or kind not in {"box", "sphere", "cylinder"}:
            _error("model_invalid", "Only box/sphere/cylinder parts are allowed; executable geometry is forbidden")
        name = _name(part.get("name", f"part_{index:03d}"), "part.name")
        if name in names:
            _error("model_invalid", f"Duplicate part name: {name}")
        names.add(name)
        item = {"name": name, "type": kind,
                "position": _vector(part.get("position", [0, 0, 0]), 3, -100, 100, "part.position"),
                "rotation": _vector(part.get("rotation", [0, 0, 0]), 3, -360, 360, "part.rotation"),
                "color": _vector(part.get("color", geometry["color"]), 3, 0, 1, "part.color")}
        # Presentation knobs, bounded so a typo cannot explode the render.
        item["bevel"] = _number(part.get("bevel", 0.0), 0.0, 0.5, "part.bevel")
        item["bevel_segments"] = _number(part.get("bevel_segments", 2), 1, 6,
                                         "part.bevel_segments", integer=True)
        item["smooth"] = bool(part.get("smooth", True))
        item["metallic"] = _number(part.get("metallic", 0.25), 0.0, 1.0, "part.metallic")
        item["roughness"] = _number(part.get("roughness", 0.35), 0.0, 1.0, "part.roughness")
        if kind == "box":
            if set(part) & {"radius", "depth", "vertices"}:
                _error("model_invalid", "box accepts size, not radius/depth/vertices")
            item["size"] = _vector(part.get("size", [1, 1, 1]), 3, 0.01, 20, "part.size")
        else:
            if "size" in part or (kind == "sphere" and "depth" in part):
                _error("model_invalid", "sphere/cylinder accepts radius (and cylinder depth), not size")
            item["radius"] = _number(part.get("radius", 0.5), 0.01, 10, "part.radius")
            item["vertices"] = _number(part.get("vertices", 16), 8, 64, "part.vertices", integer=True)
            if kind == "cylinder":
                item["depth"] = _number(part.get("depth", 1), 0.01, 20, "part.depth")
        normalized.append(item)
    views = model.get("views", ["front", "three_quarter", "side"])
    if not isinstance(views, list) or not views or len(views) > 4 or any(not isinstance(v, str) or v not in VIEWS for v in views):
        _error("model_invalid", "views must contain front/side/back/three_quarter")
    views = list(dict.fromkeys(["front", *views]))
    samples = _number(model.get("samples", 8), 1, 64, "model.samples", integer=True)
    return {"recipe": recipe, "geometry": geometry, "parts": normalized, "views": views,
            "width": size[0], "height": size[1], "samples": samples}


def _preview_ok(path, size):
    if not path or not path.is_file() or path.stat().st_size == 0:
        return False
    try:
        with Image.open(path) as image:
            image.load()
            return (image.format == "PNG"
                    and image.size == tuple(size)
                    and image.convert("RGBA").getchannel("A").getbbox() is not None)
    except OSError:
        return False


def _bad_preview_roles(files, size):
    return [role for role, path in files.items()
            if role.startswith("preview_") and not _preview_ok(path, size)]


def _validate_files(files, kind, size):
    required = {"image", "svg"} if kind == "image" else {"glb", "blend", "preview_front"}
    if not required.issubset(files):
        _error("code_output_invalid", "Missing named artifacts")
    for role, path in files.items():
        if not path.is_file() or path.stat().st_size == 0:
            _error("code_output_invalid", f"Missing or empty artifact: {role}")
        if role == "image" or role.startswith("preview_"):
            with Image.open(path) as image:
                image.load()
                if image.format != "PNG" or image.size != tuple(size) or image.convert("RGBA").getchannel("A").getbbox() is None:
                    _error("code_output_invalid", f"Incorrect dimensions or empty PNG: {role}")
        elif role == "svg":
            _safe_svg(path.read_text(encoding="utf-8"))
        elif role == "glb":
            inspect_glb(path)
            if glb_triangles(path) <= 0:
                _error("code_output_invalid", "GLB contains no triangles")
        elif role == "blend":
            with path.open("rb") as stream:
                if stream.read(7) != b"BLENDER":
                    _error("code_output_invalid", "Invalid blend header")
        else:
            _error("code_output_invalid", f"Unknown artifact role: {role}")


def _cached(cache, fingerprint, kind, size):
    # Paths and metadata are checksum-verified, not merely existence-checked.
    corrupt = 0
    for manifest_path in sorted(cache.glob("generation-*/manifest.json"), reverse=True):
        try:
            marker = manifest_path.with_name("manifest.sha256")
            if manifest_path.parent.is_symlink() or manifest_path.is_symlink() or marker.is_symlink():
                raise ValueError("cache symlinks are not followed")
            if digest_file(manifest_path) != marker.read_text().strip():
                raise ValueError("manifest digest mismatch")
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if manifest["fingerprint"] != fingerprint or manifest["kind"] != kind:
                raise ValueError("cache identity mismatch")
            files = {}
            for role, entry in manifest["artifacts"].items():
                filename = _name(entry["file"], "cached filename")
                path = manifest_path.parent / filename
                if path.is_symlink() or not path.is_file() or path.stat().st_size != entry["bytes"] or digest_file(path) != entry["sha256"]:
                    raise ValueError("artifact digest mismatch")
                files[role] = path
            _validate_files(files, kind, size)
            return files, manifest["model"], corrupt
        except (OSError, ValueError, KeyError, TypeError, ArtError, ET.ParseError):
            corrupt += 1
    return None, None, corrupt


def _render_image(svg, font, node, generation):
    svg_path = generation / "asset.svg"
    png = generation / "asset.png"
    svg_path.write_text(svg, encoding="utf-8")
    try:
        import cairosvg
    except ImportError:
        _error("cairosvg_missing", "pip install cairosvg (pure-Python SVG rasterizer used by this host)")
    try:
        data = cairosvg.svg2png(bytestring=svg.encode("utf-8"))
    except Exception as exc:
        _error("render_failed", f"cairosvg failed: {exc}")
    png.write_bytes(data)
    return {"image": png, "svg": svg_path}, {}


def _invoke_builder(task, blender, generation, *, result_name="model-result.json"):
    task = {**task, "out_dir": str(generation.resolve())}
    task_path = generation / ("preview-task.json" if task.get("preview_only") else "model-task.json")
    result_path = generation / result_name
    task_path.write_text(json.dumps(task), encoding="utf-8")
    cmd = [blender, "--background", "--factory-startup", "--disable-autoexec", "--offline-mode",
           "--python-exit-code", "7", "--python", str(BUILDER), "--", str(task_path), str(result_path)]
    try:
        proc = subprocess.run(cmd, cwd=str(SKILL_ROOT), capture_output=True, text=True,
                              timeout=900, env=_environment(blender))
    except (OSError, subprocess.TimeoutExpired) as exc:
        _error("model_render_failed", f"Blender invocation failed: {exc}")
    if proc.returncode or not result_path.is_file():
        _error("model_render_failed", f"Blender failed: {(proc.stderr or proc.stdout)[-1600:]}")
    result = json.loads(result_path.read_text(encoding="utf-8"))
    if not result.get("ok"):
        _error("model_render_failed", str(result.get("error", "Builder failed")))
    files = {role: generation / _name(name, "builder artifact") for role, name in result["files"].items()}
    return files, result.get("model") or {}


def _render_model(task, blender, generation):
    files, model = _invoke_builder(task, blender, generation)
    if "glb" not in files or not files["glb"].is_file():
        _error("model_render_failed", "Builder returned no GLB")
    triangles = glb_triangles(files["glb"])
    if triangles != model.get("triangles"):
        _error("model_render_failed",
               f"Exported triangle count {triangles} differs from evaluated mesh {model.get('triangles')}")
    model["glb_triangles"] = triangles
    model["glb_inspection"] = inspect_glb(files["glb"])
    model["verification"]["glb_container"] = True

    # Keep a valid GLB when only previews failed: re-open the .blend and render
    # the missing views instead of discarding the whole model job.
    size = [task["width"], task["height"]]
    expected_previews = [f"preview_{view}" for view in task["views"]]
    bad = [role for role in expected_previews
           if role not in files or not _preview_ok(files.get(role), size)]
    if bad and files.get("blend") and files["blend"].is_file():
        views = [role[len("preview_"):] for role in bad]
        retry_dir = generation / "preview-retry"
        retry_dir.mkdir(exist_ok=True)
        # Copy blend into the retry dir so Blender relative paths stay local.
        retry_blend = retry_dir / files["blend"].name
        shutil.copyfile(files["blend"], retry_blend)
        retry_task = {
            "preview_only": True,
            "blend": str(retry_blend.resolve()),
            "views": views,
            "width": task["width"],
            "height": task["height"],
            "samples": task["samples"],
            "model": model,
        }
        try:
            retry_files, _ = _invoke_builder(
                retry_task, blender, retry_dir, result_name="preview-result.json")
            for role, path in retry_files.items():
                if role.startswith("preview_"):
                    # Write recovered previews next to the kept GLB.
                    target = generation / path.name
                    if path.resolve() != target.resolve():
                        shutil.copyfile(path, target)
                    files[role] = target
        except ArtError:
            # Fall through to the structured preview_incomplete error below.
            pass
        bad = [role for role in expected_previews
               if role not in files or not _preview_ok(files.get(role), size)]
    if bad:
        _error("preview_incomplete",
               f"GLB produced but required previews unfinished: {', '.join(bad)}")
    return files, model


def _prepare(asset: dict, style: dict, *, verify_launch: bool = False) -> dict:
    """Validate one contracted asset and build its cache fingerprint payload.

    Split out of `render_code` so a reuse decision is computed from exactly the
    same inputs as the render that would replace it, without rasterizing.

    `verify_launch=False` keeps fingerprinting cheap and non-fatal: deciding to
    reuse an existing GLB must not require a working Blender. The fingerprint
    records the binary digest only, never a launched version string, so both
    modes agree.
    """
    if not isinstance(asset, dict):
        _error("code_invalid", "asset must be an object")
    key = _name(asset.get("key"), "asset.key")
    kind = asset.get("type")
    if not isinstance(kind, str) or kind not in {"sprite", "ui", "background", "model"}:
        _error("code_invalid", "asset.type must be sprite/ui/background/model")
    size = _vector(asset.get("size", [256, 256]), 2, 8, 2048, "asset.size")
    size = [_number(v, 8, 2048, "asset.size", integer=True) for v in size]
    state = asset.get("state", "normal")
    if not isinstance(state, str) or state not in {"normal", "pressed", "disabled", "hover"}:
        _error("code_invalid", "state must be normal/pressed/disabled/hover")
    pivot = _vector(asset.get("pivot", [0.5, 0.5]), 2, 0, 1, "asset.pivot")
    code = asset.get("code")
    if not isinstance(code, dict):
        _error("code_invalid", "asset.code must be an object")
    resolved_style = _style(style)
    payload = {"version": BACKEND_VERSION, "sources": _source_digest()}
    output_kind = "model" if kind == "model" else "image"
    svg = font = node = task = blender = None
    if output_kind == "image":
        supplied_svg = code.get("svg")
        template = code.get("template")
        params = code.get("params") or {}
        if not isinstance(params, dict):
            _error("code_invalid", "code.params must be an object")
        if supplied_svg is not None:
            if not isinstance(supplied_svg, str) or not supplied_svg.strip():
                _error("svg_invalid", "code.svg must be a nonempty SVG document or fragment")
            if re.match(r"\s*(?:<\?xml[^>]*>\s*)?<svg[\s>]", supplied_svg):
                root = _safe_svg(supplied_svg)
                root.set("width", str(size[0]))
                root.set("height", str(size[1]))
                root.attrib.setdefault("viewBox", f"0 0 {size[0]} {size[1]}")
                ET.register_namespace("", "http://www.w3.org/2000/svg")
                svg = ET.tostring(root, encoding="unicode")
            else:
                check_svg_fragment(supplied_svg)
                item = Variant(key, key, None, "", tuple(size), {}, "normal", "default", tuple(pivot), 0, 1, supplied_svg, None)
                svg = build_svg(item)
        else:
            if not isinstance(template, str):
                _error("template_unknown", "code.template must name a trusted template")
            validate_template_params(template, params, key)
            # Preserve native template behavior while adding a consistent
            # state transform for templates which do not implement it.
            item = Variant(key, key, None, template, tuple(size), params, state, "default", tuple(pivot), 0, 1, None, None,
                           resolved_style["palette"], resolved_style["tokens"])
            svg = build_svg(item)
        root = _safe_svg(svg)
        font, font_hash = _font_context(root)
        if state != "normal":
            wrapper = ET.Element("{http://www.w3.org/2000/svg}g")
            if state == "disabled":
                wrapper.set("opacity", "0.48")
            elif state == "pressed":
                wrapper.set("transform", f"translate(0 {size[1] * 0.025:g}) scale(0.98)")
            elif state == "hover":
                wrapper.set("opacity", "0.92")
            for child in list(root):
                if child.tag.split("}")[-1] != "defs":
                    root.remove(child)
                    wrapper.append(child)
            root.append(wrapper)
        # Avoid ElementTree default_namespace errors on unqualified attrs.
        ET.register_namespace("", "http://www.w3.org/2000/svg")
        svg = ET.tostring(root, encoding="unicode")
        _safe_svg(svg)
        node, renderer = _renderer_context()
        payload.update(kind="image", svg=svg, font_sha256=font_hash, renderer=renderer)
    else:
        if state != "normal":
            _error("model_invalid", "Model states require explicit geometry; only normal is currently supported")
        task = _model_task(code.get("model"), size, resolved_style)
        # Verify the binary actually launches when we are about to render: an
        # executable that cannot load its libraries would otherwise be selected
        # and fail deep inside Blender. Fingerprinting only needs its identity.
        blender = find_blender(verify_launch=verify_launch)
        if verify_launch and not blender:
            from ..backends.blender_probe import diagnose
            why = diagnose().get("hint") or "No Blender binary found"
            _error("blender_missing",
                   f"Cannot build {asset.get('key')!r} as 3D: {why}. "
                   f"Set ASSET_BLENDER_PATH or install blender on PATH; "
                   f"do not substitute a 2D view render for a model.")
        if verify_launch:
            runtime = blender_version(blender)
            if not runtime.get("available"):
                _error("blender_missing",
                       f"Blender at {blender} failed to start: {runtime.get('reason', runtime)}")
        payload.update(kind="model", task=task, builder=_hash(BUILDER),
                       helper=_hash(BUILDER.with_name("stage2_3d.py")),
                       blender={"sha256": _hash(blender) if blender else None},
                       renderer="Cycles CPU", font="none; model recipes contain no text")
    fingerprint = hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()
    return {"key": key, "kind": output_kind, "size": size, "state": state, "pivot": pivot,
            "fingerprint": fingerprint, "svg": svg, "font": font, "node": node,
            "task": task, "blender": blender}


def render_fingerprint(asset: dict, style: dict) -> str:
    """Fingerprint one asset's render inputs without rasterizing it.

    Covers template/SVG params, resolved style, size, state, pivot, renderer and
    source digests — the same payload the cache uses. Reuse can therefore be
    decided per asset: an unchanged asset is kept even when an unrelated part of
    the plan changed.
    """
    return _prepare(asset, style)["fingerprint"]


def render_code(asset: dict, style: dict, work_dir: Path, cache_dir: Path) -> dict:
    """Render a single contracted asset and return named Path artifacts.

    Model geometry/parts use metres and Blender Z-up; exported GLB, bounds,
    and box-collider metadata use glTF Y-up. The origin is ground/base centre.
    normal/pressed/disabled affect all templates, including templates which
    previously ignored the state. Caller key/pivot never enter visual cache
    identity; all filenames and current-request metadata are remapped on hits.
    """
    prepared = _prepare(asset, style, verify_launch=True)
    key, output_kind, size = prepared["key"], prepared["kind"], prepared["size"]
    state, pivot, fingerprint = prepared["state"], prepared["pivot"], prepared["fingerprint"]
    svg, font, node = prepared["svg"], prepared["font"], prepared["node"]
    task, blender = prepared["task"], prepared["blender"]
    cache_root = Path(cache_dir).resolve()
    cache = cache_root / "code_backend" / fingerprint
    if not cache.resolve().is_relative_to(cache_root):
        _error("code_path_invalid", "Cache path traverses a symlink outside cache_dir")
    cache.mkdir(parents=True, exist_ok=True)
    files, model, corrupt = _cached(cache, fingerprint, output_kind, size)
    hit = files is not None
    if not hit:
        generation = cache / f"generation-{uuid.uuid4().hex}"
        generation.mkdir()
        files, model = (_render_image(svg, font, node, generation) if output_kind == "image"
                        else _render_model(task, blender, generation))
        _validate_files(files, output_kind, size)
        manifest = {"fingerprint": fingerprint, "kind": output_kind, "model": model,
                    "artifacts": {role: {"file": path.name, "bytes": path.stat().st_size, "sha256": _hash(path)}
                                  for role, path in files.items()}}
        manifest_path = generation / "manifest.json"
        manifest_path.write_text(canonical_json(manifest), encoding="utf-8")
        # Completion marker is written last; interrupted generations are ignored.
        manifest_path.with_name("manifest.sha256").write_text(_hash(manifest_path), encoding="utf-8")
    work_root = Path(work_dir).resolve()
    destination = work_root / "code" / key / uuid.uuid4().hex
    if not destination.resolve().is_relative_to(work_root):
        _error("code_path_invalid", "Artifact path traverses a symlink outside work_dir")
    destination.mkdir(parents=True, exist_ok=False)
    exported = {}
    for role, path in files.items():
        suffix = f"__{role[8:]}" if role.startswith("preview_") else ""
        target = destination / f"{key}{suffix}{path.suffix}"
        shutil.copyfile(path, target)
        exported[role] = target
    _validate_files(exported, output_kind, size)
    return {"kind": output_kind, "files": exported, "model": dict(model or {}),
            "key": key, "state": state, "pivot": pivot, "size": size, "source": "code_render",
            "cache": {"hit": hit, "fingerprint": fingerprint, "corrupt_generations": corrupt, "dir": str(cache)},
            "warnings": []}
