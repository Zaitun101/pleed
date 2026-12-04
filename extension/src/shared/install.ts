/**
 * The commands the extension shows for installing and running the daemon, in one place. The install
 * command is the README's (tests/onboarding.test.ts checks the README contains it, and that the
 * extras exist in daemon/pyproject.toml): `uv tool install` from the repository, then `pleed setup`.
 */

/** Where `uv tool install` takes pleed from. */
export const INSTALL_SOURCE = "git+https://github.com/Zaitun101/pleed#subdirectory=daemon";
export const SETUP_COMMAND = "pleed setup";
export const SERVE_COMMAND = "pleed serve";
export const PAIR_COMMAND = "pleed pair";
/** uv, which the install command needs. */
export const UV_URL = "https://docs.astral.sh/uv/";

/** The systems pleed runs on. */
export type InstallOs = "mac" | "win";
export const INSTALL_OSES: readonly InstallOs[] = ["mac", "win"];

/** `chrome.runtime.getPlatformInfo().os` as a system pleed runs on, or null for any other. */
export function installOs(os: string): InstallOs | null {
  return os === "win" || os === "mac" ? os : null;
}

/** The extras: the local engine (mlx-whisper on Apple silicon, faster-whisper elsewhere) and the
 *  cloud engine, as in the README. Windows pins Python 3.12, as docs/install-windows.md does. */
export function installCommand(os: InstallOs, arch: string): string {
  const local = os === "mac" && arch.startsWith("arm") ? "mlx" : "faster";
  const python = os === "win" ? "--python 3.12 " : "";
  return `uv tool install ${python}"pleed[${local},openai] @ ${INSTALL_SOURCE}"`;
}
