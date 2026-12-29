import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


@pytest.fixture(autouse=True)
def _fresh_process_caches():
    """Clear code_backend's process-level caches so tests stay independent.

    `_renderer_context`, `_source_digest` and `_font_for_text` are memoized for
    speed; without clearing, one test's monkeypatch leaks into the next.
    """
    try:
        from lib.asset_runtime import code_backend
    except ImportError:
        yield
        return
    for name in ("_renderer_context", "_source_digest", "_font_for_text"):
        fn = getattr(code_backend, name, None)
        if hasattr(fn, "cache_clear"):
            fn.cache_clear()
    yield
    for name in ("_renderer_context", "_source_digest", "_font_for_text"):
        fn = getattr(code_backend, name, None)
        if hasattr(fn, "cache_clear"):
            fn.cache_clear()
