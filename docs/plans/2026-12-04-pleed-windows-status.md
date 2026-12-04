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
| Review (PR #1): restart after setup | done: a time trigger (StartBoundary = registration time, PT5M) next to the logon trigger. Live: after setup `Get-ScheduledTaskInfo pleed` shows NextRunTime; killed the daemon and its launcher at 16:35, back on the port at 16:39:39 (the scheduled run). A registration trigger was tried first: it started the task once but showed no NextRunTime |
| Review: forced stop | done: the daemon writes `daemon.pid` (pid + creation time) once it listens; after the 30 s the manager ends the task and terminates that process (creation time compared). Live: the pid in the file is the real interpreter (child of the venv launcher). Stop event taken by another process before the daemon started: the daemon logged "another pleed daemon is already running" and ignored the stop; `pleed uninstall --keep-data` took 34 s and left no `pythonw.exe`, no listener on 47811, no `daemon.pid` |
| Review: tests on fakes for every OS | done: `_fs.replace` retries and deadline, `_lock_windows` through a fake `msvcrt`, `track`/`kill_tree` with a fake `_win`, stop event with a fake kernel32 (ALREADY_EXISTS), pid file and forced stop with fake processes, `serve` with the stop event, `--home`, `--log-file`, and a daemon that cannot bind writing no pid |
| wizard_system (`pwd`, `getuid`) | done: display name via GetUserNameExW |
| browsers / extension_install / reveal | done: default browser from registry, file-dialog hint per OS |
| Engines: faster-whisper, CUDA | done: CUDA only with driver CUDA>=12, VRAM>=4 GB, cuBLAS+cuDNN; CPU int8 fallback |
| keyring on Credential Manager | done: WinVaultKeyring set/get/delete works |
| Processes | done: Job Objects, no console windows, stop event instead of SIGTERM |
| CI `windows-latest` job | added; PR #1 green on 39fae14 (daemon, daemon-windows, extension, e2e-harness, package; daemon-macos runs by hand only). The one failure before: the `pleed setup --help` test, wrapped inside the help panel at CI widths |
| Docs: install-windows (en/ru), README, troubleshooting, architecture, testing | done (express setup from main merged in) |
| Live: install, setup, doctor | install OK (after Python cap); `pleed setup --non-interactive` OK: model, service, extension copy; doctor all green except pairing |
| Live: service survives sign-out / reboot | owner (agent may not reboot) |
| Live: Chrome pairing | done: loaded unpacked, paired with `pleed pair`, doctor fully green |
| Live: consent banner | done: Ask mode banner shown on Meet, "Yes" started recording (old banner; the new top-centre banner from main is installed but Chrome has not reloaded it yet) |
| Live: Meet with e2e guests | done 2026-12-04: guests right speaker 20/20 = 100 %, coverage 1.0, owner misattributed 0, not incomplete. Guest recall 20/24 (4 phrases missed by `small` on CPU, the model setup picks for this 8 GB laptop). Owner phrases not read (host mic off), so the full gate was not run. Guest names were typed by hand as 1/2; graded after mapping ids to names by content |
| Live: upgrade while the service runs | done: `uv tool upgrade pleed` + `pleed setup --non-interactive` with the daemon running: no file locks, doctor green. But `uv tool install --force` while it runs fails half way (`Access is denied` on the venv's `Scripts`) and leaves no working `pleed`: documented (uninstall --keep-data first, recovery in troubleshooting) |
| Live: Telemost, Zoom, Discord | open (not run on Windows) |
| Live: kill daemon mid-call, close browser mid-call | open |
| Firefox family | skipped (not installed; owner's call) |

## Decisions
- Service = per-user Task Scheduler logon task from XML: works without admin (tested). `RestartOnFailure` does not restart a process that exits with an error (tested), so the trigger repeats every 5 min with `IgnoreNew`.
- Graceful stop on Windows: named event `Local\pleed-stop-<hash of config dir>`; the manager sets it, waits 30 s, then `schtasks /End` and terminates the pid in `daemon.pid` (only `/End` left the real interpreter running).
- `daemon.pid` is written when the server listens, not at the very start: holding the port is what makes a daemon the one of its home, so a daemon whose stop event is taken is still found, and a second daemon that cannot bind never overwrites the first one's pid.
- Children in Job Objects: a venv `python.exe` is a launcher; killing it alone left the real interpreter running.
- Data in `%LOCALAPPDATA%\pleed\{config,data}` (platformdirs alone gives `pleed\pleed`).
- `requires-python <3.15`: without a Python uv picked 3.15, onnxruntime has no wheels for it. Docs will use `--python 3.12`.
- `.gitattributes` `* text=auto eol=lf`: autocrlf broke the bundle byte-for-byte check.
- Bugs fixed: os.replace access denied while a reader has the file open; pipeline JSON in the ANSI code page; `uv tool dir` decoding; Windows model path taken for a size name; CLI crash on ✓ when output is piped.
- e2e harness on Windows: Meet now shows "Continue as guest" before the name box (guests.py clicks it); guests log in UTF-8; Playwright's Chromium cannot start from a packaged app's redirected AppData (`spawn UNKNOWN`), so `PLAYWRIGHT_BROWSERS_PATH` points to a plain folder.

## For the owner
- Sign out and in, and reboot: `pleed doctor` should be green without doing anything (task `pleed` in Task Scheduler).
- Reload the pleed extension in Chrome (the merged build has the new consent banner).
- Not run on Windows yet: Telemost, Zoom, Discord calls; killing the daemon or closing the browser mid-call.
