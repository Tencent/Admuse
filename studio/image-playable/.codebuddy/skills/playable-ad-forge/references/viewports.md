# Viewports: element-level layout

New recording replicas use the shared continuous layout with a project-designed card. In creative
adaptations and older builds `game.layoutViewport` can choose another composition. Strict builds
use a continuous scene without blurred side panels. Draw and hit-test the download in the same place.

The recording's aspect ratio is a design reference, not a canvas size. A playable that scales one
720 x 1280 bitmap as a unit is correct on a phone and wrong everywhere else: on a desktop window the
game shrinks into a band of black, the download card is bolted to the bottom of a portrait frame, and
the hint hand points at a spot the eye has already left.

This page covers the case the runtime's default does not: the game area, the hint, the copy and the
download card positioned independently, so each one is legible at every size.

## What the runtime already gives you

`PA.view` (read it, never write it) is recomputed on every resize:

| Field | Meaning |
| --- | --- |
| `W`, `H` | viewport in CSS pixels |
| `s` | logical-to-CSS scale |
| `gx`, `gy` | where the game area starts, in CSS pixels |
| `gw`, `gh` | the game area size in CSS pixels |
| `w`, `h` | the game area in logical units (720 x 1280 by default; tall phones yield `h` ~1560-1600) |
| `aspect` | viewport aspect ratio `W / H` |
| `safe` | `{ top, bottom, left, right }` safe-area insets in logical units (from `env(safe-area-inset-*)`) |
| `letterbox` | true when the window is wider than 3:4 |

`resize()` reads `window.visualViewport` (falling back to `innerWidth`/`innerHeight`) and listens to
`visualViewport.resize` so mobile browser bars and orientation switches never leave stale dimensions.
Anchor HUD elements to relevant gameplay locations and safe areas so notches and host controls
do not overlap scores or tap targets. There is no required top bar.

### Mainstream phone viewport matrix (`qa.py --only shots`)

`qa.py` captures five phone/tablet reference viewports plus transition and desktop views for
responsive layouts. Reconstruction v2 also sweeps the widths between anchors:

| Screenshot | Size (CSS px) | Ratio | Represents |
| --- | --- | --- | --- |
| `view_iphone_se.png` | 375 x 667 | 16:9 | compact iPhone / baseline portrait |
| `view_iphone_15.png` | 393 x 852 | 19.5:9 | iPhone 14/15/16 Pro (Dynamic Island) |
| `view_android_tall.png` | 412 x 915 | 20:9 | Samsung Galaxy S24 / Pixel / Xiaomi |
| `view_landscape.png` | 844 x 390 | 19.5:9 | landscape phone |
| `view_tablet.png` | 768 x 1024 | 3:4 | iPad / tablet portrait |

`PA.toLogical(cx, cy)` and `PA.toClient(x, y)` convert between the two spaces. Draw the game in
logical units and let the runtime scale it; position HTML or canvas furniture from `PA.view`.

## Choose the composition from the game

With `reconstruction: true, reconstructionContract: 2`, the runtime reserves the single card area
and fits the game based on `designAspect`. With enough room, the card is on the game's right,
vertically centered; as usable width decreases it passes through the lower right and finishes
below the game. Interpolation only raises the card once the two horizontal regions are disjoint.
Without a device/channel destination there is no card and no unused reservation. Use `game.resize`
for local play, hint and HUD layout. Do not supply an alternate `layoutViewport` in this mode.
Define the card's `icon`, `name` and localized `copyKey`; style the shared renderer or use
`game.drawDownloadCard(ctx, rect)` and return only the real button rect in CSS pixels. Do not
register a second CTA. Preview the actual typography, art, guidance and button at each anchor.

Outside reconstruction v2:

`game.layoutViewport({width, height, safe, aspect, hasCTA})` runs before `init` and again on resize.
Make it a pure geometry function. Return `{game: {x,y,w,h}, card?: {x,y,w,h}}` in CSS pixels.
The game rect is within the safe area; a reserved card rect must be within it as well and disjoint
from the game. With no reserved card, draw one integrated CTA in a non-play area of the game UI,
only when `PA.net.hasCTA()`. Mark its real draw rectangle with `PA.hit(..., fn, true)` or
`PA.draw.button(..., fn, {isCTA:true})`; the runtime handles device routing and touch activation.
QA reads the real registered regions via `PA.ctaRegions()`, not a hard-coded coordinate.

A reserved region can be top/bottom/left/right as the reference and sizes support. The shared card
hits only its visible button in the opt-in layout. If its visual doesn't fit, implement
`game.drawDownloadCard(ctx, rect)` and return the visible CTA's `{x,y,w,h}` in CSS pixels within
that region. The runtime uses this return value for hit-testing; don't add a second hit region.
For an integrated HUD CTA, layout and hit geometry must avoid the actual game targets even though
they share a canvas. In both cases hide the draw and hit regions when the device has no destination.
Legacy projects can retain the built-in reserved-card transition; no migration is required.

Anchor guidance to its actual input target, with or without a hand. Choose typography, copy hierarchy
and artwork framing from the brief. Size the play area around reachable targets and a continuous
background; board pieces and HUD should not be cropped to fit a layout.

For new projects, `game.acceptsPointer(x, y, pointerType)` returns whether a down contact may
enter play/input (CTA is handled separately). For drag/hold, accept a valid starting target and
commit the move only at the reference's release or threshold; implement `onCancel` without
scoring. `cfg.hintAfter` can set an idle hint delay in seconds or `false` for no returning hint;
the game still chooses whether an opening cue is needed. This is separate from inactivity
ending and the 30-second active cap.

Compute those numbers in `game.resize()`, not every frame. `PA.view` is final by the time resize
runs, and a per-frame `getBoundingClientRect` or layout read is the usual cause of a playable that
drops frames on a low-end phone. Store the result on the game and read it while drawing.

Resize must not reset progress or the clock. `PA.view` is recomputed on resize already; the game's
own state lives in `PA.game`, which resize never touches. Any layout code you add belongs in
`game.resize()`, which the runtime calls from `resize()` on every viewport change — it is for
positions only, never for resetting a round.

## Rules that come from the brief

- **No distortion.** Never scale one axis only, and never stretch a plate to fill. The background
  covers; the game keeps its aspect.
- **No cropping the play field.** Crop the background at the edges if it must; never crop a tile, a
  jar or a gate the player has to touch.
- **No overflow, no overlap.** The download entry must not cover a game action at any intermediate
  width. Test geometry in QA and review the current artwork and hit regions together.
- **Hit areas follow the visuals.** If the card moved 200 px, its tap target moved 200 px. A card
  that is drawn in one place and clicked in another is worse than a fixed layout.
- **Resize mid-drag must not break anything.** On each move, the runtime maps the current client
  point to logical coordinates and, on resize, remaps the last client point with `{reflow: true}`.
  Keep the same held object and logical grab offset; reposition without scoring or crossing
  an input threshold on reflow itself. Handle `onCancel` without submitting a move if the OS
  cancels the pointer during rotation.

## Checking it

`qa.py` writes a storyboard and card/hit geometry checks. For other sizes, review the same beat at
the anchor and intermediate viewports:

```bash
python3 "$SKILL/scripts/qa.py" "$P" --speed 2      # phone-size storyboard
# for a new replica use --require-reconstruction on the full run
# additionally exercise a real play gesture across resize and compare the source guide and action
```

A wide-screen layout that only looks right at one size is a bug, not a design choice. Say in
`notes.md` which sizes you actually looked at; do not claim more than that.
