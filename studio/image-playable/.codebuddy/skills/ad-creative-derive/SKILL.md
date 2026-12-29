---
name: ad-creative-derive
description: "Use when deriving ad creatives or reusable hot-template libraries from any mix of natural-language briefs, product info, product/reference images, .docx briefs, or hotspot events across 2277 nine-grid, 311 square, 711 landscape, and 712 portrait formats. Delivers ready-to-launch ad images (I2I product fidelity) when real product images and info are provided, or reusable clustered.json templates when not. Keywords: ad creative, template derive, festival campaign, hotspot creative, nine-grid 2277, clustered.json, 行业衍生, 热点借势生图, 节日模板, 商品广告图. Not for fetching/judging daily hotspots (use hotspot-fetch) or building HTML5 playable ads (use playable-ad-forge)."
scope: project
media: image
entry-scripts:
  - creative.py
---

# Ad Creative Derive

## Overview

Turn any combination of natural-language requirements, product info, images, `.docx` briefs, or hotspot events into either **ready-to-launch ad images** or **reusable hot-library templates** through one six-step pipeline.

- **Two delivery modes (auto-detected, overridable):**
  - `ad_deliverable`: user provides real product images + product info → I2I generation preserving the real product, delivering launch-ready images + `manifest.json`.
  - `template_library`: no real product provided → text-to-image (or style/logo ref), neutral product placeholders without invented brands, delivering 47-metric-zero `clustered.json` aligned with `04_hot_library`.
- **Four formats:** `2277` (3×3 nine-grid, 1024×1024 auto-sliced into 9 square delivery PNGs), `311` (1024×1024), `711` (1536×864), `712` (864×1536).
- **Host-native execution:** all image generation goes through `image_generate`, image reading through `vision_analyze`, file landing through `download_url`, and visual handover through `open_result_view` ([references/host-tools.md](references/host-tools.md)).

## Quick Reference

Every deterministic step runs through `run_skill_script(skill="ad-creative-derive", script="creative.py", args=[...])`. Every call emits `@@EVENT` progress markers and updates `state.json` for live frontend progress bars.

1. **Intake & Init:** `creative.py init '{}'` → obtain `run_id` (`crYYYYMMDD-xxxxxxxx`).
2. **Parse Inputs:**
   - Natural language & product info: synthesize directly as main agent; ask once in one message only for missing required items (`categories`, `form`, `quantity`, or missing product name/photo when user wants a real-product ad).
   - Images (product / style / logo): inspect with `vision_analyze`.
   - `.docx`: `creative.py parse-docx '{"run_id":"...","path":"..."}'`.
   - Hotspot (`event_id` / `insight_id`): `creative.py parse-hotspot '{"run_id":"...","event_id":"..."}'`.
     If the upstream `hotspot-fetch` skill is not deployed, or its DB / fact search is unavailable, pass the user's own event text instead of giving up:
     `creative.py parse-hotspot '{"run_id":"...","event_id":"...","manual":{"title":"...","summary":"..."}}'`.
     The result then reports `source="manual"` and `facts_verified=false` — in that case never turn the unverified facts into ad claims or on-image copy; borrow only the mood and occasion.
   - Save unified brief: `creative.py save-brief '{"run_id":"...","brief":{...}}'` ([references/input-adapters.md](references/input-adapters.md)).
3. **Retrieve Templates (Optional):**
   - Probe real library categories first when needed: `creative.py match-categories '{"query":"...","form":2277}'`.
   - Retrieve skeletons: `creative.py retrieve '{"run_id":"...","form":2277,"categories":["..."]}'` (pass `"skip_reference":true` or let missing categories fall back cleanly to `from_zero`).
4. **Plan & Confirm:**
   - Choose `form` deliberately, and state the choice to the user:
     - User named a format → use it.
     - "竖屏/信息流/抖音" → `712`; "横版/banner/开屏" → `711`; "方图/主图/详情" → `311`.
     - Batch work (multiple categories or quantity > 1) → `2277` nine-grid.
     - Nothing said → `2277`; the brief records `form_source="derived"` and a note explaining the inference. Never let the format stay an unstated default.
   - Draft creative items (`item_id`, `title`, `subtitle`, `angle`, `subject`, `bullets`, `cta`, `category_key`, `form`, optional `cluster_id`/`main_anchor`).
     Only `title`, `subtitle`, `bullets`, `cta` are printed on the image — keep them short (≤20/30/18/10 chars). Plan rationale, reference source and review notes belong in `angle` / `subject` / `visual_summary`, never in the copy fields; `save-plan` rejects internal-note wording there.
   - Validate and render HTML card: `creative.py save-plan '{"run_id":"...","plan":{"items":[{"item_id":"item_01","title":"...","angle":"...","subject":"...","bullets":[...],"cta":"..."}]}}'`.
   - Show `plan_html` via `open_result_view` and ask **once** for confirmation (for batches > 3 items, confirm sample first, then confirm scale-up once).
5. **Compile Template:**
   - `creative.py compile-template '{"run_id":"...","item_id":"item_01"}'` → validates `struct` against library keys, banned claims, palette warmth, and mode rules; returns deterministic `image_prompt`, `image_params`, `input_images`, and `prompt_sha256` ([references/template-schema.md](references/template-schema.md)).
6. **Generate, Postprocess, QA & Deliver:**
   - Call `image_generate` using `image_prompt` verbatim and `size=image_params.size`. Pass `input_images` **only when non-empty** (omit it for pure text-to-image; required for `ad_deliverable`).
   - Land the returned URL with `download_url`.
   - Register & slice (2277 auto-slices into `G1.png`–`G9.png`): `creative.py record-image '{"run_id":"...","item_id":"item_01","image_path":"...","prompt_echo":"...","image_mode":"..."}'`.
   - Inspect delivered image(s) with `vision_analyze` on 5 dimensions, then record: `creative.py record-review '{"run_id":"...","item_id":"item_01","review":{...}}'` (at most 1 retry if `needs_retry=true`; see [references/qa-checks.md](references/qa-checks.md)).
   - Export and display: `creative.py export '{"run_id":"...","mode":"preview"}'` (`publish` only when explicitly requested) and `open_result_view` on final images.

## Rules Every Run Follows

- **Confirm once before generating** (twice only when scaling a batch after sample approval). Once approved, run Steps 5–6 continuously to final delivery without pausing for extra confirmations.
- **Never invent categories or defaults.** Use `match-categories` for library categories. Derive palette, decorations, atmosphere, and copy tone from the user's theme and write them into `brief.json` — never leave them only in chat prose.
- **Strict mode integrity** ([references/output-modes.md](references/output-modes.md)):
  - In `ad_deliverable`, `image_generate` must receive `input_images`. If it returns `mode="prompt_only"`, stop and switch to an I2I-capable model; `record-image` rejects `prompt_only`.
  - In `template_library` without a user-supplied brand/logo, never invent brand names or fake prices.
- **Verbatim prompt fidelity:** pass `compile-template`'s `image_prompt` verbatim to `image_generate` and echo it in `record-image`.
- **Deterministic compliance:** never promise performance (`必爆`, `销量翻倍`, `提升CTR`, `全网第一`) or unverified claims; if `validate` / `compile-template` returns `E01` with `errors`, fix the exact fields and re-run.
- **Honest handover:** report `run_id`, `output_mode`, `form`, `done/failed`, delivery asset URLs/paths, reference source (`reference` vs `from_zero`), and any QA caveats.

## Worked Example: Real-Product Christmas Ad (711 Landscape)

1. User uploads `choco_box.png` and says: "帮这款黑巧礼盒做一张圣诞横图广告，主卖点 72% 纯可可脂、礼盒装，暖红金氛围".
2. Call `creative.py init '{}'` → `cr20261201-a1b2c3d4`. Run `vision_analyze` on `choco_box.png` to capture exact box shape, dark-green ribbon, and brand wordmark.
3. Call `creative.py save-brief` with `output_mode="ad_deliverable"`, `form=711`, `categories=["食品饮料|休闲零食|巧克力"]`, `product={"name":"黑巧礼盒","images":["..."],"visual_identity":"...","selling_points":["72%纯可可脂","节日礼盒装"]}`, and explicit HEX palette (`main="#C41E3A"`, `background="#FFF5E6"`, `accent="#D4AF37"`).
4. Call `creative.py retrieve` (`form=711`) → gets reference cluster skeleton (or `from_zero` if absent).
5. Call `creative.py save-plan` with 1–2 concrete ad proposals, open `plan_html` via `open_result_view`, and ask user once to confirm.
6. User confirms → call `compile-template` → `image_generate(prompt=..., size="1536x864", input_images=["choco_box.png"])` → `download_url` → `record-image` → `vision_analyze` 5-dim QA → `record-review` → `export(mode="preview")` → `open_result_view` on the final 1536×864 PNG.

## Common Mistakes

- **Asking too many rounds:** gather missing essentials in one concise question; derive visual details yourself and show them in the plan card.
- **Putting palette/mood only in prose:** anything not written to `brief.json` will not reach `compile-template` or `image_prompt`.
- **Ignoring `mode="prompt_only"` in `ad_deliverable`:** silent fallback destroys real-product fidelity; always check `mode` and re-route to an I2I model.
- **Skipping 2277 slicing:** a raw 3×3 sheet is not a 9-image delivery; always run `record-image` so `postprocess` cuts `G1.png`–`G9.png` and registers them.
- **Calling `creative.py` via Bash instead of `run_skill_script`:** bypasses `@@EVENT` progress streaming and workspace path governance.

## Reference Files

- [references/host-tools.md](references/host-tools.md): host tool parameters (`image_generate`, `vision_analyze`, `download_url`, `open_result_view`) and error handling.
- [references/input-adapters.md](references/input-adapters.md): how to parse all 5 input types into `CreativeBrief`.
- [references/output-modes.md](references/output-modes.md): `ad_deliverable` vs `template_library` rules and handover checklists.
- [references/template-schema.md](references/template-schema.md): library `struct` key contract, 4-form specs, and palette warmth rules.
- [references/qa-checks.md](references/qa-checks.md): 5-dimension visual QA rubric and 1-round retry protocol.
