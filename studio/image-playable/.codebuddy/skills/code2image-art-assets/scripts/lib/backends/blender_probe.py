"""Blender discovery and environment probing for the optional 3D backend.

Stage 0 discovery is read-only apart from launching the pinned Blender binary
to query its version. It never installs dependencies or accesses the network.
The actual CPU render/export/re-import evidence is loaded from the recorded
smoke-test report.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

from ..common import SKILL_ROOT


def _on_network_filesystem(path: str) -> bool | None:
    """Report whether the chosen Blender lives on a network mount.

    Returns True/False when the device name is conclusive, and None when it is
    not. `df -P` does not print the filesystem *type*, and a shared disk can be
    mounted as an ordinary block device, so the previous "last column" heuristic
    compared mount points against type names and called everything remote. Rather
    than guess, this only classifies the cases it can prove and lets callers treat
    None as unknown.
    """
    try:
        df = subprocess.run(["df", "-P", str(Path(path).resolve().parent)],
                            capture_output=True, text=True, timeout=20)
        lines = (df.stdout or "").strip().splitlines()
        if len(lines) < 2:
            return None
        fields = lines[-1].split()
        if len(fields) < 6:
            return None
        device = fields[0]
        # Explicitly remote forms: host:/export, nfs, ceph, fuse.sshfs, ...
        if ":" in device or device.startswith(("fuse", "ceph", "nfs", "//")):
            return True
        if device.startswith("/dev/") or device in {"overlay", "none", "tmpfs", "shm", "ramfs", "rootfs"}:
            # Local block device or pseudo-filesystem. A network mount can also
            # appear as /dev/*, so this is "no evidence of network", not proof.
            return False
        return None
    except (OSError, subprocess.SubprocessError, IndexError):
        return None


def writable_cache_dir() -> Path | None:
    """Where this skill may write non-deliverable state, if anywhere.

    The skill package may be mounted read-only and the host alone knows which
    directory is writable, so this does not guess one. It uses only:

    1. `ASSET_CACHE_DIR`, when the host provides it;
    2. otherwise the host's own cache roots (`XDG_CACHE_HOME`, `TMPDIR`), which
       are environment-provided rather than invented here.

    Returns None when nothing is writable. Callers must then skip caching instead
    of falling back to a path this skill made up.
    """
    candidates: list[Path] = []
    explicit = os.environ.get("ASSET_CACHE_DIR", "").strip()
    if explicit:
        candidates.append(Path(explicit))
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    if xdg:
        candidates.append(Path(xdg) / "code2image-art-assets")
    tmp = os.environ.get("TMPDIR", "").strip()
    if tmp:
        candidates.append(Path(tmp) / "code2image-art-assets-cache")
    for path in candidates:
        try:
            path.mkdir(parents=True, exist_ok=True)
            probe = path / ".write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return path
        except OSError:
            continue
    return None


def _marker_path() -> Path | None:
    """Staged-copy marker, kept out of the (possibly read-only) skill dir."""
    explicit = os.environ.get("ASSET_BLENDER_LOCAL_PATH", "").strip()
    if explicit:
        return Path(explicit)
    cache = writable_cache_dir()
    return (cache / "blender_local_path") if cache else None


def _local_stage() -> str | None:
    """Return a fast local Blender copy if one was staged.

    Blender on a shared network disk is far slower per launch, which alone can
    exceed one tool call's time budget for a single 3D asset. Staging a copy
    locally is the supported mitigation; see references/runtime-setup.md.
    """
    marker = _marker_path()
    if marker is not None and marker.is_file():
        candidate = marker.read_text(encoding="utf-8").strip()
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def _launches(executable: str, timeout: int = 25) -> tuple[bool, str]:
    """Check the binary actually starts, not merely that it is executable.

    A file can have the execute bit and still fail on a missing shared library.
    Returning such a path made `doctor` report a usable 3D chain while every real
    render died with a loader error, which is the worst possible answer.
    """
    try:
        proc = subprocess.run([executable, "--background", "--factory-startup", "--version"],
                              capture_output=True, text=True, timeout=timeout,
                              env=_environment(executable))
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)[:300]
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or '').strip().splitlines()
        return False, (detail[0] if detail else f'exit {proc.returncode}')[:300]
    return True, ''


def find_blender(verify_launch: bool = False) -> str | None:
    """Locate a usable Blender binary from host-provided sources only.

    The host knows where Blender lives; this skill does not guess. Sources, in
    priority order:

    1. a staged local copy (`ASSET_BLENDER_LOCAL_PATH` or the staged marker);
    2. `ASSET_BLENDER_PATH`;
    3. the `.blender_path` file maintained by the deployment;
    4. `blender` on `PATH`.

    There is deliberately no scan of `/tmp`, `/opt` or any guessed directory:
    inventing locations only produced false negatives on hosts that install
    elsewhere.

    `verify_launch` runs each candidate until one actually starts. Without it the
    first executable file wins, even when it cannot load its libraries.
    """
    candidates: list[str] = []
    staged = _local_stage()
    if staged:
        candidates.append(staged)
    env_path = os.environ.get("ASSET_BLENDER_PATH", "").strip()
    if env_path:
        candidates.append(env_path)
    configured = Path(SKILL_ROOT / ".blender_path")
    if configured.is_file():
        candidates.append(configured.read_text(encoding="utf-8").strip())
    found = shutil.which("blender")
    if found:
        candidates.append(found)
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate)
        try:
            if not (path.is_file() and path.stat().st_mode & 0o111):
                continue
        except OSError:
            continue
        if not verify_launch:
            return str(path)
        ok, _ = _launches(str(path))
        if ok:
            return str(path)
    return None


def diagnose() -> dict:
    """Explain *why* Blender is or is not usable, not just whether it is."""
    checks: dict[str, object] = {}
    env_path = os.environ.get("ASSET_BLENDER_PATH", "").strip()
    checks["env_override"] = env_path or None
    configured = Path(SKILL_ROOT / ".blender_path")
    pinned = configured.read_text(encoding="utf-8").strip() if configured.is_file() else None
    checks["blender_path_file"] = pinned
    checks["pinned_exists"] = bool(pinned and Path(pinned).is_file())
    checks["pinned_executable"] = bool(pinned and Path(pinned).is_file()
                                       and Path(pinned).stat().st_mode & 0o111)
    checks["on_path"] = shutil.which("blender")
    # Launch-verified discovery: an executable file that cannot load its shared
    # libraries is not usable, and saying otherwise sends the caller into a 3D
    # run that is guaranteed to fail.
    found = find_blender(verify_launch=True)
    checks["resolved"] = found
    checks["local_stage"] = _local_stage()
    checks["on_network_filesystem"] = _on_network_filesystem(found) if found else None
    failures = []
    if not found:
        for candidate in _candidate_paths():
            ok, why = _launches(candidate)
            if not ok:
                failures.append({"path": candidate, "reason": why})
    checks["launch_failures"] = failures
    if found:
        checks["version"] = blender_version(found)
    lib = _library_path_file()
    checks["library_path_file"] = str(lib) if lib and lib.is_file() else None
    hint = None
    if not found:
        if pinned and not checks["pinned_exists"]:
            hint = (f".blender_path points to {pinned}, which is not visible from this "
                    f"runtime. Set ASSET_BLENDER_PATH to a path inside the sandbox, "
                    f"or install blender on PATH.")
        elif failures:
            first = failures[0]
            hint = (f"Blender at {first['path']} cannot start: {first['reason']}. "
                    f"Set ASSET_BLENDER_PATH to a working binary, or stage one with "
                    f"`python3 scripts/stage_blender_local.py`.")
        elif not pinned:
            hint = "No .blender_path and no blender on PATH; set ASSET_BLENDER_PATH."
        else:
            hint = "Blender binary exists but is not executable."
    elif checks["on_network_filesystem"]:
        hint = ("Blender runs from a network filesystem; each 3D asset costs minutes "
                "instead of seconds. Stage it once with `python3 scripts/stage_blender_local.py`.")
    return {"available": bool(found), "resolved": found, "checks": checks, "hint": hint}


def _candidate_paths() -> list[str]:
    """Every path discovery would consider, for diagnostics only."""
    candidates: list[str] = []
    staged = _local_stage()
    if staged:
        candidates.append(staged)
    env_path = os.environ.get("ASSET_BLENDER_PATH", "").strip()
    if env_path:
        candidates.append(env_path)
    configured = Path(SKILL_ROOT / ".blender_path")
    if configured.is_file():
        candidates.append(configured.read_text(encoding="utf-8").strip())
    found = shutil.which("blender")
    if found:
        candidates.append(found)
    seen, result = set(), []
    for candidate in candidates:
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        try:
            path = Path(candidate)
            if path.is_file() and path.stat().st_mode & 0o111:
                result.append(str(path))
        except OSError:
            continue
    return result


def _environment(executable: str | None = None) -> dict:
    """Build the launch environment for the Blender we are actually running.

    LD_LIBRARY_PATH on a network filesystem is the single biggest 3D cost point:
    the dynamic loader stats and maps every library entry, and measured startup
    drops from ~57s to ~3s once the path points at local storage. So resolve the
    library directory next to the chosen binary first and only fall back to the
    recorded shared-disk path when nothing local exists.
    """
    env = dict(os.environ)
    executable = executable or find_blender()
    local_lib = None
    if executable:
        candidate = Path(executable).resolve().parent / "lib"
        if candidate.is_dir():
            local_lib = candidate
    root_file = _library_path_file()
    recorded = os.environ.get("ASSET_BLENDER_LIBRARY_PATH", "").strip()
    if not recorded and root_file is not None and root_file.is_file():
        recorded = root_file.read_text(encoding="utf-8").strip()
    if local_lib is not None:
        # Keep the Mesa fallback for GL libs the bundled binary still needs, but
        # put the local directory first so the loader stops scanning the network.
        parts = [str(local_lib)]
        for entry in recorded.split(":"):
            entry = entry.strip()
            if not entry:
                continue
            # Drop sibling lib dirs of the same install; they are already found
            # through the local copy and only add network stats.
            if Path(entry).resolve().parent == local_lib.parent:
                continue
            parts.append(entry)
        env["LD_LIBRARY_PATH"] = ":".join(parts)
    elif recorded:
        env["LD_LIBRARY_PATH"] = recorded
    return env


def _library_path_file() -> Path | None:
    """Where the deployment records extra library dirs, if it does.

    Kept in the writable cache rather than the skill package: the package may be
    mounted read-only, and a per-host library path is host state, not skill state.
    """
    cache = writable_cache_dir()
    return (cache / "blender_library_path") if cache else None


def _version_cache_path(executable: str) -> Path | None:
    """Version-cache file, or None when the host provides no writable cache."""
    cache = writable_cache_dir()
    if cache is None:
        return None
    digest = hashlib.sha256(executable.encode("utf-8")).hexdigest()[:16]
    return cache / ("blender_version-" + digest + ".json")


@lru_cache(maxsize=4)
def blender_version(path: str | None = None, timeout: int = 120) -> dict:
    """Read the Blender version, reusing a recorded result when the bytes match.

    Launching Blender just to read `--version` costs ~90s on a network filesystem,
    which is pure overhead before any asset exists. The cached record is keyed by
    the binary's size and mtime, so a replaced binary is re-probed and a cached
    result is never presented as a fresh launch.
    """
    executable = path or find_blender()
    if not executable:
        return {"available": False, "reason": "blender_missing"}
    try:
        stat = Path(executable).stat()
    except OSError as exc:
        return {"available": False, "path": executable, "reason": str(exc)}
    cache_path = _version_cache_path(executable)
    stamp = {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns}
    if cache_path is not None:
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if cached.get("stamp") == stamp and cached.get("result", {}).get("available"):
                return {**cached["result"], "cached": True}
        except (OSError, ValueError):
            pass
    try:
        cmd = [executable, "--background", "--factory-startup", "--version"]
        out = subprocess.run(
            cmd, cwd=str(SKILL_ROOT), capture_output=True, text=True,
            timeout=timeout, env=_environment(executable),
        )
    except Exception as exc:
        return {"available": False, "path": executable, "reason": str(exc)}
    lines = (out.stdout or out.stderr).strip().splitlines()
    result = {
        "available": out.returncode == 0,
        "path": executable,
        "version": lines[0] if lines else "",
        "returncode": out.returncode,
    }
    if result["available"] and result["version"] and cache_path is not None:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps({"stamp": stamp, "result": result}), encoding="utf-8")
        except OSError:
            pass
    return result


def runtime_probe() -> dict:
    """Report what the currently resolved Blender can do.

    Only facts this process can observe are reported; a missing smoke fixture is
    not evidence of capability, so the unused flags are omitted rather than
    defaulted to false.
    """
    executable = find_blender()
    version = blender_version(executable)
    return {"blender": version,
            "resolved": executable,
            "gpu_confirmed": False,
            "notes": ["GPU rendering stays disabled until a driver is confirmed.",
                      "Run `art.py qa` for real browser-side rendering evidence."]}
