# dexter-windows

Run [Dexter-1 0.8B](https://huggingface.co/SteelmanLabs/Dexter-1-0.8B) on Windows, locally, on your own GPU, and
hand it to Claude Code (or any MCP client) as a tool.

Dexter-1 is not a chat model. It is a small vision-language-action model for computer use: it looks at the screen
and moves the mouse, clicks, drags, scrolls and types. Its publisher,
[Steelman Labs](https://github.com/Steelman-Labs/dexter), ships the server for Linux and macOS and the client and
MCP for macOS only. This repository adds what Windows needs.

[Русская версия](README.ru.md)

> Unofficial. Not affiliated with Steelman Labs. Early: so far it has been run on one PC (Windows 10, RTX 3090).

## What is in here

- **A Windows client and MCP server.** Screen capture, mouse, keyboard, the window list and detection of your own
  hand on the mouse, all through WinAPI. Key combinations and typed text work whatever keyboard layout is active.
  Upstream's sources are fetched at a pinned commit and are not modified.
- **A faster start.** Upstream's loader spends over a minute drawing random weights that the checkpoint then
  overwrites. Skipping that takes the model load from **77 s to 3.4 s**, with every tensor bit-identical.
- **A replacement for the Triton kernels.** Qwen 3.5's linear attention is fast on Linux because of the Triton
  kernels of flash-linear-attention. Triton does not exist for Windows, and the fallback inside `transformers`
  walks every chunk row by row in Python. [`fast_attention.py`](win/dexter_win/fast_attention.py) computes the same
  gated delta rule in plain PyTorch, with one batched triangular solve in place of that loop. A model step goes
  from **474 ms to 147 ms**; the model's outputs differ from the fallback by about 1e-4.
- **A launcher in bare assembly.** [`dexter.exe`](launcher/dexter.asm) is 4096 bytes of MASM x64. It imports
  kernel32 and nothing else, has no C runtime, and ties the Python process to itself with a job object, so nothing
  is left running when it exits.
- **Video memory given back.** The model takes about 2.6 GB of it. After 5 minutes without use the session is
  closed and the server stops; the next `act` starts it again.
- **A one-command installer** that keeps everything inside this folder.

Measured on an RTX 3090:

| | upstream code path on Windows | this repository |
|---|---|---|
| Model load | 77 s | 3.4 s |
| One model step | 474 ms | 147 ms |
| First `act` from Claude Code (server start and load) | 110 s | 16 s |
| Client to server round trip, median | 498 ms | 160 ms |

The model card asks for a step about every 133 ms and says slower steps cost accuracy, which is why this matters.

## Requirements

- 64-bit Windows 10 or 11
- An NVIDIA GPU with a current driver. The model takes about 2.6 GB of video memory.
- [git](https://git-scm.com/) and [uv](https://docs.astral.sh/uv/) on `PATH`
- About 16 GB of disk space, and about 9 GB of downloads

Python is not needed beforehand: uv fetches its own 3.13. Visual Studio is not needed either: `dexter.exe` is in
the repository. If you would rather not trust a binary, `launcher\build.cmd` rebuilds it from the source; the
link is deterministic, so the same MSVC toolset gives the same bytes.

## Install

```powershell
git clone https://github.com/Pirog17000/dexter-windows
cd dexter-windows
powershell -ExecutionPolicy Bypass -File install.ps1
```

The installer clones upstream at a pinned commit into `repo\`, builds a Python environment in `env\`, installs
PyTorch with CUDA 12.8, downloads the weights into `hf\` and checks that the launcher starts. Running it again is
safe. Pass `-TorchIndex https://download.pytorch.org/whl/cpu` for a CPU-only install; it works but is far too slow
for real use.

Pick the folder before you install. Paths are written into the environment, so after moving the folder run
`install.ps1` again.

## Use it from Claude Code

```powershell
claude mcp add --scope user dexter -- "C:\path\to\dexter-windows\dexter.exe" mcp
```

or let the installer do it: `install.ps1 -RegisterClaude`. Start a new Claude Code session and ask it to do
something on your screen. Claude gets three tools, `act`, `close` and `setup`. The first `act` starts the model
server by itself, which takes about 15 seconds, and the server stops when the MCP process ends.

The model does not stay on the GPU for as long as Claude Code is open. A session that no tool call has touched for
5 minutes is closed, and the server stops once nobody is connected and the model has not been called for that
long. The next `act` opens a new session and loads the model again, in the same 15 seconds. To change the time,
set `DEXTER_IDLE_S` to a number of seconds, and to `0` to keep the model loaded:

```powershell
claude mcp add --scope user dexter -e DEXTER_IDLE_S=900 -- "C:\path\to\dexter-windows\dexter.exe" mcp
```

Any other MCP client works the same way over stdio:

```json
{
  "mcpServers": {
    "dexter": { "command": "C:\\path\\to\\dexter-windows\\dexter.exe", "args": ["mcp"] }
  }
}
```

Remove it from Claude Code with `claude mcp remove dexter -s user`.

## Run the server by itself

```powershell
.\dexter.exe serve
```

It listens on `ws://127.0.0.1:8766/ws` and speaks upstream's protocol.

| Option | Environment variable | Default | |
|---|---|---|---|
| `--port` | `DEXTER_PORT` | `8766` | Also read by the MCP, so set the variable to move both. |
| `--device` | `DEXTER_DEVICE` | `cuda:0` | Any torch device. |
| `--attention` | `DEXTER_ATTENTION` | `fast` | `stock` switches back to the fallback inside transformers. |
| `--idle-exit-s` | `DEXTER_IDLE_S` | `300` | Stop after this many seconds with no client and no model call. `0` never stops. The MCP reads the variable too, and closes a session unused for that long. |
| `--host` | | `127.0.0.1` | |
| | `DEXTER_SERVER_URL` | | Makes the MCP use a server that is already running somewhere instead of starting one. |

If your antivirus dislikes a tiny unsigned executable, the launcher can be skipped:
`env\Scripts\python.exe -I -m dexter_win.mcp` and `env\Scripts\python.exe -I -m dexter_win.serve` do the same.

## Limits

- The model is given the real mouse and keyboard. It moves your pointer and types into whatever has focus. Take
  the mouse and it stops; watch it while it works.
- It sees a view of at most 1512x982 pixels, and that view must lie inside the primary display. Larger windows are
  cropped around their centre. Other monitors are listed but not driven.
- Windows blocks input into windows of programs that run as administrator, and hides UAC prompts and the lock
  screen from capture.
- It is a 0.8B model, and it shows. In live runs in Firefox it switched browser tabs 4 times out of 4, opened two
  Reddit threads by their titles and used the browser's Back button. Asked for a card by a long Russian title, it
  clicked the neighbouring card, twice. Three times it moved to the target and never pressed, until the 15 s
  timeout. "Scroll down" did not scroll, and the planner turned the wheel itself. What helps: name a target by
  short visible Latin text, give one target per instruction, and look at the frame after each step.
- Tested so far, on one PC: an install into a clean folder, the full chain from MCP to model to click on a drawn
  screen with a recording mouse (`win\tests\check_model.py`), and those live runs. Reports are welcome.
- 147 ms a step is still a little above the 133 ms the model was trained for.

## Check an install

```powershell
env\Scripts\python.exe -I win\tests\check_model.py
```

runs the whole chain (launcher, MCP, server, model) against a drawn screen. It opens no window and touches neither
your mouse nor your keyboard. `win\tests\bench_model.py` times a model step phase by phase and compares the fast
attention kernel with the stock one. `win\tests\check_idle.py` leaves a session alone with a 12 second idle time
and checks that the video memory comes back and that the next `act` loads the model again.
`win\tests\check_desktop.py` checks the WinAPI layer and does move the real pointer for a moment.

## How it is put together

```
dexter.exe            launcher, MASM x64: sets the environment, starts env\Scripts\python.exe in a job object
launcher\             its source and build script
win\dexter_win\
    serve.py          model server entry: Windows-safe signals and temp files, fast load, fast attention
    fast_attention.py the gated delta rule without Triton
    desktop.py        capture (GDI), input (SendInput), mouse hook, windows, all via ctypes
    client.py         plugs desktop.py into upstream's session code
    mcp.py            MCP entry: upstream's server and tools over the Windows backend
install.ps1           fetches upstream and the weights, builds env\
```

### Reproduce Windows input cleanup without desktop input

Run the test from the installation folder.

```powershell
.\env\Scripts\python.exe -I .\win	ests	est_partial_input.py
```

The test substitutes a recording SendInput function. One case accepts a move
and a left-button press from a three-event batch, then rejects the last
event. Cleanup must send the left-button release. Other cases cover retrying
a partially accepted cleanup, a partial double-click, and an interrupted drag.
If Windows rejects a release, the client keeps the button marked as held so
a later cleanup can retry it.


Upstream is pinned to commit `92e4d53` (v0.1.0), because the port patches names inside its modules at run time.

## License

Apache License 2.0, the same as Dexter-1 and its sources. See [NOTICE](NOTICE) for what comes from where.
