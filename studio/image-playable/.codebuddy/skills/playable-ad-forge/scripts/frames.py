"""Frames from a gameplay recording: contact sheet plus full-resolution key frames.

Usage: python3 frames.py <project_dir> --video intake/gameplay.mov
                          [--fps 4] [--times 0.2,1.4,3.0] [--cols 6] [--thumb 240]
                          [--out analysis/frames] [--sheet analysis/contact_sheet.png]
                                   [--motion 5.0] [--motion-box x,y,w,h]

Writes a 4 fps contact sheet and one PNG per requested time into the project dir, then prints a
JSON summary (duration, frame count, every path) for the agent to read. No model is called and
nothing is uploaded: the frames are what vision_analyze and image_generate take as input_images.

`--motion T` measures an effect instead of just sampling it. It extracts a dense burst of frames
around T, tracks the changed region from frame to frame, and reports the motion curve: how big the
change is, where its centre travels, how far it spreads, and how long it lasts. Those numbers are
what a tween needs (duration, scale, offset, easing direction), so a pop or a burst can be rebuilt
with the recording's own timing instead of a guess. This is the same "measure the reference,
regenerate the thing" rule the audio path follows.

Video decoding: ffmpeg from PATH when present, else the imageio-ffmpeg bundled binary. Duration
comes from ffprobe (PATH or FFPROBE_BIN), falling back to the Duration line ffmpeg prints.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

TOOL_TIMEOUT = 180   # seconds; a hung decoder must fail the run, not the whole job


def ffmpeg_bin() -> str:
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"


def ffprobe_bin() -> str:
    return os.environ.get("FFPROBE_BIN") or shutil.which("ffprobe") or "ffprobe"


def run_tool(cmd: list[str]) -> subprocess.CompletedProcess:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=TOOL_TIMEOUT)
    except FileNotFoundError:
        raise SystemExit(f"missing external tool: {cmd[0]} (install ffmpeg or imageio-ffmpeg)")
    except subprocess.TimeoutExpired:
        raise SystemExit(f"timed out after {TOOL_TIMEOUT}s: {cmd[0]}")
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-4:]
        raise SystemExit(f"{cmd[0]} failed ({proc.returncode}): " + " | ".join(tail))
    return proc


def duration_s(video: Path) -> float:
    """Seconds, from ffprobe when usable, else parsed from ffmpeg's banner."""
    probe = ffprobe_bin()
    try:
        out = subprocess.run(
            [probe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(video)],
            capture_output=True, text=True, timeout=30)
        value = (out.stdout or "").strip()
        if out.returncode == 0 and value:
            return float(value)
    except Exception:
        pass
    try:
        proc = subprocess.run([ffmpeg_bin(), "-hide_banner", "-i", str(video)],
                              capture_output=True, text=True, timeout=30)
    except Exception as exc:
        raise SystemExit(f"cannot read duration: {exc}")
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", proc.stderr or "")
    if not m:
        raise SystemExit(f"cannot read duration from {video.name}")
    h, mi, s = m.groups()
    return int(h) * 3600 + int(mi) * 60 + float(s)


def _dominant_vfx_colors(rgb_frame, changed_mask, top_n=3):
    """Top quantized hex colors of the changed pixels at peak VFX frame."""
    import numpy as np

    arr = np.asarray(rgb_frame, dtype=np.uint8)
    pts = arr[changed_mask]
    if len(pts) < 8:
        return []
    # quantize to 16-step buckets so slight compression noise merges into the true VFX color
    q = (pts // 16) * 16 + 8
    cols, counts = np.unique(q, axis=0, return_counts=True)
    order = np.argsort(-counts)[:top_n]
    return [f"#{int(cols[i][0]):02x}{int(cols[i][1]):02x}{int(cols[i][2]):02x}" for i in order]


def _infer_easing(curve, live_ts, peak_t):
    """Rough easing hint from how fast spread climbs to peak vs settles."""
    if not live_ts or len(live_ts) < 3:
        return "instant"
    span = max(live_ts[-1] - live_ts[0], 1e-6)
    rel_peak = (peak_t - live_ts[0]) / span
    if rel_peak <= 0.35:
        return "ease-out"
    if rel_peak >= 0.70:
        return "ease-in"
    spreads = [c["spread"] for c in curve if live_ts[0] <= c["t"] <= live_ts[-1]]
    high_share = sum(1 for s in spreads if s >= max(spreads) * 0.8) / max(len(spreads), 1)
    return "burst-hold-fade" if high_share >= 0.45 else "linear"


def _write_dense_strip(rgb_frames, times, out_path, max_tiles=18, cols=6):
    """Render a timestamp-labeled dense-frame contact strip for vision_analyze VFX inspection."""
    from PIL import Image, ImageDraw

    if not rgb_frames:
        return None
    n = len(rgb_frames)
    if n > max_tiles:
        idxs = [int(round(i * (n - 1) / (max_tiles - 1))) for i in range(max_tiles)]
    else:
        idxs = list(range(n))
    tw, th = rgb_frames[0].size
    rows = max(1, math.ceil(len(idxs) / cols))
    pad, label_h = 4, 22
    sheet = Image.new("RGB", (cols * (tw + pad) + pad, rows * (th + label_h + pad) + pad), (20, 24, 32))
    draw = ImageDraw.Draw(sheet)
    for k, idx in enumerate(idxs):
        r, c = divmod(k, cols)
        x = pad + c * (tw + pad)
        y = pad + r * (th + label_h + pad)
        sheet.paste(rgb_frames[idx], (x, y + label_h))
        draw.text((x + 4, y + 4), f"{times[idx]:.2f}s", fill=(255, 230, 120))
    sheet.save(out_path)
    return str(out_path)


def measure_motion(root: Path, video: Path, at: float, box: str = "", fps: int = 60,
                   span: float = 1.2) -> dict:
    """Trace how the picture changes around `at`, so an effect's timing can be rebuilt.

    A contact sheet tells you an effect happened; it does not tell you it lasted 340 ms, grew from
    0.4x to 1.6x, and drifted 20 px up. Those are the numbers a `PA.tween` call needs, and guessing
    them is why effects look off. This decodes a short dense burst, diffs consecutive frames against
    the pre-effect baseline, renders a dense contact strip for visual VFX inspection, and reports
    per-frame changed-pixel share, centroid, bounding box, dominant VFX colors and easing hint.

    `box` limits the measurement to a region (`x,y,w,h` in the video's pixels), which matters when a
    score counter or a timer is also animating.
    """
    from PIL import Image, ImageChops
    import numpy as np

    out_dir = (root / "analysis" / "motion").resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    start = max(0.0, at - 0.25)
    pattern = out_dir / f"m_{at:g}_%03d.png"
    for old in out_dir.glob(f"m_{at:g}_*.png"):
        old.unlink()
    # Do NOT force `-vf fps=N`: on a 20 fps clip ffmpeg duplicates frames to reach N, and identical
    # consecutive frames make every timing below wrong (a 300 ms effect measured as 1 s). Decode at
    # the source rate and read the real rate back from what lands on disk. `-fps_mode passthrough`
    # keeps ffmpeg from duplicating; older builds spell it `-vsync 0`, and both spellings are tried
    # here because run_tool raises on a non-zero exit and a failed flag must not abort the run.
    base = [ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{start:.3f}", "-t", f"{span:.3f}", "-i", str(video), "-vf", "scale=360:-2"]
    last_err = ""
    for flag in (["-fps_mode", "passthrough"], ["-vsync", "0"], []):
        proc = subprocess.run(base + flag + [str(pattern)],
                              capture_output=True, text=True, timeout=TOOL_TIMEOUT)
        if proc.returncode == 0:
            break
        last_err = (proc.stderr or "").strip()
    else:
        raise SystemExit(f"ffmpeg could not extract motion frames: {last_err[:300]}")

    files = sorted(out_dir.glob(f"m_{at:g}_*.png"))
    if len(files) < 3:
        return {"ok": False, "reason": f"only {len(files)} frames decoded; increase --motion-span"}
    # ffmpeg caps output at the source rate: asking for 60 fps on a 20 fps clip yields 20. Derive the
    # real rate from what came out, or every timestamp below is stretched by the ratio and a 300 ms
    # effect reports as 1 s.
    real_fps = (len(files) - 1) / span if span > 0 else fps
    rate_note = None
    if abs(real_fps - fps) > 1.0:
        rate_note = (f"asked for {fps} fps but the source yields {real_fps:.0f}; "
                     f"timestamps use the real rate")
    region = None
    if box:
        try:
            region = tuple(int(v) for v in box.split(","))
            if len(region) != 4:
                region = None
        except ValueError:
            region = None

    frames, rgb_frames = [], []
    for f in files:
        rgb = Image.open(f).convert("RGB")
        if region:
            x, y, w, h = region
            sx = rgb.width / 360.0
            rgb = rgb.crop((int(x * sx), int(y * sx), int((x + w) * sx), int((y + h) * sx)))
        rgb_small = rgb.resize((180, 320))
        rgb_frames.append(rgb_small)
        frames.append(rgb_small.convert("L"))
    base = frames[0]
    curve, masks = [], []
    for i, im in enumerate(frames):
        diff = ImageChops.difference(im, base)
        arr = np.asarray(diff, dtype=np.uint8)
        changed = arr > 24
        masks.append(changed)
        share = float(changed.mean())
        ys, xs = np.nonzero(changed)
        if len(xs):
            cx, cy = float(xs.mean()), float(ys.mean())
            bbox = [int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())]
            spread = ((bbox[2] - bbox[0] + 1) * (bbox[3] - bbox[1] + 1)) / (im.width * im.height)
        else:
            cx = cy = 0.0
            bbox = None
            spread = 0.0
        curve.append({
            "t": round(start + i / real_fps, 3),   # absolute seconds in the video, not window-relative
            "changed_share": round(share, 4),
            "centroid": [round(cx, 1), round(cy, 1)],
            "bbox": bbox,
            "spread": round(spread, 4),
        })

    # duration: from the first frame the change clears 2% until it drops back under 1%
    live = [c["t"] for c in curve if c["changed_share"] >= 0.02]
    if live:
        # End where the change actually stops, i.e. after the last frame that is still live. Looking
        # for a frame under 1% from the last live one cut the measurement short whenever the effect
        # cleared gradually.
        after = [c["t"] for c in curve if c["t"] > live[-1] and c["changed_share"] < 0.01]
        end = after[0] if after else curve[-1]["t"]
        duration = round(end - live[0], 2)
        # How long the effect spends growing (or collapsing): the stretch where the changed area is
        # still moving. A pop's `grow_s` is what a tween's duration should be, separately from how
        # long it then holds before it clears.
        sizes = [(c["t"], c["spread"]) for c in curve if c["spread"] > 0]
        moving = [t0 for (t0, s), (t1, s1) in zip(sizes, sizes[1:]) if abs(s1 - s) > 1e-4]
        grow_s = round((moving[-1] - moving[0]), 2) if len(moving) > 1 else None
    else:
        duration, grow_s = 0.0, None
    peak_idx = max(range(len(curve)), key=lambda i: curve[i]["changed_share"])
    peak = curve[peak_idx]
    # growth: how much the changed region spreads from its early size to its peak
    visible = [c["spread"] for c in curve if c["spread"] > 0]
    early = min(visible) if visible else 0.0
    growth = round(peak["spread"] / early, 2) if early > 0 else None
    dom_colors = _dominant_vfx_colors(rgb_frames[peak_idx], masks[peak_idx])
    easing = _infer_easing(curve, live, peak["t"])
    strip_path = _write_dense_strip(rgb_frames, [c["t"] for c in curve], out_dir / f"strip_{at:g}.png")
    return {
        "ok": True,
        "measured_at_s": at,
        "fps": round(real_fps, 1),
        "fps_note": rate_note,
        "base_frame": str(files[0]),
        "dense_strip": strip_path,
        "duration_s": duration,
        "grow_s": grow_s,
        "peak_changed_share": peak["changed_share"],
        "peak_at_s": peak["t"],
        "growth_ratio": growth,
        "easing_hint": easing,
        "dominant_colors": dom_colors,
        "curve": curve,
        "read_this_as": (
            "duration_s is how long the effect lives; growth_ratio > 1 means it expands "
            "(a pop or a burst), < 1 means it collapses; easing_hint suggests the PA.ease curve; "
            "dominant_colors are the peak VFX hex colors; open dense_strip with vision_analyze to "
            "inspect particle shapes and UI transitions frame-by-frame"),
    }



def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Contact sheet and key frames from a recording.")
    ap.add_argument("project", help="project dir; relative outputs land here")
    ap.add_argument("--video", required=True, help="recording path (absolute or project-relative)")
    ap.add_argument("--fps", type=float, default=4.0, help="contact-sheet frames per second")
    ap.add_argument("--times", default="", help="comma-separated seconds for full-resolution frames")
    ap.add_argument("--cols", type=int, default=6, help="contact-sheet columns")
    ap.add_argument("--thumb", type=int, default=240, help="contact-sheet tile width in px")
    ap.add_argument("--max-frames", type=int, default=48, help="cap on contact-sheet frames")
    ap.add_argument("--out", default="analysis/frames", help="dir for full-resolution frames")
    ap.add_argument("--sheet", default="analysis/contact_sheet.png", help="contact-sheet path")
    ap.add_argument("--motion", default="",
                    help="measure effect(s) at second(s) (single float or comma list, e.g. 3.2,5.8): "
                         "dense strip, duration, growth, travel, dominant VFX colors, easing")
    ap.add_argument("--motion-box", default="",
                    help="x,y,w,h in video pixels to limit --motion to one element")
    ap.add_argument("--motion-fps", type=int, default=60, help="sampling rate for --motion")
    ap.add_argument("--motion-span", type=float, default=1.2, help="window seconds for --motion")
    args = ap.parse_args(argv)

    root = Path(args.project).expanduser().resolve()
    if not root.is_dir():
        raise SystemExit(f"project dir not found: {root}")
    video = Path(args.video).expanduser()
    video = video if video.is_absolute() else (root / video)
    if not video.is_file():
        raise SystemExit(f"video not found: {video}")

    dur = duration_s(video)

    # --motion is a different job from a contact sheet: measure one or more effects instead of
    # sampling the whole clip, so it returns early and does not write a sheet the caller did not ask for.
    if args.motion:
        raw_ts = [t.strip() for t in str(args.motion).split(",") if t.strip()]
        try:
            ts = [float(t) for t in raw_ts]
        except ValueError:
            raise SystemExit(f"--motion expects seconds (or comma-separated seconds), got {args.motion!r}")
        results = [measure_motion(root, video, t, args.motion_box,
                                  fps=int(args.motion_fps), span=float(args.motion_span))
                   for t in ts]
        payload = results[0] if len(results) == 1 else {"ok": all(r.get("ok") for r in results), "events": results}
        out = root / "analysis" / "motion.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(json.dumps(payload, ensure_ascii=False))
        return 0 if payload.get("ok") else 1

    if not math.isfinite(dur) or dur <= 0 or not math.isfinite(args.fps) or args.fps <= 0 or args.max_frames < 2:
        ap.error("positive video duration and --fps, and --max-frames >= 2 are required")
    # Keep the sheet bounded without truncating the timeline. Padding makes the first
    # fps sample available even on clips shorter than one output tick.
    wanted = max(1, min(args.max_frames, math.ceil(dur * args.fps)))
    rate = min(args.fps, wanted / dur)
    cols = max(1, args.cols)
    rows = max(1, math.ceil(wanted / cols))

    sheet = (root / args.sheet).resolve()
    sheet.parent.mkdir(parents=True, exist_ok=True)
    vf = (f"fps={rate:.12g}:start_time=0:round=up:eof_action=pass,"
          f"scale={max(64, args.thumb)}:-2,"
          f"tile={cols}x{rows}:nb_frames={wanted}:padding=4:margin=4")
    run_tool([ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error",
              "-i", str(video), "-vf", vf, "-frames:v", "1", str(sheet)])

    out_dir = (root / args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    times = [t.strip() for t in (args.times or "").split(",") if t.strip()]
    frames: list[str] = []
    for raw in times:
        try:
            t = max(0.0, float(raw))
        except ValueError:
            raise SystemExit(f"--times expects seconds, got {raw!r}")
        target = out_dir / f"f_{t:g}.png"
        # -ss before -i seeks fast and is accurate enough for picking an element's source frame
        run_tool([ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error",
                  "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1", str(target)])
        frames.append(str(target))

    meta = {
        "ok": True,
        "video": str(video),
        "duration_s": round(dur, 1),
        "fps": rate,
        "requested_fps": args.fps,
        "contact_sheet": str(sheet),
        "contact_frames": wanted,
        "contact_times_s": [round(i / rate, 3) for i in range(wanted)],
        "coverage": "overview; use --times and --motion for the exact opening, actions and ending",
        "key_frames": frames,
    }
    (out_dir.parent / "frames.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
