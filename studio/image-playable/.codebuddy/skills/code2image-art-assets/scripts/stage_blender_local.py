#!/usr/bin/env python3
"""Stage a Blender install onto fast local storage.

3D generation launches Blender once per model. On a shared network disk that
launch dominates: measured on one host, a 128px GLB export took 78s from the
shared disk and 0.12s from local disk. A single asset can therefore exceed one
tool call's time budget purely from I/O.

This copies an existing Blender install to local storage and records its path in
the skill's writable cache directory (not the skill package, which may be
read-only). `blender_probe.find_blender()` prefers that path.

    python3 scripts/stage_blender_local.py --source <blender-binary-or-dir> --dest <local-path>

No Blender version, directory name or destination is assumed: the source comes
from the same resolver the renderer uses (or an explicit `--source`), and the
destination is required because only the host knows which disk is fast and
writable.
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

from lib.backends.blender_probe import (  # noqa: E402
    _launches, _marker_path, blender_version, find_blender,
)


def _resolve_source(explicit: str | None) -> Path | None:
    """Find the install to copy, without assuming a version or directory name."""
    if explicit:
        candidate = Path(explicit).expanduser().resolve()
        if candidate.is_file():
            return candidate
        binary = candidate / "blender"
        return binary if binary.is_file() else None
    found = find_blender()
    return Path(found) if found else None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="stage_blender_local.py")
    parser.add_argument("--source", help="Blender binary or install directory to copy")
    parser.add_argument("--dest", required=True,
                        help="Local directory to hold the Blender copy (host-provided)")
    args = parser.parse_args(argv)

    source = _resolve_source(args.source)
    if source is None:
        print("No Blender found. Pass --source <binary-or-dir>, set ASSET_BLENDER_PATH, "
              "or put blender on PATH.", file=sys.stderr)
        return 2

    ok, why = _launches(str(source))
    if not ok:
        print(f"Source Blender cannot start: {why}", file=sys.stderr)
        return 2

    dest = Path(args.dest).expanduser().resolve()
    target = dest / "blender"
    # Reuse only when the copy is the same install and still launches; a stale
    # directory holding a different version must not be reported as staged.
    if target.is_file():
        same_install = target.stat().st_size == source.stat().st_size
        runs, why = _launches(str(target))
        if same_install and runs:
            print(f"reusing existing local copy {dest}", flush=True)
        else:
            print(f"{dest} holds a different or non-working copy; remove it and re-run "
                  f"(--dest <new-path> to keep both)", file=sys.stderr)
            return 2
    else:
        if dest.exists() and any(dest.iterdir()):
            print(f"{dest} exists and is not empty; refusing to overwrite", file=sys.stderr)
            return 2
        install_root = source.parent if source.name == "blender" else source
        dest.parent.mkdir(parents=True, exist_ok=True)
        print(f"staging {install_root} -> {dest} (one time, may be ~1 GB)", flush=True)
        shutil.copytree(install_root, dest, dirs_exist_ok=True)

    if not os.access(target, os.X_OK):
        target.chmod(0o755)

    ok, why = _launches(str(target))
    if not ok:
        print(f"staged copy cannot start: {why}", file=sys.stderr)
        return 2

    marker = _marker_path()
    if marker is None:
        print("No writable cache directory. Set ASSET_CACHE_DIR (or ASSET_BLENDER_LOCAL_PATH) "
              "so the staged path can be recorded; the copy is usable but will not be "
              "discovered automatically.", file=sys.stderr)
        return 2
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(str(target), encoding="utf-8")
    version = blender_version(str(target))
    print(f"ok local_blender={target}")
    print(f"   marker={marker}")
    print(f"   version={version.get('version', 'unknown')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
