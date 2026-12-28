"""Exercise the packed files with pointer input in offline Chromium."""
import argparse
from pathlib import Path

from playwright.sync_api import sync_playwright


def check(browser, path: Path):
    errors = []
    context = browser.new_context(viewport={"width": 360, "height": 640},
                                  has_touch=True, offline=True)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda req: errors.append(req.url) if req.url.startswith("http") else None)
    page.goto(path.resolve().as_uri())
    page.wait_for_function("window.__QA__ && __QA__.moves().length > 0", timeout=4000)
    stage = page.locator("#stage")
    bounds = stage.bounding_box()

    def xy(x, y):
        return bounds["x"] + bounds["width"] * x / 720, bounds["y"] + bounds["height"] * y / 1280

    def score():
        return page.evaluate("__QA__.state().score")

    assert score() == 0
    page.touchscreen.tap(*xy(30, 1100))
    assert score() == 0, "Background taps must not score"
    if path.stem.startswith("flux"):
        for x, message in [(450, "Wide!"), (360, "Saved!")]:
            page.mouse.move(*xy(360, 870))
            page.mouse.down()
            page.mouse.move(*xy(x, 1014), steps=5)
            page.mouse.up()
            page.wait_for_function("__QA__.moves().length > 0", timeout=3000)
            assert score() == 0, f"{message} shot scored"
            assert stage.get_attribute("aria-label").startswith(message)
    elif path.stem == "gems":
        page.touchscreen.tap(*xy(210, 581))
        assert score() == 0, "A single gem scored"

    for step in range(page.evaluate("__QA__.state().target")):
        move = page.evaluate("__QA__.moves()[0]")
        start = xy(move["x"], move["y"])
        if move["type"] == "drag":
            page.mouse.move(*start)
            page.mouse.down()
            page.mouse.move(*xy(move["end"]["x"], move["end"]["y"]), steps=6)
            page.mouse.up()
        else:
            page.touchscreen.tap(*start)
        page.wait_for_function("__QA__.state().score === " + str(step + 1), timeout=3000)
        if path.stem == "zest" and step == 0:
            page.touchscreen.tap(*start)
            assert score() == 1, "A used slice scored twice"
    assert page.evaluate("__QA__.state().won")
    assert not page.evaluate("window.__FORGE_INST__._modError")
    with page.expect_navigation(timeout=5000):
        page.touchscreen.tap(*xy(360, 1155))
    page.wait_for_function("window.__QA__ && __QA__.state().score === 0", timeout=3000)
    assert not errors, errors
    context.close()
    print(path.name, "passed: invalid input, playthrough, replay, offline")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("workspace/playable"))
    args = parser.parse_args()
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for name in ("flux", "flux-sunset", "gems", "zest"):
            check(browser, args.out / (name + ".html"))
        browser.close()
