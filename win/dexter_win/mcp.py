"""The Dexter-1 MCP for Claude Code on Windows: upstream's MCP server and tools over the Windows backend."""

import logging
import os
import sys

import anyio

import dexter_win
from dexter_win import idle

LAUNCHER_VARIABLE = "DEXTER_LAUNCHER"

# Upstream's guidance to Claude is written for a Mac. These swap the parts that are wrong on Windows.
SENTENCES = (
    ("on this Mac's real screen", "on this Windows PC's real screen"),
    ('["cmd", "a"]', '["ctrl", "a"]'),
    (
        "Check the app name in the menu bar of the last frame before them.",
        "Check which window is active in the last frame before them.",
    ),
)
PARAGRAPHS = (
    (
        "macOS can end the screen capture",
        "Windows hides UAC prompts and the lock screen from capture, and blocks mouse and keyboard input into windows of "
        "apps that run as administrator. An action then fails and says so. Ask the user to handle that window.\n"
        "Screen points are physical pixels. A view must lie inside display 0, the primary display. The model sees a "
        "view at one of a few sizes up to 1512x982, so the server crops a larger view around its centre: name a "
        "window or an area of about that size around the target.",
    ),
    (
        "The first call opens setup forms",
        "The model runs on this PC. The act that opens a session starts the Dexter-1 server when it is not running "
        "yet, and loading the model onto the GPU can take up to a minute. The setup tool is not used here.",
    ),
)
MODEL_PARAGRAPH = PARAGRAPHS[-1][1]


def idle_note(idle_s: float) -> str:
    return (
        f" A session with no tool call for {idle.shown(idle_s)} is closed and the model leaves the GPU. The next "
        "act opens a new session, takes no actions, and loads the model again."
    )


def for_windows(text: str, idle_s: float = 0.0) -> str:
    for old, new in SENTENCES:
        text = text.replace(old, new)
    paragraphs = text.split("\n\n")
    for index, paragraph in enumerate(paragraphs):
        for start, new in PARAGRAPHS:
            if paragraph.startswith(start):
                note = idle_note(idle_s) if idle_s and new is MODEL_PARAGRAPH else ""
                paragraphs[index] = new + note + ("\n" if paragraph.endswith("\n") else "")
    return "\n\n".join(paragraphs)


def reworded(value):
    if isinstance(value, str):
        return for_windows(value)
    if isinstance(value, dict):
        return {key: reworded(item) for key, item in value.items()}
    if isinstance(value, list):
        return [reworded(item) for item in value]
    return value


def server_command() -> list[str]:
    launcher = os.environ.get(LAUNCHER_VARIABLE)
    if launcher:
        return [launcher]
    return [sys.executable, "-I", "-m", "dexter_win.serve"]


def main() -> None:
    dexter_win.use_install_folder()
    dexter_win.set_dpi_aware()
    dexter_win.install_mac_stubs()

    from dexter_client.config import Settings  # noqa: PLC0415
    from dexter_client.session import KeyStatus  # noqa: PLC0415
    from dexter_client.setup import ServerAddress  # noqa: PLC0415
    from dexter_mcp import server as upstream  # noqa: PLC0415
    from dexter_mcp.__main__ import configure_process_log  # noqa: PLC0415
    from dexter_mcp.config import LOGGER_NAMES  # noqa: PLC0415
    from dexter_win.client import WinBackend, WinLocalServer, WinPermissions, WinScreenLock  # noqa: PLC0415

    home = dexter_win.home()
    logs, state = home / "logs", home / "state"
    log = logging.getLogger(__name__)
    log_path = configure_process_log(logs, (*LOGGER_NAMES, "dexter_win"))
    log.info("Log file %s", log_path)
    settings = Settings()
    try:
        idle_s = idle.idle_seconds()
    except ValueError as error:
        raise SystemExit(str(error)) from error

    upstream.ScreenLock = WinScreenLock
    upstream.INSTRUCTIONS = for_windows(upstream.INSTRUCTIONS, idle_s if settings.server_url is None else 0.0)
    for tool in upstream.TOOL_DEFINITIONS:
        tool.inputSchema = reworded(tool.inputSchema)

    def make_backend(address: ServerAddress, key: KeyStatus) -> WinBackend:
        return WinBackend(address, key, settings.takeover_s)

    def make_app(address: ServerAddress, *, runs_here: bool) -> upstream.App:
        return upstream.App(
            make_backend,
            state,
            logs,
            address,
            saved=None,
            permissions=WinPermissions(),
            find_app=lambda: None,
            make_local=lambda: WinLocalServer(server_command(), logs, url=address.url),
            local_start_s=settings.local_start_s,
            runs_here=runs_here,
        )

    try:
        if settings.server_url is not None:
            app = make_app(ServerAddress(settings.server_url, settings.api_key), runs_here=False)
        else:
            app = make_app(ServerAddress(dexter_win.LOCAL_URL, None), runs_here=True)
    except ValueError as error:
        raise SystemExit(str(error)) from error
    if idle_s:
        upstream.app_lifespan = idle.with_idle_watch(upstream.app_lifespan, idle.IdleSessions(app, idle_s))
    anyio.run(upstream.serve, app)


if __name__ == "__main__":
    main()
