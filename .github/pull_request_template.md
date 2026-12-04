## What and why

<!-- What this changes and why. Link the issue: "Fixes #123". -->

## How it was tested

<!-- Tests added or changed; for a platform or recording change, the live call you ran (platform, browser, OS). -->

## Checklist

- [ ] One change, with tests; `cd daemon && uv run pytest && uv run ruff check` pass
- [ ] `cd extension && npm test && npm run typecheck` pass (if the extension changed)
- [ ] Changed anything under `extension/`? Ran `cd extension && node scripts/bundle.mjs` and committed `daemon/src/pleed/extension_dist/`
- [ ] Docs changed with the code; `README.md` and `README.ru.md` (and other en/ru pairs) stay in step; `python3 scripts/check_links.py` passes
- [ ] New UI text added in English and Russian
- [ ] No real recordings, transcripts, names or keys in the diff
