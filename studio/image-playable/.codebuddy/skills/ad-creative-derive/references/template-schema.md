# Template Schema & Four-Form Specifications

Every run compiles each item into a library-aligned `struct` before rendering the final `image_prompt`. This guarantees both `ad_deliverable` and `template_library` share the exact same structural validation and prompt determinism.

## Four-Form Canvas Standards

- **`2277` (Nine-Grid 3×3)**: `1024x1024` (`1:1`). Prompt requests a 3×3 grid with uniform white gutters; `record-image` automatically slices into 9 square PNGs (`G1.png`–`G9.png`).
- **`311` (Square)**: `1024x1024` (`1:1`). Single image only; multi-grid phrases are blocked by `validate_template_struct`.
- **`711` (Landscape)**: `1536x864` (`16:9`). Single image only.
- **`712` (Portrait)**: `864x1536` (`9:16`). Single image only.

## Choosing the Form

`validate.infer_form` decides the format so it never silently stays at the default:

1. User/brief gives `form` → use it (`form_source="user"`).
2. Requirement mentions 竖屏/信息流/抖音 → `712`; 横版/banner/开屏 → `711`; 方图/主图/详情 → `311`.
3. Batch (quantity > 1 or multiple categories) → `2277`.
4. Otherwise → `2277` (`form_source="derived"`), and the returned `notes` explains why.

Tell the user which form was chosen and why whenever `form_source="derived"`.

## Copy vs. Internal Notes

Only four item fields are printed on the image: `title`, `subtitle`, `bullets`, `cta`. Everything else (`angle`, `subject`, `visual_summary`, `reference_note`) is for the user and the plan card only.

`save-plan` rejects copy fields that look like internal notes: wording such as 方案 / 切口 / 参考来源 / 说明 / 备注, full sentences ending in `。！？；`, or lengths beyond 20/30/18/10 characters. Fix the field instead of loosening the check — otherwise the note is rendered verbatim onto the artwork.

## Reference Skeleton vs `from_zero`

- When `retrieve` matches a library cluster (`source_mode="reference"`), `assemble_struct` inherits **structural dimensions only** (`主体一致性`, `信息分布形态`, `卡片留白`, `主体展示方式`, `视觉动线`, `叙事结构`, `单图-版面切分结构`, `单图-图文位置`, `全图-*`) while keeping color, decorations, mood, and copy strictly from the current `CreativeBrief`.
- When no cluster matches or `skip_reference=true`, `retrieve` emits a neutral `from_zero` skeleton with full `STANDARD_STRUCT_KEYS` (+ `NINE_GRID_EXTRA_KEYS` for `2277`) and no hardcoded campaign colors or brands.

## Palette Warmth & Ratio Rules

- `validate.normalize_palette` automatically moves misclassified warm HEX colors (red/orange/gold with `L < 0.90` and `S >= 0.25`) from `cool` into `warm` so warm accents never pollute cool background washes.
- High-lightness neutrals (e.g., cream `#FFF5E6`, pure white `#FFFFFF`) remain untouched.
- `ratio` accepts either decimals (`{"cool": 0.4, "warm": 0.6}`) or percentages (`{"cool": 40, "warm": 60}`).

## Overriding `struct` Fields

When calling `compile-template`, pass an optional `"struct": {...}` object to fine-tune any standard field (such as `单图-光影方向`, `单图-景别`, `元素-文本-字号`, `叙事结构`). Leave no unbound `{variable}` placeholders anywhere in `struct`.
