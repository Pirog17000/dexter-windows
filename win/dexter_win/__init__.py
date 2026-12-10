"""Windows side of Dexter-1.

Upstream (Steelman-Labs/dexter) ships its client and MCP for macOS only and its
server for Linux and macOS. This package supplies the Windows pieces and leaves
the upstream sources untouched:

  dexter_win.serve    the model server entry point (CUDA), Windows-safe
  dexter_win.desktop  screen capture, mouse, keyboard and window list via WinAPI
  dexter_win.client   the backend that plugs those into upstream's session code
  dexter_win.mcp      the MCP entry point for Claude Code
"""

import ctypes
import os
import sys
import types
from pathlib import Path

PER_MONITOR_AWARE_V2 = -4
PORT_VARIABLE = "DEXTER_PORT"
HOST = "127.0.0.1"
# Not upstream's 8765, so a Dexter server of another kind on the same PC is never mistaken for this one.
PORT = int(os.environ.get(PORT_VARIABLE) or 8766)
LOCAL_URL = f"ws://{HOST}:{PORT}/ws"


def home() -> Path:
    """The install folder: DEXTER_HOME when the launcher set it, else the folder that holds win/."""
    named = os.environ.get("DEXTER_HOME")
    return Path(named) if named else Path(__file__).resolve().parents[2]


def use_install_folder() -> None:
    """Sets what dexter.exe sets, so `python -m dexter_win.serve` and `.mcp` also work without it.

    The weights are read from <home>\\hf and nothing is fetched: install.ps1 put them there.
    """
    os.environ.setdefault("DEXTER_HOME", str(home()))
    os.environ["HF_HOME"] = str(home() / "hf")
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")


def set_dpi_aware() -> None:
    """One screen point is one physical pixel, on every monitor. Must run before any window or GDI call."""
    user32 = ctypes.windll.user32
    user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(PER_MONITOR_AWARE_V2))


class MacOnly:
    """Stands in for a macOS name that upstream reads at import time and Windows never calls."""

    def __init__(self, name: str) -> None:
        self.name = name

    def __call__(self, *args, **kwargs):
        raise RuntimeError(f"{self.name} exists on macOS only")

    def __repr__(self) -> str:
        return f"<macOS only: {self.name}>"


class MacOnlyModule(types.ModuleType):
    def __getattr__(self, name: str) -> MacOnly:
        if name.startswith("__"):
            raise AttributeError(name)
        return MacOnly(f"{self.__name__}.{name}")


def install_mac_stubs() -> None:
    """Lets upstream's dexter_client and vla_client.mac import on Windows.

    They import Quartz, ApplicationServices and fcntl at module level. The Windows
    backend replaces every class that would call into them.
    """
    for name in ("Quartz", "ApplicationServices", "fcntl"):
        sys.modules.setdefault(name, MacOnlyModule(name))
