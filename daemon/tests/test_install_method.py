"""How pleed was installed, and the command that adds an engine's extra to that install."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from pleed import install_method
from pleed.install_method import plan

TOOLS = Path("/home/u/.local/share/uv/tools")
MLX = ["mlx-whisper>=0.4"]
# An editable checkout as uv's receipt names it: an absolute path of this OS.
SRC = r"C:\src\ct\daemon" if os.name == "nt" else "/src/ct/daemon"
SRC_URI = Path(SRC).as_uri()
SRC2 = r"C:\src\pleed\daemon" if os.name == "nt" else "/src/pleed/daemon"


def uv_plan(receipt, extra="mlx", packages=MLX):
    return plan(
        extra,
        packages,
        prefix=TOOLS / "pleed",
        executable=str(TOOLS / "pleed/bin/python"),
        uv_tool_dir=TOOLS,
        pipx_venvs=[],
        receipt=receipt,
        has_pip=False,
        uv="/usr/bin/uv",
    )


def test_uv_tool_from_git_keeps_extras_and_source():
    receipt = {
        "tool": {
            "requirements": [
                {
                    "name": "pleed",
                    "extras": ["openai"],
                    "git": "https://github.com/example/pleed?subdirectory=daemon&rev=v0.2",
                }
            ]
        }
    }
    p = uv_plan(receipt)
    assert p.method == "uv-tool"
    assert p.display() == (
        "uv tool install --force "
        "'pleed[openai,mlx] @ git+https://github.com/example/pleed@v0.2#subdirectory=daemon'"
    )


def test_uv_tool_editable_checkout_with_python_and_with():
    receipt = {
        "tool": {
            "requirements": [
                {"name": "pleed", "extras": ["mlx"], "editable": SRC2},
                {"name": "rich"},
            ],
            "python": "3.12",
        }
    }
    p = uv_plan(receipt, extra="faster", packages=["faster-whisper>=1.0"])
    assert p.command == [
        "/usr/bin/uv",
        "tool",
        "install",
        "--force",
        "--python",
        "3.12",
        "--editable",
        f"pleed[mlx,faster] @ {Path(SRC2).as_uri()}",
        "--with",
        "rich",
    ]
    assert p.display().startswith("uv tool install --force --python 3.12 --editable ")


def test_uv_tool_from_an_index_with_a_specifier_and_no_receipt():
    p = uv_plan({"tool": {"requirements": [{"name": "pleed", "specifier": ">=0.1"}]}})
    assert p.display() == "uv tool install --force 'pleed[mlx]>=0.1'"
    assert uv_plan(None).display() == "uv tool install --force 'pleed[mlx]'"


def test_pipx_injects_the_extra_packages():
    p = plan(
        "mlx",
        MLX,
        prefix=Path("/home/u/.local/share/pipx/venvs/pleed"),
        executable="/home/u/.local/share/pipx/venvs/pleed/bin/python",
        uv_tool_dir=TOOLS,
        pipx_venvs=[Path("/home/u/.local/share/pipx/venvs")],
        receipt=None,
        has_pip=True,
        uv=None,
    )
    assert p.method == "pipx"
    assert p.display() == "pipx inject pleed 'mlx-whisper>=0.4'"


def test_plain_venv_uses_its_own_pip_or_uv_pip():
    common = {
        "prefix": Path("/proj/.venv"),
        "executable": "/proj/.venv/bin/python",
        "uv_tool_dir": TOOLS,
        "pipx_venvs": [],
        "receipt": None,
    }
    with_pip = plan("mlx", MLX, has_pip=True, uv=None, **common)
    assert with_pip.method == "pip"
    assert with_pip.display() == "/proj/.venv/bin/python -m pip install 'mlx-whisper>=0.4'"
    no_pip = plan("mlx", MLX, has_pip=False, uv="/usr/bin/uv", **common)
    assert no_pip.method == "uv-pip"
    assert no_pip.command == [
        "/usr/bin/uv",
        "pip",
        "install",
        "--python",
        "/proj/.venv/bin/python",
        "mlx-whisper>=0.4",
    ]


def test_extra_packages_from_the_package_metadata():
    requires = [
        "rich>=13.7",
        "faster-whisper>=1.0 ; extra == 'faster'",
        "mlx-whisper>=0.4 ; platform_machine == 'arm64' and sys_platform == 'darwin' and extra == 'mlx'",
    ]
    assert install_method.extra_packages("mlx", requires) == ["mlx-whisper>=0.4"]
    assert install_method.extra_packages("faster", requires) == ["faster-whisper>=1.0"]
    assert install_method.extra_packages("nope", requires) == []


def test_install_hint_names_the_command_for_this_install(monkeypatch):
    uv_plan = install_method.InstallPlan("uv-tool", ["/opt/uv", "tool", "install", "--force", "pleed[mlx]"])
    monkeypatch.setattr(install_method, "current_plan", lambda extra: uv_plan)
    assert install_method.install_hint("mlx") == "uv tool install --force 'pleed[mlx]'"


def test_install_hint_falls_back_to_the_generic_command(monkeypatch):
    def broken(extra):
        raise OSError("no uv here")

    monkeypatch.setattr(install_method, "current_plan", broken)
    assert install_method.install_hint("mlx") == "pip install 'pleed[mlx]'"
    empty = install_method.InstallPlan("pip", ["/venv/bin/python", "-m", "pip", "install"])
    monkeypatch.setattr(install_method, "current_plan", lambda extra: empty)
    monkeypatch.setattr(install_method, "extra_packages", lambda extra, requires=None: [])
    assert install_method.install_hint("faster") == "pip install 'pleed[faster]'"


# ---- repairing an install (no extra to add) --------------------------------------------------------


EDITABLE = {"tool": {"requirements": [{"name": "pleed", "extras": ["mlx", "openai"], "editable": SRC}]}}


def test_repair_reinstalls_an_editable_uv_tool_with_the_extras_it_has():
    p = uv_plan(EDITABLE, extra=None, packages=["icalendar>=7,<8"])
    assert p.method == "uv-tool"
    assert p.display() == f"uv tool install --force --editable 'pleed[mlx,openai] @ {SRC_URI}'"


def test_repair_of_a_uv_tool_without_extras_names_the_bare_package():
    assert uv_plan(None, extra=None, packages=[]).display() == "uv tool install --force pleed"


def test_repair_of_pipx_and_pip_installs_the_missing_packages():
    pipx = plan(
        None,
        ["icalendar>=7,<8"],
        prefix=Path("/home/u/.local/share/pipx/venvs/pleed"),
        executable="/home/u/.local/share/pipx/venvs/pleed/bin/python",
        uv_tool_dir=TOOLS,
        pipx_venvs=[Path("/home/u/.local/share/pipx/venvs")],
        receipt=None,
        has_pip=True,
        uv=None,
    )
    assert pipx.display() == "pipx inject pleed 'icalendar>=7,<8'"
    pip = plan(
        None,
        ["icalendar>=7,<8"],
        prefix=Path("/proj/.venv"),
        executable="/proj/.venv/bin/python",
        uv_tool_dir=TOOLS,
        pipx_venvs=[],
        receipt=None,
        has_pip=True,
        uv=None,
    )
    assert pip.display() == "/proj/.venv/bin/python -m pip install 'icalendar>=7,<8'"


def test_install_method_imports_without_platformdirs():
    import subprocess
    import sys

    script = (
        "import sys; sys.modules['platformdirs'] = None\n"
        "from pleed import install_method\n"
        "print(install_method.plan(None, [], prefix=__import__('pathlib').Path('/x'), executable='py',"
        " uv_tool_dir=None, pipx_venvs=[], receipt=None, has_pip=True, uv=None).method)\n"
    )
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "pip"


# ---- an engine whose package is not an extra of pleed (GigaAM, pinned to a commit)

GIGAAM = install_method.ENGINE_REQUIREMENTS["gigaam"][0]
GIGAAM_SHOWN = "'gigaam[torch] @ git+https://github.com/salute-developers/GigaAM@e9bbf2e773eedd217c6f0d3b89b9728c41332b7d'"
PLEED_GIT = {
    "name": "pleed",
    "extras": ["openai"],
    "git": "https://github.com/example/pleed?subdirectory=daemon&rev=v0.2",
}


def uv_requirement_plan(receipt):
    return plan(
        None,
        [GIGAAM],
        with_requirements=[GIGAAM],
        prefix=TOOLS / "pleed",
        executable=str(TOOLS / "pleed/bin/python"),
        uv_tool_dir=TOOLS,
        pipx_venvs=[],
        receipt=receipt,
        has_pip=False,
        uv="/usr/bin/uv",
    )


def test_the_gigaam_requirement_is_pinned_to_a_full_commit_with_pytorch():
    assert GIGAAM.startswith("gigaam[torch] @ git+https://github.com/salute-developers/GigaAM@")
    assert len(GIGAAM.rsplit("@", 1)[1]) == 40  # a full sha: pip does not resolve short ones reliably


def test_uv_tool_adds_the_requirement_with_with_and_keeps_the_rest():
    p = uv_requirement_plan({"tool": {"requirements": [PLEED_GIT, {"name": "rich"}]}})
    assert p.method == "uv-tool"
    assert p.display() == (
        "uv tool install --force "
        "'pleed[openai] @ git+https://github.com/example/pleed@v0.2#subdirectory=daemon' "
        f"--with rich --with {GIGAAM_SHOWN}"
    )


def test_uv_tool_without_a_receipt():
    assert uv_requirement_plan(None).display() == f"uv tool install --force pleed --with {GIGAAM_SHOWN}"


def test_a_git_requirement_already_in_the_receipt_survives_the_next_install():
    """Adding an extra later must not turn GigaAM back into the stale PyPI release."""
    receipt = {
        "tool": {
            "requirements": [
                PLEED_GIT,
                {
                    "name": "gigaam",
                    "extras": ["torch"],
                    "git": "https://github.com/salute-developers/GigaAM?rev=e9bbf2e773eedd217c6f0d3b89b9728c41332b7d",
                },
            ]
        }
    }
    p = uv_plan(receipt, extra="faster", packages=["faster-whisper>=1.0"])
    assert p.display().endswith(f"--with {GIGAAM_SHOWN}")
    assert p.display().count("--with") == 1


def test_installing_gigaam_again_replaces_its_old_receipt_entry():
    receipt = {"tool": {"requirements": [PLEED_GIT, {"name": "gigaam", "specifier": "==0.1.0"}]}}
    p = uv_requirement_plan(receipt)
    assert p.command.count("--with") == 1 and p.display().endswith(f"--with {GIGAAM_SHOWN}")


def test_pipx_and_pip_install_the_requirement_directly():
    common = {"receipt": None, "uv_tool_dir": TOOLS}
    pipx = plan(
        None,
        [GIGAAM],
        prefix=Path("/home/u/.local/share/pipx/venvs/pleed"),
        executable="/p/python",
        pipx_venvs=[Path("/home/u/.local/share/pipx/venvs")],
        has_pip=True,
        uv=None,
        **common,
    )
    assert pipx.display() == f"pipx inject pleed {GIGAAM_SHOWN}"
    pip = plan(
        None,
        [GIGAAM],
        prefix=Path("/proj/.venv"),
        executable="/proj/.venv/bin/python",
        pipx_venvs=[],
        has_pip=True,
        uv=None,
        **common,
    )
    assert pip.display() == f"/proj/.venv/bin/python -m pip install {GIGAAM_SHOWN}"


def test_requirement_hint_falls_back_to_plain_pip(monkeypatch):
    def broken(requirement):
        raise OSError("odd environment")

    monkeypatch.setattr(install_method, "current_requirement_plan", broken)
    assert install_method.requirement_hint("gigaam") == f"pip install {GIGAAM_SHOWN}"


def test_repairing_a_uv_tool_keeps_a_git_installed_gigaam():
    receipt = {
        "tool": {
            "requirements": [
                {"name": "pleed", "editable": SRC},
                {
                    "name": "gigaam",
                    "extras": ["torch"],
                    "git": "https://github.com/salute-developers/GigaAM?rev=e9bbf2e773eedd217c6f0d3b89b9728c41332b7d",
                },
            ]
        }
    }
    p = uv_plan(receipt, extra=None, packages=[])
    assert p.display() == (f"uv tool install --force --editable 'pleed @ {SRC_URI}' --with {GIGAAM_SHOWN}")


# ---- under launchd: PATH=/usr/bin:/bin, no uv on PATH ---------------------------------------


def test_a_receipt_in_the_prefix_proves_a_uv_tool_wherever_the_tools_folder_is():
    receipt = {"tool": {"requirements": [{"name": "pleed", "extras": ["mlx"]}]}}
    found = plan(
        "faster",
        ["faster-whisper>=1.0"],
        prefix=Path("/somewhere/else/pleed"),
        executable="/somewhere/else/pleed/bin/python",
        uv_tool_dir=Path("/wrong/guess/uv/tools"),
        pipx_venvs=[],
        receipt=receipt,
        has_pip=False,
        uv=None,
    )
    assert found.method == "uv-tool"
    assert found.display() == "uv tool install --force 'pleed[mlx,faster]'"


def test_no_pip_and_no_uv_gives_no_command_rather_than_one_that_fails():
    found = plan(
        "mlx", MLX, prefix=Path("/x"), executable="/x/bin/python", uv_tool_dir=None, pipx_venvs=[],
        receipt=None, has_pip=False, uv=None,
    )  # fmt: skip
    assert found.method == "none" and found.command == []
    assert found.display() == ""


@pytest.mark.skipif(os.name == "nt", reason="launchd and the XDG folder: macOS and Linux")
def test_current_plan_under_launchds_path(monkeypatch, tmp_path):
    """The daemon under launchd: no uv on PATH, uv's tools folder is the XDG one on macOS too."""
    home = tmp_path / "home"
    tool = home / ".local" / "share" / "uv" / "tools" / "pleed"
    tool.mkdir(parents=True)
    (tool / "uv-receipt.toml").write_text(
        '[tool]\nrequirements = [{ name = "pleed", extras = ["mlx"] }]\n', encoding="utf-8"
    )
    uv = home / ".local" / "bin" / "uv"
    uv.parent.mkdir(parents=True)
    uv.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    uv.chmod(0o755)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # Windows: what ~ means there
    monkeypatch.delenv("UV_TOOL_DIR", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setattr(install_method.sys, "prefix", str(tool))
    install_method._uv_tool_dir.cache_clear()
    try:
        found = install_method.current_plan("faster", ["faster-whisper>=1.0"])
        assert install_method._uv_tool_dir(None) == home / ".local" / "share" / "uv" / "tools"
    finally:
        install_method._uv_tool_dir.cache_clear()
    assert found.method == "uv-tool"
    assert found.command[0] == str(uv)  # found beyond PATH; shown as plain `uv`
    assert found.display() == "uv tool install --force 'pleed[mlx,faster]'"


def test_uv_tool_dir_without_uv_on_windows_is_in_roaming_appdata(monkeypatch, tmp_path):
    r"""uv keeps its tools in %APPDATA%\uv\tools on Windows (``uv tool dir``), not under platformdirs'
    local folder."""
    # Only install_method sees Windows: patching the real os.name would make pathlib build WindowsPath,
    # which cannot be created on macOS or Linux.
    monkeypatch.setattr(install_method, "os", SimpleNamespace(name="nt", environ=os.environ))
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.delenv("UV_TOOL_DIR", raising=False)
    install_method._uv_tool_dir.cache_clear()
    try:
        assert install_method._uv_tool_dir(None) == tmp_path / "Roaming" / "uv" / "tools"
    finally:
        install_method._uv_tool_dir.cache_clear()


@pytest.mark.parametrize(
    "exe",
    [r"C:\Users\Иван Петров\.local\bin\pipx.EXE", r"C:\tools\uv.exe", "/opt/homebrew/bin/pipx"],
)
def test_display_names_the_tool_without_its_folder_or_exe(exe):
    """Shown as a person types it, on any OS: `pipx`, not `pipx.EXE` or a Windows path."""
    shown = install_method.InstallPlan(method="pipx", command=[exe, "inject", "pleed", "x"]).display()
    assert shown.split()[0] in ("pipx", "uv")
