"""Record real offline Chromium frames. Requires Pillow and Playwright Chromium."""
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

PLAYABLE = Path(__file__).resolve().parents[3] / "assets/playable"


def record(browser):
    page = browser.new_page(viewport={"width": 280, "height": 400},
                            device_scale_factor=2, has_touch=True, offline=True)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("request", lambda req: errors.append(req.url) if req.url.startswith("http") else None)
    # Advance the browser's animation clock in fixed steps, independent of CPU speed.
    start = datetime.fromisoformat("2026-01-01T00:00:00+00:00")
    page.clock.install(time=start)
    page.clock.pause_at(start + timedelta(minutes=1))
    page.goto((PLAYABLE / "games/coffee.html").as_uri())
    page.wait_for_selector('[data-phase="ready"]', timeout=5000)
    bounds = page.locator("#action").bounding_box()
    tap = (bounds["x"] + bounds["width"]/2, bounds["y"] + bounds["height"]/2)
    frames, times = [], []

    def capture(step, hold):
        page.clock.fast_forward(step)
        image = Image.open(BytesIO(page.screenshot())).convert("RGB")
        frames.append(image.resize((280, 400), Image.Resampling.LANCZOS))
        times.append(hold)

    seen = set()
    for i in range(3):
        capture(60, 700 if not i else 360)
        page.touchscreen.tap(*tap)
        assert page.locator("#stage").get_attribute("data-phase") == "spinning"
        for _ in range(15):
            capture(140, 105)
        capture(160, 140)
        capture(180, 160)
        capture(320, 1050)
        assert page.locator("#stage").get_attribute("data-phase") == "result"
        seen.add(page.locator("h1").inner_text())
        page.touchscreen.tap(*tap)
        assert page.locator("#stage").get_attribute("data-phase") == "ready"
    assert len(seen) == 3 and not errors, (seen, errors)
    print(sorted(seen), len(frames), "frames", sum(times), "ms")
    return frames, times


def encode(frames, times):
    for quality in (66, 59, 49, 40, 32):
        stream = BytesIO()
        frames[0].save(stream, format="WEBP", save_all=True, append_images=frames[1:],
                       duration=times, quality=quality, method=4, loop=0)
        print("WebP quality", quality, stream.tell(), "bytes")
        if stream.tell() < 600000:
            dest = PLAYABLE / "previews/coffee.webp"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(stream.getvalue())
            return
    raise ValueError("Preview exceeds 600 KB")


if __name__ == "__main__":
    with sync_playwright() as pw:
        chromium = pw.chromium.launch()
        images, delays = record(chromium)
        chromium.close()
    encode(images, delays)
