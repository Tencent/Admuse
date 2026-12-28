# Host Tools Contract

`ad-creative-derive` relies entirely on the host platform's native tools. Do not invent external APIs or bypass these tools via raw Bash.

## Tool Mapping

- **`run_skill_script`**: execute `skill="ad-creative-derive"`, `script="creative.py"`, `args=[subcommand, json_string]`. Stdout `@@EVENT` lines stream directly to the frontend progress bar.
- **`media_model_params`**: query available image models, supported sizes, and reference-image limits before generating when unsure.
- **`image_generate`**: synchronous single-image generation.
  - Pass `prompt` verbatim from `compile-template`.
  - Pass `size` from `image_params.size` (`1024x1024`, `1536x864`, or `864x1536`).
  - Pass `input_images` (1–8 workspace paths / URLs / fileKeys) **only when `compile-template` returns a non-empty `input_images` list**; omit `input_images` for pure text-to-image.
  - Always inspect the returned JSON fields: `ok`, `error`, `cancelled`, `mode` (`image_edit` vs `prompt_only`), and image URL.
  - If `cancelled=true`, stop immediately and report to the user.
- **`download_url`**: land remote `http(s)` image URLs into the session workspace before passing `image_path` to `creative.py record-image`. If `image_generate` already returns a `local_path`, pass that local path directly to `record-image`.
- **`vision_analyze`**: inspect 1–8 local images (product photos, style references, extracted docx images, or final generated images for 5-dimension QA).
- **`ask_user_question`**: collect structured single-round clarification or plan confirmation when choices are discrete.
- **`open_result_view`**: display `plan.html` for confirmation and final delivered PNGs on the canvas.

## Environment Dependencies

- Python 3.10+ standard library covers `init`, `parse-docx`, `parse-hotspot`, `match-categories`, `retrieve`, `save-brief`, `save-plan`, `compile-template`, and `export`.
- **Pillow (`PIL`)** is required by `record-image` for `2277` nine-grid gutter detection and slicing (`G1.png`–`G9.png`). Run `creative.py probe '{}'` to confirm `pil_available=true`. If missing, report the exact `E05` message instead of pretending slicing succeeded.
