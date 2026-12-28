# Contributing to AdMuse

Pick one format and include a small reproducible example with your change.

| Area | Agent entry point | Local workspace |
| --- | --- | --- |
| Video | [admuse-video](admuse-video/SKILL.md) | [Video Studio](studio/video/README.md) |
| Image | [admuse-image](admuse-image/SKILL.md) | [Image and Playable Studio](studio/image-playable/README.md) |
| Playable | [admuse-playable](admuse-playable/SKILL.md) | [Playable setup](admuse-playable/docs/setup.md) |

## Repository layout

- Each `admuse-<format>/` is an installable bundle with a `SKILL.md` entry point. Keep workflow-specific instructions in `skills/` and setup guides in `docs/`.
- Keep the two web applications under `studio/` and their dependencies in separate environments. The video app lives at `studio/video/`. Its session data still uses `production/studio/`.
- Store image gallery artwork in `assets/image/`, shared branding in `assets/readme/` and video samples in `admuse-video/samples/`. Include a source or permission note for new material.
- Use `README.md` for English and `README.zh.md` for the Chinese edition of each overview. Check both when renaming a path.

## Before opening a pull request

1. Run `npx skills add . --list` from the repository root. Check that all three entry points appear.
2. Run the tests for the changed package. Use the setup guide for the relevant workspace and run `python -m pytest tests` from that directory.
3. Run `python3 studio/image-playable/scripts/check_oss_hygiene.py` from the repository root. Exclude credentials, customer material, generated workspaces and private infrastructure.
4. Explain the change in a short paragraph. For creative examples, include the prompt and an output you can share.

Be kind in reviews and keep each pull request focused.
