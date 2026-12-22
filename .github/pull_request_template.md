## What and why

<!-- One fix or feature. Link the issue if there is one: Fixes #... -->

## Checklist

- [ ] `uv run ruff format . && uv run ruff check && uv run pyright && uv run pytest` pass
- [ ] Tests added, using synthetic captures only (no real HAR, no real tokens or personal data)
- [ ] Example outputs regenerated if the output changed
- [ ] Line added under `## [Unreleased]` in `CHANGELOG.md`
