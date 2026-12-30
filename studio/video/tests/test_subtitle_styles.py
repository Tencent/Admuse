"""Studio 画布的字幕选项与引擎公开预设保持一致。"""
import re
from pathlib import Path


def test_canvas_subtitle_options_match_engine(monkeypatch):
    studio = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(studio.parents[1] / 'admuse-video')
    from videokit import substyles

    canvas = studio / 'frontend/src/components/canvas'
    source = (canvas / 'utils.ts').read_text(encoding='utf-8')
    options = source.split('export const SUBTITLE_STYLE_OPTIONS:', 1)[1].split('];', 1)[0]
    pairs = re.findall(r'value:\s*"([^"]+)",\s*label:\s*"([^"]+)"', options)
    assert pairs == [(style['id'], style['label']) for style in substyles.user_presets()]
