# Releasing the extension

## Chrome extension id and signing key

The Chrome extension id is pinned: the manifest carries a `key` (the public key, `extension/key.pub.txt`), so every build of the extension, loaded from anywhere, gets the same id. The daemon's CORS check allows exactly that id (`CHROME_EXTENSION_ID` in `daemon/src/pleed/__init__.py`); `daemon/tests/test_extension_id.py` fails if the two ever drift.

The matching private key is kept outside the repo (`*.pem` is gitignored); back it up in a password manager. It is needed only to pack a signed `.crx` with that id; loading the unpacked build needs only the public key.

To make a new key pair (this changes the extension id, so every installed copy must be re-paired):

```sh
openssl genrsa -out extension-key.pem 2048
openssl rsa -in extension-key.pem -pubout -outform DER | base64 | tr -d '\n' > extension/key.pub.txt
```

Then set `CHROME_EXTENSION_ID` to the id of the new key: the first 32 hex characters of `sha256(DER public key)`, with the digits `0-9a-f` mapped to the letters `a-p`. The test above prints both ids when they differ.

## Building

```sh
cd extension
npm ci
npm test
npm run build        # dist/chrome and dist/firefox
```

Load `dist/chrome` with "Load unpacked" in `chrome://extensions` (developer mode), and `dist/firefox/manifest.json` with "Load Temporary Add-on" in `about:debugging`. The Firefox id is `extension@pleed`.

## The bundle in the daemon package

`node scripts/bundle.mjs` (in `extension/`) builds both targets into `daemon/src/pleed/extension_dist/`, which is committed: a `uv tool install … @ git+…` builds the daemon without Node, so the package must find the extension already built. Every extension change rebuilds and commits it in the same commit; `npm test` (`tests/bundle.test.ts`) fails when the committed copy differs byte for byte from a fresh build. Before tagging a release, run `node scripts/bundle.mjs` once more and check that `git status` shows no change.

## Release checklist

1. `node scripts/bundle.mjs` once more: `git status` must show no change in `daemon/src/pleed/extension_dist/` (see above).
2. The git install command works as is (the extension bundle is committed). If it changes (a release wheel, a tag, PyPI), change it everywhere at once: it is pinned by `extension/tests/onboarding.test.ts` to `extension/src/shared/install.ts`, and appears in `README.md`, `README.ru.md`, `docs/install-macos.md`, `docs/install-macos.ru.md`, `docs/install-windows.md` and `docs/install-windows.ru.md`.
3. Grep the working tree and the committed bundle (`daemon/src/pleed/extension_dist/`, which should hold only the repository URL) for personal names, handles, employers, email addresses and home paths. Confirm that no `fixtures/private/` content, recording or private key (`*.pem`) is tracked (`git ls-files | grep -E 'fixtures/private|\.pem$'` prints nothing).
4. The bundled engine test sample `daemon/src/pleed/assets/sample.wav` and the test clip `daemon/tests/fixtures/audio/speech_ru.wav` are macOS `say` output. Confirm that the licence of the macOS voices allows redistributing that audio, or replace both with a CC0 clip.
5. PyPI: GigaAM is not an extra of pleed (its upstream is git-only, installed by a separate command). If pleed is published to PyPI, check that no direct-URL dependency remains in `daemon/pyproject.toml` (PyPI refuses them).
6. Run `python3 scripts/check_links.py --external` and fix what it reports.
7. Tag the release and publish the release assets.
