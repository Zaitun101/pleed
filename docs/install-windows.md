# Install on Windows

English · [Русский](install-windows.ru.md)

From nothing to your first transcript; most of the waiting is the model download. Tested on Windows 11 (x64); Windows 10 should work but has not been tested. No administrator rights are needed.

You need:

- Windows with about 2 GB free for the speech model (more for the large ones, see [engines.md](engines.md#local-models)) and some room for recordings (32 kbit/s per audio track, deleted after 30 days by default).
- A browser: Chrome 116 or newer or another Chromium browser (Edge, Brave, Vivaldi, Opera, Yandex Browser). The Firefox family works the same way as on [macOS](install-macos.md#3-load-the-extension-in-your-browser) but has not been tested on Windows yet.
- [uv](https://docs.astral.sh/uv/), the Python tool installer, and [git](https://git-scm.com/). If `uv --version` prints nothing, install both in PowerShell:

  ```powershell
  winget install --id astral-sh.uv -e
  winget install --id Git.Git -e
  ```

  Then open a new PowerShell window so it sees them. uv's own installer works too: `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`.

You do not need Python: uv fetches its own.

## 1. Install pleed

In PowerShell:

```powershell
uv tool install --python 3.12 "pleed[faster,openai] @ git+https://github.com/Zaitun101/pleed#subdirectory=daemon"
```

`faster` is the local engine (faster-whisper), `openai` adds the OpenAI cloud engine (it needs no extra packages; the other cloud engines are always included). `--python 3.12` pins a Python that every speech package supports; without it uv may pick a brand-new Python that some packages have no build for yet.

The built browser extension comes with the package, so Node.js is not needed.

If PowerShell then says `pleed: The term 'pleed' is not recognized`, run `uv tool update-shell` and open a new PowerShell window (it adds uv's tool folder, `%USERPROFILE%\.local\bin`, to your `PATH`).

To install again over an installed pleed (`uv tool install --force`, another branch, other extras), run `pleed uninstall --keep-data` first and `pleed setup` after: Windows does not let uv delete the files the running background service uses, and an install that fails half way leaves no working `pleed` ([troubleshooting](troubleshooting.md#windows-uv-says-access-is-denied-and-pleed-no-longer-starts)). `uv tool upgrade pleed` (see [Update](#update)) needs no such step.

### Install from a checkout

If you want to change pleed or follow a branch, install from your own clone instead. The built extension is in the repository (`daemon/src/pleed/extension_dist/`), so this needs no Node.js either:

```powershell
git clone https://github.com/Zaitun101/pleed
cd pleed
uv tool install --python 3.12 "pleed[faster,openai] @ ./daemon"
```

If you change the extension's code, rebuild that folder before installing (it needs [Node.js](https://nodejs.org/) 22.22.2+, 24.15.0+ or 26+): `cd extension; npm ci; node scripts/bundle.mjs`. See [CONTRIBUTING.md](../CONTRIBUTING.md).

## 2. Run the setup

```powershell
pleed setup
```

It speaks English or Russian (system language, or `--lang en` / `--lang ru`) and asks nothing: everything it picks can be changed later on the settings page. In order:

1. **System check**: one line when all is fine (Windows, GPU, free disk). The details show only when something needs attention, such as little free disk space or port 47811 held by another program.
2. **Transcription**: `faster-whisper` with the model that fits this PC: `large-v3-turbo` (1.6 GB) on an NVIDIA card it can really use (a driver for CUDA 12, about 4 GB of video memory, and the cuBLAS and cuDNN libraries, see [engines.md](engines.md)); otherwise on the CPU, `medium` or `small` depending on the memory. Setup names the model and its download size, then downloads it with a progress bar. A model that is already downloaded is not fetched again. If the disk has no room for the model plus 0.5 GB, setup does not start the download: it says how much space is missing, goes on with the other steps, and the summary marks the transcription as not finished.
3. **Settings**: the defaults. The language of your calls is detected per call (`auto`), your own microphone track gets the name the call shows for you, transcripts go to `%USERPROFILE%\pleed\transcripts` as Markdown and JSON, recording starts with **Ask** on every platform (see [privacy.md](privacy.md#consent-and-start-modes)), and no calendar is connected.
4. **Background service**: adds a task named `pleed` to the Task Scheduler that starts pleed at sign-in, without a window, and starts it again within 5 minutes if it ever stops; then checks that it answers. No administrator rights are needed.
5. **Browser extension.** For Chrome, setup opens the [Chrome Web Store](https://chromewebstore.google.com/detail/pleed/jnpkgbafoigdbcekfmcpllmlhaiapoff). Click **Add to Chrome**. For Firefox and Firefox-based browsers, setup opens pleed on [addons.mozilla.org](https://addons.mozilla.org/firefox/addon/001046fe250c47e2b3ad/). Click **Add to Firefox**. For other browsers, follow the terminal instructions. Setup then displays a six-digit code and waits up to 10 minutes for pairing.
6. **All set**: the result of every check `pleed doctor` makes and how to make a test call. Then setup opens the settings page in your browser: change the engine and model, language, your name, folders, file names and formats, recording per platform, and connect a calendar there.

If a step fails, setup says why and offers to try again or skip it (type the number of your choice); the run always ends with the checks.

**Keep the window open while it shows the pairing code:** it is waiting for the code while you do [3. Load the extension](#3-load-the-extension-in-your-browser) and [4. Pair the browser](#4-pair-the-browser) below. If it stops waiting (10 minutes), finish the setup anyway and get a new code later with `pleed pair`.

Run `pleed setup` again whenever you like: it keeps your settings, keys and recordings, fills in only what is missing, registers the service again and updates the extension files. It asks for a pairing code only when no browser is paired yet; for another browser use `pleed pair`.

### `pleed setup --custom`

The full wizard, for when you would rather choose in the terminal: ten steps that ask about each choice; Enter takes what it recommends. A cloud engine's API key is asked with hidden input and stored in the Windows Credential Manager, and a test request is sent only after you agree.

A plain `pleed setup` needs a terminal; run without one (from a script or another program) it changes nothing and points to `--non-interactive`. For scripts, `pleed setup --non-interactive` asks nothing and uses the flags you give, else the current settings, else the recommendation for the machine (it never sends a test request to a cloud engine). Useful flags: `--engine <name>`, `--model <size or repo>`, `--output-dir <folder>`, `--formats markdown,json`, `--no-service`, `--no-extension`, `--yes` (with `--custom`: download and install without asking), `--calendar-url-stdin` (reads a calendar address from standard input, never as an argument). With the extension step it still waits up to 10 minutes for pairing; add `--no-extension` and run `pleed extension open` and `pleed pair` later if nobody is at the browser. See `pleed setup --help`.

Where pleed keeps its files: settings in `%LOCALAPPDATA%\pleed\config`, sessions, recordings, the extension and the service log (`daemon.log`) in `%LOCALAPPDATA%\pleed\data`, API keys in the Windows Credential Manager.

## 3. Load the extension in your browser

**Chrome.** Open pleed in the [Chrome Web Store](https://chromewebstore.google.com/detail/pleed/jnpkgbafoigdbcekfmcpllmlhaiapoff) and click **Add to Chrome**. If the extension is already installed, continue to pairing. To reopen the listing, run `pleed extension open --browser chrome`.

For another browser, run `pleed extension open --browser <name>` and follow the prompts.

<details>
<summary>Install from a folder in Chrome or another Chromium browser</summary>

For Chrome, run `pleed extension open --browser chrome --unpacked`.

1. Open `chrome://extensions` (paste it into the address bar; Edge: `edge://extensions`, Brave: `brave://extensions`).
2. Turn on **Developer mode** (the switch at the top right; Edge: on the left).
3. Press **Load unpacked** and choose `%LOCALAPPDATA%\pleed\data\extension\chromium`. AppData is hidden in the folder dialog: click its address bar (Ctrl+L), paste the path and press Enter.
4. Pin pleed: the puzzle icon in the toolbar, then the pin next to pleed.

</details>

**Firefox**

For Firefox or a Firefox-based browser, run `pleed extension open --browser firefox` (use `zen` for Zen). It opens pleed on [addons.mozilla.org](https://addons.mozilla.org/firefox/addon/001046fe250c47e2b3ad/): click **Add to Firefox**, confirm, and enter the code. If pleed is already installed, continue to pairing.

When the extension is installed it opens its welcome page:

![The extension's welcome page: install and start pleed, pair this browser, try a call](img/onboarding-light-en.png)

## 4. Pair the browser

Pairing lets this browser talk to pleed on your computer. Click the pleed icon in the toolbar and type the 6-digit code from the setup (or from `pleed pair`). A code works once, for 10 minutes. The welcome page has the same code boxes.

![The popup asking for the pairing code](img/popup-pair.png)

The popup then shows **Ready**. Pair another browser any time with `pleed pair`.

## 5. Make a test call

Open [meet.new](https://meet.new) and join the call. With the start mode **Ask**, a banner at the top centre of the page asks "Record this call?". Press **Record** (or **Record this call** in the popup). The toolbar icon turns red while it records.

![The popup while a call waits for consent](img/popup-consent.png)

Say a few sentences, then leave the call. Processing starts 2 minutes after the call ends and takes a while (on the CPU of a small laptop, about as long as the call); `pleed sessions` shows the state (`recording`, `ended`, `queued`, `processing`, `done`, `failed`) and the transcript appears in `%USERPROFILE%\pleed\transcripts`. The settings page (`pleed settings`) lists the call with a button that shows the file.

If something is off, `pleed doctor` names the problem and the command that fixes it; [troubleshooting.md](troubleshooting.md) explains each check.

## Update

```powershell
uv tool upgrade pleed
pleed setup
```

`uv tool upgrade` fetches the latest version from the same source and keeps every extra you installed, including the ones setup added later and a `--with` entry for GigaAM. Re-running the install command instead would replace that set with the extras on the command line.

From a checkout: `git pull`, then `uv tool install --python 3.12 --reinstall-package pleed "pleed[faster,openai] @ ./daemon"` from the repository folder. Name every extra you use: this command replaces the installed set.

`pleed setup` (it keeps your settings) registers the background service again with the new version, starts it, and copies the new extension over the folders it installed before. Chrome updates the store extension automatically. For a folder or file installation, reload the extension in the browser (the circular arrow on its card in `chrome://extensions`), then reload the tabs of open calls. Until the browser reloads it, it keeps running the old build: `pleed doctor` (`extension_build`) and the popup warn about that.

## Uninstall

```powershell
pleed uninstall
uv tool uninstall pleed
```

`pleed uninstall` removes the background service, the pairings, the settings, the recorded sessions, and from the Credential Manager the engine keys, the calendar addresses and the AI refine keys it can name; a refine key for an address your settings no longer name stays ([privacy](privacy.md#what-is-stored-where)). Transcripts already written to your output folders are never touched. `--keep-data` keeps settings, sessions and keys. Remove the extension in the browser yourself.
