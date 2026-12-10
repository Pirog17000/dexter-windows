"""The Dexter-1 model server on Windows: upstream's server, started in a way Windows allows.

Upstream's `dexter-server serve` stops on two things here: asyncio has no add_signal_handler on Windows, and the
checkpoint config is read back from a temporary file that Windows keeps locked while it is open. A third stops it
on most PCs: it symlinks the weights, which Windows allows only with Developer Mode on or as administrator.

Two things are also made faster, neither changing what the model computes: the weights are not drawn at random
before the checkpoint overwrites them, and linear attention runs on dexter_win.fast_attention.
"""

import asyncio
import functools
import json
import logging
import os
import shutil
import signal
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import click

import dexter_win
from dexter_win import HOST, PORT, PORT_VARIABLE, idle

DEFAULT_DEVICE = "cuda:0"
FAST, STOCK = "fast", "stock"


class ReopenableTempfile:
    """tempfile, with files another open() can read by name while they are still open."""

    NamedTemporaryFile = staticmethod(functools.partial(tempfile.NamedTemporaryFile, delete_on_close=False))


def allow_config_reread() -> None:
    from dexter_model import policy  # noqa: PLC0415

    policy.tempfile = ReopenableTempfile


def place(target: Path, link: Path) -> str:
    """Makes `link` stand for `target` the cheapest way this account and disk allow. Returns which way."""
    for way, make in (("symlink", link.symlink_to), ("hard link", link.hardlink_to)):
        try:
            make(target)
        except OSError:
            continue
        return way
    shutil.copyfile(target, link)
    return "copy"


@contextmanager
def loadable_checkpoint(model_dir: Path) -> Iterator[Path]:
    """Upstream's loadable_checkpoint, with weights placed by `place` instead of always symlinked.

    The scratch folder sits in <home>\\state, on the disk that holds the weights, so a hard link can be made.
    """
    from dexter_server import runner as upstream  # noqa: PLC0415

    source = model_dir / upstream.PRETRAINED_DIR
    config = json.loads((source / upstream.CONFIG_FILE).read_text())
    config["vlm_model_name"] = str((model_dir / upstream.PROCESSOR_DIR).resolve())
    config["load_vlm_weights"] = False
    state = dexter_win.home() / "state"
    state.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="dexter_checkpoint_", dir=state) as scratch:
        pretrained = Path(scratch) / upstream.PRETRAINED_DIR
        pretrained.mkdir()
        ways = set()
        for file in upstream.PRETRAINED_FILES:
            if file != upstream.CONFIG_FILE:
                ways.add(place((source / file).resolve(), pretrained / file))
        (pretrained / upstream.CONFIG_FILE).write_text(json.dumps(config))
        logging.getLogger(__name__).info("checkpoint files placed by: %s", ", ".join(sorted(ways)))
        yield Path(scratch)


def load_runner(device: str, attention: str):
    """Upstream's loader, minus the random initialisation it spends over a minute on.

    Skipping it leaves nothing uninitialised: upstream refuses a checkpoint that does not hold every weight of
    the model (GuiVLAPolicy._load_as_safetensor), so each one is overwritten.
    """
    from dexter_server import runner as upstream_runner  # noqa: PLC0415
    from dexter_server import server as upstream  # noqa: PLC0415
    from transformers.initialization import no_init_weights  # noqa: PLC0415

    from dexter_win import fast_attention  # noqa: PLC0415

    upstream_runner.loadable_checkpoint = loadable_checkpoint
    model_dir = upstream_runner.download_model_dir()
    with no_init_weights():
        runner = upstream.load_runner(model_dir, device)
    if attention == FAST:
        swapped = fast_attention.install(runner.backend.policy.model)
        upstream.process_log.info("linear attention: the fast kernel in %d layers", swapped)
    return runner


async def serve_until_stopped(runner, key: str | None, host: str, port: int, idle_s: float = 0.0) -> None:
    from dexter_server.config import WEBSOCKET_ROUTE  # noqa: PLC0415
    from dexter_server.server import SessionServer, process_log  # noqa: PLC0415

    server = SessionServer(runner, key)
    loop = asyncio.get_running_loop()
    for stop_signal in (signal.SIGINT, signal.SIGTERM, signal.SIGBREAK):
        signal.signal(stop_signal, lambda *_: loop.call_soon_threadsafe(server.stop))
    keyed = "with a key" if key else "without a key"
    stays = f"stops after {idle.shown(idle_s)} without use" if idle_s else "stays until stopped"
    quiet = idle.Quiet()
    idle.count_model_calls(runner, quiet)

    def opened() -> None:
        quiet.touch()
        process_log.info("serving on ws://%s:%d%s, %s, %s", host, port, WEBSOCKET_ROUTE, keyed, stays)

    watch = asyncio.create_task(idle.stop_when_idle(server, quiet, idle_s)) if idle_s else None
    try:
        await server.run(host, port, opened)
    finally:
        if watch is not None:
            watch.cancel()


@click.command()
@click.option("--host", default=HOST, show_default=True)
@click.option("--port", default=PORT, show_default=True, type=click.IntRange(1, 65535), envvar=PORT_VARIABLE)
@click.option(
    "--device",
    default=DEFAULT_DEVICE,
    show_default=True,
    envvar="DEXTER_DEVICE",
    help="A torch device, such as cuda:0 or cpu.",
)
@click.option(
    "--attention",
    default=FAST,
    show_default=True,
    type=click.Choice([FAST, STOCK]),
    envvar="DEXTER_ATTENTION",
    help="The linear-attention kernel: this package's, or the slow one built into transformers.",
)
@click.option(
    "--idle-exit-s",
    default=None,
    type=click.FloatRange(min=0),
    help=f"Stop after this many seconds with no client and no model call. 0 never stops. "
    f"[default: {idle.IDLE_VARIABLE}, or {idle.DEFAULT_IDLE_S:g}]",
)
def main(host: str, port: int, device: str, attention: str, idle_exit_s: float | None) -> None:
    dexter_win.use_install_folder()
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    from dexter_server.config import LOG_FORMAT  # noqa: PLC0415

    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format=LOG_FORMAT, force=True)
    logging.getLogger("websockets").setLevel(logging.WARNING)
    allow_config_reread()
    from dexter_server import server as upstream  # noqa: PLC0415
    from dexter_server.runner import ModelDirError  # noqa: PLC0415

    key = upstream.read_key()
    try:
        idle_s = idle.idle_seconds() if idle_exit_s is None else idle_exit_s
    except ValueError as error:
        raise click.ClickException(str(error)) from error
    try:
        runner = load_runner(device, attention)
    except ModelDirError as error:
        raise click.ClickException(str(error)) from error
    upstream.process_log.info("loaded the model on %s", device)
    asyncio.run(serve_until_stopped(runner, key, host, port, idle_s))


if __name__ == "__main__":
    main()
