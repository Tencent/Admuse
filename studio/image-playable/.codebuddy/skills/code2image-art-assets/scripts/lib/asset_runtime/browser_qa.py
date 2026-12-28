"""Browser runtime proof: load every delivered asset in a real browser.

`verify` only accepts an asset as runtime-loaded when it sees a proof entry whose
hash matches and which records both a successful load and a successful render.
The skill required that proof but shipped no runner, so every run hand-rolled its
own Playwright script and results were not comparable.

Two honesty rules drive this module:

1. `loaded` and `rendered` are separate facts. A GLB whose scene graph parses has
   not been drawn; claiming otherwise would let a broken material/camera pass the
   release gate on a preview image.
2. The driver that gets detected is the driver that gets used. A Chromium on PATH
   is driven with its real executable path, not assumed to have a Python package
   behind it.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from ..common import ArtError, digest_file, write_json

PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>asset qa</title>
<style>body{margin:0;background:#111}canvas{display:block}</style></head>
<body>
<canvas id="canvas2d" width="512" height="512"></canvas>
<canvas id="webgl" width="512" height="512"></canvas>
<script type="module">
// A module script must import what it calls. Calling loadAssets without this
// import fails before any asset is touched.
import { loadAssets } from './assets.js';

const out = { assets: {}, errors: [], webgl: false, page_errors: [] };
out.errors = out.page_errors;
window.addEventListener('error', e => out.page_errors.push(String(e.message)));
window.addEventListener('unhandledrejection', e => out.page_errors.push(String(e.reason)));

// Two separate contexts: a canvas that owns a WebGL context must not also be
// asked for a 2D context, because the first successful getContext wins and the
// other call returns null.
const canvas2d = document.getElementById('canvas2d');
const glCanvas = document.getElementById('webgl');

function sizeCanvas(canvas, width, height) {
  const w = Math.max(1, Math.round(width || 512));
  const h = Math.max(1, Math.round(height || 512));
  canvas.width = w;
  canvas.height = h;
  return { w, h };
}

async function drawModel(api, asset) {
  // A real draw: load via the public API, render one frame, then read the
  // framebuffer back through the renderer's own context.
  const three = await import('./vendor/three.module.js');
  const { w, h } = sizeCanvas(glCanvas, 512, 512);
  const renderer = new three.WebGLRenderer({ canvas: glCanvas, antialias: true, preserveDrawingBuffer: true });
  const gl = renderer.getContext();
  if (!gl) { throw new Error('no_webgl_context'); }
  renderer.setSize(w, h, false);
  renderer.setClearColor(0x000000, 1);
  const scene = new three.Scene();
  const camera = new three.PerspectiveCamera(45, w / h, 0.01, 1000);
  // api.model() is the downstream API under test; loading the GLB again here
  // would prove the loader works, not that the delivered API works.
  const gltf = await api.model(asset.key);
  scene.add(gltf.scene);
  const box = new three.Box3().setFromObject(gltf.scene);
  const size = box.getSize(new three.Vector3());
  const center = box.getCenter(new three.Vector3());
  const radius = Math.max(size.x, size.y, size.z) || 1;
  camera.position.set(center.x + radius * 2.2, center.y + radius * 1.6, center.z + radius * 2.2);
  camera.lookAt(center);
  scene.add(new three.HemisphereLight(0xffffff, 0x333333, 2.0));
  renderer.render(scene, camera);
  const pixels = new Uint8Array(w * h * 4);
  gl.readPixels(0, 0, w, h, gl.RGBA, gl.UNSIGNED_BYTE, pixels);
  let lit = 0;
  for (let i = 0; i < pixels.length; i += 4) {
    if (pixels[i] > 8 || pixels[i + 1] > 8 || pixels[i + 2] > 8) { lit++; }
  }
  // Explicit teardown: dispose the renderer and release every geometry/material
  // so a bundle with many models does not exhaust the GPU context.
  renderer.dispose();
  gltf.scene.traverse(node => {
    if (node.geometry) node.geometry.dispose();
    if (node.material) {
      const materials = Array.isArray(node.material) ? node.material : [node.material];
      materials.forEach(material => {
        Object.values(material).forEach(value => { if (value && value.isTexture) value.dispose(); });
        material.dispose();
      });
    }
  });
  return { pixels: lit, width: w, height: h };
}

async function drawImage(api, asset, state) {
  const logical = asset.logical_size || [512, 512];
  const { w, h } = sizeCanvas(canvas2d, logical[0] + 64, logical[1] + 64);
  const ctx = canvas2d.getContext('2d');
  if (!ctx) { throw new Error('no_canvas2d_context'); }
  ctx.clearRect(0, 0, w, h);
  const img = await api.image(asset.id || asset.key, state);
  if (!img || !img.width) { throw new Error('image_not_loaded'); }
  await api.draw(ctx, asset.id || asset.key, w / 2, h / 2, state, 1);
  const data = ctx.getImageData(0, 0, w, h).data;
  let painted = 0;
  for (let i = 3; i < data.length; i += 4) { if (data[i] > 0) { painted++; } }
  return { pixels: painted, width: w, height: h };
}

try {
  const api = await loadAssets();
  out.webgl = !!(glCanvas.getContext('webgl2') || glCanvas.getContext('webgl'));

  for (const asset of api.manifest.assets) {
    const entry = { sha256: asset.sha256, id: asset.id || asset.key, state: asset.state || 'normal',
                    loaded: false, rendered: false };
    try {
      if (asset.type === 'model') {
        const gltf = await api.model(asset.id || asset.key);
        entry.loaded = !!gltf && !!gltf.scene;
        if (entry.loaded) {
          try {
            const drawn = await drawModel(api, asset);
            entry.painted_pixels = drawn.pixels;
            entry.rendered = drawn.pixels > 0;
            entry.render_method = 'webgl_browser';
            entry.render_size = [drawn.width, drawn.height];
          } catch (error) {
            entry.render_error = String(error && error.message || error).slice(0, 300);
          }
        }
      } else {
        const drawn = await drawImage(api, asset, entry.state);
        entry.loaded = true;
        entry.painted_pixels = drawn.pixels;
        entry.rendered = drawn.pixels > 0;
        entry.render_method = 'canvas2d';
        entry.render_size = [drawn.width, drawn.height];
      }
    } catch (error) {
      entry.error = String(error && error.message || error).slice(0, 300);
    }
    out.assets[asset.key] = entry;
  }
  out.ok = Object.values(out.assets).every(a => a.loaded && a.rendered);
} catch (error) {
  out.ok = false;
  out.page_errors.push(String(error && error.message || error).slice(0, 300));
}
window.__QA__ = out;
document.title = out.ok ? 'QA_OK' : 'QA_FAIL';
</script></body></html>
"""


def _which(name: str) -> str | None:
    return shutil.which(name)


def python_playwright(budget: float = 25.0) -> dict:
    """Python Playwright plus the browser binary it would actually launch.

    Both facts are checked, because either can be missing independently: the
    package may be absent, installed without a browser download, or unable to
    start at all because a shared library is missing from the host.

    `budget` caps the probe so a hanging driver cannot eat the caller's whole
    qa deadline.
    """
    try:
        import playwright  # noqa: F401
    except ImportError:
        return {"kind": None, "reason": "python playwright is not installed"}
    # The package can be installed while the browser download is missing; probe
    # the real executable so a detected driver is a runnable one.
    probe = (
        "import json\n"
        "from playwright.sync_api import sync_playwright\n"
        "with sync_playwright() as p:\n"
        "    print(json.dumps({'path': p.chromium.executable_path}))\n"
    )
    try:
        proc = subprocess.run([sys.executable, "-c", probe], capture_output=True,
                              text=True, timeout=max(5, int(budget)))
    except subprocess.TimeoutExpired:
        return {"kind": None, "reason": f"playwright driver did not respond within {int(budget)}s"}
    except (OSError, subprocess.SubprocessError) as exc:
        return {"kind": None, "reason": f"playwright driver did not start: {exc}"}
    if proc.returncode != 0:
        # Report the driver's own message: a missing shared library and a missing
        # browser download need different fixes and must not be conflated.
        detail = (proc.stderr or proc.stdout).strip().splitlines()
        message = detail[0] if detail else "playwright driver failed to start"
        return {"kind": None, "reason": message[:300]}
    try:
        path = json.loads(proc.stdout.strip().splitlines()[-1]).get("path")
    except (ValueError, IndexError):
        return {"kind": None, "reason": "playwright did not report a browser path"}
    if not path or not Path(path).is_file():
        return {"kind": None,
                "reason": "python playwright has no downloaded browser (run `playwright install chromium`)"}
    return {"kind": "playwright_python", "python": sys.executable,
            "browser_executable": path}


def available_driver(budget: float | None = None) -> dict:
    """Report the one supported driver, or explain why it is unusable.

    QA runs through Python Playwright only. Supporting several drivers meant the
    detected one and the executed one could differ; one implementation that is
    actually checked is more useful than three that are assumed.
    """
    return python_playwright(25.0 if budget is None else budget)


def _serve(bundle: Path):
    """Serve the bundle over HTTP so ES module imports work like production."""
    import http.server
    import threading

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(bundle), **kwargs)

        def log_message(self, *args):
            pass

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Quiet)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


def _run_with_python_playwright(url: str, driver: dict, timeout: int) -> dict:
    """Drive the page inside one hard budget.

    `timeout` is the remaining total budget in seconds. Every wait inside the
    script and the outer subprocess draw from that same number, so the whole call
    cannot exceed it; a page that hangs is killed by the subprocess timeout.
    """
    budget = max(1, int(timeout))
    script = f"""
import json
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    browser = p.chromium.launch(args=["--no-sandbox"],
                                executable_path={driver['browser_executable']!r})
    try:
        page = browser.new_page()
        page.goto({url!r} + "/__qa__.html", wait_until="load", timeout={budget} * 1000)
        page.wait_for_function("window.__QA__ !== undefined", timeout={budget} * 1000)
        result = page.evaluate("window.__QA__")
    finally:
        browser.close()
print(json.dumps(result))
"""
    proc = subprocess.run([driver.get("python") or sys.executable, "-c", script],
                          capture_output=True, text=True, timeout=budget)
    if proc.returncode != 0:
        raise ArtError("qa_driver_failed", (proc.stderr or proc.stdout)[-1200:])
    return json.loads(proc.stdout.strip().splitlines()[-1])


def run_bundle_qa(bundle: Path, plan: dict, *, proof_path: Path, serve=True, timeout=90) -> dict:
    """Load and draw every asset in a real browser, then write runtime proof.

    Returns `ok: false` with an actionable reason when no usable browser exists;
    it never writes a proof record it did not observe.
    """
    manifest_path = bundle / "manifest.json"
    if not manifest_path.is_file():
        raise ArtError("manifest_missing", "Build the bundle before running qa")
    # Checked before anything runs: a proof written inside the bundle would change
    # the digest it certifies, so the path contract is settled up front.
    proof_path = Path(proof_path).resolve()
    if proof_path.is_relative_to(Path(bundle).resolve()):
        raise ArtError("qa_proof_inside_bundle",
                       f"Proof path {proof_path} is inside the bundle. Write it outside, "
                       f"for example runs/<run>/proof.json, so the evidence does not "
                       f"alter the bundle it is bound to.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    has_models = any(a["type"] == "model" for a in manifest["assets"])
    # One budget covers driver detection, browser launch, page load, per-asset
    # drawing and teardown. Nothing below adds its own extra allowance.
    deadline = time.time() + max(1, timeout)

    driver = available_driver(budget=max(10, min(25, deadline - time.time())))
    if driver.get("kind") is None:
        return {
            "ok": False, "code": "browser_missing", "checked": [], "proof_path": None,
            "detail": driver.get("reason"),
            "message": ("Python Playwright with a downloaded browser is required for qa. Install with "
                        "`pip install playwright && playwright install chromium`, then re-run. "
                        "This is a deployment step, not something a production run should fix."),
            "fallback": ("You can still export an explicitly unapproved package with "
                         "`pack --candidate`; it is marked candidate and is not releasable."),
        }
    if time.time() >= deadline:
        return {"ok": False, "code": "qa_timeout", "checked": [], "proof_path": None,
                "message": f"Driver detection used the whole {timeout}s budget; re-run with a "
                           f"larger --timeout or fix the driver so probing is fast."}
    if has_models:
        # A GLB cannot be drawn without a three.js runtime module in the bundle.
        if not (bundle / "vendor" / "three.module.js").is_file():
            return {
                "ok": False, "code": "three_runtime_missing", "driver": driver,
                "proof_path": None,
                "message": ("This bundle contains GLB assets but no vendor/three.module.js, so a "
                            "browser cannot render them. Re-run `run` to ship the runtime, or "
                            "export `pack --candidate` and report 3D as unverified."),
            }

    (bundle / "__qa__.html").write_text(PAGE, encoding="utf-8")
    server = None
    try:
        if not serve:
            raise ArtError("qa_serve_required",
                           "ES module imports require HTTP; run qa without --no-serve")
        server, base = _serve(bundle)
        # The remaining budget is passed down as-is. Padding it (or letting the
        # subprocess add its own timeout) would make the total exceed the limit
        # that was promised to the caller.
        remaining = int(deadline - time.time())
        if remaining <= 0:
            return {"ok": False, "code": "qa_timeout", "checked": [], "proof_path": None,
                    "message": f"qa exceeded its {timeout}s budget before launching the browser."}
        result = _run_with_python_playwright(base, driver, remaining)
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        (bundle / "__qa__.html").unlink(missing_ok=True)

    assets = result.get("assets") or {}
    # The proof names the bundle digest it was collected against, so editing the
    # loader or any asset invalidates it through the existing binding(). A failure
    # to compute it means the evidence cannot be bound, so qa must not write a
    # proof that could later be used for approval.
    from .delivery import binding as _binding
    try:
        bundle_digest = _binding(bundle, manifest)
    except Exception as exc:
        raise ArtError("qa_binding_failed",
                       f"Cannot bind runtime evidence to the bundle: {exc}. "
                       f"No proof was written; fix the bundle and re-run qa.")
    proof = {"schema_version": "2.0",
             "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
             "bundle_digest": bundle_digest,
             "driver_kind": driver.get("kind"),
             "webgl": bool(result.get("webgl")), "assets": {}}
    checked, failed, unrendered = [], [], []
    for asset in manifest["assets"]:
        observed = assets.get(asset["key"]) or {}
        entry = {"sha256": asset["sha256"],
                 "loaded": observed.get("loaded") is True,
                 # Never infer rendering from loading. A parsed GLB is not a draw.
                 "rendered": observed.get("rendered") is True,
                 "state": asset.get("state", "normal")}
        if observed.get("render_method"):
            entry["render_method"] = observed["render_method"]
        if observed.get("render_size"):
            entry["render_size"] = observed["render_size"]
        if observed.get("painted_pixels") is not None:
            entry["painted_pixels"] = observed["painted_pixels"]
        for field in ("error", "render_error"):
            if observed.get(field):
                entry[field] = str(observed[field])[:300]
        if not entry["loaded"]:
            failed.append(asset["key"])
        elif not entry["rendered"]:
            unrendered.append(asset["key"])
        proof["assets"][asset["key"]] = entry
        checked.append(asset["key"])
    proof_path.parent.mkdir(parents=True, exist_ok=True)
    write_json(proof_path, proof)
    ok = not failed and not unrendered
    return {
        "ok": ok, "stage": "qa", "driver": driver, "webgl": bool(result.get("webgl")),
        "checked": checked, "failed": failed, "loaded_but_not_rendered": unrendered,
        "proof_path": str(proof_path),
        "verify_hint": f"verify --plan ... --bundle ... --proof {proof_path}",
        "note": ("A pass proves loading and drawing only; it is not visual approval. "
                 "GLB rendering requires a WebGL context and is reported separately from loading."),
    }
