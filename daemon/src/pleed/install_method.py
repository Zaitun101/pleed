"""How this pleed was installed, and the exact command that adds an engine's extra to that install.

- uv tool (``uv tool install pleed…``): reinstall with the extras it already has plus the new one,
  from the same source (git, a checkout, an index), read from uv's ``uv-receipt.toml``.
- pipx: ``pipx inject pleed <the extra's packages>``.
- any other environment: that environment's own pip (or ``uv pip`` when it has no pip), installing the
  extra's packages directly; ``pip install 'pleed[mlx]'`` would look for pleed on PyPI, which
  is not where every install came from.
"""

from __future__ import annotations

import functools
import importlib.metadata
import os
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs, urlsplit, urlunsplit

from pleed._proc import no_window

__all__ = [
    "ENGINE_EXTRAS",
    "ENGINE_REQUIREMENTS",
    "InstallPlan",
    "current_plan",
    "extra_packages",
    "install_hint",
    "plan",
    "requirement_hint",
]

PACKAGE = "pleed"
# engine -> (extra of the pleed package, module it imports)
ENGINE_EXTRAS = {"mlx-whisper": ("mlx", "mlx_whisper"), "faster-whisper": ("faster", "faster_whisper")}
# engine -> (requirement, module it imports); not an extra of pleed: the package has no usable
# release on PyPI, so it is installed from a pinned commit by a command the user runs (setup does not
# offer to run it).
# GigaAM's PyPI release (0.1.0, 2024) is stale: torch<=2.5.1 and no v3/v4 models. ``[torch]`` is its
# extra that pulls PyTorch (it imports torch at load time).
ENGINE_REQUIREMENTS = {
    "gigaam": (
        "gigaam[torch] @ git+https://github.com/salute-developers/GigaAM"
        "@e9bbf2e773eedd217c6f0d3b89b9728c41332b7d",
        "gigaam",
    ),
}
_EXTRA_MARKER = re.compile(r"""extra\s*==\s*["']([^"']+)["']""")

# "none": no pip and no uv in this environment, so no exact command can be given.
Method = Literal["uv-tool", "pipx", "pip", "uv-pip", "none"]
# Where uv puts itself when it is not on PATH (the daemon under launchd sees only the system folders).
_UV_PLACES = (
    ("~/.local/bin/uv.exe", "~/.cargo/bin/uv.exe")
    if os.name == "nt"
    else ("~/.local/bin/uv", "/opt/homebrew/bin/uv", "/usr/local/bin/uv", "~/.cargo/bin/uv")
)


@dataclass(frozen=True)
class InstallPlan:
    method: Method
    command: list[str]

    def display(self) -> str:
        """The command as a person would type it (``uv``/``pipx`` by name, not their full path)."""
        if not self.command:
            return ""
        shown = list(self.command)
        if self.method in ("uv-tool", "uv-pip", "pipx"):
            name = re.split(r"[\\/]", shown[0])[-1]  # a Windows path, wherever the plan is shown
            shown[0] = name[:-4] if name.lower().endswith(".exe") else name
        return shlex.join(shown)


def extra_packages(extra: str, requires: Sequence[str] | None = None) -> list[str]:
    """The requirements an extra adds, markers dropped (``mlx-whisper>=0.4``)."""
    if requires is None:
        try:
            requires = importlib.metadata.requires(PACKAGE) or []
        except importlib.metadata.PackageNotFoundError:
            requires = []
    found = []
    for requirement in requires:
        spec, _, marker = requirement.partition(";")
        if extra in _EXTRA_MARKER.findall(marker):
            found.append(spec.strip().replace(" ", ""))
    return found


def _inside(path: Path, folder: Path) -> bool:
    try:
        path.resolve().relative_to(folder.resolve())
    except (ValueError, OSError):
        return False
    return True


def _git_requirement(url: str) -> str:
    """uv's receipt form ``https://host/repo?subdirectory=d&rev=r`` -> ``git+https://host/repo@r#subdirectory=d``."""
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    ref = next((query[k][0] for k in ("rev", "tag", "branch") if k in query), None)
    base = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    text = f"git+{base}" + (f"@{ref}" if ref else "")
    if "subdirectory" in query:
        text += f"#subdirectory={query['subdirectory'][0]}"
    return text


def _requirement_name(requirement: str) -> str:
    match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", requirement)
    return match.group(1).lower().replace("_", "-") if match else requirement


def _receipt_requirement(entry: dict[str, Any]) -> str:
    """A requirement of uv's receipt as ``--with`` takes it, source included (a git install must stay a
    git install when something else is added later)."""
    extras = entry.get("extras") or []
    name = str(entry["name"]) + (f"[{','.join(extras)}]" if extras else "")
    if entry.get("git"):
        return f"{name} @ {_git_requirement(entry['git'])}"
    if entry.get("url"):
        return f"{name} @ {entry['url']}"
    if entry.get("directory") or entry.get("path"):
        return f"{name} @ {Path(entry.get('directory') or entry['path']).as_uri()}"
    return name + str(entry.get("specifier") or "")


def _uv_tool_command(
    uv: str, extra: str | None, receipt: dict[str, Any] | None, added: Sequence[str] = ()
) -> list[str]:
    """``uv tool install --force`` that keeps what the receipt has and adds ``extra`` (an extra of
    pleed) or ``added`` (requirements of other packages, installed with ``--with``)."""
    tool = (receipt or {}).get("tool") or {}
    requirements = [r for r in tool.get("requirements") or [] if isinstance(r, dict)]
    own = next((r for r in requirements if r.get("name") == PACKAGE), {})
    extras = list(dict.fromkeys([*(own.get("extras") or []), *([extra] if extra else [])]))
    name = f"{PACKAGE}[{','.join(extras)}]" if extras else PACKAGE
    command = [uv, "tool", "install", "--force"]
    if tool.get("python"):
        command += ["--python", str(tool["python"])]
    if own.get("git"):
        requirement = f"{name} @ {_git_requirement(own['git'])}"
    elif own.get("editable"):
        command.append("--editable")
        requirement = f"{name} @ {Path(own['editable']).as_uri()}"
    elif own.get("directory") or own.get("path"):
        requirement = f"{name} @ {Path(own.get('directory') or own['path']).as_uri()}"
    elif own.get("url"):
        requirement = f"{name} @ {own['url']}"
    else:
        requirement = name + str(own.get("specifier") or "")
    command.append(requirement)
    replaced = {_requirement_name(r) for r in added}
    for other in requirements:
        if other.get("name") != PACKAGE and _requirement_name(str(other["name"])) not in replaced:
            command += ["--with", _receipt_requirement(other)]
    for requirement in added:
        command += ["--with", requirement]
    return command


def plan(
    extra: str | None,
    packages: Sequence[str],
    *,
    prefix: Path,
    executable: str,
    uv_tool_dir: Path | None,
    pipx_venvs: Sequence[Path],
    receipt: dict[str, Any] | None,
    has_pip: bool,
    uv: str | None,
    with_requirements: Sequence[str] = (),
) -> InstallPlan:
    """The command for an install whose environment is ``prefix`` (``sys.prefix``): it adds ``extra`` and
    its ``packages``, or, with no extra, repairs the install (a uv tool is reinstalled from its source with
    the extras it has; pipx and pip get ``packages``, the missing requirements).

    ``with_requirements``: packages outside pleed that a uv tool gets as ``--with`` (an engine from
    ``ENGINE_REQUIREMENTS``); pipx and pip install them through ``packages`` like any other."""
    # uv's receipt in the environment proves a uv tool, wherever its tools folder is.
    if receipt is not None or (uv_tool_dir is not None and _inside(prefix, uv_tool_dir)):
        return InstallPlan("uv-tool", _uv_tool_command(uv or "uv", extra, receipt, with_requirements))
    if any(_inside(prefix, venvs) for venvs in pipx_venvs):
        return InstallPlan("pipx", [shutil.which("pipx") or "pipx", "inject", PACKAGE, *packages])
    if not has_pip and uv:
        return InstallPlan("uv-pip", [uv, "pip", "install", "--python", executable, *packages])
    if not has_pip:
        return InstallPlan("none", [])  # `python -m pip` would fail: better no command than a wrong one
    return InstallPlan("pip", [executable, "-m", "pip", "install", *packages])


# ---- the real environment ----------------------------------------------------------------------


@functools.cache  # one ``uv tool dir`` per process: the reasons of missing engines ask often
def _uv_tool_dir(uv: str | None) -> Path | None:
    if os.environ.get("UV_TOOL_DIR"):
        return Path(os.environ["UV_TOOL_DIR"])
    if uv:
        try:
            result = subprocess.run(
                [uv, "tool", "dir"],
                capture_output=True,
                text=True,
                encoding="utf-8",  # uv writes UTF-8 to a pipe: a Cyrillic user folder in the path
                errors="replace",
                timeout=10,
                check=False,
                **no_window(),
            )
        except (OSError, subprocess.TimeoutExpired):
            result = None
        if result is not None and result.returncode == 0 and result.stdout.strip():
            return Path(result.stdout.strip())
    if os.name != "nt":  # uv's own rule on macOS and Linux (not platformdirs' Application Support)
        return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "uv" / "tools"
    appdata = os.environ.get("APPDATA")  # uv's rule on Windows: the roaming folder
    return Path(appdata) / "uv" / "tools" if appdata else None


def _find_uv() -> str | None:
    """uv on PATH, else in the places its installers put it (launchd's PATH has only system folders)."""
    found = shutil.which("uv")
    if found:
        return found
    for place in _UV_PLACES:
        candidate = Path(place).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _user_data_dir(app: str) -> Path | None:
    """platformdirs' data folder of ``app``. Without platformdirs (a broken install, which is what the
    repair command is for) the XDG folder uv and pipx use on Linux and macOS; None on Windows."""
    try:
        import platformdirs
    except ImportError:
        if os.name == "nt":
            return None
        return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / app
    return Path(platformdirs.user_data_dir(app))


def _pipx_venvs() -> list[Path]:
    homes = [Path(os.environ["PIPX_HOME"])] if os.environ.get("PIPX_HOME") else []
    homes += [Path.home() / ".local" / "pipx", Path.home() / ".local" / "share" / "pipx"]
    pipx_data = _user_data_dir("pipx")
    homes += [pipx_data] if pipx_data else []
    return [home / "venvs" for home in dict.fromkeys(homes)]


def _receipt(prefix: Path) -> dict[str, Any] | None:
    try:
        with (prefix / "uv-receipt.toml").open("rb") as handle:
            return tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return None


def current_plan(extra: str | None, packages: Sequence[str] | None = None) -> InstallPlan:
    """The command for the environment this process runs in (``packages`` defaults to the extra's)."""
    from importlib.util import find_spec

    uv = _find_uv()
    prefix = Path(sys.prefix)
    if packages is None:
        packages = extra_packages(extra) if extra else []
    return plan(
        extra,
        packages,
        prefix=prefix,
        executable=sys.executable,
        uv_tool_dir=_uv_tool_dir(uv),
        pipx_venvs=_pipx_venvs(),
        receipt=_receipt(prefix),
        has_pip=find_spec("pip") is not None,
        uv=uv,
    )


def current_requirement_plan(requirement: str) -> InstallPlan:
    """The command that adds ``requirement`` (a package outside the pleed extras) to the
    environment this process runs in."""
    from importlib.util import find_spec

    uv = _find_uv()
    prefix = Path(sys.prefix)
    return plan(
        None,
        [requirement],
        with_requirements=[requirement],
        prefix=prefix,
        executable=sys.executable,
        uv_tool_dir=_uv_tool_dir(uv),
        pipx_venvs=_pipx_venvs(),
        receipt=_receipt(prefix),
        has_pip=find_spec("pip") is not None,
        uv=uv,
    )


def requirement_hint(engine: str) -> str:
    """The command a person runs to add ``ENGINE_REQUIREMENTS[engine]`` to this install; plain
    ``pip install`` when the install cannot be told."""
    requirement = ENGINE_REQUIREMENTS[engine][0]
    generic = shlex.join(["pip", "install", requirement])
    try:
        return current_requirement_plan(requirement).display() or generic
    except Exception:  # an odd environment must never break a status message
        return generic


def install_hint(extra: str) -> str:
    """The command a person runs to add ``extra`` to this install, for messages (``engines list``,
    doctor). The generic ``pip install 'pleed[extra]'`` when the install cannot be told."""
    generic = f"pip install '{PACKAGE}[{extra}]'"
    try:
        found = current_plan(extra)
    except Exception:  # an odd environment must never break a status message
        return generic
    if found.method == "none" or (found.method != "uv-tool" and not extra_packages(extra)):
        return generic  # no installer here, or the metadata names no packages: nothing exact to say
    return found.display()
