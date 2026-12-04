# Install on Linux

English · [Русский](install-linux.ru.md)

**Not yet.** Linux is not supported yet, and there is no date for it. Support would mean a systemd user service that starts pleed at login, engine defaults for Linux, and an end-to-end test on a fresh Ubuntu install, from this page to a first transcript. Until then, use [macOS](install-macos.md).

What already works, for the curious (no support yet):

- The daemon's automated tests run on Linux in CI.
- `pleed serve` runs the daemon in a terminal; there is no background service yet, so `pleed setup` reports the service as not available and `pleed doctor` says the same.
- The local engine is `faster-whisper` (install extra `faster`; on CPU, or CUDA where it is set up). `mlx-whisper` is macOS-only.
- Settings live in `~/.config/pleed/config.toml`, recordings in `~/.local/share/pleed/` (the XDG folders, see [privacy.md](privacy.md#what-is-stored-where)).
- API keys and calendar links need a Secret Service keyring (GNOME Keyring, KWallet).

The extension and the browsers are the same as on macOS. Nothing on Linux has been tested with a live call yet.
