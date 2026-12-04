# Install on macOS

English · [Русский](install-macos.ru.md)

From nothing to your first transcript; most of the waiting is the model download. Works on Apple silicon (M1 and later) and Intel Macs.

You need:

- macOS with about 2 GB free for the speech model (more for the large ones, see [engines.md](engines.md#local-models)) and some room for recordings (32 kbit/s per audio track, deleted after 30 days by default).
- A browser: Chrome 116 or newer or another Chromium browser (Edge, Brave, Arc, Vivaldi, Opera, Yandex Browser), or Firefox 128 or newer or another Firefox browser (Zen, LibreWolf, Floorp). Not Safari.
- [uv](https://docs.astral.sh/uv/), the Python tool installer. If `uv --version` prints nothing, install it with Homebrew (`brew install uv`) or with uv's own installer:

  ```sh
  curl -LsSf https://astral.sh/uv/install.sh | sh
  ```

## 1. Install pleed

Pick the line for your Mac. `mlx` is the local engine for Apple silicon, `faster` the local engine for every other machine, `openai` adds the OpenAI cloud engine (it needs no extra packages; the other cloud engines are always included).

Apple silicon:

```sh
uv tool install "pleed[mlx,openai] @ git+https://github.com/Zaitun101/pleed#subdirectory=daemon"
```

Intel:

```sh
uv tool install "pleed[faster,openai] @ git+https://github.com/Zaitun101/pleed#subdirectory=daemon"
```

The built browser extension comes with the package, so Node.js is not needed. You need git.

If the shell then says `command not found: pleed`, run `uv tool update-shell` and open a new terminal (it adds uv's tool folder to your `PATH`).

### Install from a checkout

If you want to change pleed or follow a branch, install from your own clone instead. The built extension is in the repository (`daemon/src/pleed/extension_dist/`), so this needs no Node.js either:

```sh
git clone https://github.com/Zaitun101/pleed
cd pleed
uv tool install "pleed[mlx,openai] @ ./daemon"
```

On an Intel Mac use `pleed[faster,openai]`. If you change the extension's code, rebuild that folder before installing (it needs [Node.js](https://nodejs.org/) 22.22.2+, 24.15.0+ or 26+): `cd extension && npm ci && node scripts/bundle.mjs`. See [CONTRIBUTING.md](../CONTRIBUTING.md).

## 2. Run the setup

```sh
pleed setup
```

It speaks English or Russian (system language, or `--lang en` / `--lang ru`) and asks nothing: everything it picks can be changed later on the settings page. In order:

1. **System check**: one line when all is fine (macOS, GPU, free disk). The details show only when something needs attention, such as little free disk space or port 47811 held by another program.
2. **Transcription**: the engine and model recommended for this Mac (Apple silicon: `mlx-whisper` with `whisper-large-v3-turbo`, 1.6 GB; Intel: `faster-whisper`). Setup names the model and its download size, then downloads it with a progress bar. A model that is already downloaded is not fetched again. If the disk has no room for the model plus 0.5 GB, setup does not start the download: it says how much space is missing, goes on with the other steps, and the summary marks the transcription as not finished. See [engines.md](engines.md).
3. **Settings**: the defaults. The language of your calls is detected per call (`auto`), your own microphone track gets the name the call shows for you, transcripts go to `~/pleed/transcripts` as Markdown and JSON, recording starts with **Ask** on every platform (see [privacy.md](privacy.md#consent-and-start-modes)), and no calendar is connected.
4. **Background service**: installs a launchd agent (`io.github.pleed`) that starts pleed at login, and checks that it answers.
5. **Browser extension**, the only part that needs you: setup copies the extension into a stable folder, opens that folder and prints the steps to load it (below) in your default browser, or in the first supported browser it finds. Other browsers it finds are named on one line with the command for them (`pleed extension open --browser <name>`); when it recognises none, it prints the steps for both kinds of browser. Then it shows a large 6-digit pairing code and waits up to 10 minutes for the extension to use it.
6. **All set**: the result of every check `pleed doctor` makes and how to make a test call. Then setup opens the settings page in your browser: change the engine and model, language, your name, folders, file names and formats, recording per platform, and connect a calendar there.

If a step fails, setup says why and offers to try again or skip it (type the number of your choice); the run always ends with the checks.

**Keep the terminal open while it shows the pairing code:** it is waiting for the code while you do [3. Load the extension](#3-load-the-extension-in-your-browser) and [4. Pair the browser](#4-pair-the-browser) below. If it stops waiting (10 minutes), finish the setup anyway and get a new code later with `pleed pair`.

Run `pleed setup` again whenever you like: it keeps your settings, keys and recordings, fills in only what is missing, registers the service again and updates the extension files. It asks for a pairing code only when no browser is paired yet; for another browser use `pleed pair`.

### `pleed setup --custom`

The full wizard, for when you would rather choose in the terminal: ten steps (welcome, system check, engine and model, language and your name, folder with file names and formats, recording per platform, calendar, service, browser extension, summary) that ask about each choice; Enter takes what it recommends. A cloud engine's API key is asked with hidden input and stored in the keychain, and a test request is sent only after you agree. On a re-run it offers to keep and repair, go through every step, or continue an unfinished run.

A plain `pleed setup` needs a terminal; run without one (from a script or another program) it changes nothing and points to `--non-interactive`. For scripts, `pleed setup --non-interactive` asks nothing and uses the flags you give, else the current settings, else the recommendation for the machine (it never sends a test request to a cloud engine). Useful flags: `--engine <name>`, `--model <size or repo>`, `--output-dir <folder>`, `--formats markdown,json`, `--no-service`, `--no-extension`, `--yes` (with `--custom`: download and install without asking), `--calendar-url-stdin` (reads a calendar address from standard input, never as an argument). See `pleed setup --help`.

## 3. Load the extension in your browser

`pleed setup` does the copying and prints these steps with the real paths. To do it again later, or for another browser, run `pleed extension open` (add `--browser chrome`, `--browser zen` and so on; `pleed extension --help` lists the names). The extension lives in the pleed data folder, `~/Library/Application Support/pleed/extension/`, and keeps its path across updates.

**Chrome and other Chromium browsers**

1. Open `chrome://extensions` (paste it into the address bar; Edge: `edge://extensions`, Brave: `brave://extensions`).
2. Turn on **Developer mode** (the switch at the top right).
3. Press **Load unpacked** and choose `~/Library/Application Support/pleed/extension/chromium`. In the file dialog, Cmd+Shift+G lets you paste the path.
4. Pin pleed: the puzzle icon in the toolbar, then the pin next to pleed.

**Firefox, Zen, LibreWolf, Floorp, Firefox Developer Edition, Nightly**

Every release has a build signed by Mozilla (not listed in the add-on catalogue). When your copy of pleed is a released version, `pleed setup` downloads the signed build of that version as `pleed-signed.xpi` into `~/Library/Application Support/pleed/extension/` (`pleed extension path --browser firefox` prints it). Open `about:addons`, press the gear, **Install Add-on From File…** and choose `pleed-signed.xpi`. It stays after the browser restarts, in every browser of the family.

Without a signed build (no network during setup, or a copy of pleed installed from the latest code rather than a release, so the release holds another build; setup says which), the steps it prints fall back to the unsigned build: Zen, LibreWolf, Floorp, Developer Edition and Nightly install `pleed.xpi` from the same folder the same way (all except Zen first need `xpinstall.signatures.required` set to `false` in `about:config`); release Firefox can only load it until a restart: `about:debugging#/runtime/this-firefox`, **Load Temporary Add-on…**, `manifest.json` in `~/Library/Application Support/pleed/extension/firefox`.

After an update Firefox may not grant the new sites to the extension: the popup then shows **Allow pleed on call sites**; press **Allow** and reload the call tabs ([troubleshooting](troubleshooting.md#firefox-zen-the-popup-says-allow-pleed-on-call-sites-or-the-record-button-stays-grey-on-a-call-page)).

When the extension is installed it opens its welcome page:

![The extension's welcome page: install and start pleed, pair this browser, try a call](img/onboarding-light-en.png)

## 4. Pair the browser

Pairing lets this browser talk to pleed on your computer. Click the pleed icon in the toolbar and type the 6-digit code from the setup (or from `pleed pair`). A code works once, for 10 minutes. The welcome page has the same code boxes.

![The popup asking for the pairing code](img/popup-pair.png)

The popup then shows **Ready**. Pair another browser any time with `pleed pair`.

## 5. Make a test call

Open [meet.new](https://meet.new) and join the call. With the start mode **Ask**, a banner at the top centre of the page asks "Record this call?". Press **Record** (or **Record this call** in the popup). The toolbar icon turns red while it records.

![The popup while a call waits for consent](img/popup-consent.png)

Say a few sentences, then leave the call. Processing starts 2 minutes after the call ends and takes a little while; `pleed sessions` shows the state (`recording`, `ended`, `queued`, `processing`, `done`, `failed`) and the transcript appears in `~/pleed/transcripts`. The settings page (`pleed settings`) lists the call with a button that shows the file.

If something is off, `pleed doctor` names the problem and the command that fixes it; [troubleshooting.md](troubleshooting.md) explains each check.

## Update

```sh
uv tool upgrade pleed
```

This fetches the latest version from the same source and keeps every extra you installed, including the ones setup added later (such as `faster`) and a `--with` entry for GigaAM. Re-running the install command instead would replace that set with the extras on the command line.

From a checkout: `git pull`, then `uv tool install --reinstall-package pleed "pleed[mlx,openai] @ ./daemon"` from the repository folder. Name every extra you use: this command replaces the installed set.

Then run `pleed setup` once more and keep your settings: it registers the background service again with the new version and copies the new extension over the folders it installed before. Reload the extension in the browser (the circular arrow on its card in `chrome://extensions`; Firefox family with the `.xpi`: install the new `.xpi` the same way as the first time). Then reload the tabs of open calls. Until the browser reloads it, it keeps running the old build: `pleed doctor` (`extension_build`) and the popup warn about that.

## Uninstall

```sh
pleed uninstall
uv tool uninstall pleed
```

`pleed uninstall` removes the background service, the pairings, the settings, the recorded sessions and the keys pleed stored in the keychain. Transcripts already written to your output folders are never touched. `--keep-data` keeps settings, sessions and keys. Remove the extension in the browser yourself.
