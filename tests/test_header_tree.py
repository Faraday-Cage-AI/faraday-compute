"""Check tree attention against actual independent next-token predictions."""

from dataclasses import replace
from random import Random

import pytest

from faraday_compute.header_scorer import DecoderHeaderScorer, _packs
from faraday_compute.header_tree import _tree_batches
from faraday_compute.quantity_scoring import HeaderQuery

pytestmark = pytest.mark.benchmark


def test_all_tree_batches_respect_token_and_context_bounds():
    rng = Random(18623)
    for limit in [7, 192, 644, 20480]:
        width = min(limit, 640)
        rows = []
        for i in range(5):
            prefix = [i] * rng.randrange(width)
            rows.append([prefix + [j] * rng.randint(1, width - len(prefix)) for j in range(62)])
        got = []
        for pack in _packs(rows, True, limit):
            for batch in _tree_batches(pack, limit):
                assert max(len(t[0]) for t in batch) * len(batch) <= limit
                for tokens, positions, owners, ends in batch:
                    assert len(tokens) == len(positions) == len(owners) <= width
                    for branch, end in enumerate(ends, 1):
                        selected = [j for j in range(end + 1) if owners[j] in (0, branch)]
                        assert [positions[j] for j in selected] == list(range(len(selected)))
                        got.append([tokens[j] for j in selected])
        assert got == sum(rows, [])


@pytest.mark.parametrize("family", ["qwen3", "llama"])
@pytest.mark.parametrize("depth", [None, 1])
def test_disjoint_branches_equal_independent_causal_prompts(offline_model_kernels, family, depth):
    import torch
    from transformers import LlamaConfig, LlamaForCausalLM, Qwen3Config, Qwen3ForCausalLM

    config, model_class = (
        (LlamaConfig, LlamaForCausalLM) if family == "llama" else (Qwen3Config, Qwen3ForCausalLM)
    )
    spec = config(
        vocab_size=96,
        hidden_size=32,
        head_dim=8,
        intermediate_size=64,
        num_hidden_layers=2,
        num_attention_heads=4,
        num_key_value_heads=2,
        max_position_embeddings=1024,
        pad_token_id=0,
        eos_token_id=1,
        attn_implementation="sdpa",
    )
    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(309)
        model = model_class(spec).eval()

    class Tokenizer:
        pad_token_id = 0

        def apply_chat_template(self, messages, **kwargs):
            return messages[0]["content"] + " | " + messages[1]["content"] + "!"

        def __call__(self, texts, **kwargs):
            return {"input_ids": [[ord(c) % 90 + 2 for c in s] for s in texts]}

    names = ("ab", "xy", *[c * 61 for c in "abcdefghijkl"], "z", "ax")
    tasks = (
        HeaderQuery("first", names, "ABC"),
        HeaderQuery("different and longer", names[:3], "ABCD"),
        HeaderQuery("just one", ("ab",), "ABC"),
    )
    scorer = DecoderHeaderScorer(model, Tokenizer(), tree_attention=True, decoder_depth=depth)

    # The first two branches share a prefix. The longer ones do not fit with
    # all the others. Check the mask, not just a particular set of weights.
    def check(module, args, kw):
        assert not kw["use_cache"]
        visible = kw["attention_mask"]
        positions = kw["position_ids"]
        assert visible.dtype == torch.bool and visible.ndim == 4
        assert visible.shape[1] == 1 and visible.equal(visible.tril())
        assert torch.all(visible.any(-1))
        assert positions.shape == kw["input_ids"].shape
        if positions[0, 0] == 0 and positions.shape[1] > 20:
            for row, mask in zip(positions, visible[:, 0], strict=True):
                for end in (row[1:] > 0).nonzero().flatten() + 1:
                    assert row[mask[end]].tolist() == list(range(row[end].item() + 1))

    hook = model.model.register_forward_pre_hook(check, with_kwargs=True)
    try:
        got = scorer.score_many(tasks)
        split = replace(scorer, max_batch_tokens=370).score_many(tasks)
    finally:
        hook.remove()
    ordinary = replace(scorer, tree_attention=False, reuse_prefix=False).score_many(tasks)
    for query, actual, small, reference in zip(tasks, got, split, ordinary, strict=True):
        assert tuple(actual) == tuple(small) == query.names
        for name in query.names:
            assert actual[name] == pytest.approx(reference[name], abs=1e-5)
            assert small[name] == pytest.approx(reference[name], abs=1e-5)
    other = replace(tasks[0], names=("bad neighbor", *names[1:]))
    changed = scorer.score_many((other, *tasks[1:]))
    for name in names[1:]:
        assert changed[0][name] == pytest.approx(got[0][name], abs=1e-5)
    for opts in ({"reuse_prefix": False}, {"bucket_by_length": True}, {"tree_attention": 1}):
        with pytest.raises(ValueError, match="Tree scoring|tree_attention"):
            replace(scorer, **opts).score_many(tasks)
    spec._attn_implementation = "eager"
    with pytest.raises(ValueError, match="full SDPA"):
        scorer.score_many(tasks)
