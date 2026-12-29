# Single product image → 15-second vertical ad

This editable, offline AdMuse native-code video demonstrates a practical baseline for issue #3. The fictional MOSS bottle is an original synthetic studio-style product mockup (`product.svg`), used as the sole visual asset. There are no external images, logos, model calls, music, or product-performance claims. AI-assisted source and copy; no photographic or generative-video result is implied.

[Watch or download the rendered 15-second MP4](output.mp4).

## Prompt

> Turn this single white-background sage-green bottle image into a 15-second 9:16 ad. Open with the whole bottle and a short hook; cut to a crop that highlights the carry loop and design details; end with the whole bottle, an everyday-use message, and a clear call to action. Keep the geometry and label unchanged. Use calm editorial typography, a muted sage palette, and subtle camera motion. Do not invent unseen product features, price, performance claims, testimonials or a working shopping link. Make the video silent and legible without audio. Provide a deterministic editable native HTML page.

## Reproduce

From the repository root, with Python 3.12+, FFmpeg (including ffprobe / libx264), and Chromium installed, run:

```sh
python -m pip install ./admuse-video
vk preview assets/samples/white-bg-product-15s/index.html --sheet 6 -o /tmp/moss-sheet.png
vk render submit assets/samples/white-bg-product-15s/index.html -o /tmp/moss-ad.mp4
ffprobe -v error -select_streams v:0 -show_entries stream=width,height,r_frame_rate,nb_frames:format=duration /tmp/moss-ad.mp4
```

The supplied MP4 was rendered with this entry point. Expected: 720 × 1280, 30fps, 450 frames, 15 seconds. No provider/API key required. Replace `product.svg` with your own authorized white-background image and change the image path and copy in `index.html`. The same source image is reused at different scales; the page timeline is state-free and supports seeking.

## Shot plan

| Time | Visual and purpose |
| --- | --- |
| 0–4s | Whole product; immediate visual identification and hook |
| 4–10s | Zoomed crop of the bottle's upper half; show visible details |
| 10–15s | Full product again, benefits-free copy and CTA |

The input SVG, HTML and generated video are original contributions under the repository's Apache-2.0 license.
