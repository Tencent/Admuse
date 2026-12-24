"""字幕事件在成片和局部预览中使用各自的帧坐标。"""
from types import SimpleNamespace

import pytest

from videokit import packaging
from videokit.model import SubtitlePolicy
from videokit.pipeline import compile, preview
from videokit.timeline.subtitle import SubLine, fit_font_size, preset_of


def test_hook_uses_the_spoken_frame_in_full_and_windowed_renders():
    line = SubLine('只需三秒', 30, 60, 'S1', hl=[[2, 4]], chars=[30, 34, 38, 42])
    preset = preset_of(SubtitlePolicy(style='douyin_hook'))
    data = compile._subtitle_line_data(line, preset)
    assert data['chars'][data['hl'][0][0]] == 38
    assert 'words' not in data
    event = SimpleNamespace(kind='subtitle', data={'lines': [data]})
    window = preview.window_events(SimpleNamespace(events=[event]), 35, 50,
                                   fx_filter=None, subs=True)
    local = window[0]['data']['lines'][0]
    assert local['start'] == -5
    assert local['chars'][2] == 3
    assert data['chars'][2] == 38


def test_only_send_timing_when_the_style_uses_it():
    line = SubLine('一起喝茶', 0, 24, 'S1', chars=[0, 4, 8, 12], words=[[0, 2], [2, 4]])
    hook = preset_of(SubtitlePolicy(style='douyin_hook'))
    assert 'chars' not in compile._subtitle_line_data(line, hook)
    karaoke = compile._subtitle_line_data(line, preset_of(SubtitlePolicy(style='karaoke_glow')))
    assert (karaoke['chars'], karaoke['words']) == (line.chars, line.words)
    line.hl = [[2, 4]]
    assert 'chars' not in compile._subtitle_line_data(line, preset_of(SubtitlePolicy()))
    line.chars = []
    assert 'chars' not in compile._subtitle_line_data(line, hook)


@pytest.mark.parametrize('style,pad', [('xiaohongshu_note', 0.46), ('wechat_moments', 0.4),
                                       ('douyin_hook', 0.0)])
def test_landscape_caption_includes_both_sides_of_the_panel(style, pad):
    render = SimpleNamespace(width=1920, height=1080)
    policy = SubtitlePolicy(style=style, max_chars=18, font_size=36, bottom=40).resolved(render)
    width = render.width - 2 * policy.side_margin
    assert width == packaging.LANDSCAPE_SUBTITLE_WIDTH
    text = '今天分享一个简单又实用的夏日泡茶方法'
    for spans in ([], [(2, 4)]):
        size = fit_font_size(text, policy, width, hl=spans)
        extra = 2 * (preset_of(policy)['pop'] - 1) if spans else 0
        assert (len(text) + 2 * pad + extra) * size <= width
    assert fit_font_size('一起喝茶', policy, width) == 36


def test_band_fitting_preserves_custom_margins_and_existing_presets():
    landscape = SimpleNamespace(width=1920, height=1080)
    assert SubtitlePolicy(style='douyin_hook', side_margin=660).resolved(landscape).side_margin == 660
    assert SubtitlePolicy(style='feed').resolved(landscape).side_margin == packaging.SIDE_MARGIN
    portrait = SimpleNamespace(width=1080, height=1920)
    assert SubtitlePolicy(style='wechat_moments').resolved(portrait).side_margin == 69
