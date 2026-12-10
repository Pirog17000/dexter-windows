"""The Windows backend for upstream's session host: what LiveBackend, ScreenLock, MacPermissions and LocalServer
are on a Mac. Import this only after dexter_win.install_mac_stubs() ran."""

import importlib.metadata
import msvcrt
import os
import subprocess
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from dexter_client.config import DISTRIBUTION, HOLDER_SEPARATOR, LOCK_FILE_NAME
from dexter_client.session import Holder, KeyStatus, KeyWatchingApi, ScreenBusy
from dexter_client.setup import LocalServer, LocalServerError, ServerAddress, stamp
from dexter_win.desktop import GdiFrames, WinDesktop, WinMouse, WinUserMouse
from vla_client.screen import WindowInfo
from vla_client.session import Session, ThinSession
from vla_protocol import Platform, Rect

LOCK_BYTE_AT = 1 << 20
HOLDER_BYTES = 256
STOP_WITHIN_S = 10.0


class WinBackend:
    def __init__(self, address: ServerAddress, key: KeyStatus, takeover_s: float) -> None:
        self.address = address
        self.api = KeyWatchingApi(address.url, address.key, key) if address.hosted else None
        self.desktop = WinDesktop()
        self.mouse = WinMouse()
        self.key = key
        self.takeover_s = takeover_s

    def displays(self) -> tuple[Rect, ...]:
        return self.desktop.display_rects()

    def windows(self) -> tuple[WindowInfo, ...]:
        return self.desktop.list_windows()

    def watch_user_mouse(self, on_user_mouse: Callable[[float], None]) -> WinUserMouse:
        watch = WinUserMouse(on_user_mouse)
        watch.start()
        return watch

    def new_session(self) -> Session:
        # The wire protocol names macos and linux only, and the server just logs the name. The model's own prompt
        # says "Device: pc" for every client.
        return ThinSession(
            self.address.endpoint(self.api),
            self.desktop,
            GdiFrames(),
            Platform.LINUX,
            importlib.metadata.version(DISTRIBUTION),
        )


def read_holder(fd: int) -> Holder | None:
    os.lseek(fd, 0, os.SEEK_SET)
    text = os.read(fd, HOLDER_BYTES).decode(errors="replace").strip()
    pid, _, started_at = text.partition(HOLDER_SEPARATOR)
    if not pid.isdigit() or not started_at:
        return None
    return Holder(int(pid), started_at)


class WinScreenLock:
    """One VLA session per screen, across processes. The lock is one byte far past the holder's text, so another
    process can still read who holds it."""

    def __init__(self, directory: Path) -> None:
        self.path = directory / LOCK_FILE_NAME
        self.fd: int | None = None
        self.guard = threading.Lock()

    def acquire(self) -> None:
        if self.fd is not None:
            raise RuntimeError("this process already holds the screen lock")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_BINARY, 0o600)
        try:
            os.lseek(fd, LOCK_BYTE_AT, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            holder = read_holder(fd)
            os.close(fd)
            raise ScreenBusy(holder) from None
        except BaseException:
            os.close(fd)
            raise
        self.fd = fd
        started_at = datetime.now(UTC).isoformat(timespec="seconds")
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, f"{os.getpid()}{HOLDER_SEPARATOR}{started_at}".encode())

    def release(self) -> None:
        with self.guard:
            fd, self.fd = self.fd, None
        if fd is not None:
            os.ftruncate(fd, 0)
            os.close(fd)


class WinPermissions:
    """Windows asks for no permission to read the screen or move the mouse."""

    def missing(self) -> list:
        return []

    def request(self, permission) -> None:
        return None

    def open_pane(self, permission) -> None:
        return None

    def require_trusted_here(self) -> None:
        return None


class WinLocalServer(LocalServer):
    """Starts the model server on this PC when no server answers, and stops it when the MCP ends. The server
    also stops by itself when idle, see dexter_win.idle."""

    def ensure_running(self, within_s: float, on_wait: Callable[[float], None]) -> None:
        if self.process is not None and self.process.poll() is not None:
            # It stopped by itself when idle. Whichever server answers now, if any, another MCP started.
            self.process = None
        try:
            super().ensure_running(within_s, on_wait)
        except LocalServerError as error:
            raise LocalServerError(str(error).replace("this Mac", "this PC")) from error

    def start(self) -> None:
        self.logs.mkdir(parents=True, exist_ok=True)
        self.log_path = self.logs / f"dexter-server-{stamp()}.log"
        with open(self.log_path, "wb") as out:
            self.process = subprocess.Popen(
                self.command,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
            )

    def close(self) -> None:
        if self.process is None or self.process.poll() is not None:
            return
        # The launcher holds the server in a job that dies with it, so ending this one process ends both.
        self.process.terminate()
        try:
            self.process.wait(STOP_WITHIN_S)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
