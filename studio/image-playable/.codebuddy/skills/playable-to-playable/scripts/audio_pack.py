#!/usr/bin/env python3
"""Original BGM and cue pack.

The profiles follow the same material / play / spectacle vocabulary as the
playable forge audio bus. Every sample is synthesized here. The pack contains
no third-party recording, downloaded track, or external URL. Playback is not
claimed: the caller still has to embed the files behind the source mute gate.
"""
from __future__ import annotations

import math
import os
import struct
import wave

SR = 22050
PEAK = 0.42

MATERIALS = {
    "liquid": {"wave": "sine", "root": 196, "bpm": 96, "hat": 0.12},
    "cream": {"wave": "triangle", "root": 174, "bpm": 82, "hat": 0.04},
    "powder": {"wave": "triangle", "root": 220, "bpm": 102, "hat": 0.22},
    "crisp": {"wave": "square", "root": 247, "bpm": 120, "hat": 0.42},
    "metal": {"wave": "square", "root": 185, "bpm": 112, "hat": 0.18},
    "glass": {"wave": "sine", "root": 262, "bpm": 100, "hat": 0.08},
    "fabric": {"wave": "triangle", "root": 165, "bpm": 88, "hat": 0.06},
    "electronic": {"wave": "sawtooth", "root": 220, "bpm": 128, "hat": 0.36},
    "soft": {"wave": "sine", "root": 146, "bpm": 78, "hat": 0.03},
}
PLAYS = {
    "pour": 0.92, "scratch": 1.0, "slider": 0.9, "flick": 1.18, "drag": 0.86,
    "catch": 1.22, "tap": 1.08, "claw": 0.8, "match": 1.26, "tray": 1.14,
    "slice": 1.2, "spin": 1.05, "timing": 1.24, "jigsaw": 0.9, "maze": 0.9,
    "stack": 0.94, "merge": 1.1, "memory": 0.96, "quiz": 1.0, "sort": 1.08,
}
SPECTACLES = {
    "spotlight_confetti_finale": {"hits": (0, 4, 7, 12), "bpm": 1.06},
    "coin_fountain_shower": {"hits": (0, 7, 12, 16), "bpm": 1.12},
    "velvet_shimmer_ripple": {"hits": (0, 3, 8, 12), "bpm": 0.84},
    "neon_combo_fever": {"hits": (0, 3, 7, 10), "bpm": 1.32},
    "royal_medal_stamp": {"hits": (0, 7, 12, 19), "bpm": 0.88},
    "aroma_splash_bloom": {"hits": (0, 4, 7, 14), "bpm": 0.96},
}
MATERIAL_WORDS = (
    ("electronic", ("耳机", "手机", "充电", "智能", "earbud", "phone", "sonic")),
    ("glass", ("瓶", "杯", "香水", "glass", "crystal", "bottle")),
    ("metal", ("车", "表", "金属", "watch", "metal", "steel")),
    ("fabric", ("衣", "鞋", "包", "丝", "shoe", "dress", "silk")),
    ("liquid", ("奶", "咖啡", "茶", "汁", "coffee", "tea", "juice")),
    ("cream", ("霜", "乳", "膏", "唇", "cream", "lotion")),
    ("powder", ("粉", "powder", "blush")),
    ("crisp", ("汉堡", "脆", "零食", "snack", "cookie")),
)
PLAY_WORDS = (
    ("match", ("配对", "消除", "match", "tile")),
    ("jigsaw", ("拼图", "数织", "nonogram", "jigsaw")),
    ("pour", ("倾倒", "pour")),
    ("drag", ("拖", "drag")),
    ("timing", ("计时", "timing")),
)

LICENSE = {
    "license": "original_synthesis",
    "rights": "Procedural audio created by this skill. No third-party recording, sample library, or external URL.",
    "commercial_recording": False,
}


def infer_profile(text):
    blob = (text or "").lower()
    material = next((name for name, words in MATERIAL_WORDS if any(w.lower() in blob for w in words)), "soft")
    play = next((name for name, words in PLAY_WORDS if any(w.lower() in blob for w in words)), "tap")
    return material, play


def _osc(kind, phase):
    p = phase % 1.0
    if kind == "triangle":
        return 4 * p - 1 if p < 0.5 else 3 - 4 * p
    if kind == "square":
        return 1.0 if p < 0.5 else -1.0
    if kind == "sawtooth":
        return 2 * p - 1
    return math.sin(2 * math.pi * p)


def _tone(buf, freq, start, dur, kind, gain):
    a = int(0.012 * SR)
    n = int(dur * SR)
    offset = int(start * SR)
    for i in range(n):
        at = offset + i
        if at < 0 or at >= len(buf):
            continue
        if i < a:
            env = i / a
        else:
            env = max(0.0, 1 - (i - a) / max(1, n - a))
        env *= env
        buf[at] += gain * env * _osc(kind, freq * (at / SR))


def _silence(seconds):
    return [0.0] * int(seconds * SR)


def _limit(buf):
    peak = max((abs(x) for x in buf), default=0.0)
    if peak > PEAK:
        scale = PEAK / peak
        buf = [x * scale for x in buf]
        peak = PEAK
    edge = int(0.02 * SR)
    for i in range(min(edge, len(buf))):
        w = i / edge
        buf[i] *= w
        buf[-1 - i] *= w
    return buf, round(peak, 4)


def _music(material, play, spectacle, seconds):
    mat = MATERIALS[material]
    hits = SPECTACLES[spectacle]["hits"]
    bpm = max(64, min(168, round(mat["bpm"] * PLAYS[play] * SPECTACLES[spectacle]["bpm"])))
    step = 60 / bpm / 2
    buf = _silence(seconds)
    t = 0.0
    i = 0
    while t < seconds - 0.05:
        slot = i % 8
        if slot == 0:
            _tone(buf, mat["root"] / 2, t, 0.18, "sine", 0.28)
        elif slot == 4:
            _tone(buf, mat["root"] * 2 ** (-5 / 12), t, 0.14, "sine", 0.18)
        elif slot in (2, 6):
            semi = hits[1] if slot == 2 else hits[2]
            _tone(buf, mat["root"] * 2 ** (semi / 12), t, 0.16, mat["wave"], 0.12)
        elif mat["hat"] >= 0.15:
            _tone(buf, mat["root"] * 2 ** ((hits[3] + 12) / 12), t, 0.04, "square", mat["hat"] * 0.03)
        t += step
        i += 1
    limited, peak = _limit(buf)
    return limited, peak, bpm


def _cue(material, spectacle, role):
    mat = MATERIALS[material]
    hits = SPECTACLES[spectacle]["hits"]
    root = mat["root"]
    if role == "move":
        buf = _silence(0.16)
        _tone(buf, root * 2 ** (hits[0] / 12), 0.0, 0.07, mat["wave"], 0.2)
    elif role == "win":
        buf = _silence(0.72)
        for i, semi in enumerate(hits):
            _tone(buf, root * 2 ** (semi / 12), i * 0.12, 0.22, mat["wave"], 0.16)
    elif role == "fail":
        buf = _silence(0.4)
        _tone(buf, root * 2 ** (-5 / 12), 0.0, 0.18, "sine", 0.14)
        _tone(buf, root * 2 ** (-12 / 12), 0.16, 0.2, "sine", 0.12)
    else:
        buf = _silence(0.28)
        _tone(buf, root * 2 ** (hits[2] / 12), 0.0, 0.16, "sine", 0.16)
    return _limit(buf)


def write_wav(path, samples):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with wave.open(path, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(SR)
        pcm = b"".join(struct.pack("<h", max(-32767, min(32767, int(x * 32767)))) for x in samples)
        handle.writeframes(pcm)
    return os.path.getsize(path)


def resolve_choice(table, value, label):
    if value in table:
        return value
    raise ValueError("unknown_%s:%s" % (label, value))


TRACK_ROLES = ("music", "move", "win", "fail", "cta")


def render_pack(out_dir, material=None, play=None, spectacle="spotlight_confetti_finale",
                seconds=8, text="", roles=TRACK_ROLES):
    guessed_material, guessed_play = infer_profile(text)
    material = material or guessed_material
    play = play or guessed_play
    material = resolve_choice(MATERIALS, material, "material")
    play = resolve_choice(PLAYS, play, "play")
    spectacle = resolve_choice(SPECTACLES, spectacle, "spectacle")
    if type(seconds) is not int or not 4 <= seconds <= 12:
        raise ValueError("audio_seconds_out_of_range")
    if not roles or len(set(roles)) != len(roles) or any(r not in TRACK_ROLES for r in roles):
        raise ValueError("invalid_audio_roles")
    files, bpm = {}, None
    if "music" in roles:
        music_buf, music_peak, bpm = _music(material, play, spectacle, seconds)
        files["music"] = (music_buf, music_peak, seconds)
    durations = {"move": 0.16, "win": 0.72, "fail": 0.4, "cta": 0.28}
    for role in roles:
        if role == "music":
            continue
        buf, peak = _cue(material, spectacle, role)
        files[role] = (buf, peak, durations[role])
    os.makedirs(out_dir, exist_ok=True)
    from core import sha256_file
    rows = []
    total = 0
    for role, (buf, peak, dur) in files.items():
        path = os.path.join(out_dir, role + ".wav")
        size = write_wav(path, buf)
        total += size
        rows.append({"role": role, "path": os.path.abspath(path), "bytes": size, "sha256": sha256_file(path),
                     "duration_s": dur, "peak": peak, "loop": role == "music"})
    if total > 700 * 1024:
        raise ValueError("audio_pack_too_large")
    return {
        "material": material, "play": play, "spectacle": spectacle, "bpm": bpm,
        "sample_rate": SR, "channels": 1, "seconds": seconds, "bytes": total,
        "files": rows, **LICENSE,
        "embed": {
            "music_volume": 0.18, "cue_volume": 0.7, "music_loop": "music" in roles,
            "start": "source_first_tap_unlock",
            "forbidden": ["autoplay", "external_url", "mute_gate_change"],
        },
        "note": "Original synthesized audio only. Embed behind the existing first-tap unlock; "
                "do not add autoplay or an external URL. Rendering does not prove playback.",
    }
