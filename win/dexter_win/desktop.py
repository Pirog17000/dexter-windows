"""Screen, mouse, keyboard and windows of this PC through WinAPI, in the shapes upstream's session code expects."""

import ctypes
import io
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from ctypes import wintypes as wt
from dataclasses import dataclass
from pathlib import PureWindowsPath
from typing import Literal

from PIL import Image
from pynput import keyboard
from pynput.keyboard import Controller as KeyboardController
from vla_client.config import JPEG_QUALITY
from vla_client.screen import (
    CaptureRestart,
    MouseCommand,
    ScreenPoint,
    WindowInfo,
    sizeable,
)
from vla_protocol import Rect

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")

LRESULT = ctypes.c_ssize_t
ULONG_PTR = ctypes.c_size_t

SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79
MONITORINFOF_PRIMARY = 1
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
VK_TAB = 0x09
VK_RETURN = 0x0D
# The keys of a US keyboard by character. A key combination names keys, not characters: Ctrl+T is the T key
# whatever layout is active, and no key types "t" while the layout is Russian.
US_KEYS = {
    **{letter: ord(letter.upper()) for letter in "abcdefghijklmnopqrstuvwxyz"},
    **{digit: ord(digit) for digit in "0123456789"},
    " ": 0x20, ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF, "`": 0xC0,
    "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE,
}  # fmt: skip
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000
WHEEL_DELTA = 120
ABSOLUTE_RANGE = 65536
WH_MOUSE_LL = 14
WM_QUIT = 0x0012
PM_NOREMOVE = 0
LLMHF_INJECTED = 0x01
LLMHF_LOWER_IL_INJECTED = 0x02
SRCCOPY = 0x00CC0020
CAPTUREBLT = 0x40000000
DIB_RGB_COLORS = 0
BI_RGB = 0
CURSOR_SHOWING = 1
DI_NORMAL = 3
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x80
DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
MAX_PATH_CHARS = 1024
MAX_KEPT_SURFACES = 8
HOOK_START_S = 5.0
HOOK_STOP_S = 5.0
DRAG_STEPS = 20
DRAG_STEP_S = 0.01
DRAG_HOLD_S = 0.1
MAX_CLICK_COUNT = 3
SHELL_WINDOW_CLASSES = ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd")

ButtonName = Literal["left", "right"]
BUTTON_FLAGS = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
}
PynputKey = keyboard.Key | keyboard.KeyCode


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wt.LONG),
        ("dy", wt.LONG),
        ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD),
        ("wScan", wt.WORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("union",)
    _fields_ = [("type", wt.DWORD), ("union", INPUTUNION)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wt.POINT),
        ("mouseData", wt.DWORD),
        ("flags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class CURSORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("flags", wt.DWORD), ("hCursor", wt.HANDLE), ("ptScreenPos", wt.POINT)]


class ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wt.BOOL),
        ("xHotspot", wt.DWORD),
        ("yHotspot", wt.DWORD),
        ("hbmMask", wt.HANDLE),
        ("hbmColor", wt.HANDLE),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD),
        ("biWidth", wt.LONG),
        ("biHeight", wt.LONG),
        ("biPlanes", wt.WORD),
        ("biBitCount", wt.WORD),
        ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD),
        ("biXPelsPerMeter", wt.LONG),
        ("biYPelsPerMeter", wt.LONG),
        ("biClrUsed", wt.DWORD),
        ("biClrImportant", wt.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]


MONITORENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HANDLE, wt.HDC, ctypes.POINTER(wt.RECT), wt.LPARAM)
WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
HWND_BITS = 0xFFFFFFFF
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)


def declare(function, restype, *argtypes) -> None:
    function.restype = restype
    function.argtypes = list(argtypes)


declare(user32.GetSystemMetrics, ctypes.c_int, ctypes.c_int)
declare(user32.EnumDisplayMonitors, wt.BOOL, wt.HDC, ctypes.c_void_p, MONITORENUMPROC, wt.LPARAM)
declare(user32.GetMonitorInfoW, wt.BOOL, wt.HANDLE, ctypes.POINTER(MONITORINFO))
declare(user32.GetCursorPos, wt.BOOL, ctypes.POINTER(wt.POINT))
declare(user32.SendInput, wt.UINT, wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
declare(user32.EnumWindows, wt.BOOL, WNDENUMPROC, wt.LPARAM)
declare(user32.IsWindowVisible, wt.BOOL, wt.HWND)
declare(user32.IsIconic, wt.BOOL, wt.HWND)
declare(user32.GetWindowTextW, ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
declare(user32.GetClassNameW, ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
declare(user32.GetWindowLongW, wt.LONG, wt.HWND, ctypes.c_int)
declare(user32.GetWindowRect, wt.BOOL, wt.HWND, ctypes.POINTER(wt.RECT))
declare(user32.GetWindowThreadProcessId, wt.DWORD, wt.HWND, ctypes.POINTER(wt.DWORD))
declare(user32.SetWindowsHookExW, wt.HANDLE, ctypes.c_int, HOOKPROC, wt.HANDLE, wt.DWORD)
declare(user32.UnhookWindowsHookEx, wt.BOOL, wt.HANDLE)
declare(user32.CallNextHookEx, LRESULT, wt.HANDLE, ctypes.c_int, wt.WPARAM, wt.LPARAM)
declare(user32.GetMessageW, wt.BOOL, ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT)
declare(user32.PeekMessageW, wt.BOOL, ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT)
declare(user32.PostThreadMessageW, wt.BOOL, wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM)
declare(user32.GetDC, wt.HDC, wt.HWND)
declare(user32.ReleaseDC, ctypes.c_int, wt.HWND, wt.HDC)
declare(user32.GetCursorInfo, wt.BOOL, ctypes.POINTER(CURSORINFO))
declare(user32.GetIconInfo, wt.BOOL, wt.HANDLE, ctypes.POINTER(ICONINFO))
declare(
    user32.DrawIconEx,
    wt.BOOL,
    wt.HDC,
    ctypes.c_int,
    ctypes.c_int,
    wt.HANDLE,
    ctypes.c_int,
    ctypes.c_int,
    wt.UINT,
    wt.HANDLE,
    wt.UINT,
)
declare(gdi32.CreateCompatibleDC, wt.HDC, wt.HDC)
declare(gdi32.DeleteDC, wt.BOOL, wt.HDC)
declare(
    gdi32.CreateDIBSection,
    wt.HANDLE,
    wt.HDC,
    ctypes.POINTER(BITMAPINFO),
    wt.UINT,
    ctypes.POINTER(ctypes.c_void_p),
    wt.HANDLE,
    wt.DWORD,
)
declare(gdi32.SelectObject, wt.HANDLE, wt.HDC, wt.HANDLE)
declare(gdi32.DeleteObject, wt.BOOL, wt.HANDLE)
declare(
    gdi32.BitBlt,
    wt.BOOL,
    wt.HDC,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wt.HDC,
    ctypes.c_int,
    ctypes.c_int,
    wt.DWORD,
)
declare(gdi32.GdiFlush, wt.BOOL)
declare(kernel32.GetCurrentThreadId, wt.DWORD)
declare(kernel32.GetModuleHandleW, wt.HANDLE, wt.LPCWSTR)
declare(kernel32.OpenProcess, wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
declare(kernel32.CloseHandle, wt.BOOL, wt.HANDLE)
declare(kernel32.QueryFullProcessImageNameW, wt.BOOL, wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD))
declare(dwmapi.DwmGetWindowAttribute, ctypes.c_long, wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD)


def as_rect(raw: wt.RECT) -> Rect:
    return Rect(raw.left, raw.top, raw.right - raw.left, raw.bottom - raw.top)


def display_rects() -> tuple[Rect, ...]:
    """Every monitor in physical pixels, the primary one first."""
    found: list[tuple[bool, Rect]] = []

    def take(monitor, _dc, _rect, _data) -> bool:
        info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
        if user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            found.append((not info.dwFlags & MONITORINFOF_PRIMARY, as_rect(info.rcMonitor)))
        return True

    if not user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(take), 0):
        raise ctypes.WinError(ctypes.get_last_error())
    return tuple(rect for _secondary, rect in sorted(found, key=lambda item: item[0]))


def cursor_position() -> ScreenPoint:
    point = wt.POINT()
    if not user32.GetCursorPos(ctypes.byref(point)):
        raise ctypes.WinError(ctypes.get_last_error())
    return ScreenPoint(point.x, point.y)


def absolute(value: int, origin: int, extent: int) -> int:
    """The 0..65535 coordinate whose pixel is `value`: the centre of that pixel's share of the range."""
    return ((value - origin) * ABSOLUTE_RANGE + ABSOLUTE_RANGE // 2) // extent


def move_event(point: ScreenPoint) -> INPUT:
    left, top = user32.GetSystemMetrics(SM_XVIRTUALSCREEN), user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    width, height = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN), user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    flags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
    return INPUT(
        type=INPUT_MOUSE,
        mi=MOUSEINPUT(absolute(point.x, left, width), absolute(point.y, top, height), 0, flags, 0, 0),
    )


def flag_event(flags: int, data: int = 0) -> INPUT:
    return INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(0, 0, data & 0xFFFFFFFF, flags, 0, 0))


def key_event(vk: int, scan: int, flags: int) -> INPUT:
    return INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(vk, scan, flags, 0, 0))


def typed(character: str) -> list[INPUT]:
    """The press and release that put one character into the app in front, whatever its keyboard layout."""
    if character in ("\n", "\t"):
        vk = VK_RETURN if character == "\n" else VK_TAB
        return [key_event(vk, 0, 0), key_event(vk, 0, KEYEVENTF_KEYUP)]
    units = character.encode("utf-16-le")
    codes = [int.from_bytes(units[at : at + 2], "little") for at in range(0, len(units), 2)]
    return [
        *(key_event(0, code, KEYEVENTF_UNICODE) for code in codes),
        *(key_event(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP) for code in codes),
    ]


class PartialInputError(OSError):
    """Windows accepted only the first sent events of a SendInput batch."""

    def __init__(self, sent: int, total: int) -> None:
        self.sent = sent
        super().__init__(
            f"Windows took {sent} of {total} input events. It blocks input while a UAC prompt or the lock "
            "screen is up, and into windows of apps that run as administrator"
        )


def send(events: Sequence[INPUT]) -> None:
    batch = (INPUT * len(events))(*events)
    sent = user32.SendInput(len(events), batch, ctypes.sizeof(INPUT))
    if sent != len(events):
        raise PartialInputError(sent, len(events))


def window_text(reader, window: int) -> str:
    buffer = ctypes.create_unicode_buffer(MAX_PATH_CHARS)
    return buffer.value if reader(window, buffer, MAX_PATH_CHARS) else ""


def window_rect(window: int) -> Rect | None:
    raw = wt.RECT()
    shown = dwmapi.DwmGetWindowAttribute(window, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(raw), ctypes.sizeof(raw))
    if shown != 0 and not user32.GetWindowRect(window, ctypes.byref(raw)):
        return None
    rect = as_rect(raw)
    return rect if rect.w > 0 and rect.h > 0 else None


def is_cloaked(window: int) -> bool:
    cloaked = wt.DWORD()
    dwmapi.DwmGetWindowAttribute(window, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
    return cloaked.value != 0


def owner_name(window: int) -> str:
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(window, ctypes.byref(pid))
    process = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not process:
        return ""
    try:
        buffer = ctypes.create_unicode_buffer(MAX_PATH_CHARS)
        size = wt.DWORD(MAX_PATH_CHARS)
        if not kernel32.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(size)):
            return ""
        return PureWindowsPath(buffer.value).stem
    finally:
        kernel32.CloseHandle(process)


def is_app_window(window: int) -> bool:
    if not user32.IsWindowVisible(window) or user32.IsIconic(window) or is_cloaked(window):
        return False
    if user32.GetWindowLongW(window, GWL_EXSTYLE) & WS_EX_TOOLWINDOW:
        return False
    return window_text(user32.GetClassNameW, window) not in SHELL_WINDOW_CLASSES


def list_windows() -> tuple[WindowInfo, ...]:
    """The visible top-level app windows, largest first.

    A window's number is the low 32 bits of its HWND, the only ones Windows gives meaning to. The full value can be
    sign-extended past 2**53, which a JSON number in an MCP client cannot hold exactly.
    """
    found: list[WindowInfo] = []

    def take(window, _data) -> bool:
        if is_app_window(window):
            title = window_text(user32.GetWindowTextW, window)
            rect = window_rect(window)
            if title and rect is not None:
                found.append(WindowInfo(int(window) & HWND_BITS, owner_name(window), title, rect))
        return True

    if not user32.EnumWindows(WNDENUMPROC(take), 0):
        raise ctypes.WinError(ctypes.get_last_error())
    return sizeable(found)


def resolve_key(name: str) -> PynputKey:
    if name in keyboard.Key.__members__:
        return keyboard.Key[name]
    if len(name) == 1:
        vk = US_KEYS.get(name.lower())
        return keyboard.KeyCode.from_char(name) if vk is None else keyboard.KeyCode.from_vk(vk)
    raise ValueError(f"unknown key {name!r}; use a pynput Key name or one character")


def resolve_keys(names: Sequence[str]) -> list[PynputKey]:
    if not names:
        raise ValueError("no keys given")
    return [resolve_key(name) for name in names]


class WinDesktop:
    """What the model's play loop drives: the pointer, the buttons, the wheel and the keyboard."""

    def __init__(self) -> None:
        self.keys = KeyboardController()
        self.held_keys: list[PynputKey] = []
        self.held_keys_lock = threading.Lock()
        self.left_down = False
        self.right_down = False

    def display_rects(self) -> tuple[Rect, ...]:
        return display_rects()

    def list_windows(self) -> tuple[WindowInfo, ...]:
        return list_windows()

    def position(self) -> ScreenPoint:
        return cursor_position()

    def apply(self, command: MouseCommand) -> None:
        events = [move_event(command.position)]
        changes: list[tuple[int, str, bool]] = []
        for button, down in (("left", command.left_down), ("right", command.right_down)):
            self.add_button_change(events, changes, button, down)
        if command.scroll_ticks:
            events.append(flag_event(MOUSEEVENTF_WHEEL, command.scroll_ticks * WHEEL_DELTA))
        self.send_with_buttons(events, changes)

    def add_button_change(
        self, events: list[INPUT], changes: list[tuple[int, str, bool]], button: ButtonName, down: bool
    ) -> None:
        attribute = f"{button}_down"
        if down != getattr(self, attribute):
            events.append(flag_event(BUTTON_FLAGS[button][0 if down else 1]))
            changes.append((len(events), attribute, down))

    def send_with_buttons(self, events: list[INPUT], changes: list[tuple[int, str, bool]]) -> None:
        sent = 0
        try:
            send(events)
            sent = len(events)
        except PartialInputError as error:
            sent = error.sent
            raise
        finally:
            for required, attribute, down in changes:
                if sent >= required:
                    setattr(self, attribute, down)

    def release_all(self) -> None:
        events: list[INPUT] = []
        changes: list[tuple[int, str, bool]] = []
        for button in BUTTON_FLAGS:
            self.add_button_change(events, changes, button, False)
        with self.held_keys_lock:
            held = list(self.held_keys)
        try:
            if events:
                self.send_with_buttons(events, changes)
        finally:
            self.release_keys(held)

    def type_text(self, text: str) -> None:
        """Sends characters, not keys. pynput would pick keys by the layout of this process, and the app in front
        reads them by its own: with English here and Russian there, "reddit" would arrive as "куввше"."""
        for character in text.replace("\r\n", "\n").replace("\r", "\n"):
            send(typed(character))

    def press_keys(self, keys: Sequence[str]) -> None:
        with self.pressed(keys):
            pass

    @contextmanager
    def pressed(self, keys: Sequence[str]) -> Iterator[None]:
        pressed: list[PynputKey] = []
        try:
            for key in resolve_keys(keys):
                self.keys.press(key)
                with self.held_keys_lock:
                    self.held_keys.append(key)
                pressed.append(key)
            yield
        finally:
            self.release_keys(pressed)

    def release_keys(self, keys: list[PynputKey]) -> None:
        with ExitStack() as releases:
            for key in keys:
                releases.callback(self.release_key, key)

    def release_key(self, key: PynputKey) -> None:
        self.keys.release(key)
        with self.held_keys_lock:
            if key in self.held_keys:
                self.held_keys.remove(key)


def drag_path(start: ScreenPoint, end: ScreenPoint) -> list[ScreenPoint]:
    return [
        ScreenPoint(
            round(start.x + (end.x - start.x) * step / DRAG_STEPS),
            round(start.y + (end.y - start.y) * step / DRAG_STEPS),
        )
        for step in range(1, DRAG_STEPS + 1)
    ]


class WinMouse:
    """The raw click, drag and move that Claude plays by pixel, without the model."""

    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self.sleep = sleep

    def move(self, to: ScreenPoint) -> None:
        send([move_event(to)])

    def click(self, at: ScreenPoint, button: ButtonName, count: int) -> None:
        if not 1 <= count <= MAX_CLICK_COUNT:
            raise ValueError(f"count must be between 1 and {MAX_CLICK_COUNT}")
        down, up = BUTTON_FLAGS[button]
        try:
            send([move_event(at), *([flag_event(down), flag_event(up)] * count)])
        except PartialInputError as error:
            if error.sent and error.sent % 2 == 0:
                send([flag_event(up)])
            raise

    def drag(self, start: ScreenPoint, end: ScreenPoint) -> None:
        send([move_event(start), flag_event(MOUSEEVENTF_LEFTDOWN)])
        try:
            self.sleep(DRAG_HOLD_S)
            for point in drag_path(start, end):
                send([move_event(point)])
                self.sleep(DRAG_STEP_S)
        finally:
            send([flag_event(MOUSEEVENTF_LEFTUP)])


class WinUserMouse:
    """Tells the user's hand from the model's: a low-level mouse hook that reports every event nobody injected."""

    def __init__(self, on_user_mouse: Callable[[float], None]) -> None:
        self.on_user_mouse = on_user_mouse
        self.ready = threading.Event()
        self.hook = None
        self.thread_id = 0
        self.callback = HOOKPROC(self.seen)
        self.thread = threading.Thread(target=self.run, name="user-mouse", daemon=True)

    def start(self) -> None:
        self.thread.start()
        if not self.ready.wait(HOOK_START_S):
            raise RuntimeError(f"the mouse watch did not start within {HOOK_START_S:g} s")
        if not self.hook:
            raise RuntimeError("Windows refused the mouse hook that tells the user's mouse from the model's")

    def run(self) -> None:
        message = wt.MSG()
        user32.PeekMessageW(ctypes.byref(message), None, 0, 0, PM_NOREMOVE)
        self.thread_id = kernel32.GetCurrentThreadId()
        self.hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self.callback, kernel32.GetModuleHandleW(None), 0)
        self.ready.set()
        if not self.hook:
            return
        try:
            while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                pass
        finally:
            user32.UnhookWindowsHookEx(self.hook)

    def seen(self, code: int, wparam: int, lparam: int) -> int:
        if code >= 0:
            event = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
            if not event.flags & (LLMHF_INJECTED | LLMHF_LOWER_IL_INJECTED):
                self.on_user_mouse(time.monotonic())
        return user32.CallNextHookEx(None, code, wparam, lparam)

    def stop(self) -> None:
        if not self.thread.is_alive():
            return
        user32.PostThreadMessageW(self.thread_id, WM_QUIT, 0, 0)
        self.thread.join(HOOK_STOP_S)
        if self.thread.is_alive():
            raise RuntimeError(f"the mouse watch did not stop within {HOOK_STOP_S:g} s")


@dataclass(frozen=True)
class Surface:
    bitmap: int
    pixels: ctypes.Array


class GdiFrames:
    """Reads the wanted screen area at the moment it is asked for, with the cursor drawn in, as a JPEG.

    Upstream streams the whole display at 30 fps in a child process and crops it. Here there is no stream and no
    second process: one BitBlt of just the area per request.

    Frames are asked for from several threads. A screen DC belongs to the thread that got it and dies with that
    thread, so each read takes its own and gives it back. The memory DC and the bitmaps belong to the process.
    """

    def __init__(self, quality: int = JPEG_QUALITY) -> None:
        self.quality = quality
        self.lock = threading.Lock()
        self.memory = None
        self.stock_bitmap = None
        self.surfaces: dict[tuple[int, int], Surface] = {}

    def start(self, display: Rect) -> None:
        with self.lock:
            if self.memory is not None:
                raise RuntimeError("screen capture is already started")
            screen = user32.GetDC(None)
            if not screen:
                raise RuntimeError("Windows gave no screen to read")
            try:
                self.memory = gdi32.CreateCompatibleDC(screen)
            finally:
                user32.ReleaseDC(None, screen)
            if not self.memory:
                self.memory = None
                raise RuntimeError("Windows gave no memory to read the screen into")

    def newest(self, rect: Rect) -> bytes:
        with self.lock:
            if self.memory is None:
                raise RuntimeError("screen capture is not started")
            surface = self.surface(rect.w, rect.h)
            previous = gdi32.SelectObject(self.memory, surface.bitmap)
            if self.stock_bitmap is None:
                self.stock_bitmap = previous
            screen = user32.GetDC(None)
            if not screen:
                raise RuntimeError("Windows gave no screen to read")
            try:
                copied = gdi32.BitBlt(self.memory, 0, 0, rect.w, rect.h, screen, rect.x, rect.y, SRCCOPY | CAPTUREBLT)
            finally:
                user32.ReleaseDC(None, screen)
            if not copied:
                raise RuntimeError(
                    "Windows did not let the screen be read. It hides the lock screen and UAC prompts from capture"
                )
            draw_cursor(self.memory, rect)
            gdi32.GdiFlush()
            image = Image.frombuffer("RGB", (rect.w, rect.h), surface.pixels, "raw", "BGRX", 0, 1)
            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=self.quality)
            return buffer.getvalue()

    def surface(self, width: int, height: int) -> Surface:
        kept = self.surfaces.get((width, height))
        if kept is not None:
            return kept
        if len(self.surfaces) >= MAX_KEPT_SURFACES:
            self.drop_surfaces()
        header = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), width, -height, 1, 32, BI_RGB)
        bits = ctypes.c_void_p()
        bitmap = gdi32.CreateDIBSection(
            self.memory, ctypes.byref(BITMAPINFO(header)), DIB_RGB_COLORS, ctypes.byref(bits), None, 0
        )
        if not bitmap or not bits.value:
            raise RuntimeError(f"Windows gave no {width}x{height} bitmap to read the screen into")
        surface = Surface(bitmap, (ctypes.c_ubyte * (width * height * 4)).from_address(bits.value))
        self.surfaces[(width, height)] = surface
        return surface

    def drop_surfaces(self) -> None:
        if self.stock_bitmap is not None:
            gdi32.SelectObject(self.memory, self.stock_bitmap)
        for surface in self.surfaces.values():
            gdi32.DeleteObject(surface.bitmap)
        self.surfaces.clear()

    def check(self) -> None:
        return None

    def restarts(self) -> tuple[CaptureRestart, ...]:
        return ()

    def stop(self) -> None:
        with self.lock:
            if self.memory is None:
                return
            self.drop_surfaces()
            gdi32.DeleteDC(self.memory)
            self.memory = self.stock_bitmap = None


def draw_cursor(target: int, rect: Rect) -> None:
    """BitBlt leaves the cursor out, and the model was trained on frames that show it."""
    cursor = CURSORINFO(cbSize=ctypes.sizeof(CURSORINFO))
    if not user32.GetCursorInfo(ctypes.byref(cursor)) or not cursor.flags & CURSOR_SHOWING or not cursor.hCursor:
        return
    icon = ICONINFO()
    if not user32.GetIconInfo(cursor.hCursor, ctypes.byref(icon)):
        return
    for bitmap in (icon.hbmMask, icon.hbmColor):
        if bitmap:
            gdi32.DeleteObject(bitmap)
    left = cursor.ptScreenPos.x - rect.x - icon.xHotspot
    top = cursor.ptScreenPos.y - rect.y - icon.yHotspot
    user32.DrawIconEx(target, left, top, cursor.hCursor, 0, 0, 0, None, DI_NORMAL)
