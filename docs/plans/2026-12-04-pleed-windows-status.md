# pleed on Windows: status

Working file for the Windows port (branch `smithjan/pleed-windows`). Delete before the public release, together with the handoff.

Machine: Windows 11 Pro 23H2 (10.0.22631), GeForce MX250 (driver 451.67, CUDA 11.0: too old for CTranslate2's CUDA 12, so CPU int8), Chrome. No Firefox-family browser (owner: test Chrome only).

## Environment notes

- The agent runs inside the Claude desktop app, which is an MSIX package: every write a child process makes to `%APPDATA%` / `%LOCALAPPDATA%` is redirected to `%LOCALAPPDATA%\Packages\Claude_*\LocalCache\`. Processes outside the package (a scheduled task, Explorer, the browser) do not see those files. This broke `uv python install` (junction to a redirected folder). Dev work uses `UV_PYTHON_INSTALL_DIR`/`UV_CACHE_DIR` outside AppData; real-location tests (service, CLI talking to the service) run through a scheduled task so they are outside the package. Not a pleed bug; real users do not run pleed from a packaged app.
- Installed with winget: uv 0.13.12, Node.js 26 LTS.

## Progress

| Step | State |
|---|---|
| Daemon test suite on Windows | green (was ~95 failed + 79 errors); extension 959/960 and e2e harness green |
| Pairing-file lock (`server/auth.py`) | done: msvcrt byte-range lock |
| Windows ServiceManager | done: Task Scheduler logon task; live: installed by setup, running, daemon answers |
| wizard_system (`pwd`, `getuid`) | done: display name via GetUserNameExW |
| browsers / extension_install / reveal | done: default browser from registry, file-dialog hint per OS |
| Engines: faster-whisper, CUDA | done: CUDA only with driver CUDA>=12, VRAM>=4 GB, cuBLAS+cuDNN; CPU int8 fallback |
| keyring on Credential Manager | open |
| Processes | done: Job Objects, no console windows, stop event instead of SIGTERM |
| CI `windows-latest` job | added |
| Docs: install-windows (en/ru), README, troubleshooting | open |
| Live: install, setup, doctor | install OK (after Python cap); `pleed setup --non-interactive` OK: model, service, extension copy; doctor all green except pairing |
| Live: service survives sign-out / reboot | owner (agent may not reboot) |
| Live: Chrome pairing | done: loaded unpacked, paired with `pleed pair`, doctor fully green |
| Live: consent, calls via e2e bots | open |
| Firefox family | skipped (not installed; owner's call) |

## Decisions

## Open questions / for the owner
- Service = per-user Task Scheduler logon task from XML: works without admin (tested). `RestartOnFailure` does not restart a process that exits with an error (tested), so the trigger repeats every 5 min with `IgnoreNew`.
- Graceful stop on Windows: named event `Local\pleed-stop-<hash of config dir>`; the manager sets it, waits 30 s, then `schtasks /End`.
- Children in Job Objects: a venv `python.exe` is a launcher; killing it alone left the real interpreter running.
- Data in `%LOCALAPPDATA%\pleed\{config,data}` (platformdirs alone gives `pleed\pleed`).
- `requires-python <3.15`: without a Python uv picked 3.15, onnxruntime has no wheels for it. Docs will use `--python 3.12`.
- `.gitattributes` `* text=auto eol=lf`: autocrlf broke the bundle byte-for-byte check.
- Bugs fixed: os.replace access denied while a reader has the file open; pipeline JSON in the ANSI code page; `uv tool dir` decoding; Windows model path taken for a size name; CLI crash on ✓ when output is piped.
