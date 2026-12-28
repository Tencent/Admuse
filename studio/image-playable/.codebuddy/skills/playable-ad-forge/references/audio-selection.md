# Choose, embed and verify audio

The main agent chooses the soundtrack and feedback for this brief. In `analysis/design.md`,
describe the music's mood, pacing, instruments/density and scenes, plus the game actions worth
hearing. Match the user's direction and audible reference character where applicable. Mixed
recording audio is evidence, not an isolated stem; measure it with `synth_audio.py --analyse`
if useful, without copying it or starting from a generated default spec.

1. Use user-supplied audio when it fits and advertising rights are confirmed. Otherwise include
   one instrumental bed. "The brief does not mention BGM" is not permission to omit it; omit music
   only when the user explicitly requests no music or strict reproduction of silence. Choose a
   well-produced track with a clean start and a natural loop or playable-length edit. Match mood to
   this game rather than reusing one track. Choose SFX by action and material: a disc collision
   and a net hit are different events. Leave expressly unwanted individual cues out.
2. Verify each asset's page and licence for interactive commercial advertising, editing,
   embedding and distribution in the playable. Permission for a video ad alone is not enough.
   Prefer CC0 when equally suitable. For CC BY, provide the
   required attribution, licence link and modification notice with the actually distributed
   creative in a form the placement supports; internal notes alone are insufficient. If it
   cannot travel with the creative, use another track. Pixabay's Content License is not CC0:
   embed inside the creative, don't redistribute the unchanged audio on its own. Save the
   licence evidence or certificate when available. Skip unclear rights or incompatible terms.
3. Use the [host download workflow](host-tools.md#audio-selection-and-import); web search is
   optional. Scope the search by the game's mood, pace and instrumentation. Prefer legitimate
   production files exposed by the asset page, or already cleared local files. Start with the
   sources below; download reliability guides discovery, not the musical choice.

   - [OpenGameArt](https://opengameart.org/) is the first online stop in IDC: browse Music and use
     the **File(s)** link from the same submission that identifies the author and compatible
     licence. Prefer CC0 when equally suitable. Use the actual file or listed archive, not the
     preview player.
   - [FreePD.cn](https://freepd.cn/music) is a working Chinese-language download option for
     overseas tracks. Follow the track detail page to its published MP3. Verify that the exact
     recording matches the original author's release or a track-specific entry in an archived
     original catalogue with its applicable licence. A mirror-wide CC0 claim, matching title
     alone, or uncertain recording is not enough; mark the source unverified and pick another
     track if the evidence is missing or conflicting.
   - [Incompetech](https://incompetech.com/music/royalty-free/music.html): filter by style and use a
     track only if its [licence and attribution](https://incompetech.com/music/royalty-free/licenses/)
     can be satisfied by the distributed creative.

   Compare distinct tracks where available: if a page exposes only one player URL, open another
   suitable category or asset page, or use another source. Deduplicate different encodes or mirrors
   of the same recording. Do not assume JavaScript-only tracks can be extracted from static HTML,
   guess file IDs, or accept a probe track as a default. Download the chosen *production* file after
   rights verification, audition it under the main gesture, and keep the reason for the choice in
   `analysis/design.md`. Avoid a recently used bed when a comparably good alternative is available.

   The IDC frontend probe proved that Mixkit's catalogue and `644.mp3` can reach the sandbox;
   it did **not** prove production rights. [Mixkit's music FAQ](https://mixkit.co/free-stock-music/)
   permits online ads but excludes video games: do not use that catalogue for interactive playable
   builds without explicit applicable permission. The original [FreePD.com](https://freepd.com/)
   is closed; it is not the FreePD.cn archive. Skip Aigei for default automated sourcing: an
   accessible category did not prevent the tested item page from returning 403. An upstream
   CC0 listing does not establish that a mirror actually served the same recording. Pixabay
   returned 403 in the tested environment. Kenney previews are not production packs, and SFXMint
   downloads may require credentials. See the [IDC probe results](host-tools.md#idc-audio-probe).

   If fitting, verified sources are unavailable, record the attempts and synthesize an original
   instrumental bed to fit the brief. If synthesis also cannot be completed, report that the
   music requirement is unmet; do not mark a no-BGM build as complete.
4. Put the files the creative will use inside the project, normally under `assets/raw/`.
   Add their project-relative `src` and runtime `name` to `assets/manifest.json` under `audio`.
   `prep_assets.py` decodes and encodes them as `assets/web/<name>.mp3`.
   For music preserve the useful phrase and listen at the loop seam after encoding. Avoid the
   one-shot `trim`/`max_s` fading path for a loop unless deliberately editing it. Configure
   `bitrate` and optionally `channels: 2` for stereo if the actual target fits. Bind each key to
   `"{{name.mp3}}"` in `GAME_CFG.sounds`, set `GAME_CFG.music` for an opening bed and switch only
   on real scene changes (`PA.audio.setMusic`). `PA.audio.play` maps cues to actual actions.

## Final selection ledger

Write `assets/audio_sources.json` with `tracks` covering exactly the runtime and manifest keys.
Use `kind: "music"` or `"sfx"` and describe the scene/event in `use`. For each populated kind,
mark at least one key track with `probe: "active"` or `"fail"`; choose a route that genuinely
plays it. Mark additional critical cues where their routes exercise them.

```json
{
  "tracks": [
    {
      "name": "pitch_bed", "kind": "music", "use": "match", "probe": "active",
      "origin": "licensed", "title": "Title from the asset page", "author": "Creator",
      "source_url": "https://example.invalid/track", "license": "CC0-1.0",
      "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
      "edits": "Edited to one whole phrase, encoded for the target"
    },
    {
      "name": "net_hit", "kind": "sfx", "use": "ball crosses goal line", "probe": "active",
      "origin": "synthesized", "fallback_reason": "No suitable licensed short net hit could be downloaded"
    }
  ]
}
```

Replace the example metadata with real evidence. For CC BY also record `attribution` (what
accompanies the deliverable); for `origin: "supplied"` record `rights_evidence`. If the file
comes from a mirror, use the verified upstream track page for `source_url` and separately note
the mirror item page and the recording match in `analysis/design.md`. Use
`music_omission` only for an explicit no-music requirement; quote or identify that requirement.
"No BGM requested" and failed downloads are not exceptions. No audio at all is `tracks: []` with
the explicit silence requirement.
Record what you actually use, not the shortlist. For synthesized entries only, write an explicit
spec and run `synth_audio.py <project> --spec <fallback.json>`;
with a ledger present the script refuses to render a licensed or supplied key. Rerun asset
prep on any source or settings change, then rebuild.

Run `qa.py ... --require-bgm` on a new creative. It includes the existing `--require-audio`
checks and requires a selected bed to start on the active route, after audio activation and
before the result. In new replicas and `audioUnlock: "viewport"` builds, a blank tap can
unlock the initial bed without counting as play; match action sounds to real actions only.
Use `--require-audio` alone for intentional no-music builds or unchanged legacy audio.
QA checks prepared hashes against Web audio, decoding, silence before input and cue playback; package
and external-request checks still apply. Listen to the final decoded creative, especially the
first cue, loop seam, and BGM under feedback. Note when audition wasn't possible. Neither the
ledger nor the probes certify rights, subjective quality or device playback.
