"""Build a CFR preview and untouched scoring frames from a browser screencast."""

import os
import re
import shutil
import subprocess
from bisect import bisect_left, bisect_right
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory

from evidence import QAError, digest
from play_plan import DEFAULT_VIEW, DPR, MAX_LIVE_MS

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    Image = ImageDraw = ImageFont = None


FPS, TICK = 20, 50
CSS = DEFAULT_VIEW
SCALE = DPR
SIZE = (CSS[0] * SCALE, CSS[1] * SCALE)
MAX_TICKS = 1000
MAX_EVIDENCE = 28


def _ffmpeg():
    override = os.environ.get("PLAYABLE_QA_FFMPEG")
    if override:
        if exe := shutil.which(override):
            return exe
        raise QAError("ffmpeg_missing", f"PLAYABLE_QA_FFMPEG is not executable: {override}")
    if exe := shutil.which("ffmpeg"):
        return exe
    try:
        import imageio_ffmpeg

        if exe := shutil.which(imageio_ffmpeg.get_ffmpeg_exe()):
            return exe
    except (ImportError, OSError, RuntimeError):
        pass
    raise QAError("ffmpeg_missing", "Install FFmpeg or imageio-ffmpeg, or set PLAYABLE_QA_FFMPEG.")


def _run(exe, args, stage, timeout):
    try:
        result = subprocess.run(
            [exe, *args], stdin=subprocess.DEVNULL, capture_output=True,
            text=True, errors="replace", timeout=timeout,
            env={**os.environ, "LC_ALL": "C", "AV_LOG_FORCE_NOCOLOR": "1"},
        )
    except subprocess.TimeoutExpired as exc:
        raise QAError("command_timeout", f"FFmpeg {stage} timed out after {timeout}s.") from exc
    except OSError as exc:
        raise QAError("ffmpeg_missing", f"Cannot start FFmpeg for {stage}: {exc}") from exc
    if result.returncode:
        detail = "\n".join(result.stderr.strip().splitlines()[-5:]) or str(result.returncode)
        code = "signal_exit" if result.returncode < 0 else "child_nonzero_exit"
        raise QAError(code, f"FFmpeg {stage} failed: {detail}")
    return result


def _verify(exe, path, count, size):
    log = _run(exe, [
        "-hide_banner", "-nostats", "-xerror", "-v", "info", "-threads", "2",
        "-i", str(path), "-map", "0:v:0", "-vf", "showinfo=checksum=0", "-f", "null", "-",
    ], "decode verification", 10).stderr
    stream = re.search(r"^\s*Stream #0:\d+.*Video: ([^\n]+)", log.partition("Output #")[0], re.M)
    duration = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?),", log)
    frames = re.findall(r"\bn:\s*(\d+)\s+pts:.*?pts_time:\s*(\S+).*?\bfmt:(\S+).*?\bs:(\d+x\d+)", log)
    actual_ms = None
    if duration:
        h, m, s = map(float, duration.groups())
        actual_ms = round((h * 3600 + m * 60 + s) * 1000)
    if not (
        stream and re.search(rf"^h264\b.*\byuv420p\b.*\b{size[0]}x{size[1]}\b.*\b{FPS}(?:\.0+)? fps\b", stream[1])
        and actual_ms is not None and abs(actual_ms - count * TICK) <= 40 and len(frames) == count
        and all(int(n) == i and abs(float(t) * 1000 - i * TICK) < 1 and
                fmt == "yuv420p" and dims == f"{size[0]}x{size[1]}"
                for i, (n, t, fmt, dims) in enumerate(frames))
    ):
        raise QAError(
            "child_nonzero_exit",
            f"Preview verification expected {count} H.264/yuv420p frames at {size[0]}×{size[1]}/{FPS} fps "
            f"({count * TICK}ms); decoded {len(frames)} frames, duration {actual_ms}ms, "
            f"format {stream[1] if stream else 'unknown'}.",
        )
    return actual_ms


def _font(size, cjk=False):
    if cjk:
        for path in (
            "/usr/share/fonts/google-noto-cjk/NotoSansCJKsc-Regular.otf",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            str(Path.home() / ".local/share/fonts/NotoSansCJKsc-VF.ttf"),
            "/System/Library/Fonts/PingFang.ttc",
            "C:/Windows/Fonts/msyh.ttc",
        ):
            try:
                # The standard Noto collection uses face 2 for Simplified Chinese.
                return ImageFont.truetype(path, size, index=2 if "NotoSansCJK-Regular.ttc" in path else 0)
            except OSError:
                continue
        raise QAError("child_nonzero_exit", "Install a Noto Sans CJK font to render the Chinese CTA caption.")
    try:
        return ImageFont.truetype("DejaVuSans.ttf", size)
    except OSError:
        return ImageFont.load_default(size=size)


def _lines(draw, text, font, width):
    def fits(line):
        return draw.textlength(line, font=font) <= width

    lines = []
    for paragraph in text.splitlines() or [""]:
        line = ""
        for word in paragraph.split():
            candidate = f"{line} {word}" if line else word
            if fits(candidate):
                line = candidate
                continue
            if line:
                lines.append(line)
                line = ""
            for char in word:
                if line and not fits(line + char):
                    lines.append(line)
                    line = ""
                line += char
        lines.append(line)
    if len(lines) > 7:
        lines = lines[:7]
        while not fits(lines[-1] + "…"):
            lines[-1] = lines[-1][:-1]
        lines[-1] += "…"
    return lines


def _load(path, size):
    with Image.open(path) as image:
        if image.size != size:
            raise QAError("child_nonzero_exit", f"Capture {path.name} is {image.size}, expected {size}.")
        return image.convert("RGB")


def _save(image, path):
    image.save(path, quality=93, subsampling=0)


def _slate(path, first_ms, size):
    image = Image.new("RGB", size, "#101826")
    draw = ImageDraw.Draw(image)
    draw.text((size[0] // 2, size[1] // 2 - 19 * SCALE), "Waiting for first capture",
              font=_font(min(23 * SCALE, size[0] // 12)), fill="white", anchor="mm")
    draw.text(
        (size[0] // 2, size[1] // 2 + 19 * SCALE), f"First frame received at +{first_ms / 1000:.3f}s",
        font=_font(min(17 * SCALE, size[0] // 19)), fill="#a9bbd4", anchor="mm",
    )
    _save(image, path)


def _footer(path, caption, size):
    caption = caption.strip() or "CTA not verified"
    if len(caption) > 512:
        caption = caption[:511] + "…"
    cjk = bool(re.search(r"[\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef]", caption))
    scene = Image.new("RGB", size, "#101826")
    draw = ImageDraw.Draw(scene, "RGBA")
    panel_width = min(size[0] - 56, 1000)
    left = (size[0] - panel_width) // 2
    inset = min(40, panel_width // 12)
    body = min(40, size[1] // 14)
    font = _font(body, cjk)
    lines = _lines(draw, caption, font, panel_width - 2 * inset)
    line_height = int(body * 1.6)
    height = 88 + line_height * len(lines)
    top = (size[1] - height) // 2
    bottom = top + height
    draw.rounded_rectangle((left, top, left + panel_width, bottom), 16 * SCALE, fill=(9, 16, 29, 244))
    draw.text((left + inset, top + 20), "CTA SUMMARY", font=_font(26), fill="#65e5ff", anchor="lt")
    for i, line in enumerate(lines):
        draw.text((left + inset, top + 64 + i * line_height), line, font=font, fill="white", anchor="lt")
    _save(scene, path)


def _label(item):
    return " ".join(str(item.get(k, "")) for k in ("kind", "type", "event", "phase", "role")).lower()


def _is_cta(item):
    return item.get("endcard_marker") is True or bool(
        re.search(r"cta|end_?card|host_message|navigation|redirect|store|mraid|install", _label(item))
    )


def _point(x, y, viewport):
    if (isinstance(x, (int, float)) and isinstance(y, (int, float))
            and isfinite(x) and isfinite(y) and 0 <= x < viewport[0] and 0 <= y < viewport[1]):
        return x, y
    return None


def _touches(scene, path, active, tick):
    draw = ImageDraw.Draw(scene, "RGBA")
    for action in active:
        x, y = action["x"] * SCALE, action["y"] * SCALE
        swipe = "swipe" in _label(action) or "drag" in _label(action)
        color = "#ffc955" if _is_cta(action) else "#a5ff70" if swipe else "#36ebff"
        trace = [(x, y), *((p["x"] * SCALE, p["y"] * SCALE)
                           for p in action.get("trace", []) if p["source_ms"] <= tick)]
        if swipe and len(trace) > 1:
            draw.line(trace, fill="#101826", width=7 * SCALE)
            draw.line(trace, fill=color, width=3 * SCALE)
            x, y = trace[-1]
        radius = (15 + min(6, (tick - action["source_ms"]) // 100)) * SCALE
        draw.ellipse((x - radius - 2 * SCALE, y - radius - 2 * SCALE, x + radius + 2 * SCALE, y + radius + 2 * SCALE),
                     outline="#101826", width=6 * SCALE)
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), outline=color, width=3 * SCALE)
        draw.ellipse((x - 4 * SCALE, y - 4 * SCALE, x + 4 * SCALE, y + 4 * SCALE), fill=color)
    _save(scene, path)


def _evidence(captures, shown, actions, events, out):
    times = sorted(shown)
    selected = {}

    def add(i):
        if 0 <= i < len(times) and len(selected) < MAX_EVIDENCE:
            selected[times[i]] = None

    def pair(t):
        add(bisect_left(times, t) - 1)
        add(bisect_right(times, t))

    add(0)
    add(len(times) - 1)
    cta = sorted({item["source_ms"] for item in [*events, *actions]
                  if _is_cta(item) or item.get("kind") == "page_end_reported"})
    if not cta:
        cta = sorted({item["source_ms"] for item in events if not _label(item).strip()})
    for t in (cta[:2] + cta[-1:]):
        pair(t)
        add(bisect_left(times, t))
    for item in actions:
        if item.get("feedback_source_ms") in shown:
            add(bisect_left(times, item["feedback_source_ms"]))
    for item in actions:
        pair(item.get("release_ms", item["source_ms"]))
    for t in (1000, 3000):
        add(bisect_right(times, t) - 1)
    for item in actions:
        add(bisect_left(times, item["source_ms"] + 400))

    frames_dir = out / "frames"
    frames_dir.mkdir()
    frames = []
    for i, source_ms in enumerate(sorted(selected), 1):
        frame_id = f"frame-{i:03d}"
        path = frames_dir / f"{frame_id}.jpg"
        shutil.copyfile(captures[source_ms], path)
        frames.append({
            "id": frame_id, "path": f"frames/{path.name}", "sha256": digest(path),
            "source_ms": source_ms, "video_ms": shown[source_ms],
        })
    return frames


def audio_level(path: Path) -> dict:
    """Measure captured page audio. Silence is not evidence that the creative is mute."""
    log = _run(_ffmpeg(), [
        "-hide_banner", "-nostats", "-i", str(path), "-map", "0:a:0", "-vn",
        "-af", "volumedetect", "-f", "null", "-",
    ], "audio level", 10).stderr
    counts = [int(value) for value in re.findall(r"n_samples:\s*(\d+)", log)]
    peaks = [float(value) for value in re.findall(r"max_volume:\s*(-?\d+(?:\.\d+)?) dB", log)]
    count = max(counts) if counts else 0
    db = max(peaks) if peaks else None
    return {"samples": count, "max_volume_db": db, "audible": bool(count and db is not None and db > -45)}


def _render(exe, captures, out, actions, events, caption, elapsed_ms, audio, viewport):
    size = tuple(axis * SCALE for axis in viewport)
    times = sorted(captures)
    touches = [a for a in actions if _point(a.get("x"), a.get("y"), viewport)]
    first_tick = (times[0] + TICK - 1) // TICK
    last_tick = (times[-1] + TICK - 1) // TICK
    touch_tick = max(((a.get("release_ms", a["source_ms"]) + TICK - 1) // TICK for a in touches), default=0)
    if len(times) > 1 and first_tick == last_tick:
        last_tick += 1
    # Make the first and last captures visible without a footer. The last capture
    # or touch may round into the footer; the complete clip still fits 30 seconds.
    live = min(MAX_TICKS - 4 * FPS, max((elapsed_ms + TICK - 1) // TICK, last_tick + 1, touch_tick + 1))
    total = min(MAX_TICKS, live + 4 * FPS)
    # Protect a short real response that would otherwise fall between CFR ticks.
    # Keep it within one output tick of the source time, with no speed-up or cuts.
    protected = {}
    for action in actions:
        when = action.get("feedback_source_ms")
        if when in captures:
            tick = min(live - 1, (when + TICK - 1) // TICK)
            protected.setdefault(tick, when)
    with TemporaryDirectory(prefix=".video-", dir=out) as tmp:
        work = Path(tmp)
        slate = work / "waiting.jpg"
        if times[0] > 0:
            _slate(slate, times[0], size)
        footer = work / "footer.jpg"
        _footer(footer, caption, size)
        shown = {}
        position = -1
        base_ms, base = None, None
        repeated = initial = 0
        for i in range(total):
            tick = i * TICK
            path = work / f"{i:03d}.jpg"
            if i >= live:
                path.symlink_to(footer)
                continue
            limit = (live * TICK - 1) if i == live - 1 else tick
            if i in protected:
                # The following tick again uses the most recent source available.
                source_ms = protected[i]
            else:
                source_ms = None
            while position + 1 < len(times) and times[position + 1] <= limit:
                position += 1
            if source_ms is None and position < 0:
                initial += 1
                path.symlink_to(slate)
                continue
            if source_ms is None:
                source_ms = times[0] if i == first_tick else times[position]
            repeated += int(source_ms in shown)
            shown.setdefault(source_ms, tick)
            active = [a for a in touches if a["source_ms"] <= tick < a.get("release_ms", a["source_ms"]) + 300]
            if active:
                if base_ms != source_ms:
                    base_ms, base = source_ms, _load(captures[source_ms], size)
                _touches(base.copy(), path, active, tick)
            else:
                path.symlink_to(captures[source_ms])
        preview = work / "preview.mp4"
        duration_s = total * TICK / 1000
        video_filter = "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p"
        command = [
            "-hide_banner", "-nostats", "-xerror", "-v", "warning", "-threads", "2",
            "-f", "image2", "-framerate", str(FPS), "-start_number", "0",
            "-i", str(work / "%03d.jpg"),
        ]
        if audio:
            filters = []
            mix = ["-hide_banner", "-nostats", "-xerror", "-v", "warning", "-filter_complex_threads", "1"]
            for i, source in enumerate(audio):
                mix += ["-i", source["path"]]
                filters.append(f"[{i}:a]asetpts=PTS-STARTPTS,aresample=48000:async=1:first_pts=0,"
                               f"asetpts=N/SR/TB,aformat=channel_layouts=stereo,adelay={source['offset_ms']}:all=1[s{i}]")
            inputs = "".join(f"[s{i}]" for i in range(len(audio)))
            filters.append(f"{inputs}amix=inputs={len(audio)}:normalize=0,alimiter=limit=0.98:level=0:latency=1,asetpts=N/SR/TB,"
                           f"atrim=0:{live * TICK / 1000:.3f},apad=whole_dur={duration_s:.3f}[a]")
            wave = work / "page-audio.wav"
            _run(exe, [*mix, "-filter_complex", ";".join(filters), "-map", "[a]", "-c:a", "pcm_s16le", str(wave)],
                 "page audio mix", 12)
            command += ["-i", str(wave), "-filter_threads", "1", "-vf", video_filter,
                        "-map", "0:v", "-map", "1:a", "-c:a", "aac", "-b:a", "160k",
                        "-t", f"{duration_s:.3f}"]
        else:
            command += ["-filter_threads", "1", "-vf", video_filter, "-an"]
        command += ["-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709",
                    "-color_trc", "iec61966-2-1", "-c:v", "libx264", "-threads", "2", "-preset", "veryfast",
                    "-crf", "16", "-maxrate", "10M", "-bufsize", "10M", "-movflags", "+faststart", str(preview)]
        _run(exe, command, "preview encoding", 55)
        if not preview.is_file() or not preview.stat().st_size:
            raise QAError("artifact_not_found", "FFmpeg did not write a playable preview.")
        duration_ms = _verify(exe, preview, total, size)
        audible = bool(audio and audio_level(preview)["audible"])
        frames = _evidence(captures, shown, actions, events, work)
        result = {
            "path": preview.name, "sha256": digest(preview),
            "duration_ms": duration_ms, "bytes": preview.stat().st_size,
            "audio_track": bool(audio), "audio_audible": audible, "width": size[0], "height": size[1], "fps": FPS,
            "summary_start_ms": live * TICK,
            "cadence": {"captured_samples": len(times), "used_samples": len(shown),
                        "capture_hz": round((len(times) - 1) * 1000 / max(1, times[-1] - times[0]), 1),
                        "max_sample_gap_ms": max((b - a for a, b in zip(times, times[1:])), default=0),
                        "held_output_frames": repeated, "waiting_output_frames": initial},
        }
        (work / "frames").rename(out / "frames")
        preview.rename(out / preview.name)
    return result, frames


def encode(
    raw_dir: Path, out: Path, actions: list[dict], events: list[dict], caption: str, elapsed_ms: int,
    audio: list[dict] | None = None, *, viewport=DEFAULT_VIEW,
) -> tuple[dict, list[dict]]:
    """Create preview.mp4 and frames/ under the caller's empty staging directory."""
    if Image is None:
        raise QAError("child_nonzero_exit", "Install Pillow to render preview overlays.")
    elapsed_ms = min(MAX_LIVE_MS, max(0, elapsed_ms))
    captures = {
        int(path.stem): path.resolve() for path in raw_dir.glob("*.jpg")
        if path.stem.isascii() and path.stem.isdigit() and int(path.stem) <= elapsed_ms
    }
    if not captures:
        raise QAError("artifact_not_found", "No browser screenshots were captured within the recording window.")

    def within_window(items):
        return [item for item in items if isinstance(item.get("source_ms"), int)
                and 0 <= item["source_ms"] <= elapsed_ms]

    try:
        size = tuple(axis * SCALE for axis in viewport)
        for path in captures.values():
            with Image.open(path) as frame:
                if frame.size != size:
                    raise QAError("child_nonzero_exit", f"Capture {path.name} is {frame.size}, expected {size}.")
        usable = [{"path": str(Path(s["path"]).resolve()), "offset_ms": s["offset_ms"]}
                  for s in audio or [] if 0 <= s["offset_ms"] < elapsed_ms and Path(s["path"]).is_file()]
        return _render(_ffmpeg(), captures, out.resolve(), within_window(actions),
                       within_window(events), caption, elapsed_ms, usable, viewport)
    except OSError as exc:
        raise QAError("child_nonzero_exit", f"Could not prepare or save the recording preview: {exc}") from exc


def doctor() -> dict:
    """Check that the configured FFmpeg can generate and fully decode a preview."""
    import wave
    from struct import pack

    if Image is None:
        raise QAError("child_nonzero_exit", "Install Pillow to render preview overlays.")
    exe = _ffmpeg()
    version = _run(exe, ["-version"], "version check", 5).stdout.splitlines()
    if not version:
        raise QAError("child_nonzero_exit", "FFmpeg did not report a version.")
    with TemporaryDirectory(prefix="playable-qa-video-") as tmp:
        raw, out = Path(tmp) / "raw", Path(tmp) / "out"
        raw.mkdir()
        out.mkdir()
        view = (160, 284)
        size = tuple(axis * SCALE for axis in view)
        Image.new("RGB", size, "#285584").save(raw / "40.jpg")
        Image.new("RGB", size, "#254c32").save(raw / "180.jpg")
        probe = raw / "test-tone.wav"
        with wave.open(str(probe), "wb") as track:
            track.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            track.writeframes((pack("<h", 3500) * 10 + pack("<h", -3500) * 10) * 40)
        video, frames = encode(
            raw, out, [{"source_ms": 80, "kind": "tap", "x": 40, "y": 120}],
            [{"source_ms": 200, "kind": "cta"}], "CTA 已拦截 · 未打开商店", 360,
            [{"path": str(probe), "offset_ms": 80}], viewport=view,
        )
        if not video["audio_audible"]:
            raise QAError("child_nonzero_exit", "FFmpeg smoke test lost the known audible sample.")
        return {"ok": True, "ffmpeg": exe, "ffmpeg_version": version[0], "smoke": video, "frames": len(frames)}
