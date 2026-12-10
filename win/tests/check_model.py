"""Checks the whole chain without touching the real mouse, keyboard or focus, and without opening any window.

1. dexter.exe mcp over stdio, the way Claude Code runs it. Its first act starts the model server and returns a
   frame of the real screen (read only). Then the session is closed.
2. The model plays 'Click the "Apply" button' on a drawn screen with a virtual mouse that only records.
3. The MCP ends, and the model server it started must end with it.

Run: env\\Scripts\\python.exe -I win\\tests\\check_model.py
"""

import asyncio
import base64
import io
import socket
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image, ImageDraw, ImageFont

import dexter_win
from vla_client.screen import MouseCommand, ScreenPoint
from vla_client.session import FixedEndpoint, Phase, ThinSession
from vla_protocol import Platform, Rect

HOME = dexter_win.home()
OUT = Path(__file__).parent / "out"
SCREEN = Rect(0, 0, 1366, 768)
BUTTONS = {"Cancel": Rect(930, 560, 110, 34), "Apply": Rect(1060, 560, 110, 34), "Help": Rect(250, 560, 110, 34)}
ARROW = ((0, 0), (0, 17), (4, 13), (7, 20), (10, 19), (7, 12), (12, 12))
CALL_TIMEOUT = timedelta(seconds=900)
READY_S = 120.0


class DrawnScreen:
    """A settings dialog that exists only as pixels, with a mouse that only keeps notes."""

    def __init__(self) -> None:
        self.point = ScreenPoint(200, 150)
        self.left_down = False
        self.presses: list[ScreenPoint] = []
        self.moves = 0
        self.font = ImageFont.truetype("segoeui.ttf", 15)
        self.lock = threading.Lock()

    # Desktop
    def display_rects(self) -> tuple[Rect, ...]:
        return (SCREEN,)

    def list_windows(self) -> tuple:
        return ()

    def position(self) -> ScreenPoint:
        return self.point

    def apply(self, command: MouseCommand) -> None:
        with self.lock:
            self.moves += command.position != self.point
            self.point = command.position
            if command.left_down and not self.left_down:
                self.presses.append(command.position)
            self.left_down = command.left_down

    def release_all(self) -> None:
        self.left_down = False

    def type_text(self, text: str) -> None:
        return None

    def press_keys(self, keys) -> None:
        return None

    # FrameSource
    def start(self, display: Rect) -> None:
        return None

    def newest(self, rect: Rect) -> bytes:
        image = Image.new("RGB", (SCREEN.w, SCREEN.h), (0, 120, 215))
        draw = ImageDraw.Draw(image)
        draw.rectangle((180, 110, 1200, 620), fill=(240, 240, 240), outline=(90, 90, 90))
        draw.rectangle((180, 110, 1200, 142), fill=(255, 255, 255))
        draw.text((194, 116), "Display settings", fill=(0, 0, 0), font=self.font)
        for row, line in enumerate(("Resolution: 1366 x 768", "Scale: 100%", "Night light: off")):
            draw.text((250, 220 + row * 60), line, fill=(0, 0, 0), font=self.font)
        with self.lock:
            point, held = self.point, self.left_down
        for name, box in BUTTONS.items():
            over = box.x <= point.x < box.x + box.w and box.y <= point.y < box.y + box.h
            fill = (204, 228, 247) if over and held else (229, 241, 251) if over else (225, 225, 225)
            draw.rectangle((box.x, box.y, box.x + box.w, box.y + box.h), fill=fill, outline=(0, 120, 215) if over else (173, 173, 173))
            width = draw.textlength(name, font=self.font)
            draw.text((box.x + (box.w - width) / 2, box.y + 7), name, fill=(0, 0, 0), font=self.font)
        draw.polygon([(point.x + x, point.y + y) for x, y in ARROW], fill=(255, 255, 255), outline=(0, 0, 0))
        buffer = io.BytesIO()
        image.crop((rect.x, rect.y, rect.x + rect.w, rect.y + rect.h)).save(buffer, format="JPEG", quality=50)
        return buffer.getvalue()

    def check(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def restarts(self) -> tuple:
        return ()


def inside(point: ScreenPoint, box: Rect) -> bool:
    return box.x <= point.x < box.x + box.w and box.y <= point.y < box.y + box.h


def play_on_drawn_screen() -> int:
    failures = 0
    screen = DrawnScreen()
    session = ThinSession(FixedEndpoint(dexter_win.LOCAL_URL, None), screen, screen, Platform.LINUX, "0.1.0")
    session.open()
    try:
        deadline = time.monotonic() + READY_S
        while session.state().phase is not Phase.READY:
            if session.state().phase in (Phase.FAILED, Phase.CLOSED) or time.monotonic() > deadline:
                print("the drawn session did not get ready:", session.state().shown())
                return 1
            time.sleep(0.1)
        print("drawn session:", session.state().shown())
        for name in ("Apply", "Cancel"):
            before = len(screen.presses)
            end = session.play_pointer(f'Click the "{name}" button', None, 20.0, threading.Event())
            pressed = screen.presses[before:]
            hit = bool(pressed) and inside(pressed[0], BUTTONS[name])
            print(f'"{name}": {end.how.value} after {end.seconds:g} s, pressed at {[(p.x, p.y) for p in pressed]}, '
                  f"button is {BUTTONS[name]} -> {'HIT' if hit else 'MISS'}")
            failures += not hit
        OUT.mkdir(exist_ok=True)
        (OUT / "drawn.jpg").write_bytes(screen.newest(SCREEN))
    finally:
        session.close()
    return failures


def port_open() -> bool:
    with socket.socket() as probe:
        probe.settimeout(0.5)
        return probe.connect_ex((dexter_win.HOST, dexter_win.PORT)) == 0


def kept_lines(result) -> str:
    text = "\n".join(block.text for block in result.content if block.type == "text")
    lines = [line for line in text.splitlines() if not line.startswith("window ")]
    return ("ERROR " if result.isError else "") + "\n".join(lines)


async def run() -> int:
    if port_open():
        print(f"a server already listens on {dexter_win.LOCAL_URL}; stop it first, so this check sees the MCP start one")
        return 1
    failures = 0
    server = StdioServerParameters(command=str(HOME / "dexter.exe"), args=["mcp"])
    async with stdio_client(server) as (read, write), ClientSession(read, write, read_timeout_seconds=CALL_TIMEOUT) as session:
        hello = await session.initialize()
        tools = [tool.name for tool in (await session.list_tools()).tools]
        print("MCP:", hello.serverInfo.name, hello.serverInfo.version, "tools:", tools)
        print("instructions start:", (hello.instructions or "")[:90].replace("\n", " "))
        started = time.monotonic()
        opened = await session.call_tool("act", {"wait_s": 20})
        print(f"--- first act, {time.monotonic() - started:.0f} s (it started the model server)\n{kept_lines(opened)}")
        for _ in range(6):
            if "ready" in kept_lines(opened):
                break
            opened = await session.call_tool("act", {"wait_s": 10})
            print("--- act\n" + kept_lines(opened))
        frames = [block for block in opened.content if block.type == "image"]
        print("real screen frame bytes:", [len(base64.b64decode(block.data)) for block in frames])
        failures += not frames or "ready" not in kept_lines(opened)
        print("--- close\n" + kept_lines(await session.call_tool("close", {})))
        failures += await asyncio.to_thread(play_on_drawn_screen)
    for _ in range(40):
        if not port_open():
            break
        time.sleep(0.25)
    print("model server after the MCP ended:", "STILL RUNNING" if port_open() else "stopped")
    failures += port_open()
    return failures


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
