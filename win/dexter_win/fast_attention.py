"""A faster gated delta rule for Qwen 3.5's linear-attention layers, in plain PyTorch.

On Linux the server uses the Triton kernels of flash-linear-attention. Those do not exist for Windows, and the
fallback inside transformers walks every chunk row by row in Python: about 11 000 tiny GPU calls per model step,
0.4 s on an RTX 3090. This computes the same thing with two changes that do not alter the math:

  * the row-by-row loop builds the inverse of a unit lower-triangular matrix, so one batched triangular solve
    replaces it;
  * the chunk length is a free choice of the algorithm, so longer chunks mean fewer trips through Python.

It works in float32 throughout, where the fallback drifts into bfloat16 under autocast.
"""

import torch
import torch.nn.functional as F

DEFAULT_CHUNK = 128


def l2norm(x: torch.Tensor, eps: float = 1e-6) -> torch.Tensor:
    return x * torch.rsqrt((x * x).sum(dim=-1, keepdim=True) + eps)


def chunk_gated_delta_rule(
    query,
    key,
    value,
    g,
    beta,
    chunk_size=None,
    initial_state=None,
    output_final_state=False,
    use_qk_l2norm_in_kernel=False,
    *,
    chunk: int = DEFAULT_CHUNK,
):
    """Same call and same result as transformers' torch_chunk_gated_delta_rule. `chunk_size` is ignored: the
    layer always asks for 64, and `chunk` is what this kernel uses."""
    initial_dtype = query.dtype
    with torch.autocast(query.device.type, enabled=False):
        query, key, value, beta, g = (x.transpose(1, 2).contiguous().float() for x in (query, key, value, beta, g))
        if use_qk_l2norm_in_kernel:
            query, key = l2norm(query), l2norm(key)
        batch, heads, length, key_dim = key.shape
        value_dim = value.shape[-1]
        size = min(chunk, length)
        pad = (-length) % size
        if pad:
            query, key, value = (F.pad(x, (0, 0, 0, pad)) for x in (query, key, value))
            beta, g = F.pad(beta, (0, pad)), F.pad(g, (0, pad))
        chunks = (length + pad) // size
        query = query * key_dim**-0.5

        def chunked(x: torch.Tensor) -> torch.Tensor:
            return x.reshape(batch, heads, chunks, size, x.shape[-1])

        value_beta = chunked(value * beta.unsqueeze(-1))
        key_beta = chunked(key * beta.unsqueeze(-1))
        query, key = chunked(query), chunked(key)
        g = g.reshape(batch, heads, chunks, size).cumsum(dim=-1)
        decay = (g.unsqueeze(-1) - g.unsqueeze(-2)).tril().exp().tril()

        # (I + L)^-1, where L is the strictly lower part of the decayed key overlaps.
        system = ((key_beta @ key.transpose(-1, -2)) * decay).tril(-1)
        system.diagonal(dim1=-2, dim2=-1).fill_(1.0)
        identity = torch.eye(size, dtype=system.dtype, device=system.device).expand_as(system)
        mixing = torch.linalg.solve_triangular(system, identity, upper=False, unitriangular=True)

        value_mixed = mixing @ value_beta
        key_decayed = mixing @ (key_beta * g.exp().unsqueeze(-1))
        local = ((query @ key.transpose(-1, -2)) * decay).tril()
        readers = torch.cat([key_decayed, query * g.exp().unsqueeze(-1)], dim=-2).unbind(2)
        last = g[..., -1]
        carry = (key * (last.unsqueeze(-1) - g).exp().unsqueeze(-1)).transpose(-1, -2).unbind(2)
        fade = last.exp()[..., None, None].unbind(2)
        value_mixed, local = value_mixed.unbind(2), local.unbind(2)

        state = (
            torch.zeros(batch, heads, key_dim, value_dim, dtype=value.dtype, device=value.device)
            if initial_state is None
            else initial_state.to(value)
        )
        outputs = []
        for index in range(chunks):
            read = readers[index] @ state
            fresh = value_mixed[index] - read[:, :, :size]
            outputs.append(read[:, :, size:] + local[index] @ fresh)
            state = state * fade[index] + carry[index] @ fresh
        output = torch.stack(outputs, dim=2).reshape(batch, heads, chunks * size, value_dim)[:, :, :length]
    return output.transpose(1, 2).contiguous().to(initial_dtype), (state if output_final_state else None)


def install(model: torch.nn.Module, chunk: int = DEFAULT_CHUNK) -> int:
    """Gives every linear-attention layer that still runs transformers' fallback this kernel. Returns how many."""
    from transformers.models.qwen3_5 import modeling_qwen3_5 as qwen  # noqa: PLC0415

    def kernel(*args, **kwargs):
        return chunk_gated_delta_rule(*args, **kwargs, chunk=chunk)

    swapped = 0
    for module in model.modules():
        if getattr(module, "chunk_gated_delta_rule", None) is qwen.torch_chunk_gated_delta_rule:
            module.chunk_gated_delta_rule = kernel
            swapped += 1
    return swapped
