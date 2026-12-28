# Public Open-Source Release Checklist

Before publishing **AdCreativeBuddy** to a public repository (such as GitHub), **do not** push the internal development branch history directly. Legacy commits contain historical internal filenames, internal commit author emails, and superseded internal scripts.

Instead, publish from a fresh orphan commit that preserves only the audited working tree.

## 1. Pre-Release Automated Verification

Run all checks locally from the repository root and confirm **0 errors / 0 violations**:

```bash
ruff check server/ scripts/ tests/ .codebuddy/skills/interactive-creative-ad/
pytest tests/
python3 scripts/check_oss_hygiene.py
```

## 2. Create a Clean-History Orphan Release Branch

```bash
# Ensure working tree is clean
git status

# Create a clean orphan branch with zero prior git history
git checkout --orphan public-main

# Verify no secrets, DBs, or untracked artifacts are staged
git status
python3 scripts/check_oss_hygiene.py

# Commit with clean public author metadata
git -c user.name="AdCreativeBuddy Contributors" \
    -c user.email="opensource@adcreativebuddy.dev" \
    commit -m "feat: initial open-source release of AdCreativeBuddy v1.0.0"

# Tag the release
git tag -a v1.0.0 -m "AdCreativeBuddy v1.0.0"
```

## 3. Push to the Public Remote

```bash
git remote add public https://github.com/<org>/AdCreativeBuddy.git
git push public public-main:main
git push public v1.0.0
```

## 4. Post-Push Verification

- Confirm GitHub Actions CI (`.github/workflows/admuse-image-playable-ci.yml`) is green on `main`.
- Confirm `docker compose up --build` starts cleanly and serves `GET /healthz`, `GET /`, `GET /api/chat/sessions`, and `GET /api/assets`.
