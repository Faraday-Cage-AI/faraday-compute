"""Full-vocabulary greedy decoding for an isolated CUDA worker."""

from .plan import Streams, padded


class Cuda:
    def __init__(self, model, head=None):
        self.model = model
        self.head = head

    def decode(self, rows, block, pad, eos, maximum, cache, *, prefill=None):
        if self.head and (maximum != 1 or prefill is None):
            raise ValueError("Expected one classifier token with a label selection")
        import torch

        model = self.model
        device = model.device
        with torch.inference_mode():
            past = None
            ids = torch.tensor(padded(rows, block, pad), device=device)
            batch = ids.shape[0]
            gaps = torch.tensor(block.padding, device=device)[:, None]
            prefix = block.prefix
            if prefix:
                initial = torch.tensor(block.initial(rows), device=device)
                past = model.model(input_ids=initial, use_cache=True, return_dict=True).cache
                if block.sources:
                    past.batch_select_indices(torch.tensor(block.sources, device=device))
                else:
                    past.batch_repeat_interleave(batch)
            cols = torch.arange(ids.shape[1] + prefix, device=device)
            mask = ((cols < prefix) | (cols >= gaps + prefix)).long()
            streams = Streams(block, eos)
            for step in range(maximum):
                positions = mask.cumsum(-1).sub_(1).clamp_min_(0)
                captured = []
                handle = None
                if step == 0 and prefill is not None:
                    # Capture the exact input to the Qwen unembedding. Avoid
                    # materializing the full sequence at every hidden layer.
                    handle = model.get_output_embeddings().register_forward_pre_hook(
                        lambda module, args, out=captured: out.append(args[0][:, -1, :])
                    )
                try:
                    res = model(
                        input_ids=ids,
                        attention_mask=mask,
                        position_ids=positions[:, -ids.shape[1] :],
                        cache=past,
                        use_cache=cache,
                        logits_to_keep=1,
                        return_dict=True,
                    )
                finally:
                    if handle is not None:
                        handle.remove()
                logits = res.logits[:, -1, :]
                if handle is not None:
                    (hidden,) = captured
                    logits = prefill(hidden, logits, block.indices)
                tokens = logits.argmax(-1)
                values = tokens.tolist()
                keep = streams.advance([self.head.ids[i] for i in values] if self.head else values)
                if keep == [] or step + 1 == maximum:
                    break
                past = res.cache if cache else None
                if keep is not None:
                    index = torch.tensor(keep, device=device)
                    mask = mask.index_select(0, index)
                    tokens = tokens.index_select(0, index)
                    if cache:
                        past.batch_select_indices(index)
                    else:
                        ids = ids.index_select(0, index)
                ids = tokens[:, None] if cache else torch.cat([ids, tokens[:, None]], dim=1)
                mask = torch.nn.functional.pad(mask, (0, 1), value=1)
            return streams.answers
