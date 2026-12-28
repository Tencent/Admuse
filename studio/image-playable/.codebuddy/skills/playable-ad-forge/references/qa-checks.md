# QA checks, build refusals and the game contract

`qa.py` drives the built files in headless Chromium through Playwright, inside a fake container per
network. A fake container proves the wiring, not the network's own validator: test in each network's
preview tool (see [networks.md](networks.md)).

Build `web` for the core gameplay probes. Pass `--targets web,<network>` to scope QA to the
intended outputs and ignore unrelated packages left in `dist`. If the task includes a losing
route, pass `--require-fail` to prove the three-failure terminal route; otherwise a missing bot
is recorded as `not_provided` rather than as a pass. For targets where automatic navigation was
explicitly configured and is allowed, pass those same targets to `--auto-cta`. This tests the real routes against the target's
stand-in, not actual store navigation or official approval.

Use the current command's exit status and the report's `artifacts_sha256` for the exact HTML/ZIP
being delivered. A partial `--only` report covers only those checks and does not replace a full
report. Retest after changing a deliverable. Compare the source and current screenshots for
gesture, feedback, replenishment and layout; a successful bot is not a visual or audio review.
Inspect the first live target/relation, actual input path, before/during/after feedback and result
state in the final HTML, at narrow and wide sizes. For drag or hold, cancel without scoring. Check
opening, play and ending Canvas frames and hit areas for any audio glyph, label, knob, invisible
toggle or replay action; the DOM scan cannot read canvas artwork. The
`runs.hook.changed_pixels` / `motion_detected` diagnostics do not fail a clear static or small
cue and never establish correct guidance. Strict reconstruction also checks viewport bounds
and required assets. Follow the [reconstruction evidence checklist](reconstruction.md).

Use cases to calibrate the review, not motion presets: a pair-matching game can verify the exact
two legal cells and their connection/cleared state; a flick game can compare aim and force during
the drag, then cancel and release in separate runs; a tray game can verify that the exposed tile
flies to the correct slot and that the actual set resolves. The ending should carry the measured
outcome from that route. Inspect what's legible before the store opens and what remains if it stays.
As a creative review, mentally remove the game name and swap its art. If the opening, HUD or ending
still fits an unrelated title without changing anything, return to this brief's actual input and
state. Don't redesign necessary standard controls or faithful source elements just for novelty.

New projects use `--require-bgm`: in addition to the audio checks, a selected bed must start
after `audioActivation` (or legacy `firstTouch`) and before the result on the active route.
For viewport audio, a standalone fresh-page blank click/tap must also enable audio without starting
play. The checks compare prepared MP3 hashes
to Web `sounds`, decode the entries, and verify selected playback on real bot routes. Use
`--require-audio` alone for explicit no-music projects or unchanged legacy audio.
Use `--require-fail` and `--require-timeout` for available losing and active-timeout routes. Pass
the same `--orientation` as the build for Google/Pangle package checks; verify actual viewport
behavior independently. Local checks do not certify official network placement.
Audition the final mix when possible; report what was not listened to or exercised.

## Iteration and delivery

Use the same build and runner for both phases. Each explicit profile prints a project-relative
report path under a fresh `qa/<profile>-*/` directory; screenshots and comparison sheets are next
to that report. A later iteration cannot replace delivery images, even for an identical build.
Calls without `--profile` keep the existing report and screenshot paths for automation.

- **Core input or rules:** `--profile iterate --touch` runs Web `active` by default. Add
  `--only active,fail --require-fail` for a true losing route. A rejected or canceled action is
  a separate case: check its actual state/feedback and that it did not commit, even if it never
  increments a failure counter. If the runner cannot express an input sequence, keep a small
  project-level browser probe and document the asserted deltas. Do not fork the common runner.
- **Visual or motion adjustment:** add `--only active,story --story-frames before,peak,settled`
  using this project's frame names. Select `idle` for an untouched opening or `fail` for the
  applicable losing beat. Selected storyboard routes play at real speed, sample during a drag
  and fail if requested frames are missed. `story` skips the viewport sweep; `shots` is still
  the viewport/layout check. Use `COMPARE` for source pairing and inspect the actual captures.
- **Layout or copy:** select `shots,cta` for geometry and its hit regions, and `i18n` for locale
  changes; inspect text and live targets in the affected sizes and phases. **Audio:** select
  `hook,active` with `--require-bgm` for a selected bed or `--require-audio` for an applicable
  audio ledger; include `fail` if the ledger probes it. **Container or store change:** explicitly
  add the changed target(s) and select `cta,gate` and any affected `active,fail,timeout` routes.
  Keep the relevant `--auto-cta` targets to exercise terminal host calls.

A new playable or broad revision runs `--profile delivery --targets <final-targets>` with every
applicable gate in the quick reference. It runs the whole suite, so partial `--only` selections
are rejected. It does not shorten or substitute a Web trace for target-specific terminal runs.
If a host runner cannot fit the duration, use a supported runner/time budget that can finish;
`qa.py --timeout` limits **simulated seconds per route**, not the host command's wall-clock budget.
For a narrow revision, verify affected checks plus one core action and report the scope. A legacy
HTML-only revision without `qa_bot.py` can use scoped probes and manual evidence; report which
Forge gates were not run and preserve its original runtime.

Use the report printed by the successful command. Verify `profile`, `passed`, `targets`,
`requirements`, `artifacts_sha256` and the adjacent evidence before handing off. `profile: delivery`
means the full check selection ran; the report still distinguishes provided and untested routes.
A pass does not replace the required source comparison, in-game audio/Canvas review or the network's
own checks. Finish QA on the final candidate and keep its evidence through upload. A repeat command
executes fresh QA; when nothing changed you can cite the completed current run without issuing
another command. Recheck affected evidence if the deliverable, bot, source references or required
scope change; a previous run is not evidence for a new build or a different test environment.

## Base checks

| Check                                        | Rule                                                                          |
| -------------------------------------------- | ----------------------------------------------------------------------------- |
| `audio_off_before_first_touch`               | no `AudioContext` before the first tap                                        |
| `no_mute_or_replay_controls`                | no sound or replay control at launch or at the end; also inspect canvas artwork and hot zones visually |
| `i18n_4_langs_ready`                         | runtime smoke check for the English, Spanish, Portuguese and legacy Simplified Chinese CTAs |
| `i18n_*` startup probes                      | explicit URL/host precedence, English default, optional market aliases including `zh-HK`/`zh-TW`, and HTML `lang` |
| `i18n_copy_*_complete`                       | each supplied locale and the required Spanish/Portuguese variants cover the English game keys with matching placeholders; inspect actual rendering separately |
| `idle_reaches_endcard`                       | an untouched viewer reaches the end card                                      |
| `idle_never_autoplays`                       | untouched, `qa().progress` exists and stays 0 until the end card              |
| `idle_timeout_endcard_by_15s`                | untouched, the end card shows within 15 s                                     |
| `touch_once_then_idle_reaches_endcard`       | one tap at 0.8 s, then nothing: the idle timeout or the cap ends it           |
| `recording_*`                                | `--require-reconstruction` requires contract v2, viewport/audio probes and card checks |
| `reconstruction_sweep_*`                    | actual Chromium resize samples every 24 CSS px from 360 to 1440 at a fixed height; verify bounds, button alignment, bounded steps and the bottom/side anchors |
| `viewport_audio_*`                          | blank mouse/touch activates audio without a play contact, action sound, clock, progress or exit |
| `*_single_download`, `*_download_bounds`, `*_card_hit` | custom viewport geometry has one working, in-bounds download target or none without a destination |
| `active_core_progress`, `active_reports_result`, `active_reaches_endcard` | real input advances gameplay and reaches a reported result; does not need to be a win |
| `active_core_event`, `active_wins`, `active_matches_expected_result` | checked when declared by the bot; choose the game's actual success criterion |
| `*_calls_terminal_cta` / `*_terminal_cta_timing` | on each exercised automatic exit route, observe the host call exactly once, immediately for a counted outcome or 1–2 s after the time cap |
| `fail_path_loses`                            | when a losing route is supplied, `qa_bot.fail` reaches a losing result and end card |
| `fail_path_counts_real_failures`, `fail_path_gameplay_event` | required fail route verifies actual emitted count, terminal reason and project event when declared |
| `cta_{meta,google}_{endcard,pill}_calls_...` | 4 checks: both buttons call the network's CTA                                 |
| `zero_network_requests`, `no_console_errors` | across every run                                                              |
| `meta_size_ok`, `google_size_ok`             | 2 MB HTML for Meta, 5 MB ZIP for Google                                       |

## Per-network checks

Run for every network built into `dist/`, on top of the base 19:

| Check                                     | Rule                                                                    |
| ----------------------------------------- | ----------------------------------------------------------------------- |
| `cta_{net}_{endcard,pill}_calls_{api}`    | the exact CTA call of that network, from both buttons                   |
| `cta_{net}_first_tap_never_opens_store`   | applovin, unity, mraid: the first tap on PLAY FREE opens nothing        |
| `cta_mintegral_load_calls_gameReady`      | plus `..._endcard_signals_gameEnd`                                     |
| `cta_{net}_preserves_end_state`           | the end-card download action does not reset the game                    |
| `cta_{net}_opening_does_not_start_play`   | opening CTA changes neither progress nor play clock; viewport-audio builds also verify audio activation |
| `cta_web_same_store_same_page`            | both Web download taps request the same device store URL with `_self`, active user gesture, and no popup features |
| `*_terminal_store_same_page`              | enabled Web terminal CTA requests the same store URL with `_self` and no popup features |
| `cta_{net}_{device}_store_route`          | Web/MRAID select the configured URL on Android, iPhone and iPad desktop mode; the unsuffixed check covers desktop |
| `cta_{net}_{device}_correct_availability` | a missing link for the test device hides the CTA and does not open the other store |
| `cta_liftoff_endcard_posts_complete`      | Liftoff gets `complete` at the end card                                 |
| `gate_{net}_nothing_runs_before_viewable` | applovin, unity, mraid, mintegral: no clock, no audio, no tap before go |
| `gate_{net}_runs_after_viewable`          | plus `..._pauses_when_hidden` (clock and sound) and `..._resumes`       |
| `{net}_size_ok`                           | the deliverable is under that network's cap                             |
| `package_ok_{net}`                        | ZIP targets hold `index.html` at the root; pangle also `config.json`    |

## The QA bot (`qa_bot.py`)

- `active(snap, t)` exercises a real core action; `fail(snap, t)` exercises a real losing path. A fail bot that returns `None` is the
  idle run again, so the losing path stays untested.
- Set `ACTIVE_EXPECT` to the action and outcome that matter for this game, e.g.
  `{"min_progress": 1, "event": "tray_resolved", "data": {"tiles": 3}, "result": "score"}`.
  `--require-reconstruction` requires the event for a real completed source action. Omit
  `result` when no fixed result code is appropriate. `qa().progress` should reflect the
  actual action, not the clock alone. `qa().playTarget = {x, y}` can name the first valid contact
  for lifecycle/idle probes (client pixels); otherwise the probes try the first `qa().pieces` point.
- `--require-fail` defaults to three real failure attempts. For a different observed ending,
  set the real `maxFails` in the game and declare e.g.
  `FAIL_EXPECT = {"fails": 1, "event": "tray_full", "data": {"slots": 7}}`. Emit that gameplay
  event at the actual terminal condition before `PA.session.fail()`. Never add bot-only counters.
- `timeout(snap, t)` starts real play and lets the active cap expire without triggering a win,
  failure, or unrelated idle ending. Do not advance the clock or rewrite the config in the bot.
- Bots make the first touch themselves and may read any field of the `qa()` snapshot.
- `STORYBOARD` names frames of the active run; `STORYBOARD_IDLE` frames of the untouched run. Sample
  the hook at 0.6 s or later: the template tweens it in after 0.1 s.
- Triggers filter on event data: `{"event": "bench", "data": {"count": {">=": 4}}}`.
- `COMPARE` maps storyboard frames to recording frames for `storyboard_vs_real.jpg`.
- For replica review, include the card and guide at the real contact, motion and release beats.
  Exercise negative cases, including reflow mid-gesture and separately canceled drag if relevant,
  using the delivered HTML. A matching shot-time or final count alone cannot show faithful controls.
- A level a good player clears faster can declare `ACTIVE_LENGTH = (lo, hi)`; the check is then
  named `active_length_<lo>_<hi>s`. The default active-play cap is 30 s; never pad the level.
- A full run with software WebGL has taken about 2.5 minutes. Targets, available routes, host
  speed and real-time motion capture all affect the wall-clock duration.

## Paired motion evidence for new recording replicas

Run `--require-reconstruction --require-motion-evidence` on the same outputs you will deliver.
Declare before/peak/settled captures in `MOTION_BEATS` in `qa_bot.py`; use string IDs and unique
frame names. Choose the route appropriate to the effect: `idle` → `STORYBOARD_IDLE`,
`active` → `STORYBOARD`, `fail` → `STORYBOARD_FAIL`. Pair each named capture to a real source
frame with `COMPARE`. For example:

```python
STORYBOARD = [
    ("before", {"snap": lambda s: s["ready"] and not s["acted"]}),
    ("feedback_peak", {"event": "action_committed", "delay": 0.12, "within": 0.12}),
    ("settled", {"event": "feedback_settled"}),
]
MOTION_BEATS = {
    "primary_action": {"kind": "action", "route": "active", "frames": ["before", "feedback_peak", "settled"]},
    # Also add real opening, background and outcome entries for this recording.
}
COMPARE = {
    "before": "analysis/frames/f_2.4.png",
    "feedback_peak": "analysis/frames/f_2.83.png",
    "settled": "analysis/frames/f_3.13.png",
}
```

In the full declaration include `opening`, `action`, `background`, and an active `outcome`; use
the idle route for a passive opening and the active route for a player-triggered opening.
`--require-fail` also requires the losing `outcome`. If the source really lacks introductory or
background motion, or cuts before an outcome, use `MOTION_NOT_SHOWN` keys `opening`, `background`,
`outcome` (active), or `fail_outcome` with the inspected interval and observation. That exception
doesn't waive testing the actual result in HTML. The report lists capture times and emits
`motion_<beat>.jpg` next to the report. A missing
or unreadable reference, a missed capture, out-of-order frames, or three identical images on
either side fails that beat. Evidence runs sample at real speed, including inside the bot's
drag. Set `within` (seconds) on precise time/event triggers to reject a late capture; for
frame-short or overlapping feedback, compare a denser clip or region as needed.

Review the actual matches against the source, including triggers, object anchors, sequencing,
timing and layering; a pixel change or a story label alone is not a quality check. Check the
qualifying and rejecting gameplay routes separately. For a narrow revision, use the relevant
paired motion captures and adjacent regression without forcing migration of an existing HTML.

## What `build.py` refuses

- External `src` or `href`, except `exitapi.js` on `google` and the playable SDK on `pangle`.
- `fetch`, `XMLHttpRequest`, `localStorage` and `sessionStorage` in the game's own code.
- Emoji code points in the source.
- Platform names (`App Store`, `Google Play`, `Play Store`, `iOS`, `Android`, `Apple`) in CTA labels.
- A deliverable over its network's size cap (exit code 1, `OVER LIMIT` in the log).
- An unknown network name.

Files the studio supplied get the same refusals, caps and checks as generated ones: `qa.py` cannot
tell them apart. Read the size estimate in `analysis/assets_inventory.md` before the first build,
and check by eye that compression did not damage the supplied art
([existing-assets.md](existing-assets.md), section 6).

## What the game must do

- Emit `result` with a truthful nonempty `result` key (`win`, `close`, `score`, etc.) when play ends,
  then `endcard`. An untouched idle screen may show the invitation without a played result.
- Do not emit `replay` or add any replay or mute UI. `endcard` signals `PA.net.gameEnd()`.
- Expose `qa()` with `phase`, `scale`, `progress`, client-coordinate targets and `cta`.
- Route every store exit through `PA.net.cta()`. Prefer the shared download card, pill and end
  card: they defer touch/pen navigation to pointer-up so Web preserves user activation for the exit.
  Custom CTA regions can use `PA.hit(x, y, w, h, null, true)` for that same input handling.

## After 19 of 19

All checks passing is the floor. In the report's evidence directory, open these and fix anything
unreadable, overlapping, too small or off-model:

- `hook_*.png`;
- the final `story_*.png` and `view_*.png`;
- `storyboard_vs_real.jpg` and the applicable `motion_<beat>.jpg`.

Each archetype build found 5 or 6 such bugs this way.
