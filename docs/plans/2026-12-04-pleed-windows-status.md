# pleed on Windows: status

Working file for the Windows port (branch `smithjan/pleed-windows`). Delete before the public release, together with the handoff.

Machine: Windows 11 Pro 23H2 (10.0.22631), GeForce MX250 (driver 451.67, CUDA 11.0: too old for CTranslate2's CUDA 12, so CPU int8), Chrome. No Firefox-family browser (owner: test Chrome only).

## Environment notes

- The agent runs inside the Claude desktop app, which is an MSIX package: every write a child process makes to `%APPDATA%` / `%LOCALAPPDATA%` is redirected to `%LOCALAPPDATA%\Packages\Claude_*\LocalCache\`. Processes outside the package (a scheduled task, Explorer, the browser) do not see those files. This broke `uv python install` (junction to a redirected folder). Dev work uses `UV_PYTHON_INSTALL_DIR`/`UV_CACHE_DIR` outside AppData; real-location tests (service, CLI talking to the service) run through a scheduled task so they are outside the package. Not a pleed bug; real users do not run pleed from a packaged app.
- Installed with winget: uv 0.13.12, Node.js 26 LTS.

## Progress

| Step | State |
|---|---|
| Daemon test suite on Windows | baseline: ~95 failed + 79 errors of ~1900; fixing |
| Pairing-file lock (`server/auth.py`) | open |
| Windows ServiceManager | open |
| wizard_system (`pwd`, `getuid`) | open |
| browsers / extension_install / reveal on Windows | open |
| Engines: faster-whisper defaults, CUDA detection | open |
| keyring on Credential Manager | open |
| Processes: quoting, no console windows, graceful stop | open |
| CI `windows-latest` job | open |
| Docs: install-windows (en/ru), README, troubleshooting | open |
| Live: install from docs, setup, doctor green | open |
| Live: service survives sign-out / reboot | owner (agent may not reboot) |
| Live: Chrome pairing, consent, calls via e2e bots | open |
| Firefox family | skipped (not installed; owner's call) |

## Decisions

## Open questions / for the owner
