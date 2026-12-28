# First Start & Dependency Check (`admuse-image`)

When installed via `npx skills add ./admuse-image --skill admuse-image` from this checkout, set `BUNDLE_DIR` to the directory containing `admuse-image/SKILL.md` (for example `.agents/skills/admuse-image` or `.codebuddy/skills/admuse-image`).

## 1. Check Python & Install Pillow (Required)

Python 3.10+ and `Pillow` are required for local nine-grid slicing/preview (`grid_image.py`) and persona nine-grid preview composition (`persona_nine.py`).

```bash
python3 --version
python3 -m pip install -r "$BUNDLE_DIR/requirements.txt"
```

## 2. Quick Smoke Verification

Verify that all bundled CLIs start cleanly:

```bash
python3 "$BUNDLE_DIR/scripts/tokenhub_image.py" --help
python3 "$BUNDLE_DIR/skills/nine-grid-ad-replica/scripts/grid_image.py" --help
python3 "$BUNDLE_DIR/skills/persona-nine/scripts/persona_nine.py" --help
```

Expected:
- `tokenhub_image.py --help` exits `0` (pure Python stdlib, zero third-party deps).
- `grid_image.py --help` exits `0` (requires Pillow).
- `persona_nine.py --help` exits `0` (pure Python stdlib for validation; Pillow for `preview`).
