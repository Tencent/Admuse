"""Run with Python 3 and Pillow to rebuild the standalone coffee wheel."""
from base64 import b64encode
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

HERE = Path(__file__).resolve().parent
ASSETS = HERE.parents[2] / "assets"


def cut(tile, points):
    mask = Image.new("L", tile.size)
    ImageDraw.Draw(mask).polygon(points, fill=255)
    product = tile.copy()
    product.putalpha(mask.filter(ImageFilter.GaussianBlur(0.65)))
    return product.crop(mask.getbbox())


def photos():
    # Coordinates are relative to the 520px cells of the original contact sheet.
    sheet = Image.open(ASSETS / "image/coffee.jpg").convert("RGB").resize((1560, 1560))
    tiles = [sheet.crop((x, y, x + 520, y + 520))
             for y in range(0, 1560, 520) for x in range(0, 1560, 520)]
    yield "venice", cut(tiles[0], [
        (96, 107), (103, 99), (294, 101), (316, 105), (314, 374), (306, 419),
        (108, 424), (96, 411)])
    yield "rome", cut(tiles[1], [
        (164, 75), (191, 62), (372, 69), (374, 72), (373, 143), (362, 146),
        (373, 219), (372, 355), (355, 379), (166, 364)])
    yield "decaf", cut(tiles[3], [
        (118, 144), (298, 133), (393, 154), (392, 414), (206, 434), (119, 399)])
    yield "bean", cut(tiles[8], [
        (260, 490), (262, 485), (267, 483), (274, 484), (283, 490), (288, 496),
        (288, 501), (284, 505), (278, 505), (269, 502), (263, 496)])
    # Take the wordmark directly from the light area of the yellow box.
    alpha = tiles[0].crop((159, 149, 265, 178)).convert("L").point(
        lambda value: max(0, min(255, (190 - value) * 2)))
    mark = Image.new("RGB", alpha.size, "#ffe5b2")
    mark.putalpha(alpha)
    yield "logo", mark
    yield "latte", tiles[8].crop((8, 8, 511, 420))
    yield "espresso", tiles[2].crop((9, 9, 511, 511))
    # Keep the blue decaf package and its outdoor setting. Only use the
    # unbranded glass from the forest shot, not the other product behind it.
    glass = cut(tiles[7], [
        (349, 309), (356, 302), (380, 297), (405, 295), (439, 296), (464, 301),
        (472, 307), (452, 416), (444, 424), (428, 431), (403, 433), (379, 428),
        (366, 421)])
    patio = tiles[3].crop((9, 9, 511, 511))
    shadow = Image.new("L", patio.size)
    ImageDraw.Draw(shadow).ellipse((254, 409, 456, 463), fill=187)
    patio.paste("#211008", (0, 0, 502, 502), shadow.filter(ImageFilter.GaussianBlur(10)))
    glass = glass.resize((166, 186), Image.Resampling.LANCZOS)
    patio.paste(glass, (295, 261), glass)
    yield "patio", patio


def build():
    html = (HERE / "wheel.html").read_text(encoding="utf-8")
    for name, image in photos():
        stream = BytesIO()
        image.save(stream, "WEBP", quality=92, method=6)
        html = html.replace(f"{{{{{name}}}}}", b64encode(stream.getvalue()).decode("ascii"))
    dest = ASSETS / "playable/games/coffee.html"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(html, encoding="utf-8")
    print(dest.name, dest.stat().st_size, "bytes")


if __name__ == "__main__":
    build()
