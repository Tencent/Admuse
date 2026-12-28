# AdMuse Playable setup

Self-contained lightweight Skill bundle for building single-file (`<=5MB`, zero external runtime deps) HTML5 interactive playable ads (`interactive-creative-ad`) from product photos, copy, or reference videos.

> Want the full interactive browser Web Studio UI (hosting all 13 image + playable skills)? Launch it from [`../../studio/image-playable/README.md`](../../studio/image-playable/README.md).

---

## Install from the repository root

```bash
npx skills add ./admuse-playable --skill admuse-playable
```

## Quick Setup & Smoke Test

```bash
cd admuse-playable
python3 -m pip install -r requirements.txt
python3 skills/interactive-creative-ad/scripts/agent_toolkit.py doctor
```

- **Image generation policy**: Uses user product photos (`cutout`) or the host agent's built-in image tool first. Zero built-in keys; see [`docs/providers.md`](providers.md) if you want optional `TOKENHUB_API_KEY` / `OPENAI_API_KEY` fallback for `gen-asset` / `gen-voice`.
- **Optional headless verification**: Install Playwright (`playwright>=1.64,<2` + `playwright install chromium`) to run `agent_toolkit.py verify` and capture `sheet.jpg` in a browser; see [`docs/first-start.md`](first-start.md).
