"""Rebuild the offline Mushroom Catch example with Python 3.10+ and Pillow."""

import base64
import io
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

HERE = Path(__file__).resolve().parent
ASSETS = HERE.parents[2] / "assets"
OUTPUT = ASSETS / "playable/games/claw.html"

# Hand-traced silhouettes on a 2048-square reference grid. Points are local
# to each crop so the original product photography remains the only input.
MASKS = {
    "blue": ((160, 120, 540, 570), [
        (20,170), (24,143), (34,116), (52,88), (75,66), (101,48),
        (127,36), (156,28), (184,24), (206,26), (244,35), (270,45),
        (300,65), (325,92), (342,123), (351,156), (354,194), (350,218),
        (341,239), (327,256), (309,270), (288,279), (302,297), (306,320),
        (300,339), (292,357), (280,364), (278,401), (274,409), (256,416),
        (204,425), (190,421), (179,411), (161,423), (134,427), (95,423),
        (85,417), (85,390), (80,371), (80,346), (74,324), (55,304),
        (51,290), (54,265), (63,247), (47,233), (30,215), (23,196)
    ]),
    "pink": ((60, 1480, 320, 1770), [
        (23,122), (25,100), (33,82), (53,58), (75,38), (101,26), (128,21),
        (149,22), (174,29), (202,45), (217,62), (227,83), (231,114),
        (229,132), (223,146), (211,159), (200,168), (211,177), (217,187),
        (206,195), (210,210), (207,222), (191,233), (189,250), (182,257),
        (161,259), (146,258), (111,266), (87,268), (74,261), (69,246),
        (70,227), (72,220), (69,199), (59,181), (45,172), (33,157)
    ]),
    "yellow": ((1520, 140, 1900, 590), [
        (17,168), (22,132), (34,102), (52,76), (77,52), (86,55), (112,34),
        (150,22), (187,21), (219,24), (256,36), (297,55), (330,79), (347,100),
        (359,131), (363,170), (360,203), (349,235), (334,260), (312,278),
        (286,287), (301,311), (304,328), (298,355), (281,367), (277,370),
        (275,404), (268,429), (243,435), (163,432), (117,434), (85,428),
        (82,393), (81,352), (82,331), (66,314), (55,295), (54,271), (56,252),
        (40,234), (27,209)
    ]),
}


def cutout(source, box, outline):
    crop = source.crop(box)
    mask = Image.new("L", crop.size)
    ImageDraw.Draw(mask).polygon(outline, fill=255)
    crop.putalpha(mask.filter(ImageFilter.GaussianBlur(1.3)))
    return crop.crop(mask.getbbox())


def series_photo(source):
    # Remove the thin white contact-sheet gutters by interpolating adjacent
    # scan lines, preserving all seven figures in the lower-left photograph.
    photo = source.crop((10, 1160, 1358, 1920))
    for start, end in [(670, 680), (200, 210)]:
        photo = photo.transpose(Image.Transpose.TRANSPOSE)
        for y in range(start, end):
            before, after = (photo.crop((0, row, photo.width, row + 1))
                             for row in (start - 1, end))
            photo.paste(Image.blend(before, after, (y - start + 1) / (end - start + 1)), (0, y))
    return photo.resize((900, 507), Image.Resampling.LANCZOS)


def data_uri(image):
    buffer = io.BytesIO()
    image.save(buffer, "WEBP", quality=94, method=6)
    return "data:image/webp;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def main():
    source = Image.open(ASSETS / "image/forest.jpg").resize((2048, 2048), Image.Resampling.LANCZOS)
    images = {name: cutout(source, *spec) for name, spec in MASKS.items()}
    images["series"] = series_photo(source)
    page = (HERE / "game.html").read_text(encoding="utf-8")
    for key, image in images.items():
        page = page.replace("{{" + key + "}}", data_uri(image))
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(page, encoding="utf-8")


if __name__ == "__main__":
    main()
