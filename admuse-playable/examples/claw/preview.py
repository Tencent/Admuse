"""Record a loop of the built HTML. Requires Pillow, Playwright and Chromium."""

from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

GALLERY = Path(__file__).resolve().parents[3] / "assets/playable"


def record(browser):
    page = browser.new_page(viewport={"width": 280, "height": 400},
                            device_scale_factor=2, offline=True)
    problems = []
    page.on("pageerror", lambda error: problems.append(str(error)))
    page.on("request", lambda req: problems.append(req.url) if req.url.startswith("http") else None)
    start = datetime.fromisoformat("2025-01-01T00:00:00+00:00")
    page.clock.install(time=start)
    page.clock.pause_at(start + timedelta(seconds=2))
    page.goto((GALLERY / "games/claw.html").as_uri())
    page.evaluate("Promise.all([...document.images].map(img => img.decode())).then(() => true)")
    main = page.locator("main")
    frames = []
    for i in range(80):
        if i == 8:
            page.mouse.move(140, 120)
            page.mouse.down()
        elif 8 < i <= 15:
            page.mouse.move(140 + (i - 8) * 10, 120)
        elif 16 < i <= 28:
            page.mouse.move(210 - (i - 16) * 12.5, 120)
        elif i == 29:
            page.mouse.up()
            assert main.get_attribute("data-target") == "blue"
        elif i == 33:
            page.mouse.click(140, 357)
        elif i == 77:
            assert main.get_attribute("data-phase") == "won"
            page.mouse.click(140, 357)
        page.clock.run_for(80)
        image = Image.open(BytesIO(page.screenshot())).convert("RGB")
        frames.append(image.resize((280, 400), Image.Resampling.LANCZOS))
    assert main.get_attribute("data-phase") == "aim"
    assert not problems, problems
    page.close()
    return frames


def main():
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        frames = record(browser)
        browser.close()
    dest = GALLERY / "previews/claw.webp"
    dest.parent.mkdir(exist_ok=True)
    for quality in (85, 70, 55):
        data = BytesIO()
        frames[0].save(data, "WEBP", save_all=True, append_images=frames[1:],
                       quality=quality, duration=80, loop=0, method=4)
        if data.tell() < 700_000:
            dest.write_bytes(data.getvalue())
            print(f"Recorded {len(frames)} frames, {data.tell()} bytes, quality={quality}")
            return
    raise ValueError("Preview exceeds the gallery size limit.")


if __name__ == "__main__":
    main()
