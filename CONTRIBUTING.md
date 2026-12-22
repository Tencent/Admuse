# Contributing to Admuse

Thanks for your interest! Admuse is a collection of agent skills that turn product imagery into high-performing video ads.

## Ways to contribute

- **Ad samples**: PR a new sample into `assets/samples/` with a one-line rationale (why it outperformed).
- **Effects & caption styles**: new effect packs live in `admuse-video/effects/`. See ASSETS.md for the schema.
- **Skill prompts**: refine any skill under the skill directories; keep prompt diffs small and reproducible.
- **Docs & translations**: README / demo site copy in other languages is very welcome.

## Dev setup

```bash
npx skills add tencent/admuse   # install the skill pack into Claude Code / Codex / WorkBuddy
```

Render pipeline lives in `admuse-video/`; the studio UI in `studio/`.

## PR checklist

- [ ] One logical change per PR
- [ ] Sample/effect additions include a rendered example (gif/webp) or a prompt+output pair
- [ ] No customer PII in assets

## Code of conduct

Be kind. We review promptly; small PRs merge faster.
