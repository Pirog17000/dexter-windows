"""Frees the GPU when nobody uses the model.

The model takes about 2.6 GB of video memory for as long as its server runs. Two halves end that after
DEXTER_IDLE_S seconds without use, 300 unless set, and 0 turns both off:

  * the MCP closes a session that no tool call has touched for that long, which also drops its connection;
  * the server stops once no client is connected and it is that long since a client came or the model was called.

The server decides for itself because several MCPs, one per Claude Code window, may share it. The next act finds
no server and starts one, as the first act did.
"""

import logging
import os
import time
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager

import anyio

IDLE_VARIABLE = "DEXTER_IDLE_S"
DEFAULT_IDLE_S = 300.0
MIN_POLL_S, MAX_POLL_S = 0.2, 5.0

log = logging.getLogger(__name__)


def idle_seconds(text: str | None = None) -> float:
    """The idle time allowed, from `text` or the environment. 0 means the model is never unloaded."""
    text = os.environ.get(IDLE_VARIABLE) if text is None else text
    if text is None or not text.strip():
        return DEFAULT_IDLE_S
    try:
        seconds = float(text)
    except ValueError:
        seconds = -1.0
    if not 0 <= seconds < float("inf"):
        raise ValueError(f"{IDLE_VARIABLE} is {text!r}. It takes a number of seconds, and 0 keeps the model loaded.")
    return seconds


def poll_seconds(idle_s: float) -> float:
    return min(MAX_POLL_S, max(MIN_POLL_S, idle_s / 10))


def shown(seconds: float) -> str:
    minutes = seconds / 60
    if minutes >= 1 and minutes == int(minutes):
        return f"{int(minutes)} min"
    return f"{seconds:g} s"


class Quiet:
    """How long it has been since something last happened."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.last = clock()

    def touch(self) -> None:
        self.last = self.clock()

    def lasted(self) -> float:
        return self.clock() - self.last


# ---- the server's half


def count_model_calls(runner, quiet: Quiet) -> None:
    """Makes each model call of `runner` count as use, when it starts and when it ends."""
    fire = runner.fire

    async def counted(item):
        quiet.touch()
        try:
            return await fire(item)
        finally:
            quiet.touch()

    runner.fire = counted


async def stop_when_idle(server, quiet: Quiet, idle_s: float, sleep=anyio.sleep) -> None:
    """Stops `server`, an upstream SessionServer, once it is idle. Returns after that, or when it stopped already."""
    poll_s = poll_seconds(idle_s)
    connected = False
    while not server.stopped.done():
        if server.clients and not connected:
            quiet.touch()
        connected = bool(server.clients)
        # A connected client is a held session. Its MCP closes it when it idles, and the quiet time, which runs
        # from the last model call and not from that closing, is then over already.
        if not connected and quiet.lasted() >= idle_s:
            log.info("no client, and no model call for %s: stopping, which frees the GPU", shown(idle_s))
            server.stop()
            return
        await sleep(poll_s)


# ---- the MCP's half


class IdleSessions:
    """Closes the session of an upstream MCP App once no tool call has touched it for `idle_s`."""

    def __init__(self, app, idle_s: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.app = app
        self.idle_s = idle_s
        self.quiet = Quiet(clock)
        self.in_flight = 0
        self.gate = anyio.Lock()
        self.inner: Callable[..., Awaitable] = app.call_tool
        app.call_tool = self.call_tool

    async def call_tool(self, name: str, arguments: dict, ask):
        # The gate is held only while an idle session is being closed, so a call never meets a half-closed one.
        async with self.gate:
            self.in_flight += 1
        try:
            return await self.inner(name, arguments, ask)
        finally:
            self.in_flight -= 1
            self.quiet.touch()

    def idle_session(self) -> bool:
        tools = self.app.tools
        if self.in_flight or tools is None or not tools.host.held():
            return False
        with tools.host.guard:
            live = tools.host.live
        if live is not None and live.player.batch_active():
            self.quiet.touch()
            return False
        return self.quiet.lasted() >= self.idle_s

    def close_session(self) -> None:
        tools = self.app.tools
        played = tools.host.close()
        if played is not None:
            tools.on_closed(played)
        log.info("closed the session: no tool call for %s", shown(self.idle_s))

    async def check(self) -> bool:
        async with self.gate:
            if not self.idle_session():
                return False
            await anyio.to_thread.run_sync(self.close_session)
            return True

    async def watch(self) -> None:
        while True:
            await anyio.sleep(poll_seconds(self.idle_s))
            try:
                await self.check()
            except Exception:
                log.exception("closing the idle session failed")


def with_idle_watch(lifespan, idle: IdleSessions):
    """An MCP lifespan that runs `idle.watch` inside upstream's `lifespan`."""

    @asynccontextmanager
    async def watched(app):
        async with lifespan(app), anyio.create_task_group() as tasks:
            tasks.start_soon(idle.watch)
            try:
                yield
            finally:
                tasks.cancel_scope.cancel()

    return watched
