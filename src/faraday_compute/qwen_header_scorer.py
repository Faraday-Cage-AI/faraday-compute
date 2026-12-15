"""Local, evaluation-only Qwen3 scorer for quantity_scoring.suggest_columns."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class QwenHeaderScorer:
    """One loaded, trusted Qwen3 causal LM and its matching tokenizer on one device.

    Requires a Transformers runtime with the cache argument and cache batch
    expansion. The caller owns model placement and serialization of inference.
    Cache state is local to one batch and never reused across files.
    """

    model: object
    tokenizer: object
    reuse_prefix: bool = True

    def __call__(self, instruction, names, codes):
        import torch

        model = self.model
        if (
            model.config.model_type != "qwen3"
            or model.training
            or type(self.reuse_prefix) is not bool
        ):
            raise ValueError("Use a Qwen3 model in evaluation mode and a boolean cache setting")
        if (
            type(names) is not tuple
            or not 1 <= len(names) <= 128
            or any(type(name) is not str or not 1 <= len(name) <= 64 for name in names)
            or len(set(names)) != len(names)
            or type(instruction) is not str
            or not 1 <= len(instruction) <= 1024
            or codes not in ("ABC", "ABCD")
        ):
            raise ValueError("Invalid classification input")

        tokenizer = self.tokenizer
        options = dict(add_special_tokens=False, return_attention_mask=False)
        tokens = tokenizer(list(codes), **options)["input_ids"]
        if (
            len(tokens) != len(codes)
            or any(len(x) != 1 for x in tokens)
            or len({x[0] for x in tokens}) != len(codes)
        ):
            raise ValueError("Each letter must encode to a distinct single token")
        rendered = [
            tokenizer.apply_chat_template(
                [
                    {"role": "system", "content": instruction},
                    {"role": "user", "content": name},
                ],
                tokenize=False,
                add_generation_prompt=True,
                enable_thinking=False,
            )
            for name in names
        ]
        rows = tokenizer(rendered, **options)["input_ids"]
        if (
            len(rows) != len(names)
            or any(not 1 <= len(row) <= 640 for row in rows)
            or len(set(map(tuple, rows))) != len(names)
            or tokenizer.pad_token_id is None
        ):
            raise ValueError("Invalid, duplicate or oversized tokenized column")

        output = model.get_output_embeddings()
        if output.bias is not None or output.weight.device != model.device:
            raise ValueError("Use an unsharded Qwen3 model with a bias-free output layer")
        with torch.inference_mode():
            # Only these classification logits are needed. Avoid materializing
            # the entire vocabulary at every prompt position.
            indices = torch.tensor([x[0] for x in tokens], device=model.device)
            head = output.weight.index_select(0, indices).float()
            scores = []
            for start in range(0, len(rows), 32):
                scores.extend(self._batch(torch, rows[start : start + 32], head))
        return dict(zip(names, scores, strict=True))

    def _batch(self, torch, rows, head):
        device = self.model.device
        decoder = self.model.model
        common = 0
        lengths = [len(row) for row in rows]
        width = max(lengths)
        if self.reuse_prefix and len(rows) > 1:
            for column in zip(*rows, strict=False):
                if len(set(column)) != 1:
                    break
                common += 1
            common = min(common, min(lengths) - 1)
        args = {}
        if common:
            prefix = torch.tensor([rows[0][:common]], device=device)
            cache = decoder(input_ids=prefix, use_cache=True, return_dict=True).cache
            cache.batch_repeat_interleave(len(rows))
            args["cache"] = cache
        # The decoder is causal. Read the last real token before right padding,
        # even for the shortest suffix in a mixed-length batch.
        pad = self.tokenizer.pad_token_id
        suffix = torch.tensor(
            [row[common:] + [pad] * (width - len(row)) for row in rows], device=device
        )
        state = decoder(input_ids=suffix, use_cache=bool(common), return_dict=True, **args)
        batch = torch.arange(len(rows), device=device)
        positions = torch.tensor([n - common - 1 for n in lengths], device=device)
        last = state.last_hidden_state[batch, positions]
        return (last.float() @ head.T).cpu().tolist()
