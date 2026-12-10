"""Times one model step on this GPU, phase by phase, on a drawn 1366x768 frame. No screen, no mouse, no server.

Run: dexter.exe is not involved; use  env\\Scripts\\python.exe -I win\\tests\\bench_model.py  with HF_HOME set to <home>\\hf.
"""

import io
import os
import statistics
import sys
import time

from PIL import Image, ImageDraw

import dexter_win

os.environ["HF_HOME"] = str(dexter_win.home() / "hf")
os.environ["HF_HUB_OFFLINE"] = "1"

from dexter_win.serve import allow_config_reread  # noqa: E402

ROUNDS = 12


def drawn_jpeg() -> bytes:
    image = Image.new("RGB", (1366, 768), (0, 120, 215))
    draw = ImageDraw.Draw(image)
    draw.rectangle((180, 110, 1200, 620), fill=(240, 240, 240))
    draw.rectangle((1060, 560, 1170, 594), fill=(225, 225, 225), outline=(120, 120, 120))
    draw.text((1090, 568), "Apply", fill=(0, 0, 0))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=50)
    return buffer.getvalue()


def measure(runner, fire, label: str) -> dict:
    """Runs ROUNDS steps and returns the outputs of the last one."""
    rows, walls = [], []
    for _ in range(ROUNDS):
        began = time.perf_counter()
        frames, states = runner.read_fire(fire)
        batch = runner.backend.prepare_batch([frames], [states], [fire.task], obs_times_B=[fire.times])
        actions, timings, _raw, pointer, status = runner.backend.run_prepared(batch)
        walls.append((time.perf_counter() - began) * 1000)
        rows.append(timings)
    steady = rows[3:]
    phases = {key: round(statistics.median(row[key] for row in steady), 1) for key in steady[0]}
    print(f"{label}: wall median {statistics.median(walls[3:]):.1f} ms, max {max(walls[3:]):.1f}; {phases}")
    return {"actions": actions[0], "pointer": pointer[0], "status": status[0]}


def weights(runner) -> dict:
    model = runner.backend.policy
    named = list(model.named_parameters()) + [(f"buffer {name}", value) for name, value in model.named_buffers()]
    return {name: value.detach().clone() for name, value in named}


def main() -> int:
    allow_config_reread()
    import gc  # noqa: PLC0415

    import numpy as np  # noqa: PLC0415
    import torch  # noqa: PLC0415

    from dexter_model.episode import format_task_prompt  # noqa: PLC0415
    from dexter_server.config import CAPTURE_SIZES  # noqa: PLC0415
    from dexter_server.runner import ModelRunner, download_model_dir  # noqa: PLC0415
    from dexter_server.session import JpegFrame, build_probe  # noqa: PLC0415
    from dexter_win import fast_attention, serve  # noqa: PLC0415

    prompt = format_task_prompt('Click the "Apply" button', "pc", 1366, 768)

    started = time.perf_counter()
    runner = ModelRunner.load(download_model_dir(), "cuda:0", CAPTURE_SIZES)
    print(f"upstream load {time.perf_counter() - started:.1f} s")
    expected = weights(runner)
    fire = build_probe(runner.checkpoint, prompt, JpegFrame.read(drawn_jpeg()))
    reference = measure(runner, fire, "transformers fallback")
    del runner
    gc.collect()
    torch.cuda.empty_cache()

    started = time.perf_counter()
    runner = serve.load_runner("cuda:0", serve.STOCK)
    print(f"dexter_win load {time.perf_counter() - started:.1f} s")
    got = weights(runner)
    differing = [name for name in expected if name not in got or not torch.equal(expected[name], got[name])]
    extra = sorted(set(got) - set(expected))
    print(f"weights and buffers: {len(expected)} compared, {len(differing)} differ, {len(extra)} extra", differing[:8], extra[:8])
    del expected, got
    fire = build_probe(runner.checkpoint, prompt, JpegFrame.read(drawn_jpeg()))
    again = measure(runner, fire, "fallback after the dexter_win load")
    print("   max difference:", {key: float(np.abs(again[key] - reference[key]).max()) for key in again})

    model = runner.backend.policy.model
    layers = [m for m in model.modules() if hasattr(m, "chunk_gated_delta_rule")]
    print("linear-attention layers:", len(layers))
    for chunk in (128, 192, 256, 384, 512):
        for layer in layers:
            layer.chunk_gated_delta_rule = lambda *a, chunk=chunk, **k: fast_attention.chunk_gated_delta_rule(*a, **k, chunk=chunk)
        result = measure(runner, fire, f"fast kernel, chunk {chunk}")
        print("   max difference from the fallback:", {key: float(np.abs(result[key] - reference[key]).max()) for key in result},
              "pointer", [round(float(v), 4) for v in result["pointer"]])
    return 0 if not differing and not extra else 1


if __name__ == "__main__":
    sys.exit(main())
