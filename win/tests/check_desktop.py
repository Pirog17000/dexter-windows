"""Checks the WinAPI layer on this PC: displays, windows, capture speed, cursor drawing, pointer accuracy, the hook.

Moves the pointer for a moment and puts it back. Clicks nothing.
Run: env\\Scripts\\python.exe -I win\\tests\\check_desktop.py
"""

import statistics
import sys
import time
from pathlib import Path

import dexter_win

dexter_win.set_dpi_aware()

from dexter_win import desktop  # noqa: E402
from vla_client.screen import ScreenPoint  # noqa: E402
from vla_protocol import Rect  # noqa: E402

OUT = Path(__file__).parent / "out"


def timed(call, rounds: int) -> tuple[float, float]:
    times = []
    for _ in range(rounds):
        started = time.perf_counter()
        call()
        times.append((time.perf_counter() - started) * 1000)
    return statistics.median(times), max(times)


def main() -> int:
    failures = 0
    displays = desktop.display_rects()
    print("displays:", [(d.w, d.h, d.x, d.y) for d in displays])
    windows = desktop.list_windows()
    print(f"windows: {len(windows)}; owners: {sorted({w.owner for w in windows})}")

    main_display = displays[0]
    frames = desktop.GdiFrames()
    frames.start(main_display)
    view = Rect(main_display.x + (main_display.w - 1512) // 2, main_display.y + (main_display.h - 982) // 2, 1512, 982)
    frames.newest(view)
    print("capture 1512x982 ms (median, max): %.1f %.1f" % timed(lambda: frames.newest(view), 60))
    print("capture whole display ms (median, max): %.1f %.1f" % timed(lambda: frames.newest(main_display), 10))
    print("jpeg bytes 1512x982:", len(frames.newest(view)))

    start = desktop.cursor_position()
    mouse = desktop.WinMouse()
    seen: list[float] = []
    watch = desktop.WinUserMouse(seen.append)
    watch.start()
    targets = [ScreenPoint(d.x + dx, d.y + dy) for d in displays for dx, dy in ((0, 0), (d.w - 1, d.h - 1), (d.w // 3, d.h // 3), (1001, 777))]
    wrong = []
    for target in targets:
        mouse.move(target)
        time.sleep(0.02)
        landed = desktop.cursor_position()
        if landed != target:
            wrong.append((target, landed))
    print(f"pointer accuracy: {len(targets) - len(wrong)} of {len(targets)} exact", wrong[:5])
    failures += bool(wrong)

    near = ScreenPoint(view.x + 300, view.y + 200)
    mouse.move(near)
    time.sleep(0.05)
    OUT.mkdir(exist_ok=True)
    (OUT / "cursor.jpg").write_bytes(frames.newest(Rect(near.x - 60, near.y - 40, 120, 80)))
    mouse.move(start)
    time.sleep(0.05)
    watch.stop()
    print(f"hook saw {len(seen)} events that were not injected while only this script moved the pointer")
    frames.stop()
    return failures


if __name__ == "__main__":
    sys.exit(main())
