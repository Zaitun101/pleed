# Troubleshooting

English · [Русский](troubleshooting.ru.md)

Start with:

```sh
pleed doctor
```

It runs the checks below, in this order, and prints one line per check: `ok`, `warn` or `FAIL`, the check's id, what it found, and for every problem the command that fixes it. `pleed doctor --json` gives the same as JSON (`id`, `ok`, `message`, `fix`, `warn`) for scripts; the ids never change. The settings page runs the same checks under **About → Health check**. `pleed status` is the short view: is the daemon running, how many calls are in which state, how many browsers are paired.

Below: each check by id, then problems that are not a check.

## Checks

### dependencies

**What it means.** A package pleed needs is missing, or installed in a version it does not accept. Every command then stops with `pleed cannot start: <package> is not installed`, and doctor fails this check first.

**Cause.** Usually an install that is older than the code it runs: an `--editable` install from a checkout keeps the packages of the day it was installed, while `git pull` brings code that needs newer ones. Also an interrupted install.

**Fix.** Reinstall pleed the way you installed it, with the same extras. Doctor prints the exact command for your install, for example `uv tool install --force 'pleed[mlx,openai] @ git+https://github.com/Zaitun101/pleed#subdirectory=daemon'`. A later check whose code cannot load a package fails with the same reinstall command (`cannot load the package <name>`).

### daemon_reachable

**What it means.** Nothing answers on `127.0.0.1:47811` (or your `[server] port`): the background program that receives recordings and writes transcripts is not running.

**Cause.** The service is not installed or not running (see the next check), or you run pleed without the service and did not start it.

**Fix.** `pleed setup` installs and starts the background service. Without the service, run `pleed serve` in a terminal and leave it open. While it is down, the extension keeps recordings in the browser (up to 500 MB) and sends them when it is back.

### service_installed

**What it means.** The background service (macOS: the launchd agent `io.github.pleed`; Windows: the Task Scheduler task `pleed`; both start pleed at login) is missing, installed but not running, or the service manager could not be asked.

**Cause.** Setup was run with `--no-service` or skipped that step; the service crashed at start (a broken settings file, a missing package); or it was removed.

**Fix.** `pleed setup` (re)installs it. When it is installed but not running, look at the log it names: `daemon.log` in the data folder (macOS: `~/Library/Application Support/pleed/daemon.log`, Windows: `%LOCALAPPDATA%\pleed\data\daemon.log`). On Windows the task starts pleed again within 5 minutes if it stopped; `Start-ScheduledTask pleed` starts it at once.

### port_owner

**What it means.** The port pleed uses (47811) is held by another program, so pleed cannot listen on it. When the port is free, or held by pleed itself, the check passes.

**Cause.** Another program chose the same port, or an old pleed from another install is still running.

**Fix.** Stop that program (doctor names it when it can: command and process id). Or set another port in `config.toml`:

```toml
[server]
port = 47812
```

then run `pleed setup` to restart the service. The extension is built for 47811, so with another port it cannot connect unless you build it for that port; freeing 47811 is the better fix.

### config_valid

**What it means.** `config.toml` cannot be read: a TOML syntax error, or a value pleed does not accept (the message names the key; it never repeats the value, which could be a secret).

**Cause.** A hand edit. Also a calendar with a `url` line (refused on purpose: the address belongs in the keychain).

**Fix.** Correct the key named in the message, in the file doctor names. [settings.md](settings.md) lists every key with its allowed values. To start over, delete the file: the next start writes the defaults (calendars, keys and recordings are kept, but their entries in the file are gone; re-add calendars with `pleed calendar add`). While the file is invalid, `engine_available` and `model_cached` say `cannot check: the settings file is invalid`.

### engine_available

**What it means.** No engine of your chain can run here. The message lists each engine and why: not installed, no API key, not for this platform (`mlx-whisper` needs Apple silicon). When a platform has its own chain, the check repeats for it as `engine_available:<platform>`.

**Cause.** The extra of the chosen engine was not installed, a cloud engine has no key stored, or the chain names an engine that does not exist (a typo).

**Fix.** `pleed engines list` shows each engine's state and the command that installs it; `pleed engines key <name>` stores a key; `pleed setup` picks a working engine. See [engines.md](engines.md).

### model_cached

**What it means.** The first usable engine of the chain is a local one whose model is not downloaded yet (`model_cached:<platform>` for a platform's own chain). Cloud engines need no model and pass.

**Cause.** Setup was interrupted during the download, the model was changed in the settings, or the Hugging Face cache was cleared.

**Fix.** `pleed setup` downloads it with a progress bar, or `pleed engines test <name>`. Without the download, the first call would download it while it is processed.

### disk_space

**What it means.** Less than 2 GB is free on the disk where recordings are stored. This is a warning: nothing fails yet.

**Cause.** A full disk; long calls are about 15 MB per participant per hour of audio.

**Fix.** Free up space. Audio of finished calls is deleted after `recording.retention_days` (30 by default); a smaller number or `keep_audio = false` keeps less ([settings.md](settings.md#recording)).

### paired_browsers

**What it means.** No browser extension is paired with pleed, so no browser can send it recordings.

**Cause.** Setup was run with `--no-extension` or the pairing step was skipped, or `pleed uninstall` removed the pairings.

**Fix.** Run `pleed pair` and type the 6-digit code into the extension's toolbar popup (valid 10 minutes, once). The extension itself: `pleed extension open` ([macOS](install-macos.md#3-load-the-extension-in-your-browser), [Windows](install-windows.md#3-load-the-extension-in-your-browser)).

### extension_build

**What it means.** A paired browser last ran a different build of the extension than the one this pleed carries. This is a warning: the browser may still be running the old code, which can record nothing on the new platforms or record nothing at all.

**Cause.** pleed was upgraded (and `pleed setup` copied the new build into place), but the browser keeps running the extension it loaded before until the extension is reloaded. A browser that has never reported a build (an extension older than build ids) is not listed.

**Fix.** In that browser, open the Extensions page (`chrome://extensions`, or `about:debugging#/runtime/this-firefox` in Firefox and Zen), click **Reload** on pleed, then reload the tab of the call. The popup shows the same warning while the builds differ.

### last_session

**What it means.** The most recent call failed to become a transcript. The message has its id and the error.

**Cause.** Depends on the error: no engine could transcribe it (see `engine_available`), an output could not be written (a folder that does not exist and cannot be made, a broken Markdown template), or no speech was found in any track (the call was silent, or the browser recorded silence).

**Fix.** Fix the cause, then `pleed retry <id>`. A retry of a call whose transcript was written but whose outputs failed redoes only the outputs. `pleed sessions --json` (field `error`) and the settings page show the error of every call. When the sessions cannot be read at all, the message says so and names the folder to check.

### calendars

**What it means.** A connected calendar did not sync: its secret address is missing from the keychain, it never synced, or its last sync failed (the message has the reason). Calls are still named from the last good copy of that calendar, if there is one.

**Cause and fix.**

- *The calendar server refused the address, returned a web page, or something that is not a calendar*: the secret link was reset or the calendar is no longer shared. Copy the secret address again from the calendar's settings ([calendar.md](calendar.md#where-to-find-the-secret-address)), store it with `pleed calendar add --id <id>`, then check with `pleed calendar test <id>`.
- *Timeout or network error*: check the connection, then `pleed calendar test <id>`; if it keeps failing, copy the address again as above.
- *No secret link in the keychain*: the keychain entry was deleted; `pleed calendar add --id <id>`.
- *Never synced*: `pleed calendar test <id>`.

## Other problems

### The settings page says it has no access, or that access expired

The page opens with an access key that lasts one hour and works in every tab of that browser. Get a fresh one: click the pleed icon in the toolbar and press **Settings**, or run `pleed settings`. A bookmark of the page works too once it has a fresh key.

### The popup says "Not paired"

The browser has no valid pairing (never paired, or pleed was reinstalled). Run `pleed pair` and enter the code in the popup. Recording in the browser goes on meanwhile.

### The popup says "Daemon not reachable" or "Daemon offline"

pleed is not running on this computer: see [daemon_reachable](#daemon_reachable). Calls recorded meanwhile are kept in the browser until it is back.

### The popup says the daemon or the extension needs an update

The two speak different protocol versions; the message says which side is older. Update pleed ([macOS](install-macos.md#update), [Windows](install-windows.md#update)) and reload the extension.

### `pleed extension open` says the extension files are missing

Every install carries the built extension, so this means something removed it.

- *"This installed pleed is missing its extension files"*: the install is broken. Run the reinstall command the message prints (for a uv install, the same `uv tool install --force …` you installed with).
- *"This pleed checkout has no built extension"*: you run pleed from a clone and its `daemon/src/pleed/extension_dist/` folder was deleted. Restore it with `git checkout -- daemon/src/pleed/extension_dist`, or rebuild it with the command the message prints (needs Node.js).

### Chrome: a call is marked as ended while it goes on

**Symptom.** In a Chrome call, `events.jsonl` has a `session_end` with reason `page_closed` before the call is over, typically right after the host admits guests into a Meet call. The transcript is not affected.

**Cause.** Meet changes its page without reloading it, and an older extension build took that for the page being closed. Current builds end a call for a closed tab only when the tab is closed or its page is really replaced.

**Fix.** Update the extension (`pleed setup`, then reload it in `chrome://extensions`) and reload the open call tabs. If a Chrome transcript is still missing the end of a call, send the details of that call (`pleed sessions`) with the bug report.

### The transcript comes 15 minutes after a call in Zen

Zen (and other Firefox-family browsers that keep the call's connection after you leave) gives no sign that the call page is gone, so pleed learns that the call ended from Meet's post-call screen ("Rejoin", "Return to home screen"). It reads those buttons in English and Russian only. With Meet in another language the call ends only when you close the tab, or after 15 minutes without data. Close the Meet tab after the call, or switch Meet to English or Russian. Chromium-family browsers are not affected.

### Firefox, Zen: the popup says "Allow pleed on call sites" (or the record button stays grey on a call page)

Firefox treats an extension's site access as optional, and it does not grant the sites that an update adds. An extension installed before a platform was added keeps access only to the sites it had: it never runs on the new ones, so the **Record this call** button stays grey. When that happens the popup shows a card **Allow pleed on call sites** naming the platforms (and the pleed app on this computer) that are not allowed, and the toolbar icon shows a `!`. Press **Allow** and confirm the browser's prompt, then reload the open call tabs: a page that was open before the grant has no extension code in it. Chromium browsers grant everything at install, so this normally does not appear there (it can, if you restricted the extension's site access in the browser's extension settings).

If the card does not go away after you pressed Allow, or you would rather do it by hand: open `about:addons`, pleed, **Permissions**, and switch on access to the sites.

A dev install can keep the old manifest: when the extension is installed through a proxy file (a file named after the extension's id in the profile's `extensions` folder that points at a build folder), Firefox caches its manifest in the profile's `extensions.json` and re-reads it only on a rescan, so the new sites never appear in the extension's permissions at all. A temporary add-on loaded from `about:debugging` is not affected: it re-reads its manifest on **Reload**. For a dev install, quit the browser, copy `extensions.json` to `extensions.json.bak` in the profile folder (`about:support` → **Profile Folder**), then delete the pleed entry from `extensions.json` so the next start rescans it. If the browser misbehaves afterwards, quit it and put the copy back. The safer first choice is to remove the extension in `about:addons` and install the new `.xpi` again; removing deletes the extension's storage, so pair the browser again afterwards (`pleed pair`).

### The call is not recorded

- The popup tells you why: switched off for the platform, the meeting is on your exclude list, waiting for your consent (start mode `ask`: answer the banner, or press **Record this call**), or not recording (start mode `manual`).
- The page was open before the extension was installed or reloaded: reload the call page.
- After answering "No" on the banner, that page does not ask again; reload the page to be asked again.

### The call page says "Cannot record"

You are in a call, but pleed does not hear it, so nothing is being recorded. The toolbar icon shows `!` and the popup gives the same reason. Today only Zoom is checked for this, 12 seconds after you join its audio. Reload the tab and join again; that helps when the extension was updated or installed during the call. If the warning comes back, Zoom has probably changed how it plays the sound: record this call another way, update pleed, and if it is up to date, open an issue with your browser and the date.

### The toolbar icon shows `…` instead of REC

Recording was started, but the pleed program has not received any audio of this call yet. It turns into `REC` with the first saved seconds. If it stays, check that you joined the call's audio.

### A notification says the recording stopped

**What it means.** The call was being recorded and no audio has reached pleed for 45 seconds. An open call sends audio data every 2 seconds even when nobody speaks, so this is not about silence.

**Fix.** If the call is still on, reload its page and join again: the recording goes on in the same transcript (within 15 minutes), and the transcript says which part is missing. If the call is over, ignore it. The usual cause was the browser updating the extension in the middle of a call; now the update waits until no call is being recorded.

macOS shows it under the name «Script Editor»; if you never see it, allow notifications for Script Editor in System Settings → Notifications. A Focus mode hides the banner. On Linux `notify-send` is needed. On Windows the message is only written to the daemon's log.

### The transcript does not appear

A call is processed after 2 quiet minutes, or 15 minutes after the browser stopped sending (a crash): `pleed sessions` shows the state. `queued` and `processing` mean it is on its way; long calls on slow machines take a while. `failed`: see [last_session](#last_session). `done`: the file is in your output folder (`pleed settings` → **Sessions** → show the file).

### Some lines say "Speaker 1" instead of a name

The platform never said who that participant was (for example someone who joined by phone, or a short glitch at the start). pleed writes `Speaker N` rather than guessing. The transcript's `attribution_coverage` shows how much of the speech has a name; [aliases](settings.md#aliases) can rename people the call does name.

### Some lines say "Anna + Boris" or "Unattributed"

**One stream per speaker (Google Meet, Zoom in its other modes).** Meet sometimes stops telling who is speaking for seconds or minutes while the voice goes on. pleed keeps that speech as `Unattributed` instead of dropping it or guessing; the line under the title says how much there is. Scraps shorter than a second are not transcribed, only counted.

**One mixed stream.**
On platforms that mix everyone into one audio stream (Telemost always, Zoom in some modes) pleed tells people apart only by the platform's own "who is speaking" signal, never by voice. When the signal names several people at once, the line carries all their names (`Anna + Boris`); on Zoom, whose signal names one person at a time, quick back-and-forth between two people is shown the same way. When the signal names nobody, the line is `Unattributed` (`Не определён` in Russian transcripts). Telemost has no speaking slot for everyone when more than 12 people are in the call, or in a narrow window while someone shares the screen: those people are `Unattributed`. Both labels count as unnamed in `attribution_coverage`, and neither is listed in `participants` (the people inside an `A + B` line are). The mixed recording stays in the session folder for the usual retention, so a later version can look at these stretches again.

### Discord: the popup says the tab was disconnected

The popup says «Discord disconnected this tab from the call (code …)». Discord closed the voice connection of this tab itself, and pleed ended the recording (the part before is saved and transcribed). The likely cause (not yet confirmed by a live check of the close code): the same account joined the same call somewhere else, in the Discord desktop app, on the phone or in another browser tab, and Discord moved the call there. Leave the call in the other place and join again in this tab. The code in the message is Discord's own close code of the voice connection; send it with a bug report if the disconnect had another cause.

### Discord voice does not connect in Firefox

Discord's voice chat now uses end-to-end encrypted audio, and its web client needs Firefox 142 or newer for it (Zen, LibreWolf and Floorp: a build based on Firefox 142 or newer). In an older Firefox Discord's voice does not work, so there is nothing to record. Update the browser, or use a Chromium-family browser. pleed itself installs from Firefox 128 on; this limit is Discord's.

### Zoom: my own lines are missing

pleed records your microphone only while Zoom's audio button in the meeting footer says the microphone is on: it reads the button's label (English «Mute» / «Unmute»; Russian «Выключить» or «Отключить» звук/микрофон / «Включить звук» or «Включить микрофон», short forms too), because Zoom keeps the microphone open while you are muted. The Russian wording is supported in the code but not yet confirmed in a live Russian Zoom. Buttons that act on everyone (a host's «Mute All», «Отключить звук всем») are never read as your own state. When the label cannot be read (another Zoom language, a different wording or layout), pleed records nothing of your side rather than a muted microphone's silence. The other participants are recorded as usual. Switch Zoom to English or Russian and join again; unmute for a moment to see whether recording starts (within a second). If it does not, send the exact label of the button with a bug report.

### Zoom: the popup says this meeting cannot be recorded

The popup says «This Zoom meeting blocks recording tools in the browser». The meeting's host has switched on Zoom's protection against automated clients, and Zoom shows a notice instead of letting the browser client run (pleed recognises it by its wording on the page: «automated bots aren't allowed», «detected you may be a bot», «must use Zoom RTMS»). pleed does not try to get around it. Ask the host to allow it, or record that meeting another way. The wall has so far been seen only for scripted browsers; whether a normal browser ever meets it is still to be checked.

### Zoom: lines are approximate in one call and exact in another

Zoom decides, per meeting and per person, how the audio reaches the browser, and the choice changes from call to call. When it uses WebRTC, every participant has a track of their own and is named from Zoom's participant list: exact. Otherwise Zoom delivers one mixed recording and pleed cuts it by Zoom's active-speaker signal, which names one person at a time, flips during overlaps and lags the speech: approximate, with overlaps and quick exchanges marked `A + B` and speech without a signal `Unattributed`. You cannot choose the mode. To see which one a call used: `jq 'select(.type=="raw" and .kind=="zoom.mode")' events.jsonl`, run in the call's session folder ([architecture.md](architecture.md#data-on-disk)), shows `webrtc1` or `webrtc2` (exact) or `wasm` (approximate). Zoom can also switch mid-call (for example to `wasm` when its WebRTC connection fails): then two values appear, and the call is exact up to the switch and approximate after it, in one session.

### GigaAM is skipped

GigaAM transcribes Russian only and needs the spoken language set to Russian (`general.language = "ru"`). With `auto` it is skipped and the next engine of the chain is used. It also needs `ffmpeg` on `PATH`. See [engines.md](engines.md#gigaam).

### The transcript says «Without AI: …»

[Improve with AI](ai-refine.md) is on, but the model could not be used for this call, so the transcript has the recognised text. The words after the colon say why: not logged in (run `claude` or `codex` once in a terminal and sign in), program or address not found, key rejected, usage limit reached, no connection, time limit. What to do for each: [ai-refine.md](ai-refine.md#when-it-cannot-run). Then press **Improve** next to the call in **Recent calls**: only the AI pass runs again, not the recognition. `pleed refine status` shows what is set and what stops it.

### Windows: uv says "Access is denied" and pleed no longer starts

`uv tool install --force` (or a reinstall of the whole tool) ran while the background service was running: Windows refuses to delete the service's Python, uv stops half way, and `pleed` then says `uv trampoline failed` or is not found. The old daemon may still be running from memory and holds port 47811. End it, then install again and run the setup:

```powershell
Get-NetTCPConnection -LocalPort 47811 -State Listen | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force }
```

Then run the install command from [install-windows.md](install-windows.md#1-install-pleed) and `pleed setup`. Settings, keys and recordings are kept. Next time, run `pleed uninstall --keep-data` before installing over an installed pleed; `uv tool upgrade pleed` does not need it.

### Where are the logs?

The background service writes `daemon.log` in the data folder (macOS: `~/Library/Application Support/pleed/daemon.log`, Windows: `%LOCALAPPDATA%\pleed\data\daemon.log`). `pleed serve` logs to the terminal. Logs never contain API keys, calendar addresses or webhook tokens.
