# Contributing

Thanks for helping. pleed is two programs: a browser extension (`extension/`, TypeScript, no runtime dependencies) and a local daemon (`daemon/`, Python 3.11 to 3.14, a uv project). How they fit together: [docs/architecture.md](docs/architecture.md); the wire contract between them: [docs/protocol.md](docs/protocol.md).

## Where to start

- **Questions and ideas** go to [Discussions](https://github.com/Zaitun101/pleed/discussions); **bugs and concrete requests** to [issues](https://github.com/Zaitun101/pleed/issues/new/choose) (the forms ask for what is needed to reproduce). Security problems: privately, see [SECURITY.md](SECURITY.md).
- **First contribution?** Look for issues labelled [`good first issue`](https://github.com/Zaitun101/pleed/labels/good%20first%20issue) or [`help wanted`](https://github.com/Zaitun101/pleed/labels/help%20wanted).
- **A bigger change** (a new call platform, an engine, a change to the protocol or the settings file): open an issue first and describe the approach, so nobody builds something that cannot be merged.
- Everyone taking part follows the [code of conduct](CODE_OF_CONDUCT.md).

## Ground rules

- **Attribution by construction.** A speaker is named only because the call platform says so (a per-participant track or the platform's own speaking signal), never from a voice. What the platform does not say stays `Speaker N`. Changes that guess a speaker are not accepted.
- **Local first, no telemetry.** Nothing may leave the machine unless the user configured a cloud engine, a webhook or a calendar. Secrets (API keys, calendar addresses, webhook tokens) live only in the system keychain, never in the settings file, logs, errors or API responses.
- **No real recordings or personal data in the repository.** Real captured payloads go only in the gitignored `tests/fixtures/private/`. Test audio is synthetic; test names are made up.
- **Protocol v1 changes only additively** (new optional fields), with fixtures in `tests/fixtures/protocol/` that both sides pass.
- **UI text in English and Russian**: the settings page (`daemon/src/pleed/web/i18n.js`), the popup and onboarding page (`extension/src/*/i18n.ts`), the wizard (`wizard_text.py`) and doctor (`doctor_text.py`) each have both languages: add every new string to both.

## Set up and run the tests

You need [uv](https://docs.astral.sh/uv/) and Node.js 22 (22.22.2 or later), 24 (24.15.0 or later) or 26 and newer.

```sh
cd daemon && uv sync && uv run pytest && uv run ruff check
cd extension && npm ci && npm test && npm run typecheck && npm run build
python3 scripts/check_links.py
```

To run your checkout as the installed `pleed`, install the daemon editable:

```sh
uv tool install --editable "pleed[mlx,openai] @ ./daemon"
```

That is the Apple-silicon form (on an Intel Mac use `faster` instead of `mlx`). On Windows, in PowerShell:

```powershell
uv tool install --python 3.12 --editable "pleed[faster,openai] @ ./daemon"
```

**Every extension change rebuilds and commits the bundle.** The built extension is committed in `daemon/src/pleed/extension_dist/`, because `uv tool install … @ git+…` builds the daemon package without running Node. After changing anything under `extension/` (or `daemon/src/pleed/web/tokens.css`, which the extension copies), run

```sh
cd extension && node scripts/bundle.mjs
```

and commit the changed `daemon/src/pleed/extension_dist/` in the same commit. `npm test` fails (`tests/bundle.test.ts`) when the committed bundle differs by a single byte from a fresh build; esbuild's output is deterministic, so a clean rebuild always matches.

An editable install keeps the packages of the day it was made; after a `git pull` that changes dependencies, `pleed doctor` (check `dependencies`) prints the reinstall command. Set `PLEED_HOME` to a temporary folder to try things without touching your real settings and recordings. `uv run --project daemon python scripts/demo_daemon.py` serves the real settings page on a temporary home filled with made-up calls, for UI work and screenshots (`node scripts/screenshots.mjs` takes them).

What the tests cover, and the live acceptance run with a real Meet call and scripted guests: [docs/testing.md](docs/testing.md).

## Adding a call platform (an adapter)

A platform is supported by an adapter in `extension/src/page/adapters/<platform>/`: the only platform-specific code. It watches the call's WebRTC objects and page data and reports which audio tracks exist, who is audible on a shared track, who the participants are, the title and when the call ends. The page core, the consent flow, the upload and the daemon need no change.

The full guide, with the interface, the rules for code that runs inside someone else's page and the testing expectations: [docs/adding-a-platform.md](docs/adding-a-platform.md). In short: recon in a real browser first, write the adapter next to the Meet one, register it, add the site to both content scripts in the manifest, add labels in both languages, test on synthetic fixtures, then pass a live call in one Chromium and one Firefox browser before the README calls it supported.

## Adding a speech-to-text engine

An engine turns one utterance (one speaker, up to about 28 s, 16 kHz mono) into text, behind a three-method protocol (`available`, `prepare`, `transcribe`) in `daemon/src/pleed/engines/`. Register it in `engines/__init__.py` and the settings page, the CLI, the wizard and doctor pick it up.

The full guide, with error handling, keys and tests: [docs/adding-an-engine.md](docs/adding-an-engine.md). A cloud engine follows `engines/_cloud.py` (retries, error taxonomy, the WAV upload) and is tested with a fake transport, never the network. Document it in [docs/engines.md](docs/engines.md), including what leaves the machine and a link to the provider's official data-use page.

## Adding an output format

An output turns a finished transcript into one file. The writers live in `daemon/src/pleed/outputs/`; `write_all` names files, writes them atomically and keeps a manifest so reprocessing overwrites its own files and never a file the user edited. A writer only renders text.

1. **Write the writer** in `outputs/<name>.py`: a class with `ext` (the file extension, without the dot) and `render(transcript, settings, aliases) -> str`. Use `display_names(transcript, aliases)` from `outputs/base.py` for speaker names (aliases applied), `build_meta` / `build_blocks` from `outputs/markdown.py` for the common header fields and the runs of speech, and `outputs/cues.py` for timed cues (as `srt.py` and `vtt.py` do). Treat names, titles and text as untrusted: escape whatever is special in your format. List invitees as invitees, never as speakers.
2. **Register it** in `WRITERS` in `outputs/__init__.py` and add the same name to `OUTPUT_TYPES` in `config.py` (a test checks the two match). The settings page, `pleed setup --formats` and the wizard read `OUTPUT_TYPES`.
3. **Labels.** Add `fmt.<name>` in both languages to `daemon/src/pleed/web/i18n.js` and the wizard's format label in `wizard_base.py`; if the file extension differs from the type name (as `md` for `markdown`), add it to `EXTENSIONS` in `web/logic.js` for the settings page's file-name preview.
4. **Tests** in `daemon/tests/test_outputs.py` or `test_outputs_subtitles.py`: the rendered text for a transcript with an alias, an unresolved speaker, an incomplete flag and a calendar block; special characters in names and titles; an empty transcript.
5. **Docs**: the `type` row in [docs/settings.md](docs/settings.md#outputs) and the formats in the READMEs.

## Pull requests

- Fork the repository, make your change on a branch, and open a pull request against `main`. `main` accepts changes only through pull requests whose CI checks pass (`daemon`, `extension`, `package`, `e2e-harness`; the `daemon-windows` job also runs on every push but is not required); the pull request template has the checklist. Pull requests are squash-merged.
- One change per pull request, with tests. Run the daemon and extension suites and the link check before you push; CI runs them on every push.
- Docs change with the code: a new setting goes into [docs/settings.md](docs/settings.md), a new doctor check into [docs/troubleshooting.md](docs/troubleshooting.md), and both READMEs stay in step (`README.md` and `README.ru.md`).
- The install command in the README is pinned by a test to `extension/src/shared/install.ts`; change both together.

## License

By contributing you agree that your contribution is licensed under the [MIT License](LICENSE).
