# Security policy

pleed handles call audio, transcripts and API keys on your computer, and its extension runs inside call pages. Please report anything that could expose them.

## Reporting a vulnerability

Report it privately through GitHub: **[Report a vulnerability](https://github.com/Zaitun101/pleed/security/advisories/new)** (the Security tab of this repository). Please do not open a public issue, discussion or pull request for it.

Include what an attacker can do, the steps to reproduce, and the version (the line for pleed in `uv tool list`). You will get an answer within a week. Once a fix is released, the advisory is published with credit to you unless you prefer otherwise.

## What is in scope

- Ways for a web page, another browser extension or another local user or program to read recordings, transcripts, settings or keys, to pair with the daemon, or to start or stop a recording.
- The local daemon's HTTP API on `127.0.0.1:47811`: authentication, origin checks, path handling.
- Secrets reaching places they must not: the settings file, logs, error messages, API responses.
- The extension's code running in call pages: anything a page can use to reach the extension's privileges.

Bugs in the call platforms themselves, and problems that need an attacker who already controls your user account, are out of scope.

## Supported versions

Only the latest version on `main` is supported; fixes are not backported.
