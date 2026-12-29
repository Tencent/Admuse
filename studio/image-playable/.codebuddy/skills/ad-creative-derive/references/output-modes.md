# Output Modes: Ad Deliverable vs Template Library

## Mode Auto-Detection

`validate.infer_output_mode` automatically sets `output_mode`:
- **`ad_deliverable`** when `product.images` is non-empty AND product info (`product.name` / `selling_points` / `brand`) is provided.
- **`template_library`** otherwise.

Users may override `output_mode` explicitly, but `ad_deliverable` still enforces having at least one real product image and product name.

## Side-by-Side Contract

- **Generation channel**
  - `ad_deliverable`: must pass `product.images` in `image_generate.input_images` (I2I). If the model returns `mode="prompt_only"`, treat it as a hard failure and retry with an I2I-capable model.
  - `template_library`: text-to-image by default; passes `input_images` only when the user supplied a campaign `logo_path` or `style_images`.
- **Brand & copy rules**
  - `ad_deliverable`: preserve real brand wordmark, packaging, and user-provided selling points/price. Still blocks illegal performance promises (`必爆`, `销量翻倍`, `全网第一`, medical cure claims).
  - `template_library`: neutral product phrasing; when no brand/logo is supplied, `元素-品牌标识-名称` must be `"无"` and the prompt explicitly forbids inventing logos or corner wordmarks.
- **Final export (`creative.py export`)**
  - `ad_deliverable`: writes `export/manifest.preview.json` (or `manifest.json` on `publish`) listing every launch-ready PNG (9 sliced PNGs for `2277`, 1 PNG for `311`/`711`/`712`), `image_mode`, `prompt_sha256`, and QA scores.
  - `template_library`: writes `export/clustered.preview.json` (or `clustered.json` on `publish`), structurally identical to `04_hot_library/<form>/base/<date>/clustered.json` with all 31 authoritative metric fields strictly set to `0`.
