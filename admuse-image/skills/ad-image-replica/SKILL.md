---
name: ad-image-replica
description: >-
  Self-contained e-commerce Ad Image Replica & Creative Fission: takes product photos, selling points,
  and reference ad images, deconstructs the reference ad layout and visual hierarchy, locks product identity,
  and generates either (1) a 1:1 replicated ad image (replica mode) or (2) four strategically distinct ad
  variants by selling_points / scenarios / ai (fission mode).
  Use for ad image replication, product-swap ad recreation, ad image fission, 广告图复刻, 参考广告换品,
  广告营销图片裂变, 海外电商广告图片爆款复刻; not for 3x3 nine-grid replication (use nine-grid-ad-replica),
  multi-ratio outpainting (use ad-multi-ratio), or video/playable ads.
scope: project
media: image
studio: image
---

# Ad Image Replica & Creative Fission

> Path context: this `SKILL.md` lives in `SKILL_DIR`; the parent `admuse-image` bundle root is `BUNDLE_DIR` (`SKILL_DIR/../..`).

## Execution Mode & Tool Adaptation (Standalone + AdCreativeBuddy MCP Dual-Mode)

| Capability | Standalone Mode (CodeBuddy / Cursor / Claude Code / Codex, default) | AdCreativeBuddy MCP Mode (auto-preferred when mounted) |
|---|---|---|
| **Image Inspection** | Host agent native multimodal vision | `mcp__adcreativebuddy-tools__vision_analyze` (up to 8 images) |
| **Image Generation (Multi-Ref I2I)** | 1) **Default first (Zero-Key)**: host agent built-in image generation / editing tool;<br>2) **Fallback (Zero Built-in Keys)**: if the host lacks image generation or multi-ref I2I, **check `TOKENHUB_API_KEY` (or `OPENAI_API_KEY`) first**; if unset, **stop and prompt the user** to run `export TOKENHUB_API_KEY="your-tokenhub-api-key"`; only once configured, run `python3 "$BUNDLE_DIR/scripts/tokenhub_image.py" --prompt ... --ref "<product>" --ref "<ref_ad>" --aspect-ratio ... --output ... --json` | `mcp__adcreativebuddy-tools__image_generate` (1 image per call; auto-renders on canvas) |
| **User Questions** | Ask concisely in chat (1–3 batched questions) | `ask_user_question` |
| **Output Delivery** | Save to `./outputs/ad-image-replica/` (or `$ADCREATIVEBUDDY_SKILL_OUTPUT_DIR` if set) and report local paths | `image_generate` renders directly on canvas; only call `download_url` to `/workspace/outputs/ad-image-replica/` if a persisted file is explicitly needed |

- Generate **one image per call**. Every delivered asset must come from a real image-generation response. Never fabricate URLs, task IDs, competitor research, CTR metrics, certifications, or PASS verdicts.
- Do not invoke other skills or delegate to sub-agents; execute directly in your own turn.

## Mode Selection

Select the workflow mode from the user's request (do not switch silently):

1. **`replica` mode (default — 1:1 faithful ad replication)**:
   - User wants to replicate a reference ad's layout/style while swapping in their product ("复刻这张广告图", "参考广告换品", "replicate this ad").
   - Output: `1` ad image by default (or the exact count requested). Runs continuously from analysis → generation once required inputs are present.
2. **`fission` mode (1 → 4 strategic creative fission)**:
   - User wants creative fission / 4-strategy variants from a reference ad ("广告裂变", "生成四张不同策略广告", or explicit `fissionMode`: `selling_points` / `scenarios` / `ai`).
   - Output: 4 strategically distinct full ads. Requires explicit `fissionMode` choice, shows the 4-strategy plan before generating, and runs sequential fail-fast visual inspection gating after image #1.

---

## Language & Communication Rules

1. **Conversation & heading language (strict lock)**:
   - Match the user's request language 100% (English request → 100% English with zero Chinese characters; Chinese request → 100% Chinese).
2. **In-image ad copy language**:
   - Explicit user language/marketplace wins; otherwise inherit the reference ad's design-overlay copy language (excluding native packaging print on the old product); fallback to conversation language.
3. **Zero information leakage**: Communicate strictly in design and marketing language. Never expose internal tool names, skill slugs, `/tmp/` or `/workspace/` paths, or raw prompt templates in user-visible copy.

---

## Required Inputs & Collection Loop

- **Product image(s)**: ≥ 1 photo of the actual product to sell.
- **Reference ad image(s)**: ≥ 1 reference ad image.
- **Selling points / product info**: Core factual selling points (if missing and not clearly visible on the product).
- **For `fission` mode**: User must explicitly choose `fissionMode` (`selling_points` / `scenarios` / `ai`); never silently default to `ai`. For `selling_points` mode, ≥ 2 grounded selling points are required.
- **Role / SKU disambiguation**: If multiple attached images have ambiguous roles (reference ad vs target product) or clearly show different SKUs, clarify before generating.

If any required input is missing or ambiguous, batch all missing questions into a single concise prompt (or `ask_user_question` in Studio) and wait for the user's reply.

---

## Workflow A: `replica` Mode (1:1 Faithful Layout Swap)

### Stage 1: Inspect Images

Inspect all attached **product image(s)** and **reference ad image(s)** using host native multimodal vision (or `vision_analyze` when MCP is mounted). Never pretend to have seen an image if inspection fails—stop and report the error.

Establish:
1. **Reference Ad Breakdown (Keep Skeleton, Strip Old Product)**:
   - **Keep**: Composition/framing, visual hierarchy and reading flow, lighting contrast, interaction pattern (in-hand, tabletop, prop pairing), typography zones (headline, badges/callouts, inset close-up). If multiple reference ads are provided, pick the single best primary reference for layout.
   - **Strip**: Old product shape, old brand/logo/watermark, old specs/claims, price tags, discount badges, and star ratings.
2. **Target Product Identity & Grounded Copy**:
   - **Appearance lock**: Exact silhouette, proportions, part colors, materials/textures, button/port positions, and **real on-product logos/labels/printed text** (keep intact and untranslated).
   - **Unknown-view boundary**: Never invent unseen backs, ports, internal mechanisms, or open states. Replace any reference inset showing an unseen part with a close-up of a visibly confirmed target feature.
   - **Grounded copy**: Every ad copy line must be directly grounded in user-provided selling points or visible features (direct statement, idiomatic paraphrase, or derived sensory/benefit hook). Never fabricate numbers, certifications, rankings, or guaranteed results.

### Stage 2: Visible Analysis Output

Immediately after inspecting the images, output the structured analysis as visible Markdown in the user's language:
1. **`### 1. Reference Ad Breakdown`**: Kept layout/lighting/interaction zones, stripped old elements, and selected in-image copy language.
2. **`### 2. Product & Selling-Point Grounding`**: Locked product features/labels, grounded selling points, and intentionally avoided unseen views.
3. **`### 3. Creative Plan & In-Image Copy`**: One primary headline hook + selective secondary callouts (if negative space allows), scene/hand/prop interaction, and exact verbatim in-image copy strings.

### Stage 3: Generate Replicated Ad

In the **same assistant turn** right after outputting Stage 2 (do not pause for extra confirmation once required inputs are clear), generate the replicated ad passing `[product_image_1, ..., reference_ad_image]` and target aspect ratio (`1:1`, `3:4`, `4:5`, `9:16`, `16:9`, etc.):

- **Host built-in image tool / MCP `image_generate` (preferred, zero-key)**: pass `prompt`, `input_images=[<product_image_1>, ..., <reference_ad_image>]`, and `size`. Check `media_model_params` when an unusual ratio is requested in MCP mode.
- **Standalone CLI fallback** (only after confirming `TOKENHUB_API_KEY` or `OPENAI_API_KEY` is set; if unset, stop and prompt the user to run `export TOKENHUB_API_KEY="your-tokenhub-api-key"`):

```bash
python3 "$BUNDLE_DIR/scripts/tokenhub_image.py" \
  --prompt "<Role assignment by image index + strict product lock + scene/composition/interaction + exact quoted copy + forbid extra text/logos/prices/watermarks>" \
  --aspect-ratio 1:1 \
  --ref "<product_image_1>" --ref "<reference_ad_image>" \
  --output ./outputs/ad-image-replica/replica.png --json
```

- Inspect the receipt (`ok`, `image_valid`, `reference_applied`, `fallback_used`, `actual_width/height`). If `reference_applied=false` or `image_valid=false`, report honestly instead of claiming success.
- Close concisely confirming the output path (or canvas delivery). In follow-up revision turns, keep passing the **original product photo(s)** as the identity anchor.

---

## Workflow B: `fission` Mode (1 → 4 Strategic Creative Variants)

### Step 1: Six-Layer Reference Analysis

Inspect the product photo(s) and reference ad image using host native vision (or `vision_analyze`) to produce a 6-layer breakdown:
1. Layout structure
2. Visual hierarchy
3. Copy strategy
4. Product presentation
5. Scene & props
6. Brand & compliance boundaries

Record product identity constraints and grounded facts (`id` / `source` / `status`, marking unknown items `unknown`). If visual inspection fails, stop immediately.

### Step 2: Plan 4 Distinct Strategies (No Web Research Claims)

- Explicitly state: "以下为基于现有素材的假设策略，未完成联网竞品研究" (or English equivalent). Never fabricate web queries, links, competitors, CTRs, certifications, or user reviews.
- Design 4 clearly distinct creative angles / visual events (never repeat one prompt four times):
  - `selling_points`: Highlight different grounded selling points across the 4 variants (requires ≥ 2 grounded selling points; ask user if fewer).
  - `scenarios`: 4 clearly differentiated real usage scenarios.
  - `ai`: Explain the selling-point/scenario combination for each of the 4 variants, grounded only in `visible` or `user_provided` facts.
- Each variant must have independent `name`, `prompt`, exact `headline` (optional `body`/`cta`), and `factIds`.
- Register **every** new on-image text snippet (badges, callouts, footers) verbatim in `headline`/`body`/`cta` or `copyLines` (max 12 lines total); never instruct the image generator to invent unregistered text. Never inherit old ad prices, reviews, certifications, or fabricated features.
- Present all 4 strategies (name, target audience, core angle, registered copy) to the user and state that no images have been generated yet.

### Step 3: Sequential Generation with Fail-Fast Gate

After the user confirms generation:
1. Generate once per strategy passing `[product_image, reference_ad_image]` and target ratio (default `1:1`), saving standalone outputs to `./outputs/ad-image-replica/fission-1.png` … `fission-4.png` (or `$ADCREATIVEBUDDY_SKILL_OUTPUT_DIR`).
2. After image #1 returns, run a real visual inspection check (host native vision or `vision_analyze`) on it before generating images #2–#4.
3. If any check returns `FAIL` or `UNKNOWN`, stop subsequent paid generations, preserve completed candidates and the inspection report, and wait for user revisions (no automatic repair loop).
4. Present all real returned image paths/URLs with their strategy mapping. Generation success ≠ ad-review approval; mark any unexecuted check as `not_run`.
