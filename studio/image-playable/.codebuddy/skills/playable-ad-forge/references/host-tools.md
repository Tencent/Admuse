# Host tools: no Scenario MCP required

The protocol runs unchanged without a Scenario connection. The main agent orchestrates it and reaches
the host's own tools for generation, download, image understanding and script execution. Every gate
stays: budget confirmation, sample review, asset review, full production, build, QA and the staged
visual acceptance. Nothing is waived because Scenario is absent.

| Job | Tool | How to call it |
| --- | --- | --- |
| Google Play listing evidence | `mcp__adcreativebuddy-tools__download_url` + `run_skill_script` | Use the offline plan/import flow below. Do not fetch a CTA-only link or treat promotional assets as gameplay footage. |
| Model parameters, aspect ratio, reference-image limits | `media_model_params` | Query before sizing a job. Do not assume Scenario schema fields exist. |
| Text-to-image, and image-to-image from references | `image_generate` | 1 to 8 references in `input_images` (workspace path, URL or COS fileKey). With references it routes to image-to-image. Read the returned `mode`: `prompt_only` means the references were dropped, so the result is not a style match. |
| Download a page or asset | `mcp__adcreativebuddy-tools__download_url` | Pass `url` (or `file_key`), `filename`, and a workspace-relative `dest_dir`. Check `ok`, then use `sandbox_path` or `absolute_path` from the result. A bare URL is never a downloaded asset. |
| Read frames, screenshots, contact sheets, QA storyboards | `vision_analyze` | 1 to 8 local images plus a prompt. Multi-image input is batched automatically. |
| SFX and music | host downloader + `prep_assets.py` | Supplied and cleared → fitting licensed production files → synthesize only gaps. See [audio selection](audio-selection.md). |
| Asset prep, build, QA | `run_skill_script`, or Bash | `run_skill_script(skill="playable-ad-forge", script="prep_assets.py", args=[...])` reaches this skill's `scripts/`. Project-local `make_placeholders.py` and `qa_bot.py` run through Bash. |
| Show the finished build | `open_result_view` | Call once on the final artifact. |

## Rules in this mode

- **Host downloads first.** For known public page, image, audio, video, archive and generated-result
  URLs use `mcp__adcreativebuddy-tools__download_url`, not Bash `curl`/`wget` or Python HTTP from the sandbox.
  Some hosts expose it as `download_url` in the `tcs_tools` namespace. Only use a local file once
  the tool confirms success. On failure report which URL/step failed and the tool's error; reuse
  available inputs or request the missing file. Do not silently fall back to sandbox networking.
- **Stage once per project and source version.** Reuse the confirmed local bytes when still
  available and valid. Batch independent downloads in the same round. A permanent failure, wrong
  file type, or missing production link is a reason to choose another cleared source; retry the
  same request only after finding a recoverable cause, or use a refreshed URL when required.
  Keep the exact source identity, including meaningful URL parameters; signed URLs can expire.
  Prefer the published single production track over an archive when both provide the chosen
  recording and its licence. A timeout is a transport failure, not an asset or licence result.
- **Batch review by question.** Group related source and playable frames in one
  `vision_analyze` call, within its eight-image capacity. Split groups when density or detail
  would obscure the answer. Reuse an accepted judgment only within the current project for the
  same source/candidate images, viewport, phase and review question. A changed input, timing,
  crop or surrounding sequence calls for a new review. Inspect final QA evidence even when
  earlier intermediate captures passed.
- **Group independent reads and builds with their inputs.** Read the relevant reference or
  code section and batch independent lookups; inspect an exact function when debugging it.
  Prepare changed assets before building and finish the candidate build before validating those
  files. Keep captures and the report from the same run. Use the supported runner budget for
  expensive QA; do not lower QA coverage to fit a script timeout.

### Audio selection and import

- Browse the catalogues in [audio selection](audio-selection.md). Web search is optional; a 401
  from the search API does not mean the catalogues are unreachable and is not a reason to omit BGM.
  SFXMint API downloads can require credentials or quota that `download_url` cannot supply.
- Download the relevant catalogue or asset pages, then pass the published production audio or
  archive URL to `mcp__adcreativebuddy-tools__download_url`. Read the full staged HTML when looking for links;
  a range probe only establishes connectivity. Use `sandbox_path` and confirm the file can be
  decoded by `prep_assets.py` (MP3s need not start with `ID3`). For an authorized archive, first
  list members and extract only the chosen audio and licence evidence. HTML and previews are not
  production files. If a static page has no usable production link, try another relevant page or
  catalogue; don't guess IDs or retry through sandbox HTTP.
- Set up `manifest.json` and `audio_sources.json` as in [audio selection](audio-selection.md).
  `synth_audio.py --sfx-pack-file` is an offline unpacker, not evidence that the pack is cleared.
  The published HTML never fetches music or SFX.

#### IDC audio probe

The 2026-12-05 frontend probe used `download_url` and read each successful file via
`sandbox_path`. Download and licence results are separate:

- [OpenGameArt — JRPG Piano](https://opengameart.org/content/jrpg-piano): the **File(s)** MP3
  reached the sandbox (501,990 bytes; `ffprobe`: 24.9 s). The same submission credits Joth and
  lists CC0.
- [FreePD.cn — Comedy](https://freepd.cn/music/comedy): *Comic Game Loop - Mischief* downloaded
  from its detail page (1,713,549 bytes; `ffprobe`: 42.7 s). The
  [archive's CC0 statement](https://freepd.cn/music/about) was readable; this recording's
  upstream licence was not verified in the probe.
- [Aigei — La Citadelle](https://www.aigei.com/item/la_citadelle.html): the item page returned
  HTTP 403, before any file could be downloaded. The
  [OpenGameArt CC0 listing](https://opengameart.org/content/la-citadelle) was readable, but
  that does not verify delivery or recording identity from Aigei.

These are point-in-time results and none of the tracks is a default soundtrack. The probe
identified file formats and durations; it did not do full decoding, audition or ad playback.
To retest after an environment change, stage an asset page and one production file from its
published link. Verify the file through `sandbox_path` and record licence evidence separately.
For production, continue through `prep_assets.py`, in-game audition and `--require-bgm` QA.

### Google Play plan/import

1. Run `play_intake.py --play-url <URL> --out <project>/intake --plan-only`. Download the returned
   listing URL with the returned `filename` into a fresh workspace-relative staging directory
   (e.g. `downloads/play-store-<request>`).
2. Repeat that planning command with `--listing-html <tool-returned-local-path>`. Download each
   URL in `downloads` with the exact planned `filename` into the same staging directory.
3. Run `play_intake.py --play-url <URL> --out <project>/intake --listing-html <local-listing>
   --media-dir <staging-path>`. It validates local images and writes `store.json` without egress.
   Missing/failed images are warnings, not grounds to claim complete visual evidence.
   Pass only the imported `.png`, `.jpg` or `.webp` files to image review. A staged `*.bin`
   is an input to this importer, not an image the reviewer can open.
   `--direct` is for explicitly requested standalone use, not the hosted workflow.

### YouTube evidence (optional)

For the combined v2.1-compatible workflow, pass `--youtube-search "<game name>"` to
`play_intake.py` while planning and importing. After staging the listing, plan with
`--listing-html` and `--media-dir` to obtain search requests, then replan after staging search
HTML to obtain `metadata_requests` and `image_requests`. Import without `--plan-only` once the
downloads are staged; the YouTube evidence is embedded in `store.json`. Use the separate
workflow below to enrich a Play report that already exists.

Run this after the Play report exists. Use `run_skill_script` or Bash with
`scripts/youtube_intake.py`, `--out <project>/intake`, and a fresh workspace staging folder.
The script never accesses the network:

1. Add `--youtube-search "<game name>"` (optional `--youtube-videos 2`, range 1–4) to plan search
   URLs. Use `mcp__adcreativebuddy-tools__download_url` to stage the returned `search_requests` with their
   exact filenames. Try search URLs in order until the next step shows `query_used`; don't fetch
   the other queries if there are usable candidates. Omit `--youtube-search` for listed trailers only.
2. With the same arguments add `--search-dir <staging-path>` (an empty directory is fine for
   trailers only). Stage `metadata_requests` and `image_requests` via the same MCP. For each
   image use the first `download_options` entry. If that download fails or times out once,
   try its alternate once. After one failed pair, record the warning and continue with the
   Play screenshots; do not retry the same host or delay the playable for YouTube images.
3. Keep the arguments and add `--media-dir <staging-path>` to import. `youtube.json` records
   ranked candidates, trailer metadata, validated images, their source URLs and SHA-256, and any
   gaps. It never replaces `store.json`. Keep the Play evidence if YouTube is unavailable; don't
   retry with sandbox HTTP. Public stills are references, not verified footage or licensed assets.

### Generation tool rules

- **Use the tool's real parameters.** Do not pass `capability`, `model_run`, `wait=false`,
  `jobs_wait` or `dry_run` to a host tool. `image_generate` is synchronous: it returns one image,
  and a retry is another call.
- **No quote endpoint means a stated estimate, never a fake `dry_run`.** Before a batch, state how
  many images it needs, the per-image estimate and that the price is uncertain, then get the budget.
  Do not present an invented number as a quote.
- **Handle the real return shape.** Read `ok`, `error`, `cancelled` and `mode` from the returned
  JSON. An explicit cancellation stops the batch. For a tool failure, retry only after identifying
  and addressing a recoverable cause. A successful but visually rejected asset can be regenerated
  with improved inputs as many times as needed within the authorized budget and host approvals.
- **Keep provenance.** The asset map records each asset's source frame or supplied file, the tool and
  prompt that produced it, and a hash of the delivered file. Where Scenario would name a job id, name
  the host's returned image URL or COS key.
- **Do not use the environment's built-in `ImageGen` or `ViewImage`.** They are disabled here. All
  generation goes through `image_generate`, all looking through `vision_analyze`.

## What is not covered

3D and Scenario-specific image edits (masked inpainting, outpainting, model or LoRA runs) have no
confirmed host equivalent. When a build needs one:

- list it under "host capability gaps" in `notes.md` and in the handover, with the step it blocks;
- keep the protocol's requirement in the design instead of deleting it;
- do not substitute a placeholder image or a 2D stand-in and call that step done;
- do not report that lane as migrated.

A supplied GLB still works through `pack_glb.py`. Supplied audio still works through `prep_assets.py`,
and it wins over a synthesized file of the same name. The recording's own track is a reference for
character only, not a source: its music and SFX are one mixed track (see `scenario-assets.md`).

## Deployment

A `requirements.txt` alone does not change the executor's interpreter. Point the host's skill-script
runner at a prepared Python 3.12+ environment (for example
a Python virtual environment with Playwright + Chromium installed) that has a Chromium
build and `ffprobe` on its PATH. That is host wiring; the game runtime is never modified for it.
