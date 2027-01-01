# Chrome Web Store listing

What the store's developer dashboard asks for, ready to paste. The package is `pleed-chrome-<version>.zip` from the release (or `node extension/scripts/release-packages.mjs`); the images come from `node scripts/store-images.mjs` (into `release/store/`). How a release is made: [release.md](release.md).

## Store listing

**Name:** pleed (from the manifest)

**Summary** (the manifest description, at most 132 characters): Records each participant of a call separately and hands the audio to the pleed program on this computer. Nothing leaves it.

**Description:**

> pleed turns your browser calls into transcripts where every line is under the right speaker, and does it on your computer.
>
> It records each participant of a Google Meet, Yandex Telemost, Discord (web) or Zoom (web client) call on a separate track and names them the way the call itself does, instead of guessing speakers from one mixed recording by voice. The audio goes to the pleed program running on the same computer, which transcribes it with a local speech engine and writes Markdown, JSON, subtitles or plain text.
>
> • Asks on every call, or records only the platforms you choose. The toolbar icon shows a red REC badge while it records, and says so when it cannot hear a call.
> • Nothing leaves your computer unless you set up a cloud speech engine or a webhook yourself.
> • Open source: https://github.com/Zaitun101/pleed
>
> The extension needs the free pleed program (macOS or Windows). Install it with one command and pair this browser with a 6-digit code: https://github.com/Zaitun101/pleed#install

**Category:** Productivity (Tools, if the form asks for a subcategory).

**Language:** English.

**Images:** icon `extension/src/icons/icon-128.png`; screenshots `release/store/screenshot-1.png` to `screenshot-4.png` (1280x800); small promo tile `release/store/promo-small.png` (440x280).

**Homepage:** https://github.com/Zaitun101/pleed · **Support:** https://github.com/Zaitun101/pleed/issues

## Privacy practices

**Single purpose:** Record the audio of browser calls (Google Meet, Yandex Telemost, Discord, Zoom web client), one track per participant with the names the call shows, and hand it to the pleed program on the same computer, which writes per-speaker transcripts.

**Permission justifications:**

| Permission | Why |
|---|---|
| `storage` | Keeps the pairing with the local pleed program, the settings (which platforms to record without asking, whether to turn the camera or microphone off when joining a call) and the state of the current recording. |
| `unlimitedStorage` | Buffers recorded audio on this computer while the local pleed program is briefly unreachable (restarting, the computer waking up), so a call is not lost; the buffer is capped at 500 MB and emptied as soon as the program takes it. |
| `alarms` | A one-minute timer that checks whether the local pleed program is reachable and retries handing it buffered audio, also after the browser has put the extension to sleep. |
| Host `http://127.0.0.1:47811/*` | The pleed program on this computer listens there; the extension sends it the audio and asks it for its status. Nothing is sent to any other server. |
| Hosts `meet.google.com`, `telemost.yandex.ru`, `telemost.360.yandex.ru`, `discord.com` (`ptb`, `canary`), `*.zoom.us` | The content scripts on these call sites read the call's audio streams and the names the platform shows for the speakers, and show the "Record this call?" banner. They run only on these call sites. |

**Remote code:** No. All code is in the package.

**Data usage:** Declare **Personally identifiable information** (the participants' display names), **Personal communications** (the audio of calls) and **Website content**. It is handed only to the pleed program on the same computer, never to the developer or anyone else. Tick the three certifications: not sold to third parties, not used or transferred for purposes unrelated to the single purpose, not used to determine creditworthiness or for lending.

**Privacy policy URL:** https://github.com/Zaitun101/pleed/blob/main/docs/privacy.md

## The store's extension id

The store gave the extension its own id, `jnpkgbafoigdbcekfmcpllmlhaiapoff` (the Item ID on the Package tab). The daemon pairs only with extension ids it knows: it is `CHROME_STORE_EXTENSION_ID` in `daemon/src/pleed/__init__.py`, next to the unpacked build's pinned id.
