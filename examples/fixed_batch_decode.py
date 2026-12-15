"""Fixed-length greedy throughput probe for offline Qwen3 batches.

Use one immutable eval model and one stream per instance. Never share a
probe across users. This intentionally ignores EOS and generation processors
to measure a fixed number of output tokens. It is not a chat endpoint.
"""

import threading

import torch


class FixedBatchDecode:
    def __init__(self, model, *, batch, prompt, output, prefill_rows=4):
        cfg = model.config
        if (
            model.training
            or cfg.model_type != "qwen3"
            or set(cfg.layer_types or ()) != {"full_attention"}
            or cfg._attn_implementation != "sdpa"
            or (cfg.rope_parameters or {}).get("rope_type") != "default"
        ):
            raise ValueError(
                "Expected an eval-mode Qwen3 with SDPA, full attention and default RoPE"
            )
        if any(type(x) is not int or x < 1 for x in (batch, prompt, output, prefill_rows)):
            raise ValueError("Batch dimensions must be positive integers")
        if output < 2 or prompt + output > cfg.max_position_embeddings:
            raise ValueError("Use at least two output tokens within the context limit")
        self.model = model
        self.batch = batch
        self.prompt = prompt
        self.output = output
        self.prefill_rows = prefill_rows
        self.graph = None
        self._lock = threading.Lock()
        self.device = model.device
        self._stream = (
            torch.cuda.current_stream(self.device) if self.device.type == "cuda" else None
        )
        self.pos = torch.full((1,), prompt, device=self.device, dtype=torch.long)
        self.offsets = torch.arange(prompt + output, device=self.device)
        self.token = torch.zeros(batch, 1, device=self.device, dtype=torch.long)
        self.prefix = torch.zeros_like(self.token)
        shape = (batch, cfg.num_key_value_heads, prompt + output, cfg.head_dim)
        self.buffers = [
            tuple(torch.zeros(shape, dtype=model.dtype, device=self.device) for _ in range(2))
            for _ in model.model.layers
        ]

    def update(self, key, value, layer, **kwargs):
        """Transformers calls this once per layer with rotated keys."""
        k, v = self.buffers[layer]
        if self._prefill is not None:
            rows = self._prefill
            k[rows, :, : self.prompt].copy_(key)
            v[rows, :, : self.prompt].copy_(value)
            return key, value
        k.index_copy_(2, self.pos, key)
        v.index_copy_(2, self.pos, value)
        return k, v

    def _step(self):
        # All graph arguments reside in stable buffers, including the write
        # offset. The graph reads neither future slots nor left padding.
        position = self.pos - self.prefix
        mask = (self.offsets <= self.pos) & (self.offsets >= self.prefix)
        out = self.model(
            self.token,
            cache=self,
            use_cache=True,
            position_ids=position,
            attention_mask={"full_attention": mask[:, None, None, :]},
            logits_to_keep=1,
        )
        self.token.copy_(out.logits.argmax(-1))
        self.pos.add_(1)

    def _prefill_rows(self, ids, left):
        positions = self.offsets[: self.prompt]
        for i in range(0, self.batch, self.prefill_rows):
            rows = slice(i, min(i + self.prefill_rows, self.batch))
            self._prefill = rows
            mask = None
            p = positions[None, :]
            if left is not None:
                valid = positions >= self.prefix[rows]
                causal = positions[:, None] >= positions[None, :]
                mask = causal[None, None, :, :] & valid[:, None, None, :]
                p = (positions - self.prefix[rows]).clamp_min(0)
            out = self.model(
                ids[rows],
                position_ids=p,
                attention_mask={"full_attention": mask},
                cache=self,
                use_cache=True,
                logits_to_keep=1,
            )
            self.token[rows].copy_(out.logits.argmax(-1))
        self._prefill = None

    def _run(self, ids, left, after_prefill):
        if (
            ids.shape != (self.batch, self.prompt)
            or ids.dtype != torch.long
            or ids.device != self.device
        ):
            raise ValueError("Unexpected input shape, dtype or device")
        if self.model.training or (
            self._stream is not None and torch.cuda.current_stream(self.device) != self._stream
        ):
            raise ValueError("Use the original execution stream and eval model")
        if left is None:
            self.prefix.zero_()
        elif (
            left.shape != (self.batch,)
            or left.dtype != torch.long
            or left.device != self.device
            or (left < 0).any()
            or (left >= self.prompt).any()
        ):
            raise ValueError("Expected a valid left padding length per row")
        else:
            self.prefix.copy_(left[:, None])
        self.pos.fill_(self.prompt)
        self._prefill_rows(ids, left)
        output = ids.new_empty((self.batch, self.output))
        output[:, :1].copy_(self.token)
        if after_prefill is not None:
            after_prefill()
        for j in range(1, self.output):
            if self.graph is not None:
                self.graph.replay()
            else:
                self._step()
            output[:, j : j + 1].copy_(self.token)
        return output

    @torch.inference_mode()
    def generate(self, ids, *, left=None, after_prefill=None):
        """Return just the generated IDs. Inputs may have left padding."""
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("This probe is already running")
        try:
            return self._run(ids, left, after_prefill)
        finally:
            self._lock.release()

    @torch.inference_mode()
    def capture(self):
        """Optional one-token graph. Call once before measuring on CUDA."""
        if self._stream is None or self._stream != torch.cuda.current_stream(self.device):
            raise ValueError("Capture requires the original CUDA stream")
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("This probe is already running")
        try:
            if self.graph is not None:
                raise ValueError("Graph already captured")
            self._prefill = None
            stream = torch.cuda.Stream(device=self.device)
            stream.wait_stream(self._stream)
            with torch.cuda.stream(stream):
                for _ in range(3):
                    self.pos.fill_(self.prompt)
                    self._step()
                self.pos.fill_(self.prompt)
                graph = torch.cuda.CUDAGraph()
                with torch.cuda.graph(graph, stream=stream):
                    self._step()
            self._stream.wait_stream(stream)
            self.graph = graph
        finally:
            self._lock.release()
