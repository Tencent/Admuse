"""Bounded input descriptions shared by scripts and optional page drivers."""

import re
from math import hypot
from pathlib import Path

from evidence import QAError, _read_json, _verify_file

DEFAULT_VIEW = (405, 720)
DPR = 2
MAX_LIVE_MS = 46_000
DEFAULT_OBSERVE_MS = 900
MAX_STEPS = 16
MAX_AUTO_ACTIONS = 48


def viewport_from(value):
    match = re.fullmatch(r"([0-9]{3})[xX×]([0-9]{3})", value)
    if match:
        width, height = map(int, match.groups())
        if (min(width, height) >= 240 and max(width, height) <= 960
                and width * height <= 518_400 and max(width, height) <= 3 * min(width, height)):
            return width, height
    raise QAError("invalid_arguments", "Use a bounded CSS viewport WIDTHxHEIGHT, e.g. 405x720 or 720x405.")


def _ms(value, low, high, name):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} must be {low}–{high} ms.")
    return value


def _point(x, y):
    if any(type(n) not in (int, float) or not .001 <= n <= .999 for n in (x, y)):
        raise ValueError("Coordinates must be normalized and inside the viewport.")
    return x, y


def validate_step(step):
    if not isinstance(step, dict):
        raise ValueError("Each step must be an object.")
    kind, keys = step.get("kind"), set(step) - {"kind"}
    if kind == "wait" and keys == {"ms"}:
        _ms(step["ms"], 0, 8000, "wait")
        return step
    if "observe_ms" in keys:
        _ms(step["observe_ms"], 250, 4000, "observe_ms")
        keys.remove("observe_ms")
    if kind in ("tap", "hold"):
        if kind == "hold":
            _ms(step.get("duration_ms"), 120, 4000, "hold duration")
            keys.discard("duration_ms")
        if keys == {"selector"} and isinstance(step["selector"], str) and 0 < len(step["selector"].strip()) <= 200:
            return step
        if keys == {"x", "y"}:
            _point(step["x"], step["y"])
            return step
    if kind == "swipe" and keys - {"duration_ms"} == {"x", "y", "to_x", "to_y"}:
        _point(step["x"], step["y"])
        _point(step["to_x"], step["to_y"])
        _ms(step.get("duration_ms", 280), 120, 4000, "swipe duration")
        return step
    if kind == "drag" and keys == {"points", "duration_ms"}:
        _ms(step["duration_ms"], 120, 4000, "drag duration")
        points = step["points"]
        if not isinstance(points, list) or not 2 <= len(points) <= 12:
            raise ValueError("A drag needs 2–12 waypoints.")
        for p in points:
            if not isinstance(p, dict) or set(p) != {"x", "y"}:
                raise ValueError("A waypoint must contain only x and y.")
            _point(p["x"], p["y"])
        if all(p == points[0] for p in points):
            raise ValueError("A stationary drag should be a hold.")
        return step
    raise ValueError("Unsupported step: use tap, hold, swipe, drag or wait.")


def duration(step):
    return step.get("duration_ms", 280 if step["kind"] == "swipe" else 0)


def observe_for(step, default=DEFAULT_OBSERVE_MS):
    return step.get("observe_ms", default)


def planned_ms(step, default=DEFAULT_OBSERVE_MS):
    if step["kind"] == "wait":
        return step["ms"]
    return 220 + duration(step) + observe_for(step, default)


def validate_steps(data, observe_ms):
    if not 1 <= len(data) <= MAX_STEPS:
        raise ValueError(f"Expected 1–{MAX_STEPS} steps.")
    steps = [validate_step(s) for s in data]
    if sum(planned_ms(s, observe_ms) for s in steps) > 23_000:
        raise ValueError("The sum of waits, gestures and observation windows must fit a 23 second plan.")
    return steps


def steps_from(path, observe_ms=DEFAULT_OBSERVE_MS):
    if path is None:
        return []
    try:
        data, _ = _read_json(path, 16 * 1024, "invalid_script", follow_symlinks=True, root_type=list)
        return validate_steps(data, observe_ms)
    except ValueError as exc:
        raise QAError("invalid_script", str(exc)) from exc


def steps_from_replay(path, artifact_sha, viewport, observe_ms, progress_step):
    """Translate a reviewed fixed route, never infer progress from a screenshot or input count."""
    path = path.resolve()
    row, _ = _read_json(path, 2 * 1024 * 1024, "invalid_replay")
    try:
        width, height = viewport
        if (row.get("ok") is not True or row.get("render_ok") is not True or row.get("local_input") is not True
                or row.get("command") != "browser.replay" or row.get("artifact_sha256") != artifact_sha
                or row.get("css_viewport") != {"width": width, "height": height}
                or row.get("device_scale_factor") != DPR or row.get("container") is not None
                or row.get("console_errors") != []):
            raise ValueError("Use a successful local replay of these exact bytes and CSS viewport, without SDK mocks or console errors.")
        events, observations = row.get("replay_inputs"), row.get("observations")
        if (not isinstance(events, list) or not isinstance(observations, list)
                or len(observations) != len(events) or not 1 <= len(events) <= MAX_STEPS
                or type(progress_step) is not int or not 0 <= progress_step < len(events)):
            raise ValueError("Review and identify a zero-based captured gameplay-progress step in a bounded replay.")
        check = observations[progress_step]
        frame = check.get("screenshot") if isinstance(check, dict) else None
        if not isinstance(frame, dict) or not isinstance(frame.get("sha256"), str) or not isinstance(frame.get("path"), str):
            raise ValueError("The reviewed progress step must have a captured frame.")
        parts = Path(frame["path"]).relative_to(path.parent).parts
        if len(parts) != 2 or not parts[0].startswith(".replay-frames-") or parts[1] != f"{progress_step}.png":
            raise ValueError("Keep the replay report and its original checkpoint frames in the same directory.")
        _verify_file(path.parent, parts, frame["sha256"], 16 * 1024 * 1024)
        steps = []

        def normalized(event, xkey, ykey):
            x, y = event[xkey], event[ykey]
            if not _finite(x) or not _finite(y):
                raise ValueError("Invalid replay pointer coordinates.")
            return {"x": x / width, "y": y / height}

        for i, (event, seen) in enumerate(zip(events, observations)):
            kind = event.get("type") if isinstance(event, dict) else None
            if not isinstance(seen, dict) or seen.get("index") != i or seen.get("input_type") != kind:
                raise ValueError("Replay input/observation mismatch.")
            if kind != "wait" and seen.get("input_viewport") != {"width": width, "height": height, "scale": 1}:
                raise ValueError("Scaled or resized touch surfaces need an explicitly reviewed QA script.")
            if kind == "wait":
                step = {"kind": "wait", "ms": event.get("ms", 200)}
            elif kind in {"tap", "click", "hold"}:
                step = {"kind": "hold" if kind == "hold" else "tap",
                        **normalized(event, "x", "y")}
                if kind == "hold":
                    step["duration_ms"] = event.get("ms", event.get("duration_ms", 400))
            elif kind == "drag":
                step = {"kind": "drag", "duration_ms": event.get("ms", event.get("duration_ms")),
                        "points": [normalized(event, "x1", "y1"), normalized(event, "x2", "y2")]}
            else:
                raise ValueError(f"Unsupported replay input at step {i}; use a reviewed touch script.")
            steps.append(step)
        if all(step["kind"] == "wait" for step in steps[:progress_step + 1]):
            raise ValueError("The progress frame must follow an actual gesture.")
        return validate_steps(steps, observe_ms)
    except (ValueError, KeyError, TypeError) as exc:
        raise QAError("invalid_replay", str(exc)) from exc


def timed_moves(points, width, height, duration_ms):
    """Interpolate by CSS distance and retain each supplied corner."""
    segments = [(a, b, hypot((b[0] - a[0]) * width, (b[1] - a[1]) * height))
                for a, b in zip(points, points[1:]) if a != b]
    length = sum(s[2] for s in segments)
    elapsed = 0.0
    for (x, y), (nx, ny), length_px in segments:
        part = duration_ms * length_px / length
        count = max(1, round(part / 33))
        for i in range(1, count + 1):
            f = i / count
            yield elapsed + part * f, (x + (nx - x) * f, y + (ny - y) * f)
        elapsed += part


def page_hint(row):
    """An opaque ID de-duplicates advice. It is not a recorded input ID."""
    if not isinstance(row, dict):
        return None
    if set(row) in ({"done"}, {"wait"}) and next(iter(row.values())) is True:
        return "done" if "done" in row else "wait"
    if set(row) != {"id", "action"} or not isinstance(row["id"], str) or not 0 < len(row["id"].strip()) <= 80:
        return None
    try:
        step = validate_step(row["action"])
    except ValueError:
        return None
    return (row["id"], step) if step["kind"] != "wait" else None


def page_hint_problem(row):
    """Why a live hook was ignored. None means the hook is usable."""
    if not isinstance(row, dict):
        return "not_an_object" if row is not None else "empty"
    if set(row) in ({"done"}, {"wait"}) and next(iter(row.values())) is True:
        return None
    if set(row) != {"id", "action"}:
        return "expected_id_and_action"
    if not isinstance(row.get("id"), str) or not 0 < len(row["id"].strip()) <= 80:
        return "invalid_id"
    try:
        step = validate_step(row["action"])
    except ValueError:
        return "invalid_action"
    if step["kind"] == "wait":
        return "action_cannot_be_wait"
    return None


def _finite(number):
    return type(number) in (int, float) and number == number and abs(number) != float("inf")


def _norm(obj, width, height):
    """Accept viewport pixels or a fraction. Reject anything outside the page."""
    if not isinstance(obj, dict):
        return None
    x, y = obj.get("x"), obj.get("y")
    if not _finite(x) or not _finite(y) or width <= 0 or height <= 0:
        return None
    nx, ny = (float(x), float(y)) if 0 < x <= 1 and 0 < y <= 1 else (x / width, y / height)
    if not (.001 <= nx <= .999 and .001 <= ny <= .999):
        return None
    return {"x": round(nx, 4), "y": round(ny, 4)}


def _pair(obj, width, height):
    if not isinstance(obj, dict):
        return None
    start = _norm(obj.get("from") or obj.get("source"), width, height)
    end = _norm(obj.get("to") or obj.get("target"), width, height)
    return (start, end) if start and end and start != end else None


def _points(seq, width, height, limit):
    found = []
    if not isinstance(seq, list):
        return found
    for item in seq:
        point = _norm(item, width, height)
        if point and (not found or point != found[-1]):
            found.append(point)
        if len(found) >= limit:
            break
    return found


def _swipe(start, end):
    return validate_step({"kind": "swipe", "x": start["x"], "y": start["y"],
                          "to_x": end["x"], "to_y": end["y"]})


def _gesture_token(kind, points, stamp):
    body = "|".join(f"{p['x']:.3f},{p['y']:.3f}" for p in points)
    mark = f"#{stamp}" if isinstance(stamp, str) and stamp else ""
    return f"{kind}:{body}{mark}"[:80]


def qa_hint(row, width, height):
    """Follow the next move a page already names."""
    if not isinstance(row, dict):
        return None
    if row.get("wait") is True:
        return "wait"
    stamp = row.get("_stamp")
    if row.get("terminal") is True:
        points = _points(row.get("targets"), width, height, 1)
        if len(points) == 1:
            point = points[0]
            step = validate_step({"kind": "tap", "x": point["x"], "y": point["y"]})
            step["endcard"] = True
            return _gesture_token("terminal", (point,), stamp), step
        return "done"
    phase = row.get("phase")
    if phase in ("end", "ended", "finish", "finished") or row.get("ended") is True or row.get("endcard") is True:
        return "done"
    player_turn = row.get("turn") in (None, "you", 0, "0")
    for key in ("move", "good"):
        if key == "good" and not player_turn:
            continue
        pair = _pair(row.get(key), width, height)
        if pair:
            return _gesture_token(key, pair, stamp), _swipe(*pair)
    if player_turn and row.get("ready") is not False:
        start, end = _norm(row.get("shotFrom"), width, height), _norm(row.get("shotTo"), width, height)
        if start and end and start != end:
            return _gesture_token("shot", (start, end), stamp), _swipe(start, end)
    route = _points(row.get("route"), width, height, 12)
    if len(route) >= 2:
        step = validate_step({"kind": "drag", "points": route,
                              "duration_ms": min(4000, max(280, 160 * len(route)))})
        return _gesture_token("route", route, stamp), step
    targets = row.get("targets") if isinstance(row.get("targets"), list) else []
    for item in targets:
        pair = _pair(item, width, height)
        if pair:
            return _gesture_token("target", pair, stamp), _swipe(*pair)
    points = _points(targets, width, height, 8)
    points.extend(p for p in _points(row.get("legal"), width, height, 8) if p not in points)
    points = points[:8]
    guide = _norm(row.get("guide") if isinstance(row.get("guide"), dict) else None, width, height)
    if guide and not points:
        points = [guide]
    if len(points) >= 2:
        if len(points) == 2:
            return _gesture_token("points", points, stamp), _swipe(*points)
        step = validate_step({"kind": "drag", "points": points,
                              "duration_ms": min(4000, max(280, 140 * len(points)))})
        return _gesture_token("points", points, stamp), step
    if len(points) == 1:
        point = points[0]
        return _gesture_token("tap", (point,), stamp), validate_step({"kind": "tap", "x": point["x"], "y": point["y"]})
    submit = _norm(row.get("submit"), width, height)
    if submit:
        return _gesture_token("submit", (submit,), stamp), validate_step(
            {"kind": "tap", "x": submit["x"], "y": submit["y"]})
    if row.get("ready") is False or not player_turn:
        return "wait"
    return None


def soccer_hint(row, width, height):
    """Compatibility adapter for Soccer Stars' existing __qa() contract."""
    if not isinstance(row, dict) or any(type(row.get(k)) is not int for k in ("shots", "score", "enemy", "goal")):
        return None
    if row.get("phase") == "end":
        return "done"
    if row.get("turn") != "you" or row.get("phase") not in ("wait", "play"):
        return "wait"
    try:
        drag = row["good"]
        a, b = drag["from"], drag["to"]
        step = validate_step({"kind": "swipe", "x": a["x"] / width, "y": a["y"] / height,
                              "to_x": b["x"] / width, "to_y": b["y"] / height})
    except (ArithmeticError, KeyError, TypeError, ValueError):
        return None
    return str(row["shots"]), step
