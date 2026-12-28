#!/usr/bin/env python3
"""Single-artifact playable QA. No channel approval or upload."""

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

from evidence import (QAError, agent_summary, dump_json, production_notes, save_review, show,
                      stage_input, write_report)
from observe import checks_for, is_store, target


from play_plan import DEFAULT_OBSERVE_MS, DEFAULT_VIEW, DPR, steps_from, steps_from_replay, viewport_from

VERSION = "1.3"
HERE = Path(__file__).resolve().parent
MOCKS = ("mraid", "FbPlayableAd", "ExitApi", "ScPlayableAd", "openAppStore", "playableSDK", "postMessage")
DEFAULT_OUT = Path("outputs/playable-qa")
RECORD_TIMEOUT = 140


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise QAError("invalid_arguments", message)


def ns_identity():
    return os.readlink("/proc/self/ns/net")


def worker(spec_path):
    from browser_run import run_browser
    from video import doctor, encode

    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    viewport = tuple(spec["settings"].get("viewport", DEFAULT_VIEW))
    size = tuple(axis * DPR for axis in viewport)
    if ns_identity() == spec["parent_namespace"]:
        raise QAError("browser_isolation_unavailable", "The browser worker did not enter a separate network namespace.")
    temp = spec_path.parent
    raw = temp / "raw"
    raw.mkdir()
    obs = asyncio.run(run_browser(temp / "resources", raw, spec["entry"], spec["settings"], temp))
    for key in ("actions", "events"):
        obs[key] = [row for row in obs[key] if row["source_ms"] <= obs["elapsed_ms"]]
    if spec["cmd"] == "doctor":
        from PIL import Image
        if obs["boot_ms"] is None or not any(a["feedback"] == "visible_change" for a in obs["actions"]):
            raise QAError("browser_probe_failed", "No visible response to trusted touch. " + json.dumps(
                {"boot_ms": obs["boot_ms"], "actions": obs["actions"], "events": obs["events"][:8]}))
        sizes = set()
        for path in raw.glob("*.jpg"):
            with Image.open(path) as im:
                sizes.add(im.size)
        if sizes != {size}:
            raise QAError("browser_probe_failed", f"Unexpected recording dimensions: {sorted(sizes)}.")
        return {"ok": True, "browser": obs["chromium_version"], "encoder": doctor(),
                "network": "isolated_linux_network_namespace",
                "chromium_process_sandbox": obs["chromium_process_sandbox"],
                "viewport": list(viewport), "device_scale_factor": DPR,
                "capture": list(size), "input": "native_touch"}
    findings = checks_for(obs, spec["settings"]["expected"], spec["settings"]["forbid_early"])
    out = Path(spec["staging"])
    video, frames = encode(raw, out, obs["actions"], obs["events"], findings["caption"], obs["elapsed_ms"],
                           obs.get("page_audio"), viewport=viewport)
    if not video["audio_audible"]:
        for event in obs["events"]:
            if event["kind"] == "audio_output":
                event["audible"] = False
        findings = checks_for(obs, spec["settings"]["expected"], spec["settings"]["forbid_early"])
    for row in obs["actions"] + obs["events"]:
        row["video_ms"] = row["source_ms"]
    manifest = {
        "schema": "playable-qa-recording-v1", "ok": True, "tool_version": VERSION,
        "rubric": "playable-qa-v1", "run_id": spec["run_id"], "artifact_path": spec["artifact_path"],
        "artifact_sha256": spec["artifact_sha256"], "entry_sha256": spec["entry_sha256"], "entry": spec["entry"],
        "profile": {"device": spec["settings"]["device"], "browser": obs["chromium_version"],
                    "viewport": list(viewport), "device_scale_factor": DPR,
                    "capture": list(size), "capture_backend": "chromium_screencast",
                    "capture_failures": obs["capture_failures"], "play_path": obs["play_path"],
                    "page_hint": obs.get("page_hint") or {
                        "present": False, "accepted": False, "reason": "not_consulted"},
                    "mock": spec["settings"]["mock"],
                    "input": "native_touch",
                    "real_host": "not_tested", "external_navigation_completed": False,
                    "audio_track": bool(video.get("audio_track")),
                    "audio_capture_scope": "main_page_web_audio_and_media_probe",
                    "chromium_process_sandbox": obs["chromium_process_sandbox"],
                    "settings_sha256": spec["settings_sha256"]},
        "timeline": {k: obs[k] for k in ("elapsed_ms", "boot_ms", "actions", "events", "probe_coverage")},
        "video": video, "frames": frames, **findings,
        "production": production_notes((temp / "resources" / spec["entry"]).read_text(encoding="utf-8", errors="replace")
                                       if (temp / "resources" / spec["entry"]).is_file() else ""),
        "user_accepted": "NOT VERIFIED", "submit_ready": False,
    }
    dump_json(out / "recording.json", manifest)
    return {"ok": True}


def launch_worker(spec_path, timeout=RECORD_TIMEOUT):
    unshare = shutil.which("unshare")
    if not unshare or not sys.platform.startswith("linux"):
        raise QAError("browser_isolation_unavailable", "A Linux runtime with unshare and Chromium sandbox support is required.")
    options = ["--net"] if os.geteuid() == 0 else ["--user", "--net"]
    # Keep only path/runtime settings, not service keys or session credentials.
    env = {k: os.environ[k] for k in (
        "PATH", "HOME", "PLAYWRIGHT_BROWSERS_PATH", "PLAYABLE_QA_CHROMIUM", "PLAYABLE_QA_FFMPEG",
        "FONTCONFIG_PATH", "PLAYABLE_QA_FONT"
    ) if k in os.environ}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    base = [unshare, *options, "--", sys.executable, "-B", str(Path(__file__).resolve()), "_worker", str(spec_path)]
    with subprocess.Popen(base, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          env=env, start_new_session=True, text=True) as proc:
        try:
            output, stderr = proc.communicate(timeout=timeout)
        except BaseException as exc:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(proc.pid, sig)
                except ProcessLookupError:
                    break
                try:
                    proc.communicate(timeout=1.5)
                except subprocess.TimeoutExpired:
                    continue
                break
            if isinstance(exc, subprocess.TimeoutExpired):
                raise QAError("command_timeout", f"Worker exceeded its remaining budget of {timeout:.1f} seconds.") from exc
            raise
        if proc.returncode < 0:
            raise QAError("signal_exit", f"Worker terminated by signal {-proc.returncode}.")
        try:
            result = json.loads(output)
        except ValueError as exc:
            if "unshare:" in stderr:
                raise QAError("browser_isolation_unavailable", stderr.strip()[:300]) from exc
            raise QAError("child_nonzero_exit", (stderr.strip().splitlines() or ["No worker result."])[-1][:300]) from exc
        if proc.returncode or not result.get("ok"):
            raise QAError(result.get("error", "child_nonzero_exit"), result.get("detail", "Worker failed."))
        return result


DOCTOR_HTML = """<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1">
<style>body{background:#234567;color:white}button{margin:100px;padding:20px}</style>
<button id="go">Play</button><script>
go.addEventListener('touchend', e => { if (!e.isTrusted) return; document.body.style.background='orange';
go.textContent='Moved'; window.open('https://apps.apple.com/app/id12345'); });
</script>"""


def run_doctor():
    with tempfile.TemporaryDirectory(prefix="playable-qa-") as directory:
        temp = Path(directory)
        resources = temp / "resources"
        resources.mkdir()
        (resources / "index.html").write_text(DOCTOR_HTML, encoding="utf-8")
        config = temp / "worker.json"
        dump_json(config, {
            "cmd": "doctor", "entry": "index.html", "parent_namespace": ns_identity(),
            "settings": {"steps": [{"kind": "tap", "selector": "#go"}], "device": "android", "mock": None}
        })
        return launch_worker(config, timeout=45)


def record(args):
    deadline = time.monotonic() + RECORD_TIMEOUT

    def remaining():
        left = deadline - time.monotonic()
        if left <= 0:
            raise QAError("command_timeout", f"Recording exceeded {RECORD_TIMEOUT} seconds.")
        return left

    source = args.path.resolve()
    if not source.is_file():
        raise QAError("artifact_not_found", "Provide a local HTML or ZIP file.")
    expected = target(args.expect)
    if args.expect and not is_store(expected):
        raise QAError("invalid_expected_target", "Provide an App Store or Google Play app URL with its app ID.")
    viewport = viewport_from(getattr(args, "viewport", "405x720"))
    observe_ms = getattr(args, "observe_ms", DEFAULT_OBSERVE_MS)
    if type(observe_ms) is not int or not 250 <= observe_ms <= 4000:
        raise QAError("invalid_arguments", "--observe-ms must be 250–4000.")
    replay = getattr(args, "replay", None)
    progress_step = getattr(args, "progress_step", None)
    if (replay is None) != (progress_step is None) or (replay and (args.script or args.device != "android" or args.mock)):
        raise QAError("invalid_arguments", "--replay requires --progress-step and Android without mocks or --script.")
    settings = {"steps": steps_from(args.script, observe_ms), "device": args.device, "mock": args.mock,
                "viewport": viewport, "observe_ms": observe_ms,
                "expected": expected, "forbid_early": args.forbid_early_cta}
    out = args.out.resolve()
    if out == HERE.parent or out.is_relative_to(HERE.parent):
        raise QAError("invalid_out", "Use an output directory outside the skill package.")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="playable-qa-") as job:
        temp = Path(job)
        payload = stage_input(source, temp)
        if replay:
            settings["steps"] = steps_from_replay(replay, payload["artifact_sha256"], viewport,
                                                  observe_ms, progress_step)
        run_id = payload["artifact_sha256"][:12] + "-" + uuid.uuid4().hex[:12]
        with tempfile.TemporaryDirectory(prefix=".staging-", dir=out) as stage:
            staging = Path(stage)
            cfg = temp / "worker.json"
            dump_json(cfg, {"cmd": "record", **payload, "staging": stage, "run_id": run_id,
                            "artifact_path": str(source), "parent_namespace": ns_identity(),
                            "settings": settings,
                            "settings_sha256": hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()})
            for i in range(2):
                try:
                    launch_worker(cfg, timeout=remaining())
                    break
                except QAError as exc:
                    if exc.code != "browser_launch_failed" or i:
                        raise
                    # The first attempt failed before recording; make the next
                    # attempt's raw directory independent within the same job.
                    (temp / "raw").rmdir()
            report = staging / "recording.json"
            result = show(report, source)
            write_report(report, result)
            remaining()
            destination = out / run_id
            staging.rename(destination)
    summary = agent_summary(result, destination)
    return {"ok": True, "run_id": run_id, "recording": str(destination / "recording.json"),
            "preview": str(destination / "preview.mp4"), "report": str(destination / "report.html"),
            "review_status": result["review_status"],
            "failed_checks": result["failed_checks"], "coverage_gaps": result["coverage_gaps"],
            "page_hint": summary["page_hint"], "caption": result["caption"],
            "recording_sha256": summary["recording_sha256"], "video": summary["video"],
            "frames": summary["frames"], "checks": summary["checks"], "playback": summary["playback"]}


def command(argv):
    p = Parser(description=__doc__)
    cmds = p.add_subparsers(dest="cmd", required=True, parser_class=Parser)
    cmds.add_parser("doctor")
    cmds.add_parser("selftest")
    r = cmds.add_parser("record")
    r.add_argument("--path", type=Path, required=True)
    r.add_argument("--out", type=Path, default=DEFAULT_OUT)
    playback = r.add_mutually_exclusive_group()
    playback.add_argument("--script", type=Path)
    playback.add_argument("--replay", type=Path, help="Local browser.replay report for a reviewed deterministic route.")
    r.add_argument("--progress-step", type=int, help="Zero-based captured step where the reviewer saw actual progress.")
    r.add_argument("--device", choices=("android", "ios"), default="android")
    r.add_argument("--viewport", default="405x720", help="CSS WIDTHxHEIGHT, e.g. 720x405 for landscape.")
    r.add_argument("--observe-ms", type=int, default=DEFAULT_OBSERVE_MS, help="Default observation window after a gesture.")
    r.add_argument("--mock", choices=MOCKS)
    r.add_argument("--expect")
    r.add_argument("--forbid-early-cta", action="store_true")
    for name in ("score", "show"):
        c = cmds.add_parser(name)
        c.add_argument("--recording", type=Path, required=True)
        c.add_argument("--path", type=Path, required=True, help="Original HTML/ZIP used in this recording.")
        if name == "score":
            c.add_argument("--sheet", type=Path, required=True)
        else:
            c.add_argument("--full", action="store_true", help="Print the complete recording JSON.")
    ns = p.parse_args(argv)
    if ns.cmd == "doctor":
        return run_doctor()
    if ns.cmd == "record":
        return record(ns)
    if ns.cmd == "score":
        recording = ns.recording.resolve()
        review = save_review(recording, ns.path.resolve(), ns.sheet.resolve())
        return {"ok": True, **review, "review_path": str(recording.with_name("review.json"))}
    if ns.cmd == "selftest":
        from selftest import run_tests
        return run_tests()
    shown = show(ns.recording.resolve(), ns.path.resolve())
    if getattr(ns, "full", False):
        return shown
    return agent_summary(shown, ns.recording.resolve().parent)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        data = worker(Path(argv[1])) if len(argv) == 2 and argv[0] == "_worker" else command(argv)
        print(json.dumps(data, ensure_ascii=False))
        return 0
    except QAError as exc:
        print(json.dumps({"ok": False, "error": exc.code, "detail": exc.detail}, ensure_ascii=False))
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": "runtime_error", "detail": str(exc)[:400]}, ensure_ascii=False))
    except AssertionError as exc:
        print(json.dumps({"ok": False, "error": "selftest_failed", "detail": str(exc)[:1800]}, ensure_ascii=False))
    except (KeyboardInterrupt, SystemExit) as exc:
        if isinstance(exc, SystemExit) and exc.code == 0:
            return 0
        print(json.dumps({"ok": False, "error": "signal_exit", "detail": "Interrupted."}))
    return 1


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    sys.exit(main())
