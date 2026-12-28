# Contributing to AdCreativeBuddy

Thank you for your interest in contributing to **AdCreativeBuddy**!

## Development Setup

1. Clone the repository, enter `admuse-image-playable/`, and install Python & dev dependencies:

```bash
cd admuse-image-playable
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
```

2. Install the public CodeBuddy CLI (required for live local agent turns):

```bash
npm install -g @tencent-ai/codebuddy-code
```

3. Copy `.env.example` to `.env` and configure `OPENAI_API_KEY`:

```bash
cp .env.example .env && chmod 600 .env
```

4. Launch locally with sanitized demo data:

```bash
./run_api_server.sh --demo
```

## Code Quality Checks

Before opening a pull request, make sure all three checks pass:

```bash
ruff check server/ scripts/ tests/
pytest tests/
python3 scripts/check_oss_hygiene.py
```

## Pull Request Guidelines

- Keep changes focused and well-tested; add or update tests under `tests/`.
- Follow the existing Ruff formatting/lint rules in `pyproject.toml`.
- Never commit secrets, `.env` files, personal paths, internal URLs, or runtime SQLite databases.
- When adding or modifying a Skill under `.codebuddy/skills/`, see `docs/SKILL_AUTHORING.md` and `docs/skill-write-policy.md`.

## License

By contributing, you agree that your contributions will be licensed under the [Apache License 2.0](../LICENSE).
