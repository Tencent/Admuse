# Assets from the game's own frames

Every asset in a playable comes from what the user supplied: a gameplay recording, screenshots, a
logo, a font, store links, and any art, 3D, sound or music the studio already has
([existing-assets.md](existing-assets.md)). With no recording or screenshots, it comes from the
user's one-paragraph brief. Generation rebuilds what the frames show at full detail; it never
invents the game.

## Inputs

| Case                       | Motion and payoff from                 | Stills (plate, sprites, HUD) from                                  |
| -------------------------- | -------------------------------------- | ------------------------------------------------------------------ |
| Recording only (preferred) | the recording                          | its frames                                                         |
| Screenshots only           | the genre guide and `game_description` | the screenshots                                                    |
| Both                       | the recording                          | the screenshots; frames for poses and effects the screenshots lack |
| The studio's own files     | the recording                          | the supplied files ([existing-assets.md](existing-assets.md))      |
| An idea only               | the brief, then the genre guide        | supplied art first, then concept screens as needed                   |

- Where a recording and a screenshot disagree, the recording wins for behavior, the screenshot for
  art.
- With screenshots only, the beat sheet and timings come from the genre guide. Ask for a short clip.

### From an idea

The brief is one paragraph: the world, what the finger does, the big moment, how a round ends. It
plays the recording's role.

- After the genre answer, cover the calm first screen (the waiting state, the target visible) and
  the big moment (the signature payoff). These are checkpoints, not a limit on images or rounds.
- Generate them like any other asset (see Generating, the concept-screens rows).
- The stated budget covers the whole build: count the screens against it before pricing the other
  assets.
- Unattended, start each paid batch only when its estimate fits what is left of the budget.
  With no budget, or for a batch that would exceed it, report the estimate and stop.
- When the user also supplied art, its mode from [existing-assets.md](existing-assets.md) wins:
  - **As supplied:** make no screens. A slot the game needs with no file is a question for the user
    (unattended: report it and stop).
  - **Complement or derive:** the screens fill only what that art leaves missing. Skip them when it
    leaves nothing. The supplied characters and props do appear in the screens, drawn from the
    uploaded references to match their shapes, colors and shading; the screens generate only what
    the supplied art lacks (background, layout, effects). A supplied logo goes in as a style
    reference and is never redrawn. Make them image-to-image, not text-to-image, and the supplied
    art as references ([existing-assets.md](existing-assets.md), section 4), so they match it.
- They then serve as the screenshots: plate, sprites and HUD come from them.
- They are already downloaded files: skip the contact sheet and the upload. Their source labels in
  the asset map are `concept 1` and `concept 2`.
- Build only what the brief and the genre guide state. A mechanic neither names stays out.
- Where they disagree (one boss in the brief, a crowd clash in the guide), the brief wins. The guide
  fills what the brief leaves out, motion and timing included. Note the difference in
  `analysis/brief.md`.
- In `analysis/brief.md` and `notes.md`, call the build a concept, not the user's game.
- Without store links, the template's placeholder links stay in, and the CTA would open them. The
  packages are preview only: say so first in `notes.md` and in the handover, and never hand them
  over for a campaign.

## Rights and source check

Answer these at the top of `analysis/brief.md` before using any frame:

- **Rights.** An ad for a game needs the owner's assets or written permission. Ask the user to
  confirm they own or license the game. Write the answer, or "not confirmed".
- Unattended, write "not confirmed", build, and open `notes.md` with it: the build is a test until
  the user confirms the rights.
- From an idea, write "concept" and whether a game exists yet. Supplied files still need the answer
  below.
- **Supplied files** need the same answer, and a license for the game does not always cover ads
  ([existing-assets.md](existing-assets.md), section 7).
- **First-party capture or third-party video?** A video found online is a reference only. Ask for a
  raw device capture, the logo, the store links and the font.
- **Platform UI is never art.** Do not copy player controls, captions, overlays or face-cams,
  watermarks, the mouse cursor, letterbox bars, progress bars, timestamps, or anything after a cut
  to another clip. List what you see.
- **Crop per element before uploading,** so no job sees an overlay. Never use footage past a cut.

## Working with frames

- Make a 4 fps contact sheet first, then pull full-resolution PNGs only at chosen moments.
  `scripts/frames.py` does both and prints the paths as JSON:
  `python3 $SKILL/scripts/frames.py $P --video intake/gameplay.mp4 --times 0.2,1.4,3.0`.
  It uses ffmpeg from PATH or the imageio-ffmpeg binary, and never uploads anything.
- The same clip carries sound, usually the game's own music and hits, but they are mixed into one
  track. Measure it with `--analyse` and compose new audio to match, rather than lifting samples:
  see the audio note under the asset table.
- Pick frames per element, not one master frame: the calm setup frame for the HUD and the plate, the
  clean moment after effects for pieces, the payoff moment for the hero pose. Skip motion-blurred
  frames.
- Downscale or crop 3 to 5 frames and pass them in that job's `input_images`. Give each job only the
  frames that show its elements.
- The asset map in `analysis/design.md` lists the source frame of every asset (`f_0.1`,
  `screenshot 2`, or "code").
- **Recordings glitch.** Numbers drift, labels flip, pieces change color. Write them under
  "recording glitches, do not copy" in the brief, and redraw every HUD number live.

### Matching an effect's motion (VFX, interaction & UI blueprint)

A contact sheet says an effect happened; it does not say it lasted 300 ms, grew from 0.4x to 1.6x,
flashed `#ffd23a` and drifted 30 px up. Measure every key dynamic effect with dense framing instead:

```
python3 $SKILL/scripts/frames.py $P --video intake/gameplay.mp4 --motion 3.2,5.3,12.4
python3 $SKILL/scripts/frames.py $P --video intake/gameplay.mp4 --motion 5.3 --motion-box 0,900,720,380 --motion-span 1.5
```

For each timestamp it decodes a dense burst at the source frame rate, writes a timestamp-labeled
**dense contact strip** (`analysis/motion/strip_<t>.png` — pass to `vision_analyze` to inspect
particle shapes, glow layers, hit-stop and UI transitions frame-by-frame), and reports `duration_s`,
`grow_s`, `growth_ratio`, `easing_hint` (`ease-out` / `ease-in` / `linear` / `burst-hold-fade`),
`dominant_colors` (top 3 peak VFX hex colors), centroid travel, and per-frame `curve`.

Record a 3-pillar blueprint in `analysis/brief.md` and `analysis/design.md` before coding:

1. **VFX:** every key effect (tap feedback, hit/merge/clear burst, trail, combo glow, payoff, screen
   shake/flash) mapped to its dense strip and `--motion` numbers (duration, growth, easing, hex colors).
2. **Interaction model:** exact gesture (`tap`, `hold`, `drag-direct`, `drag-joystick`, `swipe`),
   hit/snap tolerance, drag ghost/preview, pointerdown vs release semantics, and invalid-move feedback.
3. **UI blueprint:** normalized HUD bounding boxes `(x%, y%, w%, h%)`, counters/progress bars, safe
   top/bottom margins, and sampled fill/stroke/text color tokens.

Use `--motion-box x,y,w,h` when something else is moving at the same moment (a score counter, a
timer); without it the measurement includes whatever else changed and the numbers belong to no single
effect. The burst decodes at the source's own frame rate, and the report says so when that differs
from the requested rate: on a 20 fps capture a "300 ms" effect cannot be resolved finer than 50 ms.
Use separate boxes or bursts for the opening reveal, a drag preview versus the commit burst, and
an animated background object versus nearby scenery. For looping background motion, include at
least one visible cycle when the source provides it and compare an object landmark with a fixed
one. Verify around foreground occlusion in the finished playable; a color/pixel difference alone
cannot show that the intended object moved.

- **Missing views** (a level-2 tower never shown, a worried face) are designed as variants of what
  the frames show. List them as open questions for the user.

## Generating with the host tools

Generation runs through the host's own tools, not Scenario MCP; the mapping and its rules are in
[host-tools.md](host-tools.md). For each asset:

1. `media_model_params` first: confirm the aspect ratios, resolutions and how many reference images
   the host accepts. Size the job from what it returns, not from a remembered Scenario schema.
2. `image_generate` with the prompt and, when the row calls for references, those files in
   `input_images` (1 to 8 local workspace paths). Download remote references with
   `mcp__adcreativebuddy-tools__download_url` first. One call returns one image.
3. Read the return: `ok`, `error`, `cancelled`, `mode`. `mode: "prompt_only"` means the references
   were dropped and the style match failed; fix the input and call again rather than shipping it.
4. `mcp__adcreativebuddy-tools__download_url` on the returned `image_url` (or `file_key`), then use the returned
   `sandbox_path` or `absolute_path` on success.
   An image that only exists as a URL is not an asset yet.

No quote endpoint exists here. State the number of images, a per-image estimate and its uncertainty
before the batch, get the budget, and never present an estimate as a `dry_run` quote.
Check the result in its intended layout. If a necessary asset still fails, change the references,
prompt or edit strategy and retry within the authorized budget. Reuse accepted assets. There is no
fixed two-call or two-round limit.

| Asset                                     | Source | Settings that worked                                                                  |
| ----------------------------------------- | ------ | ------------------------------------------------------------------------------------- |
| Concept screens, no supplied art          | t2i    | portrait 9:16, 2 screens; the first as a reference for the second if accepted         |
| Concept screens, supplied art guides them | i2i    | portrait 9:16, 2 screens; as in section 4 of [existing-assets.md](existing-assets.md) |
| Plate                                     | i2i    | 2 to 3 frames as references, high quality, 1152 x 2048                                |
| Sprite sheets                             | i2i    | transparent background if the model offers it, 1536 x 1024, 3 x 2 cells, the frames that show each piece |
| Logo, only when none was supplied         | i2i    | transparent background, frames as style references                                    |
| Clean render for 3D                       | i2i    | 1024 x 1024, one object, plain mid-gray background                                    |
| 3D model                                  | gap    | no confirmed host equivalent; see [host-tools.md](host-tools.md)                      |
| Seamless texture                          | t2i    | 1024 x 1024, tiles in both directions                                                 |
| SFX and music                             | supplied or licensed  | Match scenes and controls; synthesize only gaps. See [audio selection](audio-selection.md). |

Use [audio selection and import](audio-selection.md) as the production workflow. The following
are source and fallback reference options (all encoded offline by `prep_assets.py`):

1. **Supplied files:** prefer fitting audio from `intake/` cleared for the creative.
2. **Fitting production assets licensed for interactive ads, before synthesis.** One instrumental
   bed is the default. Use [audio selection](audio-selection.md) for current catalogue guidance and
   evidence requirements. Use the host tool to fetch the production file or archive and record
   the source and licence in `assets/audio_sources.json`; a preview is not a production asset.
3. **Local procedural DSP (`scripts/synth_audio.py`, 38 SFX recipes + 8 loop-exact BGM beds):**
   - **`recipe`** — built-in effect or bed (`pop`, `pour`, `glass`, `merge`, `hit`, `laser`, `explosion`,
     `boost`, `unlock`, etc.; BGM beds: `arcade`, `chill`, `tense`, `upbeat`, `casual`, `action`,
     `fantasy`, `funky`).
   - **`recipe: "auto"`** — for recorded fallback cues, picks a DSP recipe from
     `SFX_PROFILES` / `MUSIC_PROFILES` and shapes it with `match`. Legacy SFX-only projects
     without an audio ledger can match a local `--library`; it never selects BGM.
   - **`custom`** — a project module with `render(params, dsp)` returning a 1-D array.

`--analyse` also appends `recommended_music` and per-effect `recommended_recipe` straight into its
JSON output so `audio_spec.json` can adopt them directly.

### Matching an effect to the recording

`--analyse` reports the clip's *transients*, not just its average. Each entry carries when it fired,
how long it rang, its spectral centroid, whether it glides up or down, and a `role`:

```json
{"at_s": 1.0, "duration_s": 0.13, "centroid_hz": 3148, "glide": "flat",
 "role": "effect", "lift_above_median_db": 45.6}
```

`role` separates the game's sound effects from its music bed. It cannot be done by beat position (a
designer may place effects on the beat too), so each transient's peak is compared with the clip's
median level and the split is taken at the widest gap in the sorted lifts: a bed's kick sits at a
steady level, a game effect stands well clear. Use the `effect` rows; ignore the `bed` rows, or the
ad reproduces the metronome.

Use these measurements when choosing real tracks or shaping the remaining synthesized cues.
Write only those fallback entries; the agent maps a cue to a game event, while analysis only
sees acoustics. Do not copy the full `--write-spec` output into the delivered sound set.

```json
{"name": "coin", "recipe": "pickup",
 "match": {"duration_s": 0.13, "bright": true, "centroid_hz": 3148, "decay": 1.2, "glide": "up"}}
```

- `duration_s` trims the body to the measured ring time.
- `bright` moves the top end (a modest lift, or a low-pass for a dull hit).
- `decay` reshapes the envelope: above 1 falls faster, below 1 rings longer.
- `centroid_hz` and `glide` are **checked, not applied**. If the recipe cannot reach the measured
  brightness, or the recording's hit sweeps a way the recipe does not, the script prints a note
  naming a recipe that can. Believe it: a recipe's own voice is part of its identity, and forcing a
  thud to sound like a coin produces neither.

Recipes by brightness (this skill's measured centroids), for choosing rather than bending:
`tap`/`blip` ~4.9k, `sizzle` ~5.2k, `powerup` ~4.8k, `pickup` ~3.2k, `clash` ~3.3k, `whoosh` ~2.8k,
`chime` ~2.3k, `shot` ~2.0k, `fail` ~1.8k, `warp` ~1.8k, `jump` ~1.2k, `dunk` ~1.1k, `gate_bad`
~1.1k, `hatch` ~0.9k, `gate_good` ~0.9k, `pop` ~0.7k, `ouch` ~0.6k, `thump` ~0.2k.

Both write to `assets/raw/` and go through `prep_assets.py` unchanged. A file the studio supplied
always wins over a generated one of the same name.

**The recording is a reference, not a source.** A gameplay capture has its music and its sound
effects mixed into one track, so lifting a stretch of "music" also lifts every gate, pop and clink
that happened during it, and there is no reliable way to separate them here. So the clip is
measured, never copied:

```
python3 $SKILL/scripts/synth_audio.py $P --analyse intake/gameplay.mp4
```

That reports tempo (with a confidence), spectral centroid, a low/mid/high energy split, onset rate
and levels. Write the bed and the effects from those numbers: match the tempo with `bpm`, the
brightness with oscillator choice and filtering, and the density with `bars` and the recipe if
synthesizing. Note how the selected audio matches the evidence and what was actually listened to.

`--list` prints the recipes; `--measure` prints levels and loop seam, the same numbers
`asset_inventory.py` reports. A custom render is validated before it ships: finite 1-D array,
sensible length, not silent, inside the project. Full contract and limits:
[host-tools.md](host-tools.md).

`gap` rows are blocked lanes: keep the requirement in the design, list it in `notes.md`, and never
substitute a stand-in and call the step complete. A supplied file for a gap row is used as supplied.

Lane notes keep their prompt and rejection patterns:
[existing-assets.md](existing-assets.md) (references and style matching),
[3d-games.md](3d-games.md) (3D decisions), and the archetype guides (sheets, cut-outs, timing).

## Prompt patterns

- **Plate:**
  1. "Remove: ..." naming every character, item, effect, number and HUD element with its position.
  2. "Keep exactly the same: ..." for the scenery, framing and camera.
  3. "Fill where characters were with matching floor; nothing on the floor."
  - For soft frames add "the frames are small and a little soft: redraw at full detail, same
    design".
  - Name reusable slots to empty: "the five round slots become empty wooden recesses".
  - **Occluded areas are generated, not faked.** Where the game's own UI covered the background (a
    panel, a HUD bar, a modal), the plate is missing that region: extend it with an edit or a
    generation that matches the surrounding style, colour and light. A plate stretched to fill, a
    blurred upscale, a mirrored strip or a tiled repeat all read as a broken build at phone size, and
    are visible in the first screenshot a reviewer takes. If the region cannot be recovered
    convincingly, crop the layout so it is never shown.
  - The plate must reach the edges of every viewport it will be seen at. Generate or edit it
    taller/wider than the play area if the brief wants a filled background, rather than leaving the
    runtime to stretch it.
- **Sheets:**
  - "Strict 3 columns by 2 rows, exactly one element per cell, generous empty transparent space,
    nothing crossing a cell border, no grid lines, no labels."
  - Number each cell with its view direction.
  - For color variants: "match the pieces in the reference frames exactly; only the color changes".
  - Ask for blank panels (gates, buttons) and draw the numbers in code.
  - Use two sheets (characters, props) rather than one crowded sheet.
- **Cutting sheets.** The grid is never exact: cut with `"blob": n` and check
  `prep_assets.py --blobs`. Glowing art (stars, rings, fire) touches across cells: cut it with
  `crop` boxes and `"largest_blob": false`. Drop glow halos with `alpha_floor`.
- **Logo.** Use the user's logo when supplied, keyed off a plain background with `"key": true`.
  Otherwise ask for a transparent background first, and key a flat background only as the fallback.
- **Music:** "Starts immediately at full energy on the first beat, no intro, no fade in, no outro,
  loops seamlessly." Trim trailing silence with `max_s`.
- **SFX:** short, with an instant onset. Nobody can listen during an agent run: pick by onset and
  loudness, boost quiet takes with `boost_db`, and say in the report that the audio was not heard.

## Report

`notes.md` lists, for every asset, its source frame or supplied file, the tool and prompt that
produced it, the returned image URL or COS key, a hash of the delivered file, the tuning, any host
capability gap that blocked a step, and what to look at first.
