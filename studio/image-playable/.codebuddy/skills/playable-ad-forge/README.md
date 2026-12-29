# playable-ad-forge: maintainer notes

How this skill was built and why it makes its choices. Not linked from `SKILL.md`; a runtime agent
does not need it.

New projects default to the Google Ads App campaigns ZIP and an offline Web preview. Google Play
reference links go through the [host download and offline import flow](references/host-tools.md#google-play-planimport).
`scripts/play_intake.py` saves public listing evidence in `intake/store.json`; the listing alone
supports a concept, not a reconstruction claim.
Optional [YouTube evidence](references/host-tools.md#youtube-evidence-optional) includes trailer
metadata and posters, ranked gameplay candidates and preview stills. Combined intake includes
it in `intake/store.json`; enrichment of an existing listing writes `intake/youtube.json`.
No video or audio is downloaded.

## v2.2.12

Browser store exits must reuse the current page. Full QA checks the opening and end-card taps,
as well as terminal auto exits when enabled; platform SDK exits keep their existing API.

## v2.2.11

`qa.py --profile iterate` defaults to the Web core route and can sample selected, real-speed
storyboard frames without the viewport sweep. `--profile delivery` runs the full check selection
in a separate evidence directory. Existing CLI calls and runtime contracts remain supported.
Reports are bound to their tested artifacts; QA execution is never skipped on a hash match.

## v2.2.10

The shared motion contract is driven by the current recording, with no case-specific or
genre-specific presets. Three valid successes still trigger the default immediate store exit;
an override must be explicitly requested for the current project.

## v2.2.9

New recording replicas add `--require-motion-evidence` alongside strict reconstruction. QA
captures editable live HTML against before/peak/settled source frames, including drawing during
a real drag and feedback on a losing route. Opening, action, background and outcome are reviewed
separately. This is corroborating evidence, not automated visual fidelity certification.

## v2.2.8

New recording replicas use `reconstructionContract: 2` for an opening download card, continuous
responsive geometry, and viewport audio activation independent of gameplay. QA sweeps live
viewports, probes blank input with mouse/touch, and can verify a game-specific terminal failure.
Source action, guide art and audiovisual comparisons still require review. Existing exported
ads and projects without the opt-in keep their previous runtime policies.

## v2.2.7

The IDC frontend probe confirmed production-file download and sandbox access for OpenGameArt
and FreePD.cn; the tested Aigei item returned 403. OpenGameArt is the first online source;
FreePD.cn requires track-specific upstream evidence. Probe tracks remain diagnostic only.
See [IDC audio probe](references/host-tools.md#idc-audio-probe).

## v2.2.6

New playables default to a brief-matched instrumental bed, with an original fallback if fitting
cleared production files are unavailable. A connectivity probe is not a licence or a default track.
`qa.py --require-bgm` checks for the selected bed during play; the legacy and intentional-silence
`--require-audio` mode remains available.

## v2.2.4

Projects can reserve their own download region or integrate a single CTA into the HUD. Verify
real input and the actual outcome, not a universal win. Plan visible progress, pressure, earned
payoff and a reason to continue from the brief. Google/Pangle orientation is explicit and
independently checked. Existing placement and runtime calls still work.

## v2.2.3

The main agent chooses motion and endings from the current input and prefers fitting licensed
music. New projects track audio through local import, encoding and playback probes. Synthesis
only fills selected gaps; the pixel-motion score is diagnostic, not a pass gate.

## v2.2.2

Store endings stay separate from the no-autoplay rule. The opening-motion check samples
0, 0.6 and 1.5 seconds and no longer asks for a full-scene pulse. YouTube image failures
stop after one pair of attempts. SVG backgrounds inline, and cut sprites lose a solid
contrasting cell border.

## v2.2.1

Three valid successes, three real failures, or 30 seconds of active play end the attempt.
Counted endings open the store immediately; the timed ending waits 1.5 seconds. Wide screens
center the game and download card together. Leave `autoRedirectNetworks` unset and report each
outcome through `PA.session`.

## v2.2.0

The canonical version is in `SKILL.md`. This release integrates the v2.1.0 Forge baseline
(`7aa4f58`) with the local host-download and reconstruction requirements. Web and URL-taking
MRAID targets select the verified Android or iOS destination; Google Ads retains its host-only
exit. Device-specific checks exercise both opening and ending CTAs in Chromium.

## Origin

This skill extends the original playable-ads skill built at Scenario: the canvas runtime
(`window.PA`), the asset preparation, the template game, the 19-check Playwright QA, the genre
picker and the eleven archetype guides come from it. Each archetype guide was written from one test
build that passed those checks. The test builds themselves are not published, and the guides were
rewritten to name no game.

## What this version adds

- **Nine network targets.** `PA.net` in the runtime adapts the CTA and the container lifecycle per
  target, and `build.py` writes each network's package plus a bundle ZIP. The game code never names
  a network.
- **Viewable gate.** On MRAID targets and Mintegral, nothing runs (no clock, no audio, no hook
  tween) until the container says the ad is viewable; the loop pauses on hide events.
- **Fake-container QA.** `qa.py` loads every built target inside a stand-in for its container and
  checks the exact CTA call, the lifecycle signals, the gate, the size cap and the package layout.
- **First-tap guard.** AppLovin and Unity document that the first tap must not open the store. The
  runtime holds `PA.net.cta()` until the second touch on `applovin`, `unity` and the generic `mraid`
  file, and `qa.py` checks it.
- **Pangle SDK placement.** TikTok documents the playable SDK at the bottom of `<body>`, before the
  developer's own JS. `build.py` inserts it right before the first script in `<body>`.
- **Optional hand image.** The hint hand is drawn as a vector unless a project supplies
  `assets/web/hand.webp`.
- **The studio's own files.** Studios often have the art, 3D, sound and music already, so the skill
  does not only start from a recording. `references/existing-assets.md` covers the intake (files in
  `intake/assets/`, never edited there), three modes per kind of asset (as supplied, complement,
  derive), style matching with the supplied art as references, the size budget, rights and the
  report. `scripts/asset_inventory.py` catalogs the files (sizes, transparency, sprite count,
  colors, audio levels and loop seam, GLB skin and clips, font embedding), flags what needs a fix
  and estimates the inlined size against the cap. The script runs on synthetic files in its tests;
  no playable was built end to end from a studio's files with this version.

- **Starting from an idea or a genre name.** The skill's public guide
  (scenario.com/explorations/playable-ads/guide.html, step 2) tells a user with only an idea to
  write one paragraph: the world, what the finger does, the big moment, how a round ends. They then
  make two concept screens on Scenario to hand over as the screenshots. The guide says most games in
  the exploration started that way. Earlier versions stopped without a recording or screenshots. The
  brief now plays the recording's role, so the "never invent a mechanic" rule still binds: nothing
  the brief and the genre guide do not state. A real game's recording still wins over any
  description.
- **Genre names in the description.** Genre-named playable requests ("a crowd runner playable")
  carried no word that matched this skill, while `scenario-game-ua-ads` lists genres for video ads.
  The description now names the most common built genres and points video ads at that sibling.

## Design choices

- **One runtime adapter instead of a per-network shim in each file.** The alternative is a small
  shim per network in the HTML head that maps a common call to that network's API. An adapter in the
  runtime keeps one code path that `qa.py` can test per target, and keeps the game free of network
  names.
- **Meta stays at 2 MB for the HTML** even inside the 5 MB ZIP, because Meta's page caps the ZIP's
  `index.html` at 2 MB.
- **No `mraid.js` script tag.** Unity documents that its webview injects MRAID. AppLovin's pages do
  not say either way; `networks.md` marks it unconfirmed.
- **Liftoff `complete`.** Two Liftoff pages disagree. The build sends it at the end card and
  `networks.md` says to settle it in Liftoff's verifier.

## Verification

- The nine-network packaging was tested against fake containers in headless Chromium: 64 of 64
  checks on a copy of one game.
- After the first-tap guard and the Pangle SDK placement, the template's placeholder game passed 67
  of 67 checks in the same fake containers (`tests/playable-ad-forge/test_qa.py`, run locally
  with Playwright 1.64.1).
- On 2 November 2026 the template's placeholder game (built with these scripts) was run in two
  networks' own tools: AppLovin's playable preview (portrait; played to the end card, the CTA click
  registered) and Google's HTML5 validator on the App Campaigns profile (all checks passed, the CTA
  opened the validator's "using the ExitApi" dialog). Google's Campaign Manager and Display & Video
  360 policies reject the `google` ZIP (they require a `clickTag`). Meta's playable preview also
  took the `meta` ZIP, passed its six spec checks and reported `FbPlayableAd.onCTAClick()` activated
  after a CTA tap. No other network's tool was run. `references/networks.md` has the details and
  what was not covered.
- Network facts were read from each network's public pages in November 2026.
  `references/networks.md` cites the page for each confirmed fact and marks the rest unconfirmed.

## Tests

`tests/playable-ad-forge/` builds the template's placeholder game (no real game art) and checks
`prep_assets.py`, `build.py` (every target, every refusal), `pack_glb.py` (a synthetic GLB) and
`asset_inventory.py` (a synthetic folder of images, sounds, GLBs, a font and an unknown file).
`test_qa.py` runs the full Playwright QA and skips when Playwright or a Chromium build is missing,
as in CI.

## Left out

- Internal QA reports and frames from the test builds.
- The bundled glove image for the hint hand: its provenance could not be confirmed, so the runtime
  draws a vector hand by default.
- Per-build generation costs and model names: model choice goes through the host's
  `media_model_params` and `image_generate`.
