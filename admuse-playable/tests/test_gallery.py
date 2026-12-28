"""Protect the playable links in both READMEs and the standalone gallery."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GALLERY = ROOT / "assets/playable"


def test_gallery_links():
    games = {p.stem for p in (GALLERY / "games").glob("*.html")}
    assert games
    for name in ("README.md", "README.zh.md"):
        doc = ROOT / "admuse-playable" / name
        text = doc.read_text(encoding="utf-8")
        links = re.findall(r'href="\.\./assets/playable/games/([\w-]+)\.html"', text)
        assert set(links) == games, name
        for asset in re.findall(r'(?:href|src)="(\.\./assets/playable/[^"]+)"', text):
            assert (doc.parent / asset).is_file(), asset
        for target in re.findall(r'<a href="([^"]+)"><img src="\.\./assets/playable/(?!cover)', text):
            assert target.endswith((".html", ".mp4")), target
            if target.endswith(".mp4"):
                assert "/inputs/" in target

    catalog = (GALLERY / "catalog.js").read_text(encoding="utf-8")
    for key in games:
        assert f'"{key}"' in catalog
        assert any((d / f"{key}.webp").is_file() for d in (GALLERY, GALLERY / "previews"))
    for asset in re.findall(r'"(inputs/[^"]+)"', catalog):
        assert (GALLERY / asset).is_file(), asset
        if asset.endswith(".mp4"):
            assert (GALLERY / asset).with_suffix(".webp").is_file()
