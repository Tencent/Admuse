"""Executable end-to-end regressions for the single-artifact QA skill."""

import os
import re
import stat
import subprocess
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

from evidence import QAError, digest, dump_json, load_recording, save_review, show, stage_input
from observe import MODEL_SCORES
from toolkit import record


STORE = "https://apps.apple.com/app/id12345"
HTML = """<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1">
<style>body{background:#234567;color:white}button,a{display:inline-block;margin:60px 20px 10px;padding:24px;
background:#9df;color:#000}canvas{width:360px;height:340px;touch-action:none}</style>"""


def eq(want, got):
    if got != want:
        raise AssertionError(f"Expected {want!r}; got {got!r}")


def expect_error(code, fn, *args):
    try:
        fn(*args)
    except QAError as exc:
        eq(code, exc.code)
    else:
        raise AssertionError(f"Expected {code}")


def run_case(root, name, body, steps=None, **options):
    case = root / name
    case.mkdir()
    artifact = case / "input.html"
    artifact.write_text(HTML + body, encoding="utf-8")
    script = case / "script.json" if steps else None
    if script:
        dump_json(script, steps)
    params = {"path": artifact, "out": case / "results", "script": script, "device": "android",
              "mock": None, "expect": None, "forbid_early_cta": False, **options}
    out = record(SimpleNamespace(**params))
    path = Path(out["recording"])
    data = show(path, artifact)
    eq(True, data["ok"])
    eq(False, data["profile"]["external_navigation_completed"])
    eq("NOT VERIFIED", data["user_accepted"])
    eq(False, data["submit_ready"])
    eq(True, 0 < data["video"]["duration_ms"] <= 30000 and bool(data["frames"]))
    return artifact, path, data, SimpleNamespace(**params)


def score_and_tamper(artifact, recording, data):
    frame = data["frames"][0]
    stamp = frame["video_ms"]
    sheet = {"recording_sha256": data["recording_sha256"], "video_sha256": data["video"]["sha256"],
             "rubric": "playable-qa-v1", "modality": "frames", "scorer": "selftest",
             "scores": {k: {"status": "not_performed", "score": None, "reason": "Not scored in fixture"}
                        for k in MODEL_SCORES}}
    sheet_path = recording.parent / "sheet.json"
    score = {"status": "scored", "score": 5, "start_ms": stamp, "end_ms": stamp,
             "note": "Fixture frame", "evidence_refs": [frame["id"]]}
    sheet["scores"]["layout"] = {**score, "end_ms": 31000}
    dump_json(sheet_path, sheet)
    expect_error("score_invalid", save_review, recording, artifact, sheet_path)
    sheet["modality"] = "video"
    summary = data["video"]["summary_start_ms"]
    sheet["scores"]["layout"] = {**score, "start_ms": summary, "end_ms": summary + 10, "evidence_refs": ["video"]}
    dump_json(sheet_path, sheet)
    expect_error("score_invalid", save_review, recording, artifact, sheet_path)
    sheet["modality"] = "frames"
    sheet["scores"]["layout"] = score
    dump_json(sheet_path, sheet)
    save_review(recording, artifact, sheet_path)
    eq(5, show(recording, artifact)["visual_scores"]["layout"]["score"])
    eq(data["recording_sha256"], digest(recording))
    saved_artifact = artifact.read_bytes()
    artifact.write_bytes(saved_artifact + b"\n")
    expect_error("evidence_stale", load_recording, recording, artifact)
    artifact.write_bytes(saved_artifact)
    evidence_file = recording.parent / frame["path"]
    evidence_file.write_bytes(evidence_file.read_bytes() + b"bad")
    expect_error("evidence_stale", show, recording, artifact)


def normal(root):
    artifact, path, data, params = run_case(root, "normal", f"""
<button id="go">Play</button><section data-endcard hidden><a href="{STORE}" target="_blank">Download</a></section>
<script>
go.onclick = e => {{ if (!e.isTrusted) return; go.hidden=true;
document.body.style.background='orange'; document.querySelector('section').hidden=false; }};
</script>""", expect=STORE)
    for k in ("boot", "response", "cta", "destination"):
        if data["checks"][k]["status"] != "passed":
            raise AssertionError((k, data["checks"][k], data["timeline"]))
    eq(True, any(e.get("endcard_marker") for e in data["timeline"]["events"] if e["kind"] == "store_navigation"))
    eq("review_material_ready", data["review_status"])
    repeated = record(params)
    eq(True, repeated["recording"] != str(path) and path.is_file())
    score_and_tamper(artifact, path, data)
    return "trusted DOM, real endcard/anchor, repeat isolation, score validation, stale evidence"


def touch_and_swipe(root):
    _, _, data, _ = run_case(root, "canvas-touch", """
<p>Move the square</p><canvas id="board" width="360" height="340"></canvas>
<script>
const box=board.getContext("2d"); box.fillStyle='pink'; box.fillRect(0,0,350,330);
let touches=0, moved=false;
board.addEventListener('touchstart', e => { if(e.isTrusted) ++touches; });
board.addEventListener('touchmove', e => { moved ||= e.isTrusted; });
board.addEventListener('touchend', e => {
  if(e.isTrusted && touches===1 && moved) { box.fillStyle='blue'; box.fillRect(0,0,350,330); ExitApi.exit(); }
});
</script>""",
        [{"kind": "swipe", "x": .18, "y": .10, "to_x": .38, "to_y": .18}],
        mock="ExitApi", expect=STORE)
    eq("passed", data["checks"]["response"]["status"])
    eq("passed", data["checks"]["cta"]["status"])
    eq("mock_container", data["checks"]["cta"]["scope"])
    eq("needs_human", data["checks"]["destination"]["status"])
    eq(1, len(data["timeline"]["actions"]))
    eq(["ExitApi.exit"], [e["api"] for e in data["timeline"]["events"] if e["kind"] == "cta"])
    return "native Canvas swipe, exactly one gesture, no-arg channel mock"


def early_and_network(root):
    _, _, data, _ = run_case(root, "early", f"""
<button id="go">Play</button>
<script>
  window.open('{STORE}');
  fetch('https://outside.invalid/resource').catch(()=>{{}});
  new WebSocket('wss://outside.invalid/socket');
  navigator.serviceWorker?.register('/sw.js').catch(()=>{{}});
  go.onclick=()=>{{window.open('https://apps.apple.com/app/id99999'); go.textContent='Moved';}};
</script>""", [{"kind": "tap", "selector": "#go"}], expect=STORE, forbid_early_cta=True)
    eq("prohibited_early_cta", data["checks"]["cta"]["reason"])
    eq("failed", data["checks"]["destination"]["status"])
    eq("needs_human", data["checks"]["offline"]["status"])
    eq("blocked", data["timeline"]["probe_coverage"]["service_workers"])
    eq(True, any(e.get("resource_type") == "websocket" for e in data["timeline"]["events"]))
    return "pre-input CTA, first touch and target mismatch; external resource/socket blocked"


def negative(root):
    _, _, data, _ = run_case(root, "idle", f"""
<style>@keyframes move{{from{{transform:translateX(0)}}to{{transform:translateX(230px)}}}}
span{{display:block;width:45px;height:40px;background:orange;animation:move .4s infinite alternate}}</style>
<button id="go">Play</button><span></span>
<script>
console.log(function dead(){{window.open('{STORE}');}}.toString());
setTimeout(()=>window.open('{STORE}'), 4200);
</script>""", [{"kind": "tap", "selector": "#go"}])
    eq("needs_human", data["checks"]["response"]["status"])
    eq("needs_human", data["checks"]["cta"]["status"])
    cta = [e for e in data["timeline"]["events"] if e["kind"] == "cta"]
    eq(1, len(cta))
    eq(False, cta[0]["trusted_input"])
    eq(False, cta[0]["endcard_marker"])
    return "background animation/dead code/idle CTA do not become input evidence"


def navigation_only(root):
    _, _, data, _ = run_case(root, "navigation-only", f"""
<a id="link" href="{STORE}">No jump</a>
<script>link.onclick=e=>{{e.preventDefault(); setTimeout(()=>{{location.href='{STORE}'}},70);}};</script>""",
        [{"kind": "tap", "selector": "#link"}], expect=STORE)
    events = data["timeline"]["events"]
    eq(True, any(e["kind"] == "anchor_intent" and e["target"] == STORE for e in events))
    eq([STORE], [e["target"] for e in events if e["kind"] == "store_navigation"])
    eq("needs_human", data["checks"]["cta"]["status"])
    eq("observed_request_parameter_matches_trigger_unconfirmed", data["checks"]["destination"]["reason"])
    eq(True, all(e["video_ms"] <= data["timeline"]["elapsed_ms"] for e in events))
    return "same-target navigation after a canceled anchor is not attributed to the click"


def message_mock(root):
    _, _, data, _ = run_case(root, "post-message",
        """<button id="go" onclick="parent.postMessage('download','*')">Download</button>""",
        [{"kind": "tap", "selector": "#go"}], mock="postMessage")
    eq("passed", data["checks"]["cta"]["status"])
    eq("mock_container", data["checks"]["cta"]["scope"])
    eq("not_performed", data["checks"]["destination"]["status"])
    return "postMessage mock captures only the recognized outgoing CTA"


def page_audio(root):
    import array
    import subprocess
    from video import _ffmpeg

    _, path, data, _ = run_case(root, "audio", """
<button id="go">Play</button>
<script>
const pulse = color => {
  document.body.style.background = color;
  const ctx = new AudioContext();
  const osc = ctx.createOscillator();
  const gain = ctx.createGain();
  osc.frequency.value = 523;
  gain.gain.value = 0.25;
  osc.connect(gain);
  gain.connect(ctx.destination);
  osc.start();
  osc.stop(ctx.currentTime + 0.30);
  ctx.resume();
};
go.onclick = e => {
  if (!e.isTrusted) return;
  pulse('lime');
  setTimeout(() => pulse('red'), 1500);
  setTimeout(() => window.open('https://apps.apple.com/app/id12345'), 1900);
};
</script>""", [{"kind": "tap", "selector": "#go"}, {"kind": "wait", "ms": 1600}])
    eq(True, data["profile"]["audio_track"])
    eq("passed", data["checks"]["mute"]["status"])
    eq("page_audio_in_recording", data["checks"]["mute"]["reason"])
    eq(2, next(e["sources"] for e in data["timeline"]["events"] if e["kind"] == "audio_output"))
    preview = path.parent / "preview.mp4"
    base = [_ffmpeg(), "-v", "error", "-i", str(preview)]
    pcm = array.array("h", subprocess.check_output(
        [*base, "-vn", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"], timeout=10))
    pixels = subprocess.check_output(
        [*base, "-an", "-vf", "crop=2:2:0:1000,scale=1:1,format=rgb24", "-f", "rawvideo", "-"], timeout=10)
    colors = [pixels[i:i+3] for i in range(0, len(pixels), 3)]
    for channel in (1, 0):
        frame_time = next(i * 50 for i, pixel in enumerate(colors) if pixel[channel] > 170
                          and max(pixel[j] for j in range(3) if j != channel) < 70)
        sound_time = next(i // 8 for i in range(max(0, frame_time - 140) * 8, (frame_time + 200) * 8, 80)
                          if max(abs(x) for x in pcm[i:i+80]) > 1200)
        eq(True, abs(frame_time - sound_time) <= 140)
    return "two independently started WebAudio sources line up with decoded color changes"


def guided_mobile(root):
    from PIL import Image
    _, path, data, _ = run_case(root, "mobile-guided", f"""
<style>
body{{margin:0}}canvas{{width:100vw;height:100vh;display:block}}
@media(min-width:481px){{canvas{{display:none}}}}
</style><canvas id="board" width="810" height="1440"></canvas>
<script>
let shots=0, end=false, moved=false;
const g=board.getContext("2d");
function draw(){{
  g.fillStyle=['#113355','#441177','#883322','#008844'][shots];
  g.fillRect(0,0,810,1440);
  for(let x=0;x<128;x++){{g.fillStyle=x%2?'white':'black';g.fillRect(x,0,1,80);}}
}}
draw();
let tick=0;
requestAnimationFrame(function clock(){{
  g.fillStyle=`rgb(${{(tick++*13)%256}},0,0)`;
  g.fillRect(770,1380,32,32);
  if(!end)requestAnimationFrame(clock);
}});
window.__qa=()=>matchMedia('(max-width:480px)').matches&&devicePixelRatio===2?
  {{shots,score:shots,enemy:0,goal:3,phase:end?'end':'play',turn:'you',
    good:{{from:{{x:170,y:480}},to:{{x:175,y:560}}}}}}:null;
window.__playableQaNextAction=()=>{{throw new Error('incompatible optional hook')}};
board.ontouchstart=e=>{{if(e.isTrusted)moved=false;}};
board.ontouchmove=e=>{{if(e.isTrusted)moved=true;}};
board.ontouchend=e=>{{if(!e.isTrusted||!moved||end)return;shots++;end=shots===3;draw();
  if(end)setTimeout(()=>window.open('{STORE}'),100);}};
</script>""", expect=STORE)
    eq([405, 720], data["profile"]["viewport"])
    eq([810, 1440], data["profile"]["capture"])
    eq("page_reported_end", data["profile"]["play_path"])
    eq(["page_qa"] * 3, [a["origin"] for a in data["timeline"]["actions"]])
    eq("passed", data["checks"]["response"]["status"])
    eq("needs_human", data["checks"]["cta"]["status"])
    eq(True, data["video"]["cadence"]["used_samples"] > 25)
    end = next(e["source_ms"] for e in data["timeline"]["events"] if e["kind"] == "page_end_reported")
    eq(True, data["video"]["summary_start_ms"] - end >= 1900)
    with Image.open(path.parent / data["frames"][-1]["path"]) as frame:
        eq((810, 1440), frame.size)
        eq(True, frame.getpixel((405, 1111))[1] > 120)
        eq(True, abs(frame.getpixel((40, 35))[0] - frame.getpixel((41, 35))[0]) > 140)
    return "405 CSS mobile breakpoint, native two-pixel density, three trusted gestures and clean endcard"


def landscape_script(root):
    from PIL import Image
    _, path, data, _ = run_case(root, "landscape-script", f"""
<style>
body{{margin:0}}canvas{{display:block;width:100vw;height:100vh;touch-action:none}}
button{{position:absolute;right:4%;top:3%;margin:0;padding:16px}}
@media(orientation:portrait){{canvas{{display:none}}}}
</style><canvas id="board" width="720" height="405"></canvas>
<button id="open" onClick="window.open('{STORE}')">Auxiliary</button>
<script>
const ctx=board.getContext('2d');
let start=0, corner=false, held=false;
function fill(color){{ctx.fillStyle=color;ctx.fillRect(0,0,720,405);}}
fill('#2a5275');
board.ontouchstart=e=>{{if(e.isTrusted){{start=performance.now();corner=false;}}}};
board.ontouchmove=e=>{{if(e.isTrusted&&e.touches[0].clientX>610&&e.touches[0].clientY<140)corner=true;}};
board.ontouchend=e=>{{
  if(!e.isTrusted || !matchMedia('(orientation:landscape)').matches || devicePixelRatio!==2) return;
  if(!held && performance.now()-start>=450){{
    held=true;setTimeout(()=>fill('#775522'),650);
  }}else if(held&&corner&&e.changedTouches[0].clientX>530&&e.changedTouches[0].clientY>240){{
    fill('#008844');
  }}
}};
</script>""", [
        {"kind": "tap", "selector": "#open", "observe_ms": 400},
        {"kind": "hold", "x": .76, "y": .55, "duration_ms": 520, "observe_ms": 1350},
        {"kind": "drag", "points": [{"x": .72, "y": .55}, {"x": .91, "y": .26}, {"x": .83, "y": .71}],
         "duration_ms": 420},
    ], viewport="720x405", expect=STORE)
    actions = data["timeline"]["actions"]
    eq(["tap", "hold", "drag"], [a["kind"] for a in actions])
    eq("script_finished", data["profile"]["play_path"])
    eq([720, 405], data["profile"]["viewport"])
    eq([1440, 810], [data["video"]["width"], data["video"]["height"]])
    eq("delayed", actions[1].get("feedback_pattern"))
    eq("persistent", actions[2].get("feedback_pattern"))
    eq(True, any(p["x"] > 610 and p["y"] < 140 for p in actions[2]["trace"]))
    cta = [e for e in data["timeline"]["events"] if e["kind"] == "cta"]
    eq(["a1"], [e["action_id"] for e in cta])
    with Image.open(path.parent / data["frames"][-1]["path"]) as frame:
        eq((1440, 810), frame.size)
        eq(True, frame.getpixel((1200, 665))[1] > 120)
    return "landscape, delayed hold, corner drag, subsequent script steps survive early CTA"


def generic_hint(root):
    _, _, data, _ = run_case(root, "hint", """
<style>canvas{display:block;width:100vw;height:100vh;touch-action:none}</style>
<canvas id="board"></canvas><button onclick="window.open('https://apps.apple.com/app/id12345')">Play Now</button>
<script>
let step=0;
const g=board.getContext('2d');
g.fillStyle='navy'; g.fillRect(0,0,300,150);
window.__qa=()=>({shots:0,score:0,enemy:0,goal:3,phase:'play',turn:'you',good:{from:{x:50,y:50},to:{x:80,y:80}}});
window.__playableQaNextAction=()=>performance.now()<3000 ? {wait:true} : step===2 ? {done:true} : {
  id:'tile-'+step,action:{kind:'tap',x:step===0?.45:.60,y:.5}};
board.ontouchend=e=>{if(!e.isTrusted)return;
  setTimeout(()=>{step++;g.fillStyle=step===1?'orange':'lime';g.fillRect(0,0,300,150);},1100);};
</script>""")
    eq("page_reported_end", data["profile"]["play_path"])
    eq(["page_hint", "page_hint"], [a["origin"] for a in data["timeline"]["actions"]])
    eq("cta_not_observed", data["checks"]["cta"]["reason"])
    return "generic page hints without counters, de-duplication, no football actions or incidental CTA"


def canvas_without_hint(root):
    _, _, data, _ = run_case(root, "blind-canvas", """
<canvas id="board"></canvas><button onclick="window.open('https://apps.apple.com/app/id12345')">Play Now</button>
<script>board.ontouchstart=()=>window.open('https://apps.apple.com/app/id12345');</script>""")
    eq("needs_script", data["profile"]["play_path"])
    eq([], data["timeline"]["actions"])
    eq("cta_not_observed", data["checks"]["cta"]["reason"])
    return "unknown Canvas and ambiguous Play Now are not blind-tapped"


def incomplete_script(root):
    _, _, data, _ = run_case(root, "missing-step", f"""
<button id="open" onclick="document.body.style.background='orange';window.open('{STORE}')">Play</button>
""", [{"kind": "tap", "selector": "#open"}, {"kind": "tap", "selector": "#missing"}], expect=STORE)
    eq("passed", data["checks"]["cta"]["status"])
    eq("passed", data["checks"]["response"]["status"])
    eq("needs_replay", data["review_status"])
    eq(["play_path"], data["coverage_gaps"])
    eq([2], data["checks"]["play_path"]["unconfirmed_steps"])
    return "a successful first CTA cannot hide a missing later script target"


def _qa_collect_contract():
    source = Path(__file__).with_name("browser_run.py").read_text(encoding="utf-8")
    found = re.search(r'QA_COLLECT = r"""(\(\) => \{.*?\n\})"""', source, re.S)
    if not found:
        raise AssertionError("QA_COLLECT was not found")
    script = r"""
const collect = __BODY__;
const document = { querySelector() { return null; }, querySelectorAll() { return []; }, scripts: [] };
global.document = document;
function run(qa) {
  global.window = { __qa: () => qa };
  return collect();
}
const selected = run({ phase: 1, sel: 0, taps: 1, pairs: [{ a: { x: 10, y: 400 }, b: { x: 80, y: 400 } }] });
if (!selected.targets || selected.targets[0].x !== 80) throw new Error('sel 0 ' + JSON.stringify(selected));
const guide = run({ phase: 'play', guide: 1, taps: 0, matches: 0, targets: [
  { x: 0, y: 0, w: 10, h: 10, cx: 5, cy: 5 }, { x: 40, y: 40, w: 20, h: 20, cx: 50, cy: 50 }] });
if (!guide.targets || guide.targets.length !== 1 || guide.targets[0].x !== 50) throw new Error('guide ' + JSON.stringify(guide));
const line = run({ phase: 'map', round: 1, origin: { x: 30, y: 40 }, good: { x: 200, y: 100 },
  targets: [{ x: 1, y: 1 }, { x: 2, y: 2 }, { x: 3, y: 3 }] });
if (!line.move || line.move.from.x !== 30 || line.move.to.x !== 200 || (line.targets && line.targets.length))
  throw new Error('line ' + JSON.stringify(line));
const path = run({ phase: 'play', targets: [{ x: 10, y: 10 }, { x: 20, y: 20 }, { x: 30, y: 30 }] });
if (!path.targets || path.targets.length !== 3) throw new Error('path ' + JSON.stringify(path));
const over = run({ phase: 'win', taps: 4, matches: 2 });
if (over.ended !== true || over.terminal === true) throw new Error('end ' + JSON.stringify(over));
const grouped = run({ phase: 'play', tray: [2], pieces: [
  { x: 10, y: 20, kind: 0 }, { x: 30, y: 20, kind: 1 }, { x: 50, y: 40, kind: 2 }] });
if (!grouped.targets || grouped.targets.length !== 1 || grouped.targets[0].x !== 50)
  throw new Error('tray ' + JSON.stringify(grouped));
const common = run({ phase: 'play', pieces: [
  { x: 10, y: 20, type: 'a' }, { x: 40, y: 20, type: 'b' }, { x: 70, y: 20, type: 'b' }] });
if (!common.targets || common.targets[0].x !== 40) throw new Error('common ' + JSON.stringify(common));
const plain = run({ phase: 'play', pieces: [{ x: 12, y: 18 }, { x: 40, y: 18 }] });
if (!plain.targets || plain.targets[0].x !== 12) throw new Error('plain ' + JSON.stringify(plain));
const menu = run({ menu: true, phase: 'wait', playTarget: { x: 180, y: 220 },
  pieces: [{ x: 10, y: 400, kind: 1 }, { x: 30, y: 400, kind: 1 }] });
if (!menu.targets || menu.targets[0].x !== 180 || menu.move) throw new Error('menu ' + JSON.stringify(menu));
const shot = run({ phase: 'play', shot: { from: { x: 40, y: 300 }, to: { x: 20, y: 240 } },
  pieces: [{ x: 90, y: 90, team: 0 }] });
if (!shot.move || shot.move.from.x !== 40 || shot.move.to.y !== 240) throw new Error('shot ' + JSON.stringify(shot));
const drag = run({ phase: 'play', playTarget: { x: 50, y: 80 }, dragTarget: { x: 120, y: 80 } });
if (!drag.move || drag.move.to.x !== 120) throw new Error('drag ' + JSON.stringify(drag));
const slide = run({ phase: 'play', pieces: [{ x: 30, y: 40, type: 'lemon', to: { x: 30, y: 90 }, count: 1 }] });
if (!slide.move || slide.move.to.y !== 90) throw new Error('slide ' + JSON.stringify(slide));
const named = run({ phase: 'play', tap: { x: 40, y: 50 }, pieces: [
  { x: 10, y: 20, kind: 1 }, { x: 30, y: 20, kind: 1 }] });
if (!named.targets || named.targets[0].x !== 40) throw new Error('tap ' + JSON.stringify(named));
const held = run({ phase: 'play', selected: [7], pieces: [
  { x: 10, y: 20, id: 7, kind: 3 }, { x: 80, y: 20, id: 8, kind: 3 }, { x: 40, y: 90, id: 9, kind: 1 }] });
if (!held.targets || held.targets[0].x !== 80) throw new Error('held ' + JSON.stringify(held));
const second = run({ phase: 'play', selected: 4, pair: [{ x: 15, y: 40 }, { x: 70, y: 40 }] });
if (!second.targets || second.targets[0].x !== 70) throw new Error('pair ' + JSON.stringify(second));
const intro = run({ phase: 'wait', started: false, intro: 0.4, pieces: [{ x: 10, y: 20, kind: 1 }] });
if (intro.wait !== true) throw new Error('intro ' + JSON.stringify(intro));
console.log('ok');
""".replace("__BODY__", found.group(1))
    result = subprocess.run(["node", "-e", script], text=True, capture_output=True, timeout=20)
    if result.returncode != 0:
        raise AssertionError(result.stderr.strip() or result.stdout.strip() or "qa collect failed")


def plan_and_feedback(root):
    from PIL import Image
    from browser_run import feedback_pattern
    from play_plan import qa_hint, steps_from, viewport_from

    shot = qa_hint({"phase": "wait", "ready": True, "turn": 0,
                    "shotFrom": {"x": 100, "y": 400}, "shotTo": {"x": 160, "y": 280}}, 405, 720)
    eq("swipe", shot[1]["kind"])
    eq("done", qa_hint({"phase": "end", "shotFrom": {"x": 100, "y": 400}, "shotTo": {"x": 160, "y": 280}}, 405, 720))
    eq("wait", qa_hint({"ready": False, "shotFrom": {"x": 100, "y": 400}, "shotTo": {"x": 160, "y": 280}}, 405, 720))
    drag = qa_hint({"route": [{"x": 40, "y": 80, "i": 1}, {"x": 90, "y": 80}, {"x": 140, "y": 120}]}, 405, 720)
    eq("drag", drag[1]["kind"])
    eq(3, len(drag[1]["points"]))
    pair = qa_hint({"targets": [{"source": {"x": 30, "y": 600}, "target": {"x": 200, "y": 240}}]}, 405, 720)
    eq("swipe", pair[1]["kind"])
    eq(None, qa_hint({"phase": "play", "cta": {"x": 200, "y": 640}}, 405, 720))
    same = {"phase": "play", "ready": True, "turn": 0, "shotFrom": {"x": 100, "y": 400}, "shotTo": {"x": 160, "y": 280}}
    eq(True, qa_hint({**same, "_stamp": "0"}, 405, 720)[0] != qa_hint({**same, "_stamp": "1"}, 405, 720)[0])
    eq("tap", qa_hint({"submit": {"x": 200, "y": 640}}, 405, 720)[1]["kind"])
    eq("wait", qa_hint({"wait": True, "shotFrom": {"x": 10, "y": 10}, "shotTo": {"x": 20, "y": 20}}, 405, 720))
    terminal = qa_hint({"terminal": True, "phase": "end", "targets": [{"x": 200, "y": 400}]}, 405, 720)
    eq("tap", terminal[1]["kind"])
    eq(True, terminal[1]["endcard"] is True and terminal[0].startswith("terminal:"))
    eq("done", qa_hint({"terminal": True, "phase": "end"}, 405, 720))
    eq("drag", qa_hint({"targets": [{"x": 10, "y": 10}, {"x": 40, "y": 20}, {"x": 80, "y": 40}]}, 405, 720)[1]["kind"])
    _qa_collect_contract()
    from observe import checks_for

    def rule_obs(events, elapsed=8000):
        return {"events": events, "actions": [{"source_ms": 1000, "feedback": "visible_change"}],
                "boot_ms": 400, "elapsed_ms": elapsed}

    opened = rule_obs([{"kind": "cta", "source_ms": 5000, "trusted_input": False, "api": "window.open",
                        "scope": "browser", "target": "https://play.google.com/store/apps/details?id=com.example.game"},
                       {"kind": "end_rule", "source_ms": 4900, "reason": "time"}])
    eq("passed", checks_for(opened, None, False)["checks"]["end_rule"]["status"])
    eq("auto_redirect_time", checks_for(opened, None, False)["checks"]["end_rule"]["reason"])
    eq("page_end_rule_requested_store", checks_for(opened, None, False)["checks"]["cta"]["reason"])
    late = rule_obs([{"kind": "store_navigation", "source_ms": 12000, "trusted_input": False, "api": "browser.navigation",
                      "scope": "browser", "target": "https://play.google.com/store/apps/details?id=com.example.game"}])
    eq("observed_store_request", checks_for(late, None, False)["checks"]["cta"]["reason"])
    eq("review_material_ready", checks_for(late, None, False)["review_status"])
    early = rule_obs([{"kind": "cta", "source_ms": 4200, "trusted_input": False, "api": "window.open",
                       "scope": "browser", "target": "https://play.google.com/store/apps/details?id=com.example.game"}])
    eq("request_seen_but_input_unconfirmed", checks_for(early, None, False)["checks"]["cta"]["reason"])
    finished = checks_for({**opened, "play_path": "page_path_incomplete"}, None, False)
    eq("review_material_ready", finished["review_status"])
    eq([], finished["coverage_gaps"])
    missing = rule_obs([], elapsed=40000)
    eq("needs_human", checks_for(missing, None, False)["checks"]["end_rule"]["status"])
    eq("play_not_engaged", checks_for(missing, None, False)["checks"]["end_rule"]["reason"])
    played = {"events": [], "actions": [{"source_ms": 1000 + i * 1000, "feedback": "visible_change"} for i in range(4)],
              "boot_ms": 400, "elapsed_ms": 40000}
    eq("auto_redirect_missing", checks_for(played, None, False)["checks"]["end_rule"]["reason"])
    idle = rule_obs([{"kind": "end_rule_watched", "source_ms": 12000}])
    eq("idle_end_before_play", checks_for(idle, None, False)["checks"]["end_rule"]["reason"])
    bare = rule_obs([{"kind": "end_rule", "source_ms": 9000, "reason": "fails"}])
    eq("end_rule_without_store_request", checks_for(bare, None, False)["checks"]["end_rule"]["reason"])
    short = rule_obs([])
    eq("not_performed", checks_for(short, None, False)["checks"]["end_rule"]["status"])
    tapped = rule_obs([{"kind": "cta", "source_ms": 30000, "trusted_input": True, "endcard_marker": True,
                        "scope": "browser", "api": "window.open",
                        "target": "https://play.google.com/store/apps/details?id=com.example.game"}],
                      elapsed=36000)
    eq("play_not_engaged", checks_for(tapped, None, False)["checks"]["end_rule"]["reason"])
    from evidence import production_notes, render_report
    notes = production_notes("playLimit: false, autoRedirectNetworks: []")
    if not any(note["id"] == "play_limit" and note["status"] == "failed" for note in notes):
        raise AssertionError(notes)
    if not any(note["id"] == "auto_redirect_networks" for note in notes):
        raise AssertionError(notes)
    report = render_report({
        "caption": "缺少自动跳转", "review_status": "issues_found", "failed_checks": ["end_rule"],
        "video": {"width": 810, "height": 1440, "duration_ms": 26000},
        "profile": {"play_path": "page_reported_end", "audio_track": True},
        "checks": {"end_rule": {"status": "failed", "reason": "auto_redirect_missing"}},
        "timeline": {"actions": [], "events": []},
        "production": notes,
        "visual_scores": {"guide": {"status": "not_performed", "score": None, "reason": "未评分"}},
    })
    if "<!DOCTYPE html>" not in report or "首屏引导" not in report or "未评分" not in report:
        raise AssertionError(report[:240])
    if "playable-ad-forge" not in report or "autoRedirectNetworks" not in report:
        raise AssertionError("missing revision prompt")

    script = root / "step-input.json"
    old = [{"kind": "tap", "selector": "#play"}, {"kind": "wait", "ms": 500},
           {"kind": "swipe", "x": .4, "y": .5, "to_x": .4, "to_y": .2}]
    dump_json(script, old)
    eq(old, steps_from(script))
    for bad in ([{"kind": "hold", "x": .5, "y": .5, "duration_ms": True}],
                [{"kind": "wait", "ms": 8000}] * 3,
                [{"kind": "drag", "points": [{"x": 1.2, "y": .4}, {"x": .5, "y": .7}], "duration_ms": 400}]):
        dump_json(script, bad)
        expect_error("invalid_script", steps_from, script)
    script.write_text('[{"kind":"wait","ms":1,"ms":2}]', encoding="utf-8")
    expect_error("invalid_script", steps_from, script)
    pipe = root / "script-fifo"
    os.mkfifo(pipe)
    expect_error("invalid_script", steps_from, pipe)
    expect_error("invalid_arguments", viewport_from, "960x960")
    eq((720, 405), viewport_from("720x405"))
    action = {"source_ms": 100, "release_ms": 200, "x": 500, "y": 260}
    before = Image.new("RGB", (96, 168), "black")
    changed = Image.new("RGB", (96, 168), "white")
    idle = [0.0] * 28
    tests = [("transient", [(210, changed), (250, changed), (340, before)]),
             ("persistent", [(260, changed), (620, changed)]),
             ("delayed", [(380, before), (770, changed), (900, changed)]),
             ("transient", [(260, changed), (320, before)]),
             (None, [(260, changed), (260, changed)])]
    for want, sequence in tests:
        result = feedback_pattern(action, (720, 405), idle, before, sequence, 1000)
        eq(want, result[0] if result else None)
    eq(None, feedback_pattern(action, (720, 405), idle, before, tests[2][1], 600))
    eq(None, feedback_pattern(action, (720, 405), [.5] * 28, before, tests[1][1], 1000))
    return "plan bounds, legacy script compatibility, distinct transient/persistent/delayed frames"


def cfr_evidence(root):
    from PIL import Image
    from video import encode

    raw, out = root / "flash-raw", root / "flash-encoded"
    raw.mkdir()
    out.mkdir()
    for when, color in [(20, "black"), (154, "red"), (190, "black"), (260, "black")]:
        Image.new("RGB", (480, 480), color).save(raw / f"{when}.jpg")
    actions = [{"source_ms": 100, "kind": "tap", "x": 210, "y": 120, "feedback_source_ms": 154}]
    _, frames = encode(raw, out, actions, [], "CTA not verified", 320, viewport=(240, 240))
    flash = next(f for f in frames if f["source_ms"] == 154)
    eq(200, flash["video_ms"])
    Image.new("RGB", (480, 500)).save(raw / "250.jpg")
    expect_error("child_nonzero_exit", lambda: encode(raw, out, [], [], "", 320, viewport=(240, 240)))
    return "short flash survives frame quantization, mixed source dimensions rejected"


def media_audio(root):
    import array
    import base64
    import io
    import math
    import subprocess
    import wave
    from video import _ffmpeg

    tone = io.BytesIO()
    with wave.open(tone, "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        wav.writeframes(array.array("h", (int(9000 * math.sin(i * 2 * math.pi * 440 / 8000))
                                         for i in range(4000))).tobytes())
    wav_uri = "data:audio/wav;base64," + base64.b64encode(tone.getvalue()).decode()
    _, path, data, _ = run_case(root, "media", f"""
<button id="go">Play</button><audio id="clip" src="{wav_uri}" muted></audio>
<script>
go.onclick=()=>{{
  clip.play();
  setTimeout(()=>{{clip.currentTime=0;clip.muted=false;clip.play();}},1000);
}};
</script>""", [{"kind": "tap", "selector": "#go"}, {"kind": "wait", "ms": 1600}])
    eq(True, data["video"]["audio_audible"])
    pcm = array.array("h", subprocess.check_output(
        [_ffmpeg(), "-v", "error", "-i", str(path.parent / "preview.mp4"), "-vn",
         "-ac", "1", "-ar", "8000", "-f", "s16le", "-"], timeout=10))
    start = data["timeline"]["actions"][0]["source_ms"]
    def peak(a, b):
        return max(abs(x) for x in pcm[(start+a)*8:(start+b)*8])
    eq(True, peak(0, 850) < 400 and peak(1080, 1390) > 1600)
    return "HTML media capture honors muted playback and captures a later audible replay"


def zip_cases(root):
    z1, z2 = root / "a.zip", root / "b.zip"
    for path, tag in ((z1, "one"), (z2, "two")):
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("index.html", HTML + "<script src='assets/game.js'></script>")
            z.writestr("assets/game.js", f"document.body.append('label {tag}');")
            z.writestr("aux.html", "Other page")
    one, two = stage_input(z1, root / "one"), stage_input(z2, root / "two")
    eq(True, one["entry_sha256"] == two["entry_sha256"] and one["artifact_sha256"] != two["artifact_sha256"])
    eq(True, (root / "one/resources/assets/game.js").is_file())
    for i, bad in enumerate(("../outside", "./index.html", "symlink")):
        path = root / f"bad{i}.zip"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("index.html", HTML)
            if bad == "symlink":
                link = zipfile.ZipInfo(bad)
                link.create_system = 3
                link.external_attr = (stat.S_IFLNK | 0o777) << 16
                z.writestr(link, "/tmp")
            else:
                z.writestr(bad, "bad")
        expect_error("input_not_self_contained", stage_input, path, root / "rejected")
    return "ZIP resources, full-archive binding, unsafe/duplicate/symlink paths"


def summary_shape():
    from evidence import agent_summary
    shown = {
        "recording_sha256": "a" * 64, "artifact_sha256": "b" * 64,
        "review_status": "needs_review", "failed_checks": [], "coverage_gaps": [],
        "caption": "endcard", "user_accepted": "NOT VERIFIED", "submit_ready": False,
        "timeline": {"actions": [{"feedback": "visible_change"}, {"feedback": "none"}]},
        "checks": {"boot": {"status": "passed", "reason": "visible", "trace": [1, 2, 3]}},
        "video": {"path": "preview.mp4", "sha256": "c" * 64, "duration_ms": 1000, "bytes": 10},
        "frames": [{"id": "f1", "path": "frames/a.jpg", "video_ms": 10, "source_ms": 10, "sha256": "d" * 64}],
        "profile": {"page_hint": {"accepted": False, "ever_accepted": True}},
    }
    out = agent_summary(shown, Path("/tmp/qa-run"))
    eq(True, out["summary"] is True and "timeline" not in out)
    eq("/tmp/qa-run/frames/a.jpg", out["frames"][0]["path"])
    eq("/tmp/qa-run/preview.mp4", out["video"]["path"])
    eq("passed", out["checks"]["boot"]["status"])
    eq(False, "trace" in out["checks"]["boot"])
    eq(1, out["playback"]["visible_feedback_actions"])
    return "recording summary keeps frame paths and omits the event trace"


def replay_handoff(root):
    import hashlib
    from evidence import dump_json
    from play_plan import steps_from_replay

    frames = root / ".replay-frames-test"
    frames.mkdir()
    frame = frames / "2.png"
    data = b"checkpoint fixture"
    frame.write_bytes(data)
    replay = root / "handoff.json"
    events = [{"type": "wait", "ms": 100}, {"type": "hold", "x": 180, "y": 120, "ms": 240},
              {"type": "drag", "x1": 180, "y1": 120, "x2": 360, "y2": 180, "ms": 400}]
    row = {"ok": True, "render_ok": True, "local_input": True,
           "command": "browser.replay", "artifact_sha256": "a" * 64,
           "css_viewport": {"width": 720, "height": 405}, "device_scale_factor": 2, "container": None,
           "console_errors": [], "replay_inputs": events,
           "observations": [{"index": i, "input_type": e["type"],
                             "input_viewport": {"width": 720, "height": 405, "scale": 1}}
                            for i, e in enumerate(events)]}
    row["observations"][2]["screenshot"] = {"path": str(frame), "sha256": hashlib.sha256(data).hexdigest()}
    dump_json(replay, row)
    args = (replay, row["artifact_sha256"], (720, 405), 900, 2)
    steps = steps_from_replay(*args)
    eq(["wait", "hold", "drag"], [step["kind"] for step in steps])
    eq(.25, steps[2]["points"][0]["x"])
    eq(400, steps[2]["duration_ms"])
    expect_error("invalid_replay", steps_from_replay, replay, "b" * 64, (720, 405), 900, 2)
    expect_error("invalid_replay", steps_from_replay, replay, row["artifact_sha256"], (405, 720), 900, 2)
    expect_error("invalid_replay", steps_from_replay, replay, row["artifact_sha256"], (720, 405), 900, 0)
    events[1] = {"type": "key"}
    row["observations"][1]["input_type"] = "key"
    dump_json(replay, row)
    expect_error("invalid_replay", steps_from_replay, *args)
    frame.write_bytes(b"changed")
    expect_error("evidence_stale", steps_from_replay, *args)
    return "reviewed replay handoff validates bounds, gestures, viewport, artifact and checkpoint"


def hint_shape():
    from play_plan import page_hint, page_hint_problem
    good = {"id": "move-1", "action": {"kind": "tap", "x": 0.2, "y": 0.3}}
    eq(True, page_hint(good) is not None and page_hint_problem(good) is None)
    bad = {"action": {"kind": "tap", "x": 0.2, "y": 0.3}}
    eq(None, page_hint(bad))
    eq("expected_id_and_action", page_hint_problem(bad))
    eq(None, page_hint_problem({"wait": True}))
    eq("empty", page_hint_problem(None))
    return "rejected next-action shapes stay diagnostic"


def hint_recovery():
    import asyncio
    from unittest.mock import patch
    import browser_run as browser

    class Session:
        crashed = False
        page_hint = None
        play_path = None

        def __init__(self):
            self.events = []
            self.steps = 0

        def now(self):
            return self.steps * 1000

        def log(self, name, **detail):
            self.events.append({"kind": name, **detail})

        async def scan(self):
            return None

        async def dom(self):
            return {}

    async def simulate(rows, fallback):
        session = Session()
        browser._remember_hint(session, {"__status": "value", "value": {"wait": True}})
        eq(True, session.page_hint["accepted"])

        async def hint(_, mode):
            session.steps += 1
            if mode == "page_qa":
                eq(True, fallback)
                action = ("next", {"kind": "tap", "x": .5, "y": .5})
                return "page_qa", action if session.steps == 4 else "done"
            item = rows.pop(0)
            browser._remember_hint(session, {"__status": "value", "value": {item: True} if item else None})
            return mode, item

        async def action(*args, **kwargs):
            return {"feedback": "visible_change"}

        async def skip(_):
            return None

        with patch.object(browser, "read_hint", hint), patch.object(browser, "act_and_observe", action), \
                patch.object(browser.asyncio, "sleep", skip):
            eq(True, await browser.drive_page(session, None, "page_hint", "wait", 200))
        eq(fallback, any(e["kind"] == "page_hint_fallback" for e in session.events))
        if fallback:
            eq(False, session.page_hint["accepted"])
            eq(True, session.page_hint["ever_accepted"])

    asyncio.run(simulate([None, None, None], True))
    asyncio.run(simulate([None, None, "wait", "done"], False))
    return "non-action wait followed by malformed hints falls back only if the hook does not recover"


def run_tests():
    from video import doctor, _ffmpeg

    def run(test, root):
        try:
            return test(root)
        except AssertionError as exc:
            raise AssertionError(f"{test.__name__}: {exc}") from exc

    with tempfile.TemporaryDirectory(prefix="playable-qa-selftest-") as directory:
        root = Path(directory)
        env = os.environ.get("PLAYABLE_QA_FFMPEG")
        os.environ["PLAYABLE_QA_FFMPEG"] = str(root / "absent")
        try:
            expect_error("ffmpeg_missing", _ffmpeg)
        finally:
            if env is None:
                os.environ.pop("PLAYABLE_QA_FFMPEG", None)
            else:
                os.environ["PLAYABLE_QA_FFMPEG"] = env
        eq(True, doctor()["ok"])
        cases = ["input error + H.264 encode/decode", summary_shape(), replay_handoff(root), zip_cases(root), plan_and_feedback(root),
                 cfr_evidence(root), hint_shape(), hint_recovery()]
        with ThreadPoolExecutor(max_workers=2) as pool:
            cases.extend(pool.map(lambda f: run(f, root), (normal, touch_and_swipe, early_and_network, negative,
                                                     navigation_only, message_mock, page_audio, guided_mobile,
                                                     media_audio, landscape_script, generic_hint,
                                                     canvas_without_hint, incomplete_script)))
        return {"ok": True, "cases": cases, "passed": len(cases)}
