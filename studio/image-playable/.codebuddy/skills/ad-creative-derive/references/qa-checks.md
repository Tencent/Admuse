# Visual QA Checks & Retry Protocol

After `record-image` succeeds, inspect the delivered image(s) using `vision_analyze` (for `2277`, inspect the `master` sheet plus any key slices) and score all 5 dimensions (1–5 scale, pass threshold `>= 3.5` per dimension and average `>= 3.8`):

1. **`structure_fit`**: layout matches requested form (`2277` 3×3 cleanly separable; `311`/`711`/`712` single image with zero stray grid lines) and reference skeleton when applicable.
2. **`subject_fidelity`**:
   - In `ad_deliverable`: real product shape, packaging, colors, and brand wordmark match `product.images`. If the product looks hallucinated or altered, fail this dimension.
   - In `template_library`: subject is crisp, clean, and category-appropriate.
3. **`copy_legibility`**: Chinese text matches the planned title/subtitle/CTA cleanly with no garbled characters, clipping, or overlapping text.
4. **`color_atmosphere`**: rendered colors and mood match the confirmed `brief.palette` and `atmosphere` (e.g., no unintended blue tint on a warm red-gold theme).
5. **`compliance`**: no watermarks, no illegal performance claims, and in brandless `template_library` mode zero invented corner logos or brand names.

## Calling `record-review`

```json
{
  "run_id": "cr20261201-a1b2c3d4",
  "item_id": "item_01",
  "review": {
    "dimensions": {
      "structure_fit": {"score": 4.5, "pass": true, "note": "构图均衡"},
      "subject_fidelity": {"score": 4.5, "pass": true, "note": "礼盒外观与参考图一致"},
      "copy_legibility": {"score": 4.0, "pass": true, "note": "主标题清晰无错字"},
      "color_atmosphere": {"score": 4.5, "pass": true, "note": "红金圣诞氛围准确"},
      "compliance": {"score": 5.0, "pass": true, "note": "无水印无违规词"}
    }
  }
}
```

## Retry Cap

- If `record-review` returns `needs_retry=true` (attempt 1 failed), adjust the `struct` / prompt per `retry_hint`, re-run `compile-template` → `image_generate` → `download_url` → `record-image` → `vision_analyze` → `record-review`.
- Maximum 1 retry (2 total attempts). If attempt 2 still fails, report the exact remaining issues honestly to the user instead of looping forever.
