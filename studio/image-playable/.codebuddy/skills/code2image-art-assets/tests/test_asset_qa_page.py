"""QA page static checks that a real browser would otherwise be first to catch.

The previous QA regression tests replaced the browser runner entirely, so a page
that called `loadAssets` without importing it still passed. These checks parse
the page source itself, which fails fast and needs no browser.
"""
import re
from pathlib import Path

from lib.asset_runtime.browser_qa import PAGE


def test_page_imports_load_assets_it_calls():
    """A module script must import every binding it calls."""
    calls = set(re.findall(r"\b(loadAssets|GLTFLoader)\s*\(", PAGE))
    assert "loadAssets(" in PAGE, "the page no longer exercises the public API"
    assert re.search(r"import\s*\{[^}]*loadAssets[^}]*\}\s*from\s*'\./assets\.js'", PAGE), \
        "loadAssets is called but not imported; the page fails before any asset runs"
    if "GLTFLoader(" in PAGE:
        assert re.search(r"GLTFLoader[^;]*from\s*'\./vendor/gltf-loader\.js'|"
                         r"import\s*\{[^}]*GLTFLoader[^}]*\}", PAGE), \
            "GLTFLoader is used without an import"


def test_page_uses_separate_canvas_contexts():
    """One canvas cannot serve WebGL and 2D at the same time."""
    assert "getContext('2d')" in PAGE or 'getContext("2d")' in PAGE
    has_webgl_ctx = "getContext('webgl" in PAGE or 'getContext("webgl' in PAGE
    assert has_webgl_ctx
    # The 2D canvas id and the WebGL canvas id must differ, and each call site
    # must reference a distinct variable.
    ids = set(re.findall(r'<canvas id="([^"]+)"', PAGE))
    assert len(ids) >= 2, f"expected distinct canvases for 2D and WebGL, got {ids}"
    two_d = re.search(r"const\s+(\w+)\s*=\s*document\.getElementById\('canvas2d'\)", PAGE)
    gl = re.search(r"const\s+(\w+)\s*=\s*document\.getElementById\('webgl'\)", PAGE)
    assert two_d and gl and two_d.group(1) != gl.group(1)


def test_page_reads_pixels_from_renderer_context():
    """The framebuffer must be read from the renderer's own context."""
    assert "renderer.getContext()" in PAGE
    assert "readPixels" in PAGE


def test_page_uses_public_api_for_models():
    """Loading the GLB again directly would test the loader, not the delivery."""
    assert "api.model(" in PAGE
    assert "new GLTFLoader().loadAsync" not in PAGE


def test_page_reports_page_errors():
    assert "window.addEventListener('error'" in PAGE
    assert "unhandledrejection" in PAGE


def test_page_disposes_gpu_resources():
    assert "renderer.dispose()" in PAGE
    assert "geometry.dispose()" in PAGE
    assert "material.dispose()" in PAGE
