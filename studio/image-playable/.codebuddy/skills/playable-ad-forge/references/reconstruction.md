# Strict recording reconstruction

Use this lane for recording-based replicas, not for creative adaptation or an unrelated HTML
revision. Ship a playable implementation, never a video player or a pre-rendered sequence.

1. **Cover the whole recording.** Read `frames.json` and the contact sheet; the sheet is a
   bounded overview. Extract explicit frames for the start and end and every play/feedback/transition
   with `--times`. For a rapid effect or uncertain gesture, take a dense burst in the seconds
   surrounding it with `--motion` and `--motion-span`; repeat by region when motions overlap.
   Record in `analysis/design.md`: video interval and frame references, visible assets and state,
   player press/hold/move/release and valid hit region (separate independent object movement),
   exact commit condition and one relevant rejection case, feedback before/peak/settled, audio cue
   and transition. Mark unknown or assumed rules. If the record is ambiguous about the core input
   or rule, ask specifically about that input or rule; do not treat approval of other rules as
   consent to simplify it. Document departures with timestamp and reason.
2. **Rebuild evidence, not the scaffold.** Account for all visible backgrounds, characters,
   objects, text, VFX and tutorial elements. Prefer supplied assets and clean frames; reconstruct
   obscured art and generate missing art as needed. Do not impersonate original art with geometric
   placeholders, nor add mechanics, items, stages or failure conditions. Compare each key operation
   with the source, including hit area, snapping (if shown), movement, object appearance/removal,
   refill, counter, text outline/shadow/reveal, easing, and cue for the next operation. Test before,
   peak and after at the precision the source frames allow. Drop a reference glitch only with an
   explicit note. A visually rejected asset can be regenerated; two calls are not a limit.
3. **Configure the touch-first runtime.** Set `reconstruction: true, reconstructionContract: 2`,
   `designAspect` to the play area's aspect (width divided by height), and `background` to the
   supplied or reconstructed full-bleed image key. When the destination exists, show one designed
   download card from the opening through the result, with the actual game icon and name,
   localized short pitch and one clear button. Match the color, type and hierarchy to the game;
   no invented rating, unrelated identity, extra CTA or naked HUD button. Configure
   `downloadCard: {icon, name, copyKey}` and put the pitch in each enabled locale. The reserved
   card travels between right-centered, lower-right and below play as space changes; the runtime
   owns its geometry. Style the shared card or implement `drawDownloadCard(ctx, rect)` with the
   same contents; return only the visible button in CSS pixels. See [Viewports](viewports.md).
   Use `game.resize()` for anchored HUD, never to reset state. Only the background may use
   aspect-preserving cover; use a convincingly extended wide asset rather than blurred sidebars,
   stretched images or tiled filler. A portrait preference sets the primary composition and review
   order; it does not force a fixed canvas or justify rotating game art sideways. Put actual touch
   paths and pointer targets first; test mouse second. Use `game.acceptsPointer` to separate real
   contacts from blank taps. Preserve the held object and its grab offset when `onMove` receives
   `{reflow: true}`; reposition without triggering a gameplay threshold from the resize alone.
   If the OS cancels the pointer, restore via `onCancel` without completing the action.
4. **Guide only, never play.** Use the reference's actual guidance, or the user's explicit
   adaptation. Do not invent a looping hand when the source needs none. For a hand use a
   clean transparent `hand.webp` (prefer supplied, extracted or generated art to improvised
   vector shapes) and set `hand: {tipX, tipY, angle, height, pressScale}`; the tip is normalized to
   the image and angle is in radians. For a white glove, keep one index finger, natural curled
   fingers and the source direction; use smooth press, motion and release with a soft shadow and
   slight press scale. Bind the fingertip/path to live targets while leaving critical content visible.
   A genuine action dismisses the hint; any permitted repeat must not
   perform an input. Inspect its tip at press, drag and release at each layout extreme. If the
   source has arrows instead of a hand, draw the equivalent and set `guideKind: "custom"`. A
   custom-rendered hand must still show the same visual evidence. Use `guideKind: "none"` only
   when no guide is intended. Record the source or brief for either choice and review the first move.
5. **Match audio by scene and action.** Inventory reference times. Prefer usable supplied
   audio cleared for ads, then fitting licensed music and SFX; synthesize only missing cues.
   `synth_audio.py --analyse` can measure character without assuming a mixed track is an isolated
   stem. See [audio selection](audio-selection.md) for recording sources and embedding them.
   Configure `music` for the first scene and use
   `PA.audio.setMusic(key)` when the soundtrack actually changes (short crossfade when both
   tracks are ready). Bind cues by action via
   `PA.audio.play`, not by the closest recipe's name. A trusted interaction anywhere on the visible
   canvas unlocks audio, including blanks and the CTA; only gameplay can play action sounds or
   start its clock. A short decode grace window can cover the first cue but should not replay stale sounds. A silent
   recording alone is not a request for no music. If the brief requires reproducing its silence,
   keep it; otherwise distinguish any deliberately added bed from the source. Without listening,
   say what the automated checks proved rather than claiming identical audio.
6. **Apply the ad ending policy separately from gameplay.** Begin `PA.session.start()` once on
   the first valid play action. Call `PA.session.success()` once per recognized successful event
   and `PA.session.fail()` for real failure events only. The default is immediate exit on the
   third success or third failure, or exit after about 1.5 seconds at the 30-second active cap;
   the first threshold wins. Leave `maxSuccesses` unset. When a call returns
   true, stop processing that input and let the session callback preserve the outcome and show the
   ending. A natural earlier game conclusion can still end the playable without fabricating a
   success. If there is a confirmed different failure threshold, configure `maxFails` and verify
   it with `FAIL_EXPECT`; don't fabricate failures. A CTA tap does not count as gameplay.
   A different success-exit rule is a project-only override: apply it only on an explicit
   request for the current deliverable, and test the requested change and unaffected exits.
   Neither motion fidelity nor a prior project authorizes an override.
   Do not copy the legacy
   ten-second active-idle ending into this mode unless the brief calls for it. An untouched viewer never
   auto-opens anything. Web uses `window.open(url, "_self")` in the current page; if the browser/host blocks it, the card
   remains clickable and progress is not reset. Leave `autoRedirectNetworks` unset: counted endings
   attempt the exit immediately, time waits about 1.5 s. Preserve the actual outcome when showing the
   end state; never hold the exit for decorative motion. Mandatory first-tap rules still apply. No placeholder
   store addresses; without a real destination, label the deliverable preview-only.

## Motion review

Use the existing `analysis/design.md` ledger. For each distinct beat, record the source interval
and layer, its trigger and anchor, before/peak/settled frames, motion direction and timing, layering
and visibility, and how the player can reproduce it. Different gestures, feedback, or a changing
round need separate entries; repeated identical effects can use one representative beat.

- **Opening:** inspect the time from the first source frame to the first real input. Rebuild the
  actual reveal, opening controls, hint or framing transition when present, in the same order,
  including transitions triggered by the player. Passive motion must not make a move, start the
  play clock, or route to the store. A recording overlay or editor cut is not gameplay: preserve
  the visible intent as live layers where feasible and disclose any omitted footage-only cut.
- **Operation and rules:** distinguish player input, motion caused by that input, and independent
  scene motion. For each distinct action, trace contact, preview or in-progress feedback if present,
  the exact commit condition and resulting state. Verify a valid case and a realistic rejection
  or cancellation where applicable. When difficulty or stages differ, show the consequences in
  real play, not just labels. Confirm the current
  clip after a changed attachment or store identity; neither a store genre nor an earlier clip
  can establish the current rule.
- **Background:** compare the same object against fixed landmarks in a dense crop. Separate camera
  motion, lighting, particles, and independently moving objects. Isolate an animated object
  where needed, keep its pivot and occlusions, and check it remains perceptible behind foreground
  content at supported layouts. A global zoom, palette pulse or unrelated floating particles
  cannot substitute for an individual object's motion. If the clip is static or ambiguous and
  the user asks for motion, distinguish requested enhancement from observed motion.
- **Outcome:** record the anchor, visual signature, layering, duration, and clear-out for valid,
  rejected and terminal feedback when present.
  Drive them from actual rule outcomes; use separate real bot routes for winning and losing where
  applicable. Recreate visual signatures before tuning intensity; generic confetti is not evidence
  of a matched effect. Keep gameplay and store policy separate; do not extend an exit merely to
  show an animation. Capture the playable end state in the fake host and disclose real-host limits.

Use dense regional strips for rapid or overlapping motion as described in
[Motion blueprint](scenario-assets.md#matching-an-effects-motion-vfx-interaction--ui-blueprint).
Run `qa.py --require-reconstruction --require-motion-evidence` on new replicas to capture
paired source/playable frames, then review their timing and appearance. Add any additional captures
needed for source fidelity (mid-gesture, later stages or a short clip if three frames cannot show
the behavior). State observed fidelity, deliberate deviations and unresolved/untested beats in
`notes.md`; a frame pair is evidence for review, not a visual pass by itself.

## Evidence before delivery

Use the exact packaged HTML and current QA hashes. Verify the video ledger, reference vs playable
still/motion frames, and matched scene audio. Review the opening's icon, pitch, CTA hit region and
guide; capture press, motion and release where applicable. Use a small and a tall portrait phone,
a landscape touch screen, tablet and desktop. QA sweeps intermediate widths; visually inspect an
in-between layout too. For a drag, hold a real target → move → resize → move to the updated target →
release, checking game progress, clock and grab offset. Also cancel a fresh drag and confirm it
doesn't score. Tap the opening and end card with touch and check the same store target and
preserved state; try blank-space audio in a fresh page. Keep loose claims out of the report:
browser automation can prove calls and geometry; it cannot certify visual taste, audible fidelity,
real-store navigation, touch hardware behavior or official channel approval.
