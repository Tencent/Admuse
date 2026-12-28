# First Start & Dependency Check (`admuse-playable`)

When installed via `npx skills add ./admuse-playable --skill admuse-playable` from this checkout, set `BUNDLE_DIR` to the directory containing `admuse-playable/SKILL.md` (for example `.agents/skills/admuse-playable` or `.codebuddy/skills/admuse-playable`).

## 1. Check Python & Install Pillow (Required)

Python 3.10+ and `Pillow` are required for interactive ad sprite cutout and packaging (`agent_toolkit.py cutout` / `pack`).

```bash
python3 --version
python3 -m pip install -r "$BUNDLE_DIR/requirements.txt"
```

## 2. Optional: Playwright for Headless Playthrough Verification

`interactive-creative-ad` can pack single-file HTML5 playable ads with **only Python + Pillow**. To also run headless browser playthrough verification and render `sheet.jpg` (`agent_toolkit.py verify`), install Playwright + Chromium:

```bash
python3 -m pip install "playwright>=1.64,<2"
playwright install chromium
```

## 3. Quick Smoke Verification

Verify that the bundled CLI starts cleanly and runtime assets are intact:

```bash
python3 "$BUNDLE_DIR/skills/interactive-creative-ad/scripts/agent_toolkit.py" doctor
```

Expected: `agent_toolkit.py doctor` prints `"ok": true` and `"assets_ready": true`.
