"""Checks that an unused model leaves the GPU and comes back, without touching the mouse, keyboard or focus.

1. The rules, on stand-ins with a clock that the check moves: what counts as use for the MCP and for the server.
2. The real thing, with DEXTER_IDLE_S short and on a port of its own: dexter.exe mcp opens a session (it reads
   the screen, nothing more), is left alone, and must close the session; the server must then stop and give the
   video memory back; the next act must start it again.

Run: env\\Scripts\\python.exe -I win\\tests\\check_idle.py          add --rules to skip the second part
"""

import asyncio
import os
import socket
import subprocess
import sys
import threading
import time
from datetime import timedelta
from types import SimpleNamespace

IDLE_S = 12.0
PORT = 8769
os.environ["DEXTER_PORT"] = str(PORT)
os.environ["DEXTER_IDLE_S"] = f"{IDLE_S:g}"

import anyio  # noqa: E402
from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402

import dexter_win  # noqa: E402
from dexter_win import idle  # noqa: E402

HOME = dexter_win.home()
CALL_TIMEOUT = timedelta(seconds=900)
FREED_MB = 1500


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Host:
    def __init__(self) -> None:
        self.guard = threading.Lock()
        self.live = None
        self.closed = 0

    def open(self, *, active: bool = False) -> None:
        self.live = SimpleNamespace(player=SimpleNamespace(batch_active=lambda: active))

    def held(self) -> bool:
        return self.live is not None

    def close(self) -> int | None:
        if self.live is None:
            return None
        self.live, self.closed = None, self.closed + 1
        return 3


class App:
    def __init__(self) -> None:
        self.tools = None
        self.calls = []

    async def call_tool(self, name, arguments, ask):
        self.calls.append(name)
        if "sleep" in arguments:
            await arguments["sleep"].wait()
        return ["done"]


def expect(what: str, got, want) -> int:
    ok = got == want
    print(f"  {'ok  ' if ok else 'FAIL'} {what}" + ("" if ok else f": got {got!r}, wanted {want!r}"))
    return not ok


async def mcp_rules() -> int:
    failures = 0
    clock, app, played = Clock(), App(), []
    watch = idle.IdleSessions(app, 300.0, clock)
    failures += expect("a call goes through to the app", await app.call_tool("act", {}, None), ["done"])
    clock.now += 1000
    failures += expect("no session, nothing to close", await watch.check(), False)

    host = Host()
    app.tools = SimpleNamespace(host=host, on_closed=played.append)
    host.open()
    watch.quiet.touch()
    clock.now += 299
    failures += expect("a session 299 s quiet stays", await watch.check(), False)
    clock.now += 2
    failures += expect("a session 301 s quiet is closed", (await watch.check(), host.closed, played), (True, 1, [3]))
    failures += expect("and only once", await watch.check(), False)

    host.open(active=True)
    clock.now += 1000
    failures += expect("a session that is playing stays", await watch.check(), False)
    host.open()
    clock.now += 299
    failures += expect("and its quiet time starts when the playing ends", await watch.check(), False)
    clock.now += 2
    failures += expect("so it closes 300 s after that", await watch.check(), True)

    host.open()
    waiting = anyio.Event()
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(app.call_tool, "act", {"sleep": waiting}, None)
        await anyio.sleep(0.05)
        clock.now += 1000
        failures += expect("a session with a call in flight stays", await watch.check(), False)
        waiting.set()
    failures += expect("the end of a call is use too", await watch.check(), False)
    clock.now += 301
    failures += expect("300 s after the call it closes", await watch.check(), True)
    return failures


async def server_rules() -> int:
    failures = 0
    clock = Clock()

    class Server:
        def __init__(self) -> None:
            self.clients, self.stops = set(), 0
            self.stopped = asyncio.get_running_loop().create_future()

        def stop(self) -> None:
            self.stops += 1
            self.stopped.set_result(None)

    async def run(script) -> Server:
        """`script` moves the clock and the server once per poll, and ends the watch by returning False."""
        server, quiet = Server(), idle.Quiet(clock)

        async def sleep(_seconds: float) -> None:
            if not script(server, quiet):
                raise asyncio.CancelledError

        try:
            await idle.stop_when_idle(server, quiet, 300.0, sleep)
        except asyncio.CancelledError:
            pass
        return server

    steps = iter(range(100))

    def unused(server, quiet) -> bool:
        clock.now += 100
        return next(steps) < 10

    server = await run(unused)
    failures += expect("an unused server stops, once", server.stops, 1)

    steps = iter(range(100))

    def connected(server, quiet) -> bool:
        server.clients.add("ws")
        clock.now += 1000
        return next(steps) < 5

    failures += expect("a server with a client stays", (await run(connected)).stops, 0)

    steps = iter(range(100))

    def called(server, quiet) -> bool:
        clock.now += 250
        quiet.touch()
        return next(steps) < 5

    failures += expect("a server whose model is called stays", (await run(called)).stops, 0)

    def leaving(*, calls_the_model: bool):
        steps, seen = iter(range(100)), []

        def script(server, quiet) -> bool:
            step = next(steps)
            if step == 0:
                server.clients.add("ws")
            if step == 3:
                if calls_the_model:
                    quiet.touch()
                server.clients.clear()
            clock.now += 200
            seen.append(server.stops)
            return step < 10

        return script, seen

    script, seen = leaving(calls_the_model=False)
    server = await run(script)
    failures += expect("when a client that idled 600 s leaves, it stops at once", (server.stops, len(seen)), (1, 4))
    script, seen = leaving(calls_the_model=True)
    server = await run(script)
    failures += expect("300 s after the model call of a client that left", (server.stops, len(seen)), (1, 5))

    quiet, fired = idle.Quiet(clock), []

    async def fire(item):
        clock.now += 7
        fired.append(item)
        return "result"

    runner = SimpleNamespace(fire=fire)
    idle.count_model_calls(runner, quiet)
    clock.now += 50
    failures += expect("a model call gives its result", (await runner.fire("x"), fired), ("result", ["x"]))
    failures += expect("and counts as use when it ends", quiet.lasted(), 0.0)
    return failures


def setting_rules() -> int:
    failures = 0
    for text, want in (("", 300.0), ("  ", 300.0), ("0", 0.0), ("45", 45.0), ("1.5", 1.5)):
        failures += expect(f"DEXTER_IDLE_S={text!r}", idle.idle_seconds(text), want)
    for text in ("-1", "soon", "inf", "nan"):
        try:
            idle.idle_seconds(text)
        except ValueError:
            refused = True
        else:
            refused = False
        failures += expect(f"DEXTER_IDLE_S={text!r} is refused", refused, True)
    return failures


def forgets_a_server_that_stopped() -> int:
    dexter_win.install_mac_stubs()
    from dexter_win.client import WinLocalServer  # noqa: PLC0415

    started = []
    local = WinLocalServer(["none"], HOME / "logs", probe=lambda _url, _key: SimpleNamespace(found=True))
    local.start = lambda: started.append(1)
    local.process = SimpleNamespace(poll=lambda: 0)
    local.ensure_running(1.0, lambda _waited: None)
    return expect(
        "a server that stopped is not started again while another answers", (started, local.process), ([], None)
    )


def port_open() -> bool:
    with socket.socket() as probe:
        probe.settimeout(0.5)
        return probe.connect_ex((dexter_win.HOST, PORT)) == 0


def gpu_used_mb() -> int:
    out = subprocess.run(
        ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
        capture_output=True,
        text=True,
        check=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return sum(int(line) for line in out.stdout.split())


def text_of(result) -> str:
    text = "\n".join(block.text for block in result.content if block.type == "text")
    kept = [line for line in text.splitlines() if not line.startswith("window ")]
    return ("ERROR " if result.isError else "") + " | ".join(kept)[:200]


async def until(condition, within_s: float) -> float | None:
    started = time.monotonic()
    while time.monotonic() - started < within_s:
        if condition():
            return time.monotonic() - started
        await asyncio.sleep(0.25)
    return None


async def the_real_thing() -> int:
    if port_open():
        print(f"something already listens on port {PORT}; this check needs it free")
        return 1
    failures = 0
    before = gpu_used_mb()
    server = StdioServerParameters(command=str(HOME / "dexter.exe"), args=["mcp"], env=dict(os.environ))
    async with stdio_client(server) as (read, write), ClientSession(read, write, read_timeout_seconds=CALL_TIMEOUT) as session:
        hello = await session.initialize()
        told = "5 min" not in (hello.instructions or "") and f"{IDLE_S:g} s" in (hello.instructions or "")
        failures += expect("the instructions tell Claude the idle time", told, True)
        started = time.monotonic()
        opened = await session.call_tool("act", {"wait_s": 20})
        print(f"  first act, {time.monotonic() - started:.0f} s: {text_of(opened)}")
        loaded = gpu_used_mb()
        failures += expect("the first act started the server", port_open(), True)
        print(f"  video memory: {before} MB before, {loaded} MB with the model")

        # Use keeps it: a call every few seconds, for longer than the idle time.
        for _ in range(4):
            await asyncio.sleep(IDLE_S / 2.5)
            again = await session.call_tool("act", {"wait_s": 0})
        failures += expect("a session in use stays open past the idle time", "ended" in text_of(again) or again.isError, False)
        failures += expect("and the server with it", port_open(), True)

        took = await until(lambda: not port_open(), IDLE_S * 2 + 15)
        failures += expect("left alone, the server stops", took is not None, True)
        if took is not None:
            print(f"  it stopped {took:.1f} s after the last call, with the idle time {IDLE_S:g} s")
            failures += expect("not before the idle time, and soon after it", IDLE_S - 1 <= took <= IDLE_S + 8, True)
        await until(lambda: gpu_used_mb() < loaded - FREED_MB, 15)
        freed = loaded - gpu_used_mb()
        failures += expect(f"the video memory came back ({freed} MB)", freed > FREED_MB, True)
        closed = await session.call_tool("close", {})
        failures += expect("the idle session was closed", text_of(closed), "no session was open")

        started = time.monotonic()
        reopened = await session.call_tool("act", {"wait_s": 20})
        print(f"  act after the unload, {time.monotonic() - started:.0f} s: {text_of(reopened)}")
        failures += expect("the next act starts the server again", port_open() and not reopened.isError, True)
        frames = [block for block in reopened.content if block.type == "image"]
        failures += expect("and returns a frame", bool(frames), True)
        print("  close: " + text_of(await session.call_tool("close", {})))
    took = await until(lambda: not port_open(), 15)
    failures += expect("the server ends with the MCP", took is not None, True)
    return failures


async def run(*, rules_only: bool) -> int:
    print("the setting")
    failures = setting_rules()
    print("the MCP's half")
    failures += await mcp_rules()
    print("the server's half")
    failures += await server_rules()
    print("the local server")
    failures += forgets_a_server_that_stopped()
    if not rules_only:
        print(f"the real thing, idle time {IDLE_S:g} s, port {PORT}")
        failures += await the_real_thing()
    print("PASS" if not failures else f"FAIL: {failures}")
    return failures


if __name__ == "__main__":
    sys.exit(asyncio.run(run(rules_only="--rules" in sys.argv)))
