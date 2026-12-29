"""Render music and sound effects procedurally: no model call, no network, no external service.

Usage
  python3 synth_audio.py <project_dir>                    # render assets/audio_spec.json
  python3 synth_audio.py <project_dir> --spec my.json     # another spec
  python3 synth_audio.py --list                           # the recipe catalog
  python3 synth_audio.py <project_dir> --measure          # print levels and loop seams of assets/raw

Writes 16-bit mono WAV at 44100 Hz into <project_dir>/assets/raw/, which is exactly what
prep_assets.py encodes to mp3 and inlines. Add a manifest entry per file (or reuse the template's
names) and the runtime plays them through PA.audio.

A spec is two lists:

  {
    "sfx": [
      {"name": "pop",   "recipe": "pop",    "pitch": 1.0},
      {"name": "coin",  "recipe": "pickup", "pitch": 1.12},
      {"name": "gate",  "recipe": "gate_good"}
    ],
    "music": [
      {"name": "music", "recipe": "arcade", "bpm": 112, "bars": 8, "key": "A", "mode": "minor"}
    ]
  }

Every field but name and one of recipe/custom is optional. `pitch` multiplies the recipe's own pitches
(1.12 is one semitone up). `seed` makes a render reproducible; the default seed is a CRC of the name,
so a rebuild writes the same bytes and therefore the same hash.

Custom sounds. When no recipe marks the event, the agent writes the sound itself: a small module in
the project, named by `"custom"` instead of `"recipe"`.

  {"name": "lantern", "custom": "audio/lantern.py", "params": {"hue": 0.7}}

  # audio/lantern.py
  def render(params, dsp):
      n = int(dsp.SR * 0.4)
      f = dsp.freq_curve(520, n, 900)
      return dsp.sine(f, n) * dsp.exp_env(n, 0.09)

The module gets `dsp`, which carries every primitive this file uses (oscillators, filters, envelopes,
reverb, pitch helpers) plus a `rng` seeded from the name. Use `dsp` rather than importing numpy and
calling `np.random`, or the render stops being reproducible. `params` is passed through unchanged, so
one module can serve several sounds that differ by a few numbers.

A custom render is checked before it can ship: it must return a finite 1-D float array, be at least
0.03 s (sfx) or 4 s (music), not exceed 3 s or 120 s, and not be silent. Peak, DC offset and, for
music, a non-matching loop point are reported as notes. Shortcomings that would make the file sound
broken fail the run instead of reaching the end card.

The recording is a reference, not a source. A mobile gameplay clip carries its music and its sound
effects mixed into one track, so lifting a stretch of "music" also lifts every gate, pop and clink
that happened during it, and nothing here can separate them. So the clip is measured, never copied:

  python3 synth_audio.py <project> --analyse intake/gameplay.mp4

prints tempo (with a confidence), spectral centroid, low/mid/high energy split, onset rate and levels.
Write the bed and the effects from those numbers with `recipe` fields, or with a `custom` module when
a recipe does not fit. That keeps the new audio in the game's character while every sound in the
final build is one this pipeline generated cleanly.

Sound design rules that matter for a playable:
  - every effect starts at full amplitude (an onset delayed by a fade-in reads as a laggy button);
  - effects end below -40 dBFS so a trimmed tail cannot click;
  - music renders a whole number of bars and folds its release tail back onto the head, so the loop
    point is seamless by construction rather than by crossfade;
  - peaks sit under -1 dBFS so prep_assets' boost_db limiter has headroom and nothing clips.

This is synthesis, not sampling. It suits chiptune and clean-casual registers well; it cannot produce
a recorded orchestra, a licensed track, or a recognisable acoustic instrument.
"""
import argparse
import json
import math
import shutil
import subprocess
import sys
import wave
import zlib
from pathlib import Path

from audio_contract import LEDGER, load_ledger

import numpy as np
from scipy import signal

SR = 44100
TOOL_TIMEOUT = 300


def ffmpeg_bin():
    """ffmpeg from PATH when present, else the imageio-ffmpeg bundled binary."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"


def run_tool(cmd, **kw):
    """Run an external tool with a timeout and an explicit failure on a non-zero exit."""
    try:
        proc = subprocess.run(cmd, timeout=TOOL_TIMEOUT, **kw)
    except FileNotFoundError:
        raise SystemExit(f"missing external tool: {cmd[0]} (install ffmpeg or imageio-ffmpeg)")
    except subprocess.TimeoutExpired:
        raise SystemExit(f"external tool timed out after {TOOL_TIMEOUT}s: {cmd[0]}")
    return proc

# ── core dsp ────────────────────────────────────────────────────────────────────────────────


def t_axis(n, sr=SR):
    return np.arange(int(n), dtype=np.float64) / sr


def phase(freq, sr=SR):
    """Phase from an instantaneous-frequency curve: the only drift-free way to sweep."""
    freq = np.asarray(freq, dtype=np.float64)
    return 2 * np.pi * np.cumsum(freq) / sr


def freq_curve(f0, n, f1=None, curve="exp"):
    """A frequency curve from f0 to f1 (or flat f0). Exponential reads musical; linear reads like a riser.

    f0 may be a per-sample array (a wobbling centre), a scalar, or a single-element array; the point
    of this helper is that every caller, including FM's modulation input, gets one array back.
    """
    n = int(n)
    arr = np.asarray(f0, dtype=np.float64)
    if arr.ndim and arr.size == n:
        base = arr
    elif arr.ndim == 0 or arr.size == 1:
        base = np.full(n, float(arr.reshape(-1)[0]))
    else:
        base = np.resize(arr, n).astype(np.float64)
    if f1 is None:
        return base
    target = np.asarray(f1, dtype=np.float64)
    if target.ndim == 0 or target.size == 1:
        if float(target.reshape(-1)[0]) == 0 or float(base.reshape(-1)[0]) == 0:
            return base
        if curve == "exp" and np.all(base > 0) and float(target.reshape(-1)[0]) > 0:
            return base * (float(target.reshape(-1)[0]) / base) ** np.linspace(0.0, 1.0, n)
        return np.linspace(base, target.reshape(-1)[0], n)
    return np.linspace(base, np.resize(target, n), n)


def sine(freq, n, sr=SR):
    return np.sin(phase(freq, sr))


def additive_pulse(freq, n, duty=0.5, max_harmonics=48, sr=SR):
    """Band-limited pulse by additive synthesis: no aliasing, unlike a naive square."""
    n = int(n)
    ph = phase(freq, sr)
    out = np.zeros(n)
    f_peak = float(np.max(np.atleast_1d(freq)))
    top = max(1, min(max_harmonics, int((sr / 2) / max(f_peak, 1e-6))))
    for k in range(1, top + 1):
        amp = (2.0 / (k * math.pi)) * math.sin(k * math.pi * duty)
        if abs(amp) < 1e-4:
            continue
        out += amp * np.sin(k * ph)
    return out


def soft_saw(freq, n, sr=SR):
    """Sawtooth as a bounded harmonic sum; warmer than a pulse, still cheap."""
    n = int(n)
    ph = phase(freq, sr)
    out = np.zeros(n)
    f_peak = float(np.max(np.atleast_1d(freq)))
    top = max(1, min(24, int((sr / 2) / max(f_peak, 1e-6))))
    for k in range(1, top + 1):
        out += (2.0 / (k * math.pi)) * ((-1) ** (k + 1)) * np.sin(k * ph)
    return out


def triangle(freq, n, sr=SR):
    return (2 / math.pi) * np.arcsin(np.sin(phase(freq, sr)))


def fm(carrier_freq, n, ratio=2.0, index=3.0, index_env=None, sr=SR):
    """Two-operator FM: bells, mallets and metallic pings come from a fast-decaying index."""
    n = int(n)
    mod = sine(freq_curve(carrier_freq * ratio, n), n, sr)
    idx = np.full(n, float(index)) if index_env is None else np.asarray(index_env, dtype=np.float64)
    return np.sin(phase(carrier_freq, sr) + idx * mod)


def noise(n, seed=0, kind="white"):
    rng = np.random.default_rng(int(seed))
    x = rng.standard_normal(int(n))
    if kind == "pink":
        b = [0.049922035, -0.095993537, 0.050612699, -0.004408786]
        a = [1, -2.494956002, 2.017265875, -0.522189400]
        x = signal.lfilter(b, a, x)
    return x


def lowpass(x, cutoff, order=2, sr=SR):
    cutoff = min(float(cutoff), sr / 2 * 0.98)
    b, a = signal.butter(order, cutoff / (sr / 2), btype="low")
    return signal.lfilter(b, a, x)


def highpass(x, cutoff, order=2, sr=SR):
    cutoff = max(float(cutoff), 20.0)
    b, a = signal.butter(order, cutoff / (sr / 2), btype="high")
    return signal.lfilter(b, a, x)


def bandpass(x, lo, hi, order=2, sr=SR):
    lo = max(float(lo), 20.0)
    hi = min(float(hi), sr / 2 * 0.98)
    if hi <= lo:
        return np.zeros_like(x)
    b, a = signal.butter(order, [lo / (sr / 2), hi / (sr / 2)], btype="band")
    return signal.lfilter(b, a, x)


def sweep_filter(x, lo, hi, order=2, sr=SR):
    """A filter whose cutoff travels lo -> hi: whooshes and risers.

    Short blocks each get their own cutoff. Blocks are 5 ms, far below an audible edge.
    """
    n = len(x)
    out = np.zeros(n)
    block = max(64, int(0.005 * sr))
    for start in range(0, n, block):
        end = min(start + block, n)
        cutoff = lo * (hi / lo) ** (start / max(n - 1, 1))
        out[start:end] = bandpass(x[start:end], cutoff * 0.5, cutoff * 1.5, order, sr)
    return out


def exp_env(n, tau, attack=0.002, sr=SR):
    """Percussive envelope: 2 ms attack, exponential decay. Starts at full amplitude."""
    n = int(n)
    t = t_axis(n, sr)
    return np.clip(t / max(attack, 1e-6), 0.0, 1.0) * np.exp(-t / max(tau, 1e-6))


def adsr_env(n, a=0.01, d=0.1, s=0.6, r=0.2, sr=SR):
    """ADSR sized to n samples; the release lands on 0 so a cut cannot click."""
    n = int(n)
    na, nd, nr = [max(1, int(x * sr)) for x in (a, d, r)]
    ns = max(0, n - na - nd - nr)
    env = np.concatenate([
        np.linspace(0, 1, na, endpoint=False),
        np.linspace(1, s, nd, endpoint=False),
        np.full(ns, s),
        np.linspace(s, 0, nr),
    ])
    return env[:n] if len(env) >= n else np.pad(env, (0, n - len(env)))


def reverb(x, decay=0.35, mix=0.22, seed=7, out_len=None, sr=SR):
    """Convolution with a decaying noise tail: cheap, and reads as a room.

    out_len lets a caller keep the reverb tail past the dry signal's end; without it the tail is cut
    at the dry length, which sounds like a gate slamming shut on a bell.
    """
    n = int(decay * sr)
    if n <= 1 or not len(x):
        return x
    ir = noise(n, seed) * np.exp(-t_axis(n, sr) / (decay / 3.0))
    ramp = int(0.004 * sr)
    ir[:ramp] *= np.linspace(0, 1, ramp)
    wet = signal.fftconvolve(x, ir, mode="full")
    want = int(out_len) if out_len else len(x)
    wet = wet[:want]
    if not len(wet):
        return x
    # fftconvolve can return one sample short of `want` after slicing; align both to len(wet) instead
    # of assuming they match, or the dry/wet sum raises a broadcast error.
    dry = np.zeros(len(wet))
    keep = min(len(x), len(wet))
    dry[:keep] = x[:keep]
    wet = wet / max(np.max(np.abs(wet)), 1e-9)
    dry = dry / max(np.max(np.abs(dry)), 1e-9)
    return (1 - mix) * dry + mix * wet


def fade_tail(x, ms=30, sr=SR):
    """Land the final samples on 0 with a raised cosine, so trimming the file cannot click.

    30 ms rather than a 5 ms declick: a game effect that still carries energy at its last sample
    needs a musical release, not a hard ramp, or the cut is audible as a chop.
    """
    n = min(len(x), max(1, int(ms * 1e-3 * sr)))
    if n > 0:
        x = x.copy()
        x[-n:] *= 0.5 * (1 + np.cos(np.linspace(0.0, np.pi, n)))
    return x


def normalize(x, peak_db=-1.5):
    peak = float(np.max(np.abs(x))) if len(x) else 0.0
    return x if peak < 1e-9 else x / peak * (10 ** (peak_db / 20))


def midi_hz(midi):
    return 440.0 * 2 ** ((midi - 69) / 12.0)


NOTE_OFFSET = {"C": 0, "C#": 1, "DB": 1, "D": 2, "D#": 3, "EB": 3, "E": 4, "F": 5, "F#": 6,
               "GB": 6, "G": 7, "G#": 8, "AB": 8, "A": 9, "A#": 10, "BB": 10, "B": 11}

SCALES = {
    "major": [0, 2, 4, 5, 7, 9, 11],
    "minor": [0, 2, 3, 5, 7, 8, 10],
    "dorian": [0, 2, 3, 5, 7, 9, 10],
    "mixolydian": [0, 2, 4, 5, 7, 9, 10],
    "penta_minor": [0, 3, 5, 7, 10],
    "penta_major": [0, 2, 4, 7, 9],
}


def key_root_midi(key="A", octave=2):
    name = key.upper().replace("♯", "#").replace("♭", "B")
    return 12 * (octave + 1) + NOTE_OFFSET.get(name, 9)


def scale_degree(root_midi, scale, degree, octave_shift=0):
    """Degree may be negative or beyond the scale; it wraps into lower and higher octaves."""
    steps = SCALES[scale]
    octs, idx = divmod(int(degree), len(steps))
    return root_midi + 12 * (octs + octave_shift) + steps[idx]


def stable_seed(name):
    """CRC instead of hash(): Python's hash is salted per process and would break reproducibility."""
    return zlib.crc32(str(name).encode("utf-8")) & 0x7FFFFFFF


# ── sound effects ────────────────────────────────────────────────────────────────────────────
# Short by design: a playable fires these many times a second, and PA.audio throttles repeats.


def sfx_pop(p, rng):
    """A unit appears: fast upward sweep with a hard decay, the most-used sound in a crowd game."""
    n = int(0.16 * SR)
    x = sine(freq_curve(420 * p, n, 1180 * p), n) * exp_env(n, 0.045)
    x += 0.18 * sine(freq_curve(840 * p, n, 2360 * p), n) * exp_env(n, 0.03)
    return x


def sfx_pickup(p, rng):
    """Coin or gem: two stacked notes, the second brighter. FM keeps it metallic without noise."""
    out = np.zeros(int(0.22 * SR))
    for f, t0 in ((880 * p, 0.0), (1318 * p, 0.055)):
        n = int(0.14 * SR)
        seg = fm(f, n, ratio=2.01, index=2.2, index_env=exp_env(n, 0.02) * 2.2)
        seg = (seg + 0.4 * sine(f, n)) * exp_env(n, 0.05)
        s = int(t0 * SR)
        out[s: s + n] += seg[: len(out) - s]
    return out


def sfx_tap(p, rng):
    """UI tap: a pitched body plus a bright click so it reads on a phone speaker."""
    n = int(0.07 * SR)
    body = sine(freq_curve(700 * p, n, 460 * p), n) * exp_env(n, 0.018)
    click = highpass(noise(n, rng.integers(1 << 30)), 2600) * exp_env(n, 0.006)
    return body + 0.35 * click


def sfx_blip(p, rng):
    """Confirm accept: a clean pulse blip, two steps up."""
    out = np.zeros(int(0.20 * SR))
    for deg, t0 in ((0, 0.0), (4, 0.06)):
        n = int(0.12 * SR)
        seg = additive_pulse(freq_curve(523 * p * 2 ** (deg / 12), n), n, duty=0.3) * exp_env(n, 0.04)
        s = int(t0 * SR)
        out[s: s + n] += seg[: len(out) - s]
    # Two overlapping pulses stack to +4 dB before normalize(); a UI blip must sit well below the
    # payoff sounds, so it is scaled here rather than left to the global limiter.
    return out * 0.5


def sfx_gate_good(p, rng):
    """A door that counts up: a bright major triad stab, short and wide."""
    n = int(0.34 * SR)
    out = np.zeros(n)
    for ratio in (1.0, 1.26, 1.5, 2.0):
        out += sine(freq_curve(523 * p * ratio, n), n) * exp_env(n, 0.10)
    out += 0.3 * additive_pulse(freq_curve(1046 * p, n), n, duty=0.5) * exp_env(n, 0.05)
    return out


def sfx_gate_bad(p, rng):
    """A door that counts down: detuned low pulse with a falling sweep. Not a harsh buzz."""
    n = int(0.30 * SR)
    f = freq_curve(330 * p, n, 150 * p)
    x = additive_pulse(f, n, duty=0.45) * exp_env(n, 0.09)
    x += 0.5 * additive_pulse(f * 1.01, n, duty=0.5) * exp_env(n, 0.09)
    return lowpass(x, 1800)


def sfx_clash(p, rng):
    """Crowd clash: a noise transient over a low thump, with a short room behind it."""
    n = int(0.42 * SR)
    burst = bandpass(noise(n, rng.integers(1 << 30)), 300, 5200) * exp_env(n, 0.055)
    thump = sine(freq_curve(150 * p, n, 62 * p), n) * exp_env(n, 0.10)
    return reverb(burst + 0.9 * thump, decay=0.18, mix=0.16, out_len=int(0.55 * SR))


def sfx_shot(p, rng):
    """A projectile: a fast downward pitch plus a noise crack, kept bright so it cuts through."""
    n = int(0.13 * SR)
    x = sine(freq_curve(1400 * p, n, 520 * p), n) * exp_env(n, 0.028)
    x += 0.5 * bandpass(noise(n, rng.integers(1 << 30)), 1800, 7000) * exp_env(n, 0.014)
    return lowpass(x, 9000)


def sfx_sizzle(p, rng):
    """Continuous hiss with a wobbling band: a surface being painted or a stream flowing."""
    n = int(0.45 * SR)
    base = bandpass(noise(n, rng.integers(1 << 30)), 1600, 6000)
    wob = 1 + 0.25 * np.sin(phase(freq_curve(23, n)))
    return highpass(base * wob * adsr_env(n, 0.02, 0.10, 0.55, 0.16), 900)


def sfx_whoosh(p, rng):
    """A transition: noise travelling upward through a moving band."""
    n = int(0.55 * SR)
    return sweep_filter(noise(n, rng.integers(1 << 30)), 300 * p, 4200 * p) * adsr_env(n, 0.10, 0.18, 0.5, 0.24)


def sfx_warp(p, rng):
    """Speed burst: a pulse sweep up with an FM layer. Bigger and longer than a pop."""
    n = int(0.50 * SR)
    f = freq_curve(220 * p, n, 1760 * p)
    x = additive_pulse(f, n, duty=0.35) * adsr_env(n, 0.02, 0.12, 0.45, 0.20)
    x += 0.4 * fm(f, n, ratio=1.5, index=1.8, index_env=exp_env(n, 0.15) * 1.8)
    return x


def sfx_thump(p, rng):
    """Building or dropping something heavy: pitch-dropping sine with a soft click."""
    n = int(0.28 * SR)
    body = sine(freq_curve(220 * p, n, 70 * p), n) * exp_env(n, 0.075)
    click = lowpass(noise(n, rng.integers(1 << 30)), 1200) * exp_env(n, 0.008)
    return body + 0.25 * click


def sfx_hatch(p, rng):
    """Something emerges: a bubbly pitch wobble around a rising centre."""
    n = int(0.36 * SR)
    centre = freq_curve(420 * p, n, 720 * p)
    wobble = 1 + 0.10 * np.sin(phase(freq_curve(18, n)))
    x = sine(centre * wobble, n) * exp_env(n, 0.14)
    x += 0.3 * fm(centre * 2, n, ratio=2.0, index=1.2, index_env=exp_env(n, 0.05) * 1.2)
    return x


def sfx_powerup(p, rng):
    """Level up, unlock, legendary: an ascending arpeggio landing on a held chord."""
    steps = [0, 4, 7, 12, 16]
    step_len = 0.055
    n = int((len(steps) * step_len + 0.42) * SR)
    out = np.zeros(n)
    for i, deg in enumerate(steps):
        seg_n = int(0.30 * SR)
        seg = additive_pulse(freq_curve(523 * p * 2 ** (deg / 12), seg_n), seg_n, duty=0.3) * exp_env(seg_n, 0.10)
        s = int(i * step_len * SR)
        out[s: s + seg_n] += seg[: n - s] * (0.55 + 0.09 * i)
    tail_s = int(len(steps) * step_len * SR)
    tail_n = n - tail_s
    chord = np.zeros(tail_n)
    for ratio in (1.0, 1.26, 1.5):
        chord += sine(freq_curve(1046 * p * ratio, tail_n), tail_n)
    out[tail_s:] += 0.35 * chord * adsr_env(tail_n, 0.01, 0.10, 0.5, 0.22)
    return out


def sfx_chime(p, rng):
    """A key, a switch, a cork: one clean bell with a room tail."""
    n = int(0.50 * SR)
    x = fm(1046 * p, n, ratio=3.01, index=1.6, index_env=exp_env(n, 0.06) * 1.6)
    x += 0.5 * fm(1568 * p, n, ratio=2.0, index=0.9, index_env=exp_env(n, 0.04) * 0.9)
    return reverb(x * exp_env(n, 0.16), decay=0.22, mix=0.18, out_len=int(0.72 * SR))


def sfx_jump(p, rng):
    """A hop: a quick up-sweep on a triangle, warm and small."""
    n = int(0.16 * SR)
    x = triangle(freq_curve(330 * p, n, 660 * p), n) * exp_env(n, 0.055)
    x += 0.2 * sine(freq_curve(660 * p, n, 1320 * p), n) * exp_env(n, 0.035)
    return x


def sfx_dunk(p, rng):
    """The big beat of a platformer: low impact, bright crack, short room."""
    n = int(0.55 * SR)
    body = sine(freq_curve(180 * p, n, 52 * p), n) * exp_env(n, 0.14)
    crack = bandpass(noise(n, rng.integers(1 << 30)), 900, 8000) * exp_env(n, 0.02)
    return reverb(body + 0.6 * crack, decay=0.30, mix=0.20, out_len=int(0.75 * SR))


def sfx_ouch(p, rng):
    """A light penalty: a short falling triangle, disappointed rather than harsh."""
    n = int(0.26 * SR)
    x = triangle(freq_curve(440 * p, n, 220 * p), n) * exp_env(n, 0.09)
    x += 0.3 * sine(freq_curve(220 * p, n, 110 * p), n) * exp_env(n, 0.08)
    return lowpass(x, 4000)


def sfx_win(p, rng):
    """Win: a major arpeggio then a held triad, the longest effect in the set."""
    steps = [0, 4, 7, 12]
    step_len = 0.085
    n = int((len(steps) * step_len + 0.75) * SR)
    out = np.zeros(n)
    for i, deg in enumerate(steps):
        seg_n = int(0.45 * SR)
        seg = additive_pulse(freq_curve(523 * p * 2 ** (deg / 12), seg_n), seg_n, duty=0.4) * exp_env(seg_n, 0.13)
        s = int(i * step_len * SR)
        out[s: s + seg_n] += seg[: n - s]
    chord_s = int(len(steps) * step_len * SR)
    chord_n = n - chord_s
    chord = np.zeros(chord_n)
    for ratio in (1.0, 1.26, 1.5, 2.0):
        chord += additive_pulse(freq_curve(523 * p * ratio, chord_n), chord_n, duty=0.35)
    out[chord_s:] += 0.55 * chord * adsr_env(chord_n, 0.02, 0.14, 0.55, 0.30)
    return reverb(out, decay=0.32, mix=0.16, out_len=int(1.35 * SR))


def sfx_fail(p, rng):
    """Fail: two falling steps on a soft pulse, ending low. Honest, not punishing."""
    out = np.zeros(int(0.60 * SR))
    for deg, t0, dur in ((0, 0.0, 0.22), (-3, 0.14, 0.42)):
        n = int(dur * SR)
        f = freq_curve(392 * p * 2 ** (deg / 12), n, 392 * p * 2 ** ((deg - 2) / 12))
        seg = additive_pulse(f, n, duty=0.45) * adsr_env(n, 0.01, 0.10, 0.4, 0.16)
        s = int(t0 * SR)
        out[s: s + n] += seg[: len(out) - s]
    return lowpass(out, 3200)


# ── expanded SFX recipes (+18 mobile game essentials) ────────────────────────────────────────


def sfx_pour(p, rng):
    """Liquid pouring: bubbly rising bandpass noise with resonant pitch droplets."""
    n = int(0.45 * SR)
    stream = sweep_filter(noise(n, rng.integers(1 << 30), "pink"), 500 * p, 1900 * p)
    wob = 0.7 + 0.3 * np.sin(phase(freq_curve(14, n, 24)))
    bub = sine(freq_curve(420 * p, n, 920 * p) * (1 + 0.12 * np.sin(phase(freq_curve(19, n)))), n)
    return (0.75 * stream * wob + 0.35 * bub) * adsr_env(n, 0.02, 0.08, 0.65, 0.14)


def sfx_glass(p, rng):
    """Glass/jar clink: high inharmonic FM partials with crisp decay."""
    n = int(0.28 * SR)
    x = fm(1760 * p, n, ratio=2.76, index=1.8, index_env=exp_env(n, 0.025) * 1.8) * exp_env(n, 0.07)
    x += 0.45 * sine(freq_curve(2840 * p, n), n) * exp_env(n, 0.05)
    return reverb(x, decay=0.18, mix=0.15, out_len=int(0.40 * SR))


def sfx_merge(p, rng):
    """Merge-2/3 combine: warm rising swell into a bright harmonic pop."""
    n = int(0.36 * SR)
    swell = sine(freq_curve(360 * p, n, 1080 * p), n) * adsr_env(n, 0.01, 0.08, 0.5, 0.15)
    spark = fm(1080 * p, n, ratio=2.0, index=1.4, index_env=exp_env(n, 0.05) * 1.4) * exp_env(n, 0.12)
    return 0.75 * swell + 0.45 * spark


def sfx_slide(p, rng):
    """Tile or card swipe: short airy friction whoosh."""
    n = int(0.18 * SR)
    return sweep_filter(noise(n, rng.integers(1 << 30)), 800 * p, 3400 * p) * exp_env(n, 0.055)


def sfx_lock(p, rng):
    """Blocked or locked control: dry wooden/metallic double-knock."""
    out = np.zeros(int(0.20 * SR))
    for f0, t0 in ((260 * p, 0.0), (210 * p, 0.075)):
        n = int(0.08 * SR)
        seg = triangle(freq_curve(f0, n, f0 * 0.65), n) * exp_env(n, 0.022)
        seg += 0.3 * bandpass(noise(n, rng.integers(1 << 30)), 900, 2600) * exp_env(n, 0.01)
        s = int(t0 * SR)
        out[s: s + n] += seg[: len(out) - s]
    return out


def sfx_combo(p, rng):
    """Combo streak: rapid sparkling triad chime."""
    out = np.zeros(int(0.38 * SR))
    for i, deg in enumerate((0, 4, 7, 12)):
        n = int(0.18 * SR)
        f = 784 * p * 2 ** (deg / 12)
        seg = fm(f, n, ratio=2.0, index=1.2, index_env=exp_env(n, 0.03) * 1.2) * exp_env(n, 0.06)
        s = int(i * 0.045 * SR)
        out[s: s + n] += seg[: len(out) - s]
    return reverb(out, decay=0.20, mix=0.14, out_len=int(0.48 * SR))


def sfx_hit(p, rng):
    """Meaty combat impact: punchy low sine drop plus crisp mid-band crack."""
    n = int(0.20 * SR)
    body = sine(freq_curve(210 * p, n, 58 * p), n) * exp_env(n, 0.045)
    snap = bandpass(noise(n, rng.integers(1 << 30)), 600, 3800) * exp_env(n, 0.018)
    return body + 0.65 * snap


def sfx_laser(p, rng):
    """Sci-fi beam/zap: sharp exponential down-sweep on a narrow pulse."""
    n = int(0.20 * SR)
    f = freq_curve(2400 * p, n, 340 * p, curve="exp")
    return additive_pulse(f, n, duty=0.22) * exp_env(n, 0.055)


def sfx_explosion(p, rng):
    """Heavy explosion: low sub boom layered with filtered pink noise rumble."""
    n = int(0.70 * SR)
    sub = sine(freq_curve(110 * p, n, 32 * p), n) * exp_env(n, 0.16)
    rumble = lowpass(noise(n, rng.integers(1 << 30), "pink"), 1400) * exp_env(n, 0.22)
    crack = bandpass(noise(n, rng.integers(1 << 30)), 1200, 6000) * exp_env(n, 0.03)
    return reverb(0.9 * sub + 0.85 * rumble + 0.5 * crack, decay=0.35, mix=0.18, out_len=int(0.85 * SR))


def sfx_shield(p, rng):
    """Metallic deflect or armor block: ringing FM clang."""
    n = int(0.32 * SR)
    x = fm(820 * p, n, ratio=1.414, index=3.2, index_env=exp_env(n, 0.045) * 3.2) * exp_env(n, 0.11)
    x += 0.35 * highpass(noise(n, rng.integers(1 << 30)), 3200) * exp_env(n, 0.012)
    return x


def sfx_build(p, rng):
    """Place/build structure: solid thump followed by a bright confirmation snap."""
    out = np.zeros(int(0.28 * SR))
    n1 = int(0.16 * SR)
    out[:n1] += sine(freq_curve(200 * p, n1, 75 * p), n1) * exp_env(n1, 0.045)
    n2 = int(0.14 * SR)
    s2 = int(0.065 * SR)
    out[s2: s2 + n2] += 0.65 * fm(980 * p, n2, ratio=2.0, index=1.5, index_env=exp_env(n2, 0.025) * 1.5) * exp_env(n2, 0.045)
    return out


def sfx_upgrade(p, rng):
    """Upgrade/level-up: bright 3-step rising synth chord."""
    out = np.zeros(int(0.50 * SR))
    for i, deg in enumerate((0, 5, 9, 12)):
        n = int(0.24 * SR)
        f = 587 * p * 2 ** (deg / 12)
        seg = (0.6 * soft_saw(freq_curve(f, n), n) + 0.4 * sine(freq_curve(f * 2, n), n)) * exp_env(n, 0.09)
        s = int(i * 0.065 * SR)
        out[s: s + n] += seg[: len(out) - s]
    return lowpass(out, 6500)


def sfx_boost(p, rng):
    """Turbo/nitro boost: revving saw sweep + filtered air rush."""
    n = int(0.55 * SR)
    rev = soft_saw(freq_curve(160 * p, n, 920 * p), n) * adsr_env(n, 0.02, 0.12, 0.55, 0.22)
    rush = sweep_filter(noise(n, rng.integers(1 << 30)), 400 * p, 4800 * p) * adsr_env(n, 0.04, 0.15, 0.5, 0.22)
    return lowpass(0.65 * rev + 0.55 * rush, 7500)


def sfx_crash(p, rng):
    """Car/obstacle crash: crunching metallic FM burst over a heavy low impact."""
    n = int(0.45 * SR)
    thud = sine(freq_curve(130 * p, n, 38 * p), n) * exp_env(n, 0.11)
    crunch = bandpass(noise(n, rng.integers(1 << 30)), 450, 5500) * exp_env(n, 0.085)
    clang = fm(480 * p, n, ratio=2.37, index=4.0, index_env=exp_env(n, 0.04) * 4.0) * exp_env(n, 0.08)
    return 0.85 * thud + 0.75 * crunch + 0.45 * clang


def sfx_footstep(p, rng):
    """Soft footstep: brief low-passed tap for walk/run cycles."""
    n = int(0.08 * SR)
    thud = sine(freq_curve(140 * p, n, 65 * p), n) * exp_env(n, 0.018)
    grit = lowpass(noise(n, rng.integers(1 << 30), "pink"), 1100) * exp_env(n, 0.012)
    return thud + 0.4 * grit


def sfx_splash(p, rng):
    """Water splash: rapid downward-then-upward filtered noise droplets."""
    n = int(0.40 * SR)
    body = sweep_filter(noise(n, rng.integers(1 << 30), "pink"), 1600 * p, 600 * p) * exp_env(n, 0.12)
    spray = highpass(noise(n, rng.integers(1 << 30)), 2200) * exp_env(n, 0.06)
    return 0.8 * body + 0.4 * spray


def sfx_countdown(p, rng):
    """Timer tick / countdown beep: crisp resonant sine pip."""
    n = int(0.11 * SR)
    return sine(freq_curve(880 * p, n), n) * exp_env(n, 0.032)


def sfx_unlock(p, rng):
    """Chest/reward unlock: bright bell flourish with sparkle tail."""
    out = np.zeros(int(0.65 * SR))
    for i, deg in enumerate((0, 4, 7, 11, 12)):
        n = int(0.32 * SR)
        f = 659 * p * 2 ** (deg / 12)
        seg = fm(f, n, ratio=3.0, index=1.4, index_env=exp_env(n, 0.04) * 1.4) * exp_env(n, 0.11)
        s = int(i * 0.06 * SR)
        out[s: s + n] += seg[: len(out) - s]
    return reverb(out, decay=0.28, mix=0.18, out_len=int(0.85 * SR))


SFX_RECIPES = {
    "pop": sfx_pop, "pickup": sfx_pickup, "tap": sfx_tap, "blip": sfx_blip,
    "gate_good": sfx_gate_good, "gate_bad": sfx_gate_bad, "clash": sfx_clash,
    "shot": sfx_shot, "sizzle": sfx_sizzle, "whoosh": sfx_whoosh, "warp": sfx_warp,
    "thump": sfx_thump, "hatch": sfx_hatch, "powerup": sfx_powerup, "chime": sfx_chime,
    "jump": sfx_jump, "dunk": sfx_dunk, "ouch": sfx_ouch, "win": sfx_win, "fail": sfx_fail,
    "pour": sfx_pour, "glass": sfx_glass, "merge": sfx_merge, "slide": sfx_slide,
    "lock": sfx_lock, "combo": sfx_combo, "hit": sfx_hit, "laser": sfx_laser,
    "explosion": sfx_explosion, "shield": sfx_shield, "build": sfx_build, "upgrade": sfx_upgrade,
    "boost": sfx_boost, "crash": sfx_crash, "footstep": sfx_footstep, "splash": sfx_splash,
    "countdown": sfx_countdown, "unlock": sfx_unlock,
}

SFX_HINTS = {
    "pop": "a unit appears, or a critter pops",
    "pickup": "a coin or gem is collected",
    "tap": "a UI button is pressed",
    "blip": "a move is accepted",
    "gate_good": "a gate multiplies the count up",
    "gate_bad": "a gate cuts the count down",
    "clash": "two crowds meet",
    "shot": "a projectile fires",
    "sizzle": "a continuous stream or painted surface",
    "whoosh": "a transition or a fast swipe",
    "warp": "a speed burst or a teleport",
    "thump": "something is built or dropped",
    "hatch": "something emerges from an egg or pod",
    "powerup": "level up, unlock, or a legendary result",
    "chime": "a key, a switch, or a cork",
    "jump": "the player hops",
    "dunk": "the big impact of the ad",
    "ouch": "a light penalty",
    "win": "the win line",
    "fail": "the near-fail line",
    "pour": "liquid pouring between containers (sort puzzle)",
    "glass": "glass jar or crystal clink",
    "merge": "two items combining into a higher tier",
    "slide": "a tile, card or piece sliding across a board",
    "lock": "a locked button or invalid move knock",
    "combo": "rapid streak or chain match chime",
    "hit": "meaty combat hit or enemy strike",
    "laser": "sci-fi beam or energy shot",
    "explosion": "heavy blast or screen-clear boom",
    "shield": "metallic armor deflect or block",
    "build": "placing a tower, block or building",
    "upgrade": "upgrading a unit, weapon or tower",
    "boost": "nitro, turbo or speed pad",
    "crash": "vehicle collision or heavy obstacle smash",
    "footstep": "soft rhythmic walk or run step",
    "splash": "water splash or dive",
    "countdown": "timer tick or final-seconds pip",
    "unlock": "chest, stage or reward fanfare",
}

# Acoustic profiles for automatic recipe matching (recipe: "auto" and --analyse recommendations)
SFX_PROFILES = {
    "pop":       {"centroid_hz": 750,  "duration_s": 0.14, "glide": "up",   "tags": ["pop", "spawn", "bubble", "unit"]},
    "pickup":    {"centroid_hz": 3200, "duration_s": 0.20, "glide": "up",   "tags": ["coin", "gem", "collect", "reward", "pickup"]},
    "tap":       {"centroid_hz": 4900, "duration_s": 0.06, "glide": "down", "tags": ["ui", "click", "tap", "button"]},
    "blip":      {"centroid_hz": 4800, "duration_s": 0.16, "glide": "up",   "tags": ["ui", "confirm", "accept", "select"]},
    "gate_good": {"centroid_hz": 950,  "duration_s": 0.30, "glide": "flat", "tags": ["gate", "buff", "positive", "plus"]},
    "gate_bad":  {"centroid_hz": 1100, "duration_s": 0.28, "glide": "down", "tags": ["gate", "debuff", "negative", "minus"]},
    "clash":     {"centroid_hz": 3300, "duration_s": 0.38, "glide": "down", "tags": ["clash", "crowd", "battle", "payoff"]},
    "shot":      {"centroid_hz": 2000, "duration_s": 0.12, "glide": "down", "tags": ["shoot", "gun", "bullet", "fire", "projectile"]},
    "sizzle":    {"centroid_hz": 5200, "duration_s": 0.42, "glide": "flat", "tags": ["stream", "paint", "burn", "hiss"]},
    "whoosh":    {"centroid_hz": 2800, "duration_s": 0.48, "glide": "up",   "tags": ["swipe", "transition", "wind", "fly"]},
    "warp":      {"centroid_hz": 1800, "duration_s": 0.45, "glide": "up",   "tags": ["warp", "teleport", "speed", "portal"]},
    "thump":     {"centroid_hz": 220,  "duration_s": 0.24, "glide": "down", "tags": ["drop", "heavy", "land", "thud"]},
    "hatch":     {"centroid_hz": 900,  "duration_s": 0.34, "glide": "up",   "tags": ["egg", "hatch", "emerge", "spawn"]},
    "powerup":   {"centroid_hz": 4800, "duration_s": 0.65, "glide": "up",   "tags": ["levelup", "powerup", "legendary", "payoff"]},
    "chime":     {"centroid_hz": 2300, "duration_s": 0.50, "glide": "flat", "tags": ["bell", "key", "switch", "clear"]},
    "jump":      {"centroid_hz": 1200, "duration_s": 0.15, "glide": "up",   "tags": ["jump", "hop", "bounce"]},
    "dunk":      {"centroid_hz": 1100, "duration_s": 0.50, "glide": "down", "tags": ["slam", "boss", "impact", "payoff"]},
    "ouch":      {"centroid_hz": 600,  "duration_s": 0.24, "glide": "down", "tags": ["hurt", "damage", "penalty", "miss"]},
    "win":       {"centroid_hz": 5100, "duration_s": 1.05, "glide": "up",   "tags": ["win", "victory", "complete", "clear"]},
    "fail":      {"centroid_hz": 1800, "duration_s": 0.55, "glide": "down", "tags": ["fail", "lose", "gameover", "wrong"]},
    "pour":      {"centroid_hz": 1350, "duration_s": 0.42, "glide": "up",   "tags": ["pour", "liquid", "water", "sort"]},
    "glass":     {"centroid_hz": 3100, "duration_s": 0.25, "glide": "flat", "tags": ["glass", "jar", "crystal", "clink"]},
    "merge":     {"centroid_hz": 1500, "duration_s": 0.34, "glide": "up",   "tags": ["merge", "combine", "fuse", "evolve"]},
    "slide":     {"centroid_hz": 2400, "duration_s": 0.16, "glide": "up",   "tags": ["slide", "drag", "card", "tile", "move"]},
    "lock":      {"centroid_hz": 1200, "duration_s": 0.18, "glide": "down", "tags": ["lock", "blocked", "error", "invalid"]},
    "combo":     {"centroid_hz": 2900, "duration_s": 0.36, "glide": "up",   "tags": ["combo", "streak", "chain", "match"]},
    "hit":       {"centroid_hz": 1400, "duration_s": 0.18, "glide": "down", "tags": ["hit", "punch", "strike", "attack", "enemy"]},
    "laser":     {"centroid_hz": 2600, "duration_s": 0.18, "glide": "down", "tags": ["laser", "zap", "beam", "scifi"]},
    "explosion": {"centroid_hz": 900,  "duration_s": 0.65, "glide": "down", "tags": ["explosion", "boom", "bomb", "blast", "payoff"]},
    "shield":    {"centroid_hz": 2700, "duration_s": 0.28, "glide": "flat", "tags": ["shield", "armor", "block", "metal"]},
    "build":     {"centroid_hz": 1300, "duration_s": 0.24, "glide": "up",   "tags": ["build", "place", "tower", "craft"]},
    "upgrade":   {"centroid_hz": 2500, "duration_s": 0.46, "glide": "up",   "tags": ["upgrade", "enhance", "rankup"]},
    "boost":     {"centroid_hz": 2100, "duration_s": 0.50, "glide": "up",   "tags": ["boost", "nitro", "turbo", "race", "dash"]},
    "crash":     {"centroid_hz": 1700, "duration_s": 0.42, "glide": "down", "tags": ["crash", "smash", "wreck", "break"]},
    "footstep":  {"centroid_hz": 450,  "duration_s": 0.07, "glide": "down", "tags": ["step", "footstep", "walk", "run"]},
    "splash":    {"centroid_hz": 1900, "duration_s": 0.36, "glide": "down", "tags": ["splash", "water", "dive", "drop"]},
    "countdown": {"centroid_hz": 920,  "duration_s": 0.10, "glide": "flat", "tags": ["tick", "timer", "countdown", "clock"]},
    "unlock":    {"centroid_hz": 2800, "duration_s": 0.60, "glide": "up",   "tags": ["unlock", "chest", "treasure", "prize"]},
}


# ── music beds ──────────────────────────────────────────────────────────────────────────────

MUSIC_RECIPES = {}


def music_recipe(fn):
    MUSIC_RECIPES[fn.__name__.replace("bed_", "")] = fn
    return fn


def _place(buf, start, seg):
    """Add seg into buf at sample start, clipped to the buffer end."""
    start = int(start)
    n = int(min(len(seg), len(buf) - start)) if start < len(buf) else 0
    if n > 0:
        buf[start: start + n] += seg[:n]


def _note(freq, dur_s, voice="pulse", duty=0.4):
    n = max(1, int(dur_s * SR))
    f = freq_curve(freq, n)
    if voice == "pulse":
        return additive_pulse(f, n, duty=duty)
    if voice == "saw":
        return soft_saw(f, n)
    if voice == "tri":
        return triangle(f, n)
    return sine(f, n)


def _kick(amp=0.85):
    n = int(0.16 * SR)
    return sine(freq_curve(150, n, 48), n) * exp_env(n, 0.05) * amp


def _hat(seed, amp=0.2, bright=6500):
    n = int(0.05 * SR)
    return highpass(noise(n, seed), bright) * exp_env(n, 0.012) * amp


def _snare(seed, amp=0.30):
    n = int(0.14 * SR)
    return bandpass(noise(n, seed), 900, 5000) * exp_env(n, 0.035) * amp


@music_recipe
def bed_arcade(p, rng):
    """Chiptune: pulse bass on the beat, a 16th arpeggio, noise hats, a sine kick."""
    bpm, bars = p["bpm"], p["bars"]
    beat = 60.0 / bpm
    bar = beat * 4
    total = int(round(bars * bar * SR))
    buf = np.zeros(total + int(2.0 * SR))

    root = key_root_midi(p["key"], p["octave"])
    scale, prog = p["mode"], p["progression"]
    arp = [0, 2, 4, 7, 4, 2]
    steps = 16 if p["energy"] == "high" else 8

    for b in range(bars):
        deg = prog[b % len(prog)]
        bass = scale_degree(root, scale, deg)
        for e in range(8):
            m = bass if e % 2 == 0 else bass + 7
            seg = _note(midi_hz(m), beat * 0.42, "pulse", 0.5) * exp_env(int(beat * 0.42 * SR), 0.11)
            _place(buf, (b * bar + e * beat / 2) * SR, seg)
        for s in range(steps):
            m = scale_degree(root, scale, deg + arp[s % len(arp)], 2)
            # A full step, not 0.7 of one: the last note must ring into the loop point, or the bar
            # ends in a hole that reads as a stutter on every repeat.
            seg = _note(midi_hz(m), beat / 4, "pulse", 0.25)
            seg *= exp_env(len(seg), 0.05)
            _place(buf, (b * bar + s * beat / 4) * SR, seg * 0.30)
        for k in (0, 2):
            _place(buf, (b * bar + k * beat) * SR, _kick())
        for h in range(8):
            _place(buf, (b * bar + h * beat / 2) * SR,
                   _hat(rng.integers(1 << 30), 0.24 if h % 2 == 0 else 0.16))
        for s in (1, 3):
            _place(buf, (b * bar + s * beat) * SR, _snare(rng.integers(1 << 30)))

    _close_loop(buf, total, root, scale, prog[(bars - 1) % len(prog)], bar, beat)
    return _fold_loop(buf, total)


@music_recipe
def bed_chill(p, rng):
    """Soft bed: triangle pad, sparse sine plucks, brushed hats. Sits under a puzzle playable."""
    bpm, bars = p["bpm"], p["bars"]
    beat = 60.0 / bpm
    bar = beat * 4
    total = int(round(bars * bar * SR))
    buf = np.zeros(total + int(3.0 * SR))

    root = key_root_midi(p["key"], p["octave"])
    scale, prog = p["mode"], p["progression"]

    for b in range(bars):
        deg = prog[b % len(prog)]
        chord = [scale_degree(root, scale, deg + k, 1) for k in (0, 2, 4, 7)]
        for m in chord:
            seg = _note(midi_hz(m), bar * 1.05, "tri")
            seg *= adsr_env(len(seg), 0.35, 0.5, 0.55, 0.6)
            _place(buf, b * bar * SR, seg * 0.22)
        for k, off in ((0, 0.0), (1, 2.5)):
            n = int(0.6 * SR)
            seg = sine(freq_curve(midi_hz(chord[1 + k] + 12), n), n) * exp_env(n, 0.16)
            _place(buf, (b * bar + off * beat) * SR, seg * 0.30)
        for h in range(4):
            _place(buf, (b * bar + (h + 0.5) * beat) * SR, _hat(rng.integers(1 << 30), 0.10, 5000))
        # A soft root an octave below the pad: without it the bed has nothing under 200 Hz and reads
        # thin on a phone speaker, which is where a playable is actually heard.
        n = int(bar * SR)
        sub = sine(freq_curve(midi_hz(scale_degree(root, scale, deg)), n), n)
        sub *= adsr_env(n, 0.12, 0.4, 0.6, 0.5)
        _place(buf, b * bar * SR, sub * 0.34)

    _close_loop(buf, total, root, scale, prog[(bars - 1) % len(prog)], bar, beat)
    return _fold_loop(buf, total)


@music_recipe
def bed_tense(p, rng):
    """Driving bed for a survivor or tower defense: pulsing low synth, a tick, a sine sub."""
    bpm, bars = p["bpm"], p["bars"]
    beat = 60.0 / bpm
    bar = beat * 4
    total = int(round(bars * bar * SR))
    buf = np.zeros(total + int(2.0 * SR))

    root = key_root_midi(p["key"], p["octave"])
    scale, prog = p["mode"], p["progression"]

    for b in range(bars):
        deg = prog[b % len(prog)]
        base = scale_degree(root, scale, deg)
        for e in range(16):
            m = base + (12 if e % 8 in (3, 7) else 0)
            seg = _note(midi_hz(m), beat / 4 * 0.8, "saw")
            seg *= exp_env(len(seg), 0.045)
            _place(buf, (b * bar + e * beat / 4) * SR, seg * (0.26 if e % 2 == 0 else 0.16))
        for s in range(4):
            n = int(0.10 * SR)
            tick = bandpass(noise(n, rng.integers(1 << 30)), 2200, 6000) * exp_env(n, 0.02)
            _place(buf, (b * bar + s * beat) * SR, tick * 0.20)
        n = int(0.20 * SR)
        _place(buf, b * bar * SR, sine(freq_curve(60, n, 42), n) * exp_env(n, 0.07) * 0.7)

    _close_loop(buf, total, root, scale, prog[(bars - 1) % len(prog)], bar, beat)
    return _fold_loop(buf, total)


@music_recipe
def bed_upbeat(p, rng):
    """Bright bed: a pulse hook over offbeat stabs. Good for a merge or sort game."""
    bpm, bars = p["bpm"], p["bars"]
    beat = 60.0 / bpm
    bar = beat * 4
    total = int(round(bars * bar * SR))
    buf = np.zeros(total + int(2.0 * SR))

    root = key_root_midi(p["key"], p["octave"])
    scale, prog = p["mode"], p["progression"]
    hook = [0, 2, 4, 2, 5, 4, 2, 0]

    for b in range(bars):
        deg = prog[b % len(prog)]
        for s, h in enumerate(hook):
            seg = _note(midi_hz(scale_degree(root, scale, deg + h)), beat / 2 * 0.75, "pulse", 0.3)
            seg *= adsr_env(len(seg), 0.005, 0.05, 0.5, 0.04)
            _place(buf, (b * bar + s * beat / 2) * SR, seg * 0.26)
        for s in (1, 3):
            n = int(beat * 0.4 * SR)
            stab = np.zeros(n)
            for k in (0, 2, 4):
                stab += _note(midi_hz(scale_degree(root, scale, deg + k, -1)), beat * 0.4, "saw")[:n]
            stab *= adsr_env(n, 0.005, 0.06, 0.35, 0.10)
            _place(buf, (b * bar + s * beat) * SR, stab * 0.20)
        for k in (0, 2):
            _place(buf, (b * bar + k * beat) * SR, _kick(0.75))
        for h in range(8):
            _place(buf, (b * bar + h * beat / 2) * SR, _hat(rng.integers(1 << 30), 0.18, 7000))

    _close_loop(buf, total, root, scale, prog[(bars - 1) % len(prog)], bar, beat)
    return _fold_loop(buf, total)


@music_recipe
def bed_casual(p, rng):
    """Warm marimba/pluck puzzle bed: wooden FM plucks, soft bass, light shaker."""
    bpm, bars = p["bpm"], p["bars"]
    beat = 60.0 / bpm
    bar = beat * 4
    total = int(round(bars * bar * SR))
    buf = np.zeros(total + int(2.0 * SR))

    root = key_root_midi(p["key"], p["octave"])
    scale, prog = p["mode"], p["progression"]
    pat = [0, 2, 4, 2, 5, 4, 2, 4]

    for b in range(bars):
        deg = prog[b % len(prog)]
        for s, h in enumerate(pat):
            n = int(beat * 0.45 * SR)
            f = midi_hz(scale_degree(root, scale, deg + h, 1))
            seg = fm(f, n, ratio=2.0, index=1.1, index_env=exp_env(n, 0.03) * 1.1) * exp_env(n, 0.11)
            _place(buf, (b * bar + s * beat / 2) * SR, seg * 0.30)
        for k in (0, 2):
            n = int(beat * 0.8 * SR)
            bass = _note(midi_hz(scale_degree(root, scale, deg)), beat * 0.8, "tri") * exp_env(n, 0.25)
            _place(buf, (b * bar + k * beat) * SR, bass * 0.38)
        for h in range(8):
            _place(buf, (b * bar + h * beat / 2) * SR, _hat(rng.integers(1 << 30), 0.09, 5500))

    _close_loop(buf, total, root, scale, prog[(bars - 1) % len(prog)], bar, beat)
    return _fold_loop(buf, total)


@music_recipe
def bed_action(p, rng):
    """Fast driving bed for runners, racing and shooters: octave saw bass, punchy four-on-the-floor kick."""
    bpm, bars = p["bpm"], p["bars"]
    beat = 60.0 / bpm
    bar = beat * 4
    total = int(round(bars * bar * SR))
    buf = np.zeros(total + int(2.0 * SR))

    root = key_root_midi(p["key"], p["octave"])
    scale, prog = p["mode"], p["progression"]

    for b in range(bars):
        deg = prog[b % len(prog)]
        base = scale_degree(root, scale, deg)
        for e in range(16):
            m = base + (12 if e % 2 == 1 else 0)
            seg = _note(midi_hz(m), beat / 4 * 0.85, "saw") * exp_env(int(beat / 4 * 0.85 * SR), 0.05)
            _place(buf, (b * bar + e * beat / 4) * SR, seg * 0.26)
        for k in range(4):
            _place(buf, (b * bar + k * beat) * SR, _kick(0.82))
        for s in (1, 3):
            _place(buf, (b * bar + s * beat) * SR, _snare(rng.integers(1 << 30), 0.34))
        for h in range(8):
            _place(buf, (b * bar + (h + 0.5) * beat / 2) * SR, _hat(rng.integers(1 << 30), 0.20, 7500))

    _close_loop(buf, total, root, scale, prog[(bars - 1) % len(prog)], bar, beat)
    return _fold_loop(buf, total)


@music_recipe
def bed_fantasy(p, rng):
    """Arpeggiated RPG / tower-defense bed: harp-like triangle arps over warm pad and timpani pulse."""
    bpm, bars = p["bpm"], p["bars"]
    beat = 60.0 / bpm
    bar = beat * 4
    total = int(round(bars * bar * SR))
    buf = np.zeros(total + int(2.5 * SR))

    root = key_root_midi(p["key"], p["octave"])
    scale, prog = p["mode"], p["progression"]
    arp = [0, 2, 4, 7, 9, 7, 4, 2]

    for b in range(bars):
        deg = prog[b % len(prog)]
        for k in (0, 2, 4):
            seg = _note(midi_hz(scale_degree(root, scale, deg + k, 1)), bar * 1.02, "tri")
            seg *= adsr_env(len(seg), 0.25, 0.4, 0.5, 0.45)
            _place(buf, b * bar * SR, seg * 0.18)
        for s, h in enumerate(arp):
            n = int(beat * 0.55 * SR)
            f = midi_hz(scale_degree(root, scale, deg + h, 1))
            seg = (0.7 * triangle(freq_curve(f, n), n) + 0.3 * sine(freq_curve(f * 2, n), n)) * exp_env(n, 0.16)
            _place(buf, (b * bar + s * beat / 2) * SR, seg * 0.28)
        for k in (0, 2.5):
            n = int(0.24 * SR)
            timp = sine(freq_curve(midi_hz(scale_degree(root, scale, deg)), n), n) * exp_env(n, 0.08)
            _place(buf, (b * bar + k * beat) * SR, timp * 0.45)

    _close_loop(buf, total, root, scale, prog[(bars - 1) % len(prog)], bar, beat)
    return _fold_loop(buf, total)


@music_recipe
def bed_funky(p, rng):
    """Syncopated hypercasual/idle groove: bouncy octave bassline, crisp offbeat chords and claps."""
    bpm, bars = p["bpm"], p["bars"]
    beat = 60.0 / bpm
    bar = beat * 4
    total = int(round(bars * bar * SR))
    buf = np.zeros(total + int(2.0 * SR))

    root = key_root_midi(p["key"], p["octave"])
    scale, prog = p["mode"], p["progression"]
    bass_hits = [(0.0, 0), (0.75, 0), (1.5, 7), (2.0, 0), (2.75, 5), (3.5, 7)]

    for b in range(bars):
        deg = prog[b % len(prog)]
        base = scale_degree(root, scale, deg)
        for pos, off in bass_hits:
            n = int(beat * 0.45 * SR)
            seg = _note(midi_hz(base + off), beat * 0.45, "pulse", 0.35) * exp_env(n, 0.11)
            _place(buf, (b * bar + pos * beat) * SR, seg * 0.34)
        for pos in (0.5, 1.5, 2.5, 3.5):
            n = int(beat * 0.32 * SR)
            stab = np.zeros(n)
            for k in (0, 2, 4):
                stab += _note(midi_hz(scale_degree(root, scale, deg + k, 1)), beat * 0.32, "pulse", 0.25)[:n]
            _place(buf, (b * bar + pos * beat) * SR, stab * exp_env(n, 0.07) * 0.16)
        for k in (0, 2):
            _place(buf, (b * bar + k * beat) * SR, _kick(0.78))
        for s in (1, 3):
            _place(buf, (b * bar + s * beat) * SR, _snare(rng.integers(1 << 30), 0.32))

    _close_loop(buf, total, root, scale, prog[(bars - 1) % len(prog)], bar, beat)
    return _fold_loop(buf, total)


MUSIC_PROFILES = {
    "arcade":  {"bpm_range": (110, 145), "centroid_hz": 2400, "energy": "high",   "moods": ["arcade", "retro", "runner", "shooter"]},
    "chill":   {"bpm_range": (75, 105),  "centroid_hz": 900,  "energy": "low",    "moods": ["chill", "puzzle", "calm", "sort"]},
    "tense":   {"bpm_range": (115, 145), "centroid_hz": 1700, "energy": "high",   "moods": ["tense", "survivor", "boss", "defense"]},
    "upbeat":  {"bpm_range": (105, 130), "centroid_hz": 2100, "energy": "medium", "moods": ["upbeat", "merge", "bright", "happy"]},
    "casual":  {"bpm_range": (95, 120),  "centroid_hz": 1400, "energy": "medium", "moods": ["casual", "puzzle", "sort", "merge", "idle"]},
    "action":  {"bpm_range": (128, 165), "centroid_hz": 2600, "energy": "high",   "moods": ["action", "racing", "fast", "runner", "combat"]},
    "fantasy": {"bpm_range": (90, 120),  "centroid_hz": 1500, "energy": "medium", "moods": ["fantasy", "rpg", "tower", "adventure"]},
    "funky":   {"bpm_range": (105, 128), "centroid_hz": 1900, "energy": "medium", "moods": ["funky", "idle", "hypercasual", "groovy"]},
}


def pick_sfx_recipe(match=None, tag=None, name=""):
    """Pick the closest built-in SFX recipe by semantic tag + acoustic measurement (centroid, duration, glide)."""
    match = match or {}
    tokens = set()
    for raw_t in (tag, name):
        if raw_t:
            for w in str(raw_t).lower().replace("-", "_").split("_"):
                if w:
                    tokens.add(w)
    want_c = match.get("centroid_hz")
    want_d = match.get("duration_s")
    want_g = match.get("glide")
    best_name, best_cost, best_why = "pop", 1e9, "default fallback"
    for rname, prof in SFX_PROFILES.items():
        cost = 0.0
        reasons = []
        rtags = set(prof["tags"]) | {rname}
        if tokens & rtags:
            cost -= 2.5
            reasons.append("tag match " + ",".join(sorted(tokens & rtags)))
        if want_c is not None and float(want_c) > 0:
            diff = abs(math.log2((prof["centroid_hz"] + 50.0) / (float(want_c) + 50.0)))
            cost += diff * 1.4
            reasons.append(f"centroid ~{prof['centroid_hz']} Hz")
        if want_d is not None and float(want_d) > 0:
            cost += abs(prof["duration_s"] - float(want_d)) * 2.0
        if want_g in ("up", "down", "flat") and prof["glide"] == want_g:
            cost -= 0.6
            reasons.append(f"glide {want_g}")
        elif want_g in ("up", "down") and prof["glide"] != want_g:
            cost += 0.6
        if cost < best_cost:
            best_name, best_cost = rname, cost
            best_why = "; ".join(reasons) if reasons else f"closest profile (~{prof['centroid_hz']} Hz)"
    return best_name, round(best_cost, 2), best_why


def pick_music_recipe(analysis=None, mood=None):
    """Pick the closest built-in BGM bed from `--analyse` metrics and/or mood hint."""
    analysis = analysis or {}
    bpm = (analysis.get("bpm_guess") or {}).get("bpm")
    cent = analysis.get("spectral_centroid_hz")
    onset = analysis.get("onset_rate_per_s")
    mood_toks = set(str(mood or "").lower().replace("-", "_").split("_")) - {""}
    best_name, best_cost = "upbeat", 1e9
    for rname, prof in MUSIC_PROFILES.items():
        cost = 0.0
        if mood_toks & (set(prof["moods"]) | {rname}):
            cost -= 3.0
        lo, hi = prof["bpm_range"]
        if bpm:
            mid = (lo + hi) / 2.0
            cost += abs(float(bpm) - mid) / 25.0
        if cent:
            cost += abs(math.log2((prof["centroid_hz"] + 100.0) / (float(cent) + 100.0))) * 1.2
        if onset is not None:
            want_e = "high" if onset >= 4.5 else "low" if onset <= 2.0 else "medium"
            if prof["energy"] != want_e:
                cost += 0.6
        if cost < best_cost:
            best_name, best_cost = rname, cost
    prof = MUSIC_PROFILES[best_name]
    pick_bpm = round(float(bpm), 1) if bpm else round(sum(prof["bpm_range"]) / 2.0)
    pick_mode = "minor" if best_name in ("arcade", "tense", "action", "fantasy") else "major"
    return {"recipe": best_name, "bpm": pick_bpm, "mode": pick_mode,
            "reason": f"best match for bpm={bpm or 'auto'}, centroid={cent or 'auto'} Hz, mood={mood or 'auto'}"}


def fetch_sfx_pack(url, out_dir, *, local_file=None):
    """Download & unpack an inline-base64 SFX audition page (e.g. https://sfx-audition-ab.page.tuber.cc/)
    into a local reusable library folder with catalog.json + MP3 files."""
    import base64
    import re
    import urllib.request

    out = Path(out_dir).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    if local_file is not None:
        html = Path(local_file).read_text(encoding="utf-8", errors="replace")
    else:
        req = urllib.request.Request(url, headers={"User-Agent": "playable-ad-forge/1.0"})
        with urllib.request.urlopen(req, timeout=90) as resp:
            html = resp.read().decode("utf-8", "replace")
    m = re.search(r"const\s+ITEMS\s*=\s*(\[.*?\]);", html, re.S)
    if not m:
        raise SystemExit(f"could not find `const ITEMS = [...]` in {url}")
    items = json.loads(m.group(1))
    catalog = []
    for it in items:
        src = it.get("synth_src") or ""
        if not src.startswith("data:audio/") or "," not in src:
            continue
        raw_bytes = base64.b64decode(src.split(",", 1)[1])
        safe_id = re.sub(r"[^\w.-]+", "_", str(it.get("id") or it.get("name") or len(catalog)))
        fname = f"{safe_id}.mp3"
        (out / fname).write_bytes(raw_bytes)
        catalog.append({
            "id": it.get("id"),
            "name": it.get("name", ""),
            "category": it.get("category", ""),
            "desc": it.get("desc", ""),
            "dur": it.get("dur"),
            "file": fname,
            "source_url": url,
        })
    (out / "catalog.json").write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return catalog


def _load_audio_file(path):
    """Decode any local audio file (mp3/wav/ogg) to 44.1 kHz mono float64 via ffmpeg."""
    cmd = [ffmpeg_bin(), "-v", "error", "-y", "-i", str(path),
           "-vn", "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"]
    proc = run_tool(cmd, capture_output=True)
    if proc.returncode != 0:
        return None
    x = np.frombuffer(proc.stdout, dtype=np.float32).astype(np.float64)
    return x if len(x) else None


def match_library_file(lib_dir, spec):
    """Search a local audio library dir (catalog.json or plain wav/mp3/ogg files) by tag/name/duration."""
    if not lib_dir:
        return None, None
    lib = Path(lib_dir).expanduser().resolve()
    if not lib.is_dir():
        return None, None
    queries = []
    for key in ("library_query", "tag", "name"):
        val = spec.get(key)
        if val:
            queries.extend(w for w in str(val).lower().replace("-", "_").split("_") if len(w) >= 2)
    if not queries:
        return None, None
    want_dur = (spec.get("match") or {}).get("duration_s")
    cat_path = lib / "catalog.json"
    entries = []
    if cat_path.is_file():
        try:
            for e in json.loads(cat_path.read_text(encoding="utf-8")):
                p = lib / e.get("file", "")
                if p.is_file():
                    hay = f"{e.get('id','')} {e.get('name','')} {e.get('category','')} {e.get('desc','')}".lower()
                    entries.append((p, hay, e.get("dur")))
        except Exception:
            pass
    if not entries:
        for ext in ("*.wav", "*.mp3", "*.ogg"):
            for p in sorted(lib.glob(ext)):
                entries.append((p, p.stem.lower(), None))
    best_p, best_score = None, 0.0
    for p, hay, dur in entries:
        score = sum(2.0 for q in queries if q in hay)
        if score <= 0:
            continue
        if want_dur and dur:
            score -= min(1.5, abs(float(dur) - float(want_dur)))
        if score > best_score:
            best_p, best_score = p, score
    return best_p, (f"library:{best_p.name}" if best_p else None)


def _fold_loop(buf, total):
    """Trim to exactly `total` samples and add the release tail back onto the head.

    The buffer then flows from its end into its start with no discontinuity: a tail-fold loop. It is
    why the music needs no crossfade and no ffmpeg seam fix.
    """
    if len(buf) > total:
        tail = buf[total:]
        buf = buf[:total].copy()
        n = min(len(tail), total)
        buf[:n] += tail[:n]
    return buf


def _close_loop(buf, total, root_midi, scale, degree, bar, beat):
    """Bridge the end of the last bar into the loop point.

    Without this the last subdivision's envelope decays to silence a few tens of milliseconds before
    the bar line, so every repeat has a hole where the downbeat should be. A soft held root on the
    last beat, whose decay is allowed to run past `total` and is folded onto the head, keeps energy
    continuous across the seam and is what a looped bed normally does anyway.
    """
    n = int((beat * 1.0 + 0.45) * SR)            # rings past the bar line by 0.45 s
    m = scale_degree(root_midi, scale, degree, 1)
    start = int((total - beat * SR))
    for midi, amp, voice in ((m, 0.34, "tri"), (m - 12, 0.30, "sine"), (m + 12, 0.16, "tri")):
        seg = _note(midi_hz(midi), n / SR, voice) * adsr_env(n, 0.02, 0.18, 0.45, 0.30)
        _place(buf, start, seg * amp)
    return buf


# ── rendering ───────────────────────────────────────────────────────────────────────────────

CUSTOM_LIMITS = {
    # kind: (min_s, max_s, warn_above_s)
    "sfx": (0.03, 3.0, 2.5),
    "music": (4.0, 120.0, 90.0),
}


class DSP:
    """The primitives shipped to a custom renderer, so it does not reimplement (or get wrong) them.

    Attributes: SR, rng (seeded per name, for reproducible noise), and every helper below. A custom
    file uses `dsp.sine`, `dsp.exp_env`, `dsp.reverb` and so on, never `np.random` directly, or the
    render stops being reproducible.
    """

    SR = SR
    # oscillators
    t_axis = staticmethod(t_axis)
    phase = staticmethod(phase)
    freq_curve = staticmethod(freq_curve)
    sine = staticmethod(sine)
    additive_pulse = staticmethod(additive_pulse)
    soft_saw = staticmethod(soft_saw)
    triangle = staticmethod(triangle)
    fm = staticmethod(fm)
    # noise and filters
    noise = staticmethod(noise)
    lowpass = staticmethod(lowpass)
    highpass = staticmethod(highpass)
    bandpass = staticmethod(bandpass)
    sweep_filter = staticmethod(sweep_filter)
    # envelopes and space
    exp_env = staticmethod(exp_env)
    adsr_env = staticmethod(adsr_env)
    reverb = staticmethod(reverb)
    fade_tail = staticmethod(fade_tail)
    normalize = staticmethod(normalize)
    # pitch
    midi_hz = staticmethod(midi_hz)
    key_root_midi = staticmethod(key_root_midi)
    scale_degree = staticmethod(scale_degree)
    SCALES = SCALES

    def __init__(self, rng):
        self.rng = rng

    def noise_samples(self, n, kind="white"):
        """Noise from the seeded stream: the reproducible replacement for np.random inside a custom file."""
        return noise(n, self.rng.integers(1 << 30), kind)


def analyse_recording(root, rel_path, max_s=45.0):
    """Measure a recording's audio so a new bed and new effects can be written to match it.

    This reads the clip; it never copies samples into an asset. A gameplay capture has its music and
    its sound effects mixed into one track, so lifting a "music" stretch also lifts every gate, pop
    and clink that happened during it. There is no reliable way to separate them here, so the clip is
    treated as a reference for *character* only: tempo, key, brightness and level, which this function
    reports and `recipe` or `custom` then reproduce from scratch.

    Returns a dict the agent can read and put in analysis/: bpm guess with its confidence, the
    spectral centroid (how bright the mix is), loudness, whether the track is clipped, a rough
    low/mid/high energy split, and the onset rate (events per second, a hint at how busy the SFX are).
    """
    p = Path(rel_path)
    if not p.is_absolute():
        p = (root / p) if (root / p).is_file() else p
    if not p.is_file():
        raise SystemExit(f"recording: no such file {rel_path!r}")
    cmd = [ffmpeg_bin(), "-v", "error", "-y", "-i", str(p),
           "-vn", "-t", f"{float(max_s):.3f}", "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"]
    proc = run_tool(cmd, capture_output=True)
    if proc.returncode != 0:
        err = (proc.stderr or b"").decode("utf-8", "replace")
        if "does not contain any stream" in err or "matches no streams" in err:
            return {"has_audio": False, "reason": "the clip has no audio track"}
        raise SystemExit(f"ffmpeg could not read audio from {p.name}: {err[:300]}")
    x = np.frombuffer(proc.stdout, dtype=np.float32).astype(np.float64)
    if not len(x) or float(np.max(np.abs(x))) < 1e-4:
        return {"has_audio": False, "reason": "the audio track is silent"}

    peak = float(np.max(np.abs(x)))
    cent = spectral_centroid(x)
    low, mid, high = band_energy_split(x)
    transients = separate_bed_events(find_transients(x), x)
    for ev in transients:
        if ev.get("role") == "effect":
            rec, _, why = pick_sfx_recipe(ev)
            ev["recommended_recipe"] = {"recipe": rec, "reason": why}
    bpm_info = estimate_bpm(x)
    orate = onset_rate(x)
    info = {
        "has_audio": True,
        "duration_analysed_s": round(len(x) / SR, 2),
        "peak_db": round(20 * math.log10(max(peak, 1e-9)), 1),
        "mean_db": round(20 * math.log10(max(float(np.sqrt(np.mean(x ** 2))), 1e-9)), 1),
        "clipped": bool(peak >= 0.999),
        "spectral_centroid_hz": round(cent),
        "energy_low_mid_high": [round(low, 3), round(mid, 3), round(high, 3)],
        "onset_rate_per_s": round(orate, 2),
        "transients": transients,
        "bpm_guess": bpm_info,
    }
    info["recommended_music"] = pick_music_recipe(info)
    info["note"] = (
        "reference only: this is a mixed track of the game's music AND its sound effects. "
        "Use recommended_music / recommended_recipe (or recipe: 'auto' / custom / CC0 library) "
        "instead of lifting samples from the clip."
    )
    return info


def dominant_hz(x, sr=SR, min_hz=60.0, max_hz=8000.0):
    """The strongest spectral peak and its frequency: the tone a hit is actually playing.

    Returns `(hz, magnitude)`; `(0.0, 0.0)` when the window is too short or silent. Parabolic
    interpolation around the peak bin keeps it usable at low frequencies, where an FFT bin is wide.
    """
    n = len(x)
    if n < 64:
        return 0.0, 0.0
    window = x * np.hanning(n)
    spec = np.abs(np.fft.rfft(window))
    freqs = np.fft.rfftfreq(n, 1 / sr)
    band = (freqs >= min_hz) & (freqs <= max_hz)
    if not band.any():
        return 0.0, 0.0
    idx = np.flatnonzero(band)
    k = int(idx[int(np.argmax(spec[band]))])
    mag = float(spec[k])
    if mag <= 1e-9:
        return 0.0, 0.0
    if 0 < k < len(spec) - 1:
        a, b, c = spec[k - 1], spec[k], spec[k + 1]
        denom = (a - 2 * b + c)
        shift = 0.5 * (a - c) / denom if abs(denom) > 1e-12 else 0.0
        hz = float(freqs[k] + shift * (freqs[1] - freqs[0]))
    else:
        hz = float(freqs[k])
    return max(0.0, hz), mag


def spectral_centroid(x, sr=SR):
    """The mix's centre of mass in Hz: a proxy for whether a game's audio is bright or warm."""
    if len(x) < 2048:
        return 0.0
    mono = x - float(np.mean(x))
    spec = np.abs(np.fft.rfft(mono * np.hanning(len(mono))))
    freqs = np.fft.rfftfreq(len(mono), 1 / sr)
    total = float(spec.sum())
    return float((spec * freqs).sum() / total) if total > 0 else 0.0


def band_energy_split(x, sr=SR):
    """Share of energy below 250 Hz, between 250 and 2500, and above 2500."""
    if len(x) < 2048:
        return 0.0, 0.0, 0.0
    spec = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2
    freqs = np.fft.rfftfreq(len(x), 1 / sr)
    total = float(spec.sum()) or 1.0
    return (float(spec[freqs < 250].sum() / total),
            float(spec[(freqs >= 250) & (freqs < 2500)].sum() / total),
            float(spec[freqs >= 2500].sum() / total))


def onset_rate(x, sr=SR):
    """Transients per second: a busy arcade game reads ~4-8, a calm puzzle ~1-3."""
    if len(x) < int(0.5 * sr):
        return 0.0
    return float(len(find_transients(x, sr))) / (len(x) / sr)


def find_transients(x, sr=SR, max_events=12, window=0.45, floor_s=0.03):
    """The individual hits in a recording, each with the numbers a recipe needs to imitate it.

    `--analyse` used to average the whole clip, which is the wrong statistic for sound effects: an
    average over ten seconds of mixed music and hits describes neither, and a single global centroid
    cannot say whether a coin is bright or a thud is dull. So the clip is cut at its transients and
    each one is measured on its own: when it starts, how long it rings, how bright it is, its peak,
    and which way its pitch moves.

    Returns a list of dicts, loudest first, capped at `max_events`. An event is a rise in the onset
    envelope above the clip's own threshold, and its window runs until the envelope falls back below
    a tenth of that peak or `window` seconds pass.
    """
    if len(x) < int(0.12 * sr):
        return []
    hop_s = 0.010
    hop = int(hop_s * sr)
    frames = len(x) // hop
    if frames < 8:
        return []
    env = np.array([np.sqrt(np.mean(x[i * hop:(i + 1) * hop] ** 2)) for i in range(frames)])
    flux = np.maximum(np.diff(env), 0.0)
    # A short percussive effect can have its whole attack inside the first 10 ms bucket: the envelope
    # then only ever falls, `np.diff` is all negative, and a flux-based gate rejects the clip outright
    # (this is why `pop`, `tap` and `jump` measured as "no transients"). For a short clip the onset is
    # the loudest point, so check that instead of an increase.
    short_clip = len(x) < int(1.0 * sr)
    if short_clip:
        if float(env.max()) < 1e-5:
            return []
    elif not flux.size or float(flux.max()) < 1e-5:
        return []
    # A single isolated effect is all attack and decay, so a threshold built from its own mean and
    # standard deviation sits above every onset and nothing is detected. For a clip this short the
    # answer is simply "the hit at the start": measure it from sample 0 instead of hunting for peaks.
    if len(x) < int(1.0 * sr):
        head = env[: max(3, len(env) // 4)]
        if len(head) and float(head.max()) >= 0.5 * float(env.max()):
            peaks = [0]
        else:
            peaks = [int(np.argmax(env))]
    else:
        # A fixed multiple of the standard deviation is too permissive on a clip that also has music:
        # it fires on the bed's own swells and then reports a centroid of 0 for a slice that is mostly
        # silence. Require the onset to be a real step up from the local level as well.
        thresh = max(float(flux.mean() + 1.5 * flux.std()), 0.02 * float(env.max()))
        peaks = []
        for i in range(1, len(flux) - 1):
            if flux[i] <= thresh or flux[i] < flux[i - 1] or flux[i] < flux[i + 1]:
                continue
            # local rise: the envelope must climb by a real margin, not drift
            before = float(env[max(0, i - 3):i + 1].mean())
            after = float(env[i:min(len(env), i + 3)].mean())
            if before > 1e-6 and after / before < 1.6:
                continue
            peaks.append(i)

    # keep one event per cluster: a single hit often trips two adjacent buckets, and a decaying
    # effect (a fail jingle with two notes) can trip a later one. Merge anything within 250 ms.
    merged, last = [], -999.0
    for i in peaks:
        if i * hop_s - last <= 0.25:
            continue
        merged.append(i)
        last = i * hop_s
    peaks = merged

    events = []
    for i in peaks:
        # flux[i] is the rise from frame i to i+1, so a detected peak means the hit sits at frame
        # i+1; slice from i there or the window opens on the 10 ms of silence before the transient.
        # The short-clip path already starts at the hit, so it must not shift.
        hit_i = i if short_clip else i + 1
        start_s = hit_i * hop_s
        start_i = max(0, int(start_s * sr))
        seg = x[start_i: start_i + int(window * sr)]
        if len(seg) < int(floor_s * sr):
            continue
        body_peak = float(np.max(np.abs(seg)))
        if body_peak < 1e-4:
            continue
        # ring time: from the hit until the envelope stays under a tenth of its own peak
        env_seg = np.array([np.sqrt(np.mean(seg[j * hop:(j + 1) * hop] ** 2))
                            for j in range(max(1, len(seg) // hop))])
        if not len(env_seg) or float(env_seg.max()) < 1e-6:
            continue
        peak_env = float(env_seg.max())
        below = np.flatnonzero(env_seg < peak_env * 0.10)
        decay_s = float(below[0] * hop_s) if len(below) else float(window)
        decay_s = max(floor_s, min(window, decay_s))
        body = seg[:int(decay_s * sr)]
        if len(body) < int(floor_s * sr):
            continue
        cent = spectral_centroid(body, sr)
        # Pitch direction from the dominant frequency, not from a band centroid. A recipe like
        # `pickup` is two stacked notes, so segment centroids averaged across both notes read "flat"
        # (ratio 0.96) while the sound clearly sweeps up. The peak bin of an early window against a
        # late one follows the tone itself.
        f_early = dominant_hz(body[: max(64, min(len(body), int(0.030 * sr)))], sr)
        f_late = dominant_hz(body[-max(64, min(len(body), int(0.030 * sr))):], sr)
        if f_early[0] and f_late[0]:
            ratio = (f_late[0] + 1.0) / (f_early[0] + 1.0)
        else:
            c_early = spectral_centroid(body[: max(1, len(body) // 3)], sr)
            c_late = spectral_centroid(body[-max(1, len(body) // 3):], sr)
            ratio = (c_late + 1.0) / (c_early + 1.0)
        glide = "up" if ratio > 1.25 else "down" if ratio < 0.8 else "flat"
        low, mid, high = band_energy_split(body, sr)
        events.append({
            "at_s": round(start_s, 2),
            "duration_s": round(decay_s, 2),
            "peak_db": round(20 * math.log10(max(body_peak, 1e-9)), 1),
            "centroid_hz": round(cent),
            "glide": glide,
            "glide_ratio": round(ratio, 2),
            "pitch_hz": [round(f_early[0]) if f_early[0] else None,
                         round(f_late[0]) if f_late[0] else None],
            "energy_low_mid_high": [round(low, 2), round(mid, 2), round(high, 2)],
            "bright": bool(cent > 2500),
        })
    events.sort(key=lambda e: -e["peak_db"])
    return events[:max_events]


def separate_bed_events(events, x=None, sr=SR):
    """Label measured transients `effect` or `bed` by how far each stands above the clip's own floor.

    Beat alignment does not work: a designer dropping effects on the beat (or a test clip placing them
    at whole seconds) puts them on the grid too, so position alone cannot tell a snare from a coin.
    Loudness does: a bed's kick sits at a steady level with every other beat, while a game's effect is
    a one-off spike well above the surrounding music. So each event's peak is compared with the clip's
    median level, and the ones that stand clear are the effects.

    `x` is optional so the labelling degrades to "all effects" rather than failing.
    """
    if not events:
        return events
    if x is None or not len(x):
        for e in events:
            e["role"] = "effect"
            e["role_reason"] = "no signal available to compare against; treated as an effect"
        return events
    floor_db = 20 * math.log10(max(float(np.median(np.abs(x))), 1e-9))
    lifts_sorted = sorted(e["peak_db"] - floor_db for e in events)
    # Split by structure, not by a fixed dB constant. A mixed clip has a tight low cluster (the bed's
    # steady beats, all within a couple of dB of each other) and a looser high group (effects at
    # different levels). The old rule required a 6 dB gap and an 8 dB group-mean difference, which a
    # real mixed clip failed at 4.7 dB — so every beat was kept as an effect and the ad reproduced
    # the metronome. What actually distinguishes them is that the low cluster is *uniform*.
    cut = None
    best = None
    n = len(lifts_sorted)
    for i in range(1, n):
        lo, hi = lifts_sorted[:i], lifts_sorted[i:]
        if len(lo) < 2 or len(hi) < 1:
            continue
        spread_lo = lo[-1] - lo[0]
        gap = hi[0] - lo[-1]
        # a bed cluster is tight (small internal spread) and separated from the effects by more than
        # its own spread; score by how cleanly both hold
        if gap <= 1.5 or spread_lo > max(4.0, gap * 1.6):
            continue
        mean_gap = (sum(hi) / len(hi)) - (sum(lo) / len(lo))
        score = gap + mean_gap - spread_lo
        if best is None or score > best[0]:
            best = (score, (lo[-1] + hi[0]) / 2.0)
    if best is not None:
        cut = best[1]
    for e in events:
        lift = e["peak_db"] - floor_db
        e["lift_above_median_db"] = round(lift, 1)
        e["role"] = "effect" if (cut is None or lift >= cut) else "bed"
        e["role_reason"] = (
            f"{lift:.0f} dB above the clip's median level; "
            + ("treated as an effect" if cut is None
               else f"split at {cut:.0f} dB ({'effect' if lift >= cut else 'bed'})"))
    if cut is None:
        # One cluster means the analysis could not tell the two apart, which on a music-only clip is
        # the right answer: there is nothing standing out to imitate. Say that instead of leaving the
        # caller to assume all twelve are effects worth copying.
        spread = (max(lifts_sorted) - min(lifts_sorted)) if lifts_sorted else 0.0
        note = ("every transient sits within "
                f"{spread:.0f} dB of the others, so nothing stands clear of the mix. "
                "If this clip has no sound effects, that is correct and there is nothing to copy. "
                "If it does, re-run with --motion-box or trim to the moment the effect fires.")
        for e in events:
            e["role_note"] = note
    return events


def estimate_bpm(x, sr=SR):
    """Tempo by scoring candidate beat grids against the onset envelope.

    Autocorrelation alone kept failing here: a bed whose kick lands on every beat correlates just as
    well at half and double tempo, so 90 read as 180 and 160 as 80. This tries each tempo in range,
    builds the beat grid it implies, and keeps the one whose grid actually lands on onset energy.
    `confidence` is how far the winner beats a random grid, so a mixed track with a loud SFX pulse
    reports low confidence instead of a confident wrong answer.
    """
    if len(x) < int(4.0 * sr):
        return {"bpm": None, "confidence": 0.0, "reason": "clip under 4 s: too short to estimate tempo"}
    hop_s = 0.010
    hop = int(hop_s * sr)
    frames = len(x) // hop
    if frames < 32:
        return {"bpm": None, "confidence": 0.0, "reason": "clip too short to estimate tempo"}
    env = np.array([np.sqrt(np.mean(x[i * hop:(i + 1) * hop] ** 2)) for i in range(frames)])
    flux = np.maximum(np.diff(env), 0)
    if float(flux.std()) < 1e-6:
        return {"bpm": None, "confidence": 0.0, "reason": "no clear pulse in the track"}
    flux = np.convolve(flux, np.ones(3) / 3, mode="same")
    flux = flux / (float(flux.sum()) or 1.0)

    duration = frames * hop_s
    best = (None, -1.0)
    for bpm in np.arange(70.0, 181.0, 0.5):
        period = 60.0 / bpm
        score = 0.0
        for phase in (0.0, 0.5):
            t = phase * period
            hits = 0.0
            while t < duration:
                i = int(t / hop_s)
                if 0 <= i < len(flux):
                    hits += float(flux[i])
                t += period
            score = max(score, hits)
        if score > best[1]:
            best = (float(bpm), score)

    if best[0] is None:
        return {"bpm": None, "confidence": 0.0, "reason": "no candidate tempo scored"}
    bpm, score = best

    # Doubling is legitimate (a 90 BPM groove with eighth-note hats really does accent 180), but only
    # when the off-beats carry their own energy. Check the midpoint between two beats: if it is as
    # strong as the beat, report the double; if it is not, halve back, because the true pulse is the
    # slower one and the fast fit was just catching the same hits twice.
    def grid_energy(at_bpm, phase):
        period = 60.0 / at_bpm
        t = phase * period
        total = 0.0
        while t < duration:
            i = int(t / hop_s)
            if 0 <= i < len(flux):
                total += float(flux[i])
            t += period
        return total

    if bpm > 100:
        half = bpm / 2.0
        if half >= 70:
            on = grid_energy(bpm, 0.0)
            off = grid_energy(bpm, 0.5)
            # off-beat strength relative to the on-beat: a true double has strong off-beats
            if on > 0 and off / on < 0.35:
                bpm = half

    beats = duration / (60.0 / bpm)
    # `flux` is normalised to sum 1 across all frames, so a blind grid that probes `beats` single
    # buckets catches on average beats/frames of the total. That is the fair baseline, and the fitted
    # grid's share is `score`; the ratio is how many times better than blind the fit is.
    baseline = min(1.0, beats * hop_s / max(duration, 1e-9))
    ratio = score / max(baseline, 1e-9)
    # 1.0 is blind. A few times better is already a firm fit; 4x or more on a clean bed is typical.
    # Map 1..4 onto 0..1 and clamp, so the number reads as "how sure", not as a raw statistic.
    confidence = max(0.0, min(1.0, (ratio - 1.0) / 3.0))
    return {"bpm": round(bpm, 1), "confidence": round(confidence, 2),
            "reason": "beat-grid fit against the onset envelope, off-beat check for double-time; "
                      "a loud SFX pulse can still mislead it"}


def load_custom(root, rel_path):
    """Import a custom renderer from inside the project.

    Constrained to the project directory: an absolute path or a `..` escape is refused, so a spec
    cannot pull code from elsewhere on the machine. The module must define
    `render(params, dsp) -> 1-D float array`.
    """
    import importlib.util

    root = Path(root).resolve()
    p = (root / rel_path).resolve()
    try:
        p.relative_to(root)
    except ValueError:
        raise SystemExit(f"custom renderer must live inside the project: {rel_path!r}")
    if not p.is_file():
        raise SystemExit(f"custom renderer not found: {p}")
    mod_name = "pa_custom_" + format(zlib.crc32(str(p).encode("utf-8")), "08x")
    spec = importlib.util.spec_from_file_location(mod_name, p)
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except Exception as exc:
        raise SystemExit(f"custom renderer {rel_path!r} failed to import: {type(exc).__name__}: {exc}")
    fn = getattr(mod, "render", None)
    if not callable(fn):
        raise SystemExit(f"custom renderer {rel_path!r} must define render(params, dsp)")
    return fn


def validate_custom(x, label, kind):
    """Refuse a custom render that cannot ship.

    A generated file that is silent, non-finite, too short, too long or clipped would otherwise sail
    through prep_assets and reach the end card sounding broken, so it is checked here where the
    message can name the file and the reason.
    """
    x = np.asarray(x, dtype=np.float64)
    if x.ndim != 1:
        raise SystemExit(f"{label}: render must return a 1-D array, got shape {x.shape}")
    if not len(x):
        raise SystemExit(f"{label}: render returned an empty array")
    if not np.all(np.isfinite(x)):
        raise SystemExit(f"{label}: render returned NaN or inf")
    dur = len(x) / SR
    lo, hi, warn = CUSTOM_LIMITS[kind]
    if dur < lo:
        raise SystemExit(f"{label}: {dur:.3f}s is shorter than the {lo}s minimum for a {kind}")
    if dur > hi:
        raise SystemExit(f"{label}: {dur:.2f}s exceeds the {hi}s maximum for a {kind}")
    peak = float(np.max(np.abs(x)))
    if peak < 1e-4:
        raise SystemExit(f"{label}: render is silent (peak {peak:.6f})")
    notes = []
    if peak > 1.0:
        notes.append(f"peak {peak:.2f} before normalize: will be scaled to -1.4 dBFS")
    dc = float(np.mean(x))
    if abs(dc) > 0.02:
        notes.append(f"DC offset {dc:+.3f}: removed on write")
    if dur > warn:
        notes.append(f"{dur:.1f}s is long for a {kind}; check it is not a duplicate of the music bed")
    return notes


def write_wav(path, x, peak_db=-1.4):
    """16-bit mono WAV. No dither: at -1.4 dBFS the truncation sits far below the noise floor.

    A DC offset is removed here rather than only reported: FM and asymmetric waveforms carry a small
    one, and left in it steals headroom and can thump when a sound starts.
    """
    x = np.asarray(x, dtype=np.float64)
    if len(x):
        x = x - float(np.mean(x))
    x = normalize(x, peak_db)
    pcm = np.clip(np.round(x * 32767.0), -32768, 32767).astype("<i2")
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())
    return path.stat().st_size


def shape_sfx(x, spec):
    """Bend a rendered effect toward a measured transient, without touching the recipe itself.

    A recipe hard-codes its own decay and brightness, and rewriting twenty of them would be a large,
    risky edit. Instead the measurement from `--analyse` is applied here as a small set of
    post-processes, so `{"recipe": "pop", "match": {"duration_s": 0.09, "bright": false}}` imitates a
    recording's hit while the recipe keeps its identity:

    - `duration_s` trims (or, with `tail`, holds) the body to the measured ring time;
    - `decay` reshapes the envelope toward the measured one, faster or slower;
    - `bright` filters the top off a dull hit, or lifts it on a bright one;
    - `glide` cannot be applied after the fact, so it is reported rather than faked.
    """
    m = spec.get("match") or {}
    if not m or not len(x):
        return x
    sr = SR
    x = np.asarray(x, dtype=np.float64).copy()

    if m.get("decay") is not None:
        try:
            factor = float(m["decay"])
        except (TypeError, ValueError):
            factor = 1.0
        if factor != 1.0 and len(x) > 8:
            # exponentiate the existing envelope: >1 decays faster, <1 slower
            env = np.abs(x)
            smooth = np.convolve(env, np.ones(64) / 64, mode="same") + 1e-9
            gain = (smooth / smooth.max()) ** (factor - 1.0)
            x = x * np.clip(gain, 0.0, 4.0)
            x = x / max(float(np.max(np.abs(x))), 1e-9)

    if m.get("duration_s") is not None:
        try:
            want = max(0.03, float(m["duration_s"]))
        except (TypeError, ValueError):
            want = len(x) / sr
        target_n = int(want * sr)
        if target_n < len(x):
            x = fade_tail(x[:target_n], 8.0)
        elif m.get("tail"):
            x = np.concatenate([x, np.zeros(target_n - len(x))])
            x = fade_tail(x, 8.0)

    if m.get("bright") is not None:
        try:
            bright = bool(m["bright"])
        except (TypeError, ValueError):
            bright = None
        if bright is False:
            x = lowpass(x, 3200)
        elif bright is True:
            # Add a top-band copy scaled to the signal. This is a modest lift by design: a recipe
            # whose energy is low (a bell, a thud) has almost nothing above 2 kHz to amplify, and
            # forcing it just raises the noise floor and thins the tail. When the measured hit is
            # much brighter than the recipe can reach, the note below says so and points at a
            # brighter recipe instead of pretending the match succeeded.
            top = bandpass(x, 2000, 9000)
            x = x + 0.8 * top
            x = x - float(np.mean(x))
            x = x / max(float(np.max(np.abs(x))), 1e-9)

    return x


def render_sfx(spec, root=None, lib_dir=None):
    if spec.get("custom"):
        if root is None:
            raise SystemExit("a custom sfx needs the project dir to resolve its module")
        fn = load_custom(root, spec["custom"])
        dsp = DSP(np.random.default_rng(int(spec.get("seed", stable_seed(spec["name"])))))
        try:
            x = fn(dict(spec), dsp)
        except SystemExit:
            raise
        except Exception as exc:
            raise SystemExit(f"{spec['name']}: custom renderer raised {type(exc).__name__}: {exc}")
        notes = validate_custom(x, spec["name"], "sfx")
        for n in notes:
            print(f"  note [{spec['name']}]: {n}")
        return fade_tail(np.asarray(x, dtype=np.float64), 5.0), f"custom:{spec['custom']}"

    recipe = spec.get("recipe", "auto")
    if recipe == "auto":
        lib_path, lib_origin = match_library_file(lib_dir, spec)
        if lib_path:
            x = _load_audio_file(lib_path)
            if x is not None:
                x = shape_sfx(x, spec)
                return fade_tail(x, 5.0), lib_origin
        picked, _, why = pick_sfx_recipe(spec.get("match"), tag=spec.get("tag"), name=spec.get("name", ""))
        print(f"  auto [{spec['name']}]: picked recipe '{picked}' ({why})")
        recipe = picked
        origin = f"auto:{picked}"
    else:
        origin = recipe

    fn = SFX_RECIPES[recipe]
    seed = int(spec.get("seed", stable_seed(spec["name"])))
    x = fn(float(spec.get("pitch", 1.0)), np.random.default_rng(seed))
    x = shape_sfx(x, spec)

    # Report where a match could not actually follow the measurement, rather than implying success.
    m = spec.get("match") or {}
    if m.get("centroid_hz") is not None and len(x):
        got = spectral_centroid(x)
        want = float(m["centroid_hz"])
        if want > 0 and abs(got - want) / want > 0.35:
            alt, _, why = pick_sfx_recipe(m, tag=spec.get("tag"), name=spec.get("name", ""))
            print(f"  note [{spec['name']}]: measured {want:.0f} Hz but '{recipe}' sits at "
                  f"{got:.0f} Hz; closest recipe in library is '{alt}' ({why})")
    if m.get("glide") in ("up", "down"):
        prof = SFX_PROFILES.get(recipe, {})
        if prof.get("glide") != m["glide"]:
            alt, _, _ = pick_sfx_recipe(m, tag=spec.get("tag"), name=spec.get("name", ""))
            print(f"  note [{spec['name']}]: recording glides {m['glide']} while '{recipe}' is "
                  f"{prof.get('glide', 'unknown')}; consider '{alt}' or recipe: 'auto'")
    return fade_tail(x, 5.0), origin


def render_music(spec, root=None):
    if spec.get("custom"):
        if root is None:
            raise SystemExit("a custom music bed needs the project dir to resolve its module")
        fn = load_custom(root, spec["custom"])
        dsp = DSP(np.random.default_rng(int(spec.get("seed", stable_seed(spec["name"])))))
        try:
            x = fn(dict(spec), dsp)
        except SystemExit:
            raise
        except Exception as exc:
            raise SystemExit(f"{spec['name']}: custom renderer raised {type(exc).__name__}: {exc}")
        notes = validate_custom(x, spec["name"], "music")
        jump = abs(float(x[-1]) - float(x[0])) if len(x) > 1 else 0.0
        if jump > 0.05:
            notes.append(f"loop_jump {jump:.3f}: the end does not meet the start, so looping will click. "
                         "Render whole bars and fold the tail onto the head, as the built-in beds do")
        for n in notes:
            print(f"  note [{spec['name']}]: {n}")
        return np.asarray(x, dtype=np.float64), f"custom:{spec['custom']}"

    recipe = spec.get("recipe", "auto")
    spec = dict(spec)
    if recipe == "auto":
        rec = pick_music_recipe(spec.get("match"), mood=spec.get("mood"))
        recipe = rec["recipe"]
        spec.setdefault("bpm", rec["bpm"])
        spec.setdefault("mode", rec["mode"])
        print(f"  auto [{spec['name']}]: picked music bed '{recipe}' ({rec['reason']})")
        origin = f"auto:{recipe}"
    else:
        origin = recipe

    fn = MUSIC_RECIPES[recipe]
    seed = int(spec.get("seed", stable_seed(spec["name"])))
    p = {
        "bpm": float(spec.get("bpm", 112)),
        "bars": int(spec.get("bars", 8)),
        "key": spec.get("key", "A"),
        "mode": spec.get("mode", "minor"),
        "octave": int(spec.get("octave", 2)),
        "energy": spec.get("energy", "high"),
        "progression": list(spec.get("progression", [0, 5, 3, 4])),
    }
    if p["mode"] not in SCALES:
        raise SystemExit(f"unknown mode {p['mode']!r}; use one of {sorted(SCALES)}")
    # No fade here: _fold_loop already makes the end flow into the start, and any ramp would dip the
    # loop point to silence, which reads as a pump on every repeat.
    return fn(p, np.random.default_rng(seed)), origin


def measure(path):
    """The same numbers asset_inventory.py reports, so a render can be checked without a second run."""
    with wave.open(str(path), "rb") as w:
        n = w.getnframes()
        raw = np.frombuffer(w.readframes(n), dtype="<i2").astype(np.float64) / 32768.0
    if not n:
        return {"duration_s": 0.0, "peak_db": -120.0, "mean_db": -120.0,
                "silent_start": True, "silent_end": True, "loop_jump": 0.0}
    dur = n / SR
    db = lambda v: round(20 * math.log10(max(float(v), 1e-9)), 1)  # noqa: E731
    w5 = max(1, int(SR * 0.05))
    return {
        "duration_s": round(dur, 3),
        "peak_db": db(np.max(np.abs(raw))),
        "mean_db": db(np.sqrt(np.mean(raw ** 2))),
        "silent_start": bool(np.max(np.abs(raw[:w5])) < 0.003),
        "silent_end": bool(np.max(np.abs(raw[-w5:])) < 0.003),
        "loop_jump": round(abs(float(raw[-1]) - float(raw[0])), 5),
    }


DEFAULT_SPEC = {
    "sfx": [
        {"name": "pop", "recipe": "pop"},
        {"name": "payoff", "recipe": "clash"},
        {"name": "win", "recipe": "win"},
        {"name": "fail", "recipe": "fail"},
    ],
    "music": [
        {"name": "music", "recipe": "arcade", "bpm": 112, "bars": 8, "key": "A", "mode": "minor"},
    ],
}


def spec_from_analysis(info, limit=6):
    """Turn an `--analyse` result into a renderable spec, so replication is the default path.

    Before this, `--analyse` printed numbers and the agent had to hand-write a spec from them; in
    practice that step was skipped and builds shipped the template's default sounds instead of the
    recording's character. This writes the spec directly: every `effect` transient becomes an SFX
    entry with the recipe the analysis already recommended plus its `match` measurement, and the
    music bed comes from `recommended_music` with the measured tempo.

    Slots are named by what the sound is for, not by its timestamp, because a playable needs
    `pop`/`pickup`/`win` to bind to game events, and a role name is what the game code calls.
    """
    sfx, used = [], set()
    for ev in info.get("transients", []):
        if ev.get("role") != "effect":
            continue
        rec = (ev.get("recommended_recipe") or {}).get("recipe")
        if not rec:
            continue
        # name the slot from the recipe's own role, which already matches the game's vocabulary
        name = rec
        n = 2
        while name in used:
            name = f"{rec}{n}"
            n += 1
        used.add(name)
        sfx.append({
            "name": name,
            "recipe": rec,
            "match": {"duration_s": ev.get("duration_s"), "centroid_hz": ev.get("centroid_hz"),
                      "glide": ev.get("glide")},
        })
        if len(sfx) >= limit:
            break
    # a playable always needs an ending pair, even when the recording never showed one
    for must in ("win", "fail"):
        if must not in used:
            sfx.append({"name": must, "recipe": must})
            used.add(must)

    music = []
    rm = info.get("recommended_music") or {}
    if rm.get("recipe"):
        music.append({"name": "music", "recipe": rm["recipe"], "bpm": rm.get("bpm"),
                      "mode": rm.get("mode"), "bars": 8})
    else:
        music.append({"name": "music", "recipe": "arcade", "bpm": 112, "mode": "minor", "bars": 8})
    return {"sfx": sfx, "music": music}


def sync_manifest(root, rendered):
    """Point the manifest's audio entries at the files just rendered, by name.

    Without this the manifest keeps pointing at whatever was there before (a placeholder mp3, an
    older take) and prep_assets silently encodes that instead: the build looks fine and ships the
    wrong sound. Returns the list of entries rewritten.
    """
    man_path = root / "assets" / "manifest.json"
    if not man_path.is_file():
        return []
    man = json.loads(man_path.read_text())
    entries = man.get("audio")
    if not isinstance(entries, list):
        return []
    changed = []
    by_name = {name: path for name, path in rendered.items()}
    for e in entries:
        name = e.get("name")
        if name in by_name:
            want = by_name[name].relative_to(root).as_posix()
            if e.get("src") != want:
                e["src"] = want
                changed.append(name)
    if changed:
        man_path.write_text(json.dumps(man, indent=2) + "\n")
    return changed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("project", nargs="?", help="project dir; the spec defaults to <project>/assets/audio_spec.json")
    ap.add_argument("--spec", help="path to a spec JSON")
    ap.add_argument("--list", action="store_true", help="print the recipe catalog and exit")
    ap.add_argument("--measure", action="store_true", help="measure assets/raw audio instead of rendering")
    ap.add_argument("--analyse", metavar="CLIP",
                    help="report a recording's tempo, brightness, energy split and levels; "
                         "the clip is measured, never copied (no flag existed before)")
    ap.add_argument("--write-spec", action="store_true",
                    help="with --analyse: also write assets/audio_spec.json from the measurement, so "
                         "the first render already matches the recording instead of the defaults")
    ap.add_argument("--spec-limit", type=int, default=6,
                    help="how many measured effects to put in a generated spec (default 6)")
    ap.add_argument("--library", metavar="DIR",
                    help="optional local CC0/sfx-pack directory (catalog.json or audio files) "
                         "searched first when recipe is 'auto'")
    sfx = ap.add_mutually_exclusive_group()
    sfx.add_argument("--fetch-sfx-pack", metavar="URL",
                    help="download and unpack an inline-base64 SFX audition page "
                         "(e.g. https://sfx-audition-ab.page.tuber.cc/) into --library or <project>/assets/audio_library")
    sfx.add_argument("--sfx-pack-file", metavar="HTML", help="unpack a local download_url result without network access")
    ap.add_argument("--sfx-pack-source", metavar="URL", help="record the original URL with --sfx-pack-file")
    a = ap.parse_args()

    if a.fetch_sfx_pack or a.sfx_pack_file:
        target_dir = a.library or (Path(a.project) / "assets" / "audio_library" if a.project else None)
        if not target_dir:
            ap.error("SFX pack import needs either <project> or --library <dir>")
        cat = fetch_sfx_pack(a.fetch_sfx_pack or a.sfx_pack_source or a.sfx_pack_file,
                             target_dir, local_file=a.sfx_pack_file)
        print(f"unpacked {len(cat)} audio files + catalog.json into {Path(target_dir).resolve()}")
        return 0

    if a.list:
        print(f"sound effects ({len(SFX_RECIPES)} recipes; also supports recipe: \"auto\"):")
        for k in sorted(SFX_RECIPES):
            print(f"  {k:12} {SFX_HINTS.get(k, '')}")
        print(f"\nmusic beds ({len(MUSIC_RECIPES)} recipes; loop-exact, also supports recipe: \"auto\"):")
        for k in sorted(MUSIC_RECIPES):
            prof = MUSIC_PROFILES.get(k, {})
            moods = ", ".join(prof.get("moods", []))
            print(f"  {k:12} {moods}")
        print("\nfields: name (required), then recipe (or 'auto') or custom")
        print("        custom: \"<project-relative .py>\" defining render(params, dsp)")
        print("        also: pitch, seed, tag, mood, library_query, params")
        print("        match: {duration_s, decay, bright, centroid_hz, glide} bends/matches a recipe")
        print("        music recipes also take bpm, bars, key, mode, octave, progression, energy")
        return 0

    if a.analyse:
        if not a.project:
            ap.error("--analyse needs the project dir as its first argument")
        root = Path(a.project)
        info = analyse_recording(root, a.analyse)
        print(json.dumps(info, indent=1))
        if info.get("has_audio"):
            if a.write_spec:
                spec = spec_from_analysis(info, limit=max(1, a.spec_limit))
                out = root / "assets" / "audio_spec.json"
                out.parent.mkdir(parents=True, exist_ok=True)
                existing = out.is_file()
                if existing:
                    backup = out.with_suffix(".json.bak")
                    backup.write_text(out.read_text(encoding="utf-8"), encoding="utf-8")
                    print(f"note: replaced {out.relative_to(root)} (previous kept as "
                          f"{backup.name})", file=sys.stderr)
                out.write_text(json.dumps(spec, indent=1) + "\n", encoding="utf-8")
                names = [s["name"] for s in spec["sfx"]]
                bed = spec["music"][0]
                print(f"\nwrote {out.relative_to(root)}: {len(names)} sfx "
                      f"({', '.join(names)}), bed '{bed['recipe']}' at {bed.get('bpm')} bpm",
                      file=sys.stderr)
                print("next: python3 scripts/synth_audio.py <project>  to render it", file=sys.stderr)
            else:
                # to stderr: stdout stays pure JSON so a caller can pipe it straight into a parser
                print("\nNext: write recipe/custom sounds that match those numbers, or pass "
                      "--write-spec to have them written for you. Do not lift samples from the clip: "
                      "its music and SFX are one mixed track.", file=sys.stderr)
        return 0

    if not a.project:
        ap.error("a project dir is required unless --list is used")
    root = Path(a.project)
    raw = root / "assets" / "raw"

    if a.measure:
        files = sorted(raw.glob("*.wav"))
        if not files:
            print(f"no wav in {raw}; mp3 files need asset_inventory.py")
            return 1
        for f in files:
            m = measure(f)
            print(f"{f.name:18} {m['duration_s']:6.2f}s  peak {m['peak_db']:6.1f} dB  "
                  f"mean {m['mean_db']:6.1f} dB  start_silent={m['silent_start']}  "
                  f"end_silent={m['silent_end']}  loop_jump={m['loop_jump']}")
        return 0

    spec_path = Path(a.spec) if a.spec else root / "assets" / "audio_spec.json"
    if spec_path.is_file():
        spec = json.loads(spec_path.read_text())
    elif (root / LEDGER).exists():
        ap.error("select an explicit synthesis spec for the missing cues; no default set is rendered")
    else:
        spec = DEFAULT_SPEC
        print(f"no spec at {spec_path}; rendering the default set")

    contracted = (root / LEDGER).exists()
    if contracted:
        try:
            selected = load_ledger(root)
            manifest = json.loads((root / "assets/manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            ap.error(str(exc))
        protected = {(root / item["src"]).resolve() for item in manifest.get("audio", [])
                     if selected.get(item["name"], {}).get("origin") != "synthesized"}
        raw = raw / "synthesized"
        names = set()
        for section, kind in (("music", "music"), ("sfx", "sfx")):
            for entry in spec.get(section, []):
                name = entry["name"]
                row = selected.get(name, {})
                if name in names or row.get("origin") != "synthesized" or row.get("kind") != kind:
                    ap.error(f"{name}: synthesis may only render selected, unique {kind} fallback cues")
                output = (raw / f"{name}.wav").resolve()
                if output in protected or not output.is_relative_to(root.resolve()):
                    ap.error(f"{name}: fallback output conflicts with another audio source")
                names.add(name)
        # A library auto-match is external audio; declare it as a licensed local input instead.
        if a.library:
            ap.error("import licensed library selections through manifest.json, not synthesis")

    total, count = 0, 0
    rendered = {}
    lib_dir = None if contracted else (
        a.library or (root / "assets" / "audio_library" if (root / "assets" / "audio_library").is_dir() else None))
    for s in spec.get("sfx", []):
        rec = s.get("recipe", "auto")
        if not s.get("custom") and rec != "auto" and rec not in SFX_RECIPES:
            raise SystemExit(f"unknown sfx recipe {rec!r}; run --list "
                             f"(or set \"recipe\": \"auto\" / \"custom\")")
        out = raw / f"{s['name']}.wav"
        wav, origin = render_sfx(s, root, lib_dir=lib_dir)
        total += write_wav(out, wav)
        rendered[s["name"]] = out
        m = measure(out)
        count += 1
        print(f"sfx   {out.name:18} {m['duration_s']:5.2f}s  {out.stat().st_size / 1024:6.1f} KB  "
              f"peak {m['peak_db']:5.1f} dB  {origin}  end_silent={m['silent_end']}")
    for s in spec.get("music", []):
        rec = s.get("recipe", "auto")
        if not s.get("custom") and rec != "auto" and rec not in MUSIC_RECIPES:
            raise SystemExit(f"unknown music recipe {rec!r}; run --list "
                             f"(or set \"recipe\": \"auto\" / \"custom\")")
        out = raw / f"{s['name']}.wav"
        wav, origin = render_music(s, root)
        total += write_wav(out, wav, peak_db=-2.0)
        rendered[s["name"]] = out
        m = measure(out)
        count += 1
        print(f"music {out.name:18} {m['duration_s']:5.2f}s  {out.stat().st_size / 1024:6.1f} KB  "
              f"peak {m['peak_db']:5.1f} dB  {origin}  loop_jump {m['loop_jump']}")

    changed = sync_manifest(root, rendered)
    if changed:
        print(f"manifest audio src updated for: {', '.join(changed)}")
    print(f"wrote {count} files, {total / 1024:.0f} KB raw into {raw}")
    print("next: prep_assets.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
