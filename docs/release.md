# Releasing the extension

## Chrome extension id and signing key

The Chrome extension id is pinned: the manifest carries a `key` (the public key, `extension/key.pub.txt`), so every build of the extension, loaded from anywhere, gets the same id. The daemon's CORS check allows that id and the Chrome Web Store's (`CHROME_EXTENSION_ID` and `CHROME_STORE_EXTENSION_ID` in `daemon/src/pleed/__init__.py`); `daemon/tests/test_extension_id.py` fails if the pinned id and the key ever drift.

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
7. Set the same version in `extension/package.json`, `daemon/pyproject.toml` (and the `pleed` entry of `daemon/uv.lock`) and `pleed.__version__` (`daemon/src/pleed/__init__.py`), rebuild the bundle (its `VERSION` follows `package.json`), merge, then tag: `git tag v<version> && git push origin v<version>`. The release workflow does the rest (below).

## The release workflow

`.github/workflows/release.yml` runs on a pushed `v*` tag. It stops unless the tag, `extension/package.json`, `daemon/pyproject.toml`, `pleed.__version__` and the bundle's `VERSION` agree and the committed bundle is a fresh build. Then it:

- submits the Firefox build to the addons.mozilla.org catalogue (the **listed** channel, since 0.1.1; 0.1.0 was unlisted) from the bundle folder itself, so the signed file carries the same `BUILD` id the daemon expects. The listing (summary, description, category, homepage, licence, notes for Mozilla's reviewers) comes from `extension/amo-metadata.json` and is sent with every version, so change it there, not on the developer hub; the source archive goes along, because the build is bundled. It needs the repository secrets `AMO_JWT_ISSUER` and `AMO_JWT_SECRET` (an API key from https://addons.mozilla.org/en-US/developers/addon/api/key/). AMO accepts each version number once, and a listed one must be higher than every earlier version. A rejected upload or listing stops the run before anything is published, so after the fix the same tag can be moved and pushed again (`git tag -f v<version> && git push -f origin v<version>`) as long as AMO did not create the version;
- waits up to 30 minutes for Mozilla to approve the version and downloads the signed file. A version can pass the automatic review in minutes or be held for a manual one that takes days; a first listed version is likely to be held. When the wait runs out the release goes out without the `.xpi` and the run fails with a notice. Do not re-run that job (the release exists, the version is submitted); once the developer hub (https://addons.mozilla.org/en-US/developers/addons) shows the version approved, run **Actions → firefox-attach → Run workflow** with the tag: it downloads the approved file from AMO's public API, checks its `BUILD` and signature, and adds it to the release;
- packs the Chrome Web Store zip: the Chrome build with the manifest's `key` removed, since the store assigns its own;
- publishes a GitHub Release `v<version>` with `pleed-firefox-<version>.xpi` (when approved in time, see above), `pleed-chrome-<version>.zip` and `pleed-source-<version>.zip`.

Firefox setup opens the addons.mozilla.org listing (`FIREFOX_STORE_URL` in `daemon/src/pleed/extension_install.py`), as Chrome setup opens the Chrome Web Store. The optional file installation (`pleed extension path` or `pleed extension open --unpacked`) downloads `pleed-firefox-<version>.xpi` of its own version from that release, keeps it only if its `BUILD` matches the bundled Firefox build and it is signed, and otherwise shows the unsigned paths. `node extension/scripts/release-packages.mjs` makes the zip and the source archive locally (into `release/`, git-ignored).

The Chrome Web Store upload is by hand in the developer dashboard (https://chrome.google.com/webstore/devconsole). The store gave the extension its own id (`CHROME_STORE_EXTENSION_ID`, `jnpkgbafoigdbcekfmcpllmlhaiapoff`), which the daemon's CORS check allows next to the unpacked build's.

The addons.mozilla.org listing gets its text from `extension/amo-metadata.json` (above). What that file does not carry is added by hand on the developer hub, once: the screenshots (`release/store/screenshot-*.png`, from `node scripts/store-images.mjs`), the support site (https://github.com/Zaitun101/pleed/issues) and the privacy policy (the text of [privacy.md](privacy.md)).

A listed extension updates itself: the browser fetches each new approved version from addons.mozilla.org (the Chrome Web Store does the same), while the pleed program changes only when its user runs `uv tool upgrade pleed`. An extension newer than the program shows a different build, so the popup and `pleed doctor` (`extension_build`) then ask to update the program instead of reloading the extension. Keep the protocol compatible across a release for that window (see [protocol.md](protocol.md)).

