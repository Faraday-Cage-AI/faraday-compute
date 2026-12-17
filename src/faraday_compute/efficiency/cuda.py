"""Full-vocabulary greedy decoding for an isolated CUDA worker."""

from .plan import Streams, padded


class Cuda:
    def __init__(self, model):
        self.model = model

    def decode(self, rows, block, pad, eos, maximum, cache):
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
                initial = torch.tensor([rows[block.indices[0]][:prefix]], device=device)
                past = model.model(input_ids=initial, use_cache=True, return_dict=True).cache
                past.batch_repeat_interleave(batch)
            cols = torch.arange(ids.shape[1] + prefix, device=device)
            mask = ((cols < prefix) | (cols >= gaps + prefix)).long()
            streams = Streams(block, eos)
            for step in range(maximum):
                positions = mask.cumsum(-1).sub_(1).clamp_min_(0)
                res = model(
                    input_ids=ids,
                    attention_mask=mask,
                    position_ids=positions[:, -ids.shape[1] :],
                    cache=past,
                    use_cache=cache,
                    logits_to_keep=1,
                    return_dict=True,
                )
                tokens = res.logits[:, -1, :].argmax(-1)
                keep = streams.advance(tokens.tolist())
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
