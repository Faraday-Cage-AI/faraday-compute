"""The benchmark and the serving worker must preserve prompts, order and stopping."""

import pytest

from faraday_compute.efficiency.measure import measure
from faraday_compute.efficiency.plan import batches, padded


def test_layout_preserves_order_and_duplicates():
    rows = [[1] * 20 + [n] * (n + 1) for n in [3, 1, 2, 0, 1, 3]] + [[2] * 22]
    for mode in ("off", "decode", "sorted", "prefix", "compact", "adaptive"):
        result = {}
        for block in batches(rows, 4, mode, limit=64):
            assert len(block.indices) <= 4
            tails = padded(rows, block, -1)
            assert (block.prefix + len(tails[0])) * len(tails) <= 64
            for i, t in zip(block.indices, tails, strict=True):
                assert i not in result
                result[i] = rows[block.indices[0]][: block.prefix] + [n for n in t if n != -1]
                assert len(rows[i]) > block.prefix
        assert [result[i] for i in range(len(rows))] == rows
    with pytest.raises(ValueError):
        list(batches(rows, 0, "prefix"))
    with pytest.raises(ValueError):
        list(batches(rows, 1, "prefix", limit=2))


def test_token_accounting():
    class Tok:
        pad_token_id = 0
        eos_token_id = 2

        def apply_chat_template(self, inputs, **kwargs):
            return [int(x[0]["content"]) for x in inputs]

        def __call__(self, rows, **kwargs):
            return {"input_ids": [[1] * 18 + [x] for x in rows]}

        def batch_decode(self, seq, **kwargs):
            return [str(i[0]) for i in seq]

    class Echo:
        def decode(self, rows, block, *args):
            return [[rows[i][-1], 2] for i in block.indices]

    m = measure(Echo(), Tok(), ["4", "6", "5"], 3, "prefix")
    assert m["prompt_tokens"] == 57
    assert m["batches"][0]["kv_reuse"] == 36
    assert [x["output"] for x in m["answers"]] == ["4", "6", "5"]
    assert all(x["stop"] for x in m["answers"])


def test_groupwise_packing_and_scales():
    torch = pytest.importorskip("torch")
    from faraday_compute.efficiency.precision import groups_of_64, symmetric

    x = torch.linspace(-2, 2, 128 * 16).reshape(16, 128)
    x[0] = 0
    weight, params = groups_of_64(x)
    assert tuple(weight.shape) == (16, 64) and tuple(params.shape) == (2, 16, 2)
    y = torch.stack([weight >> 4, weight % 16], -1).view(16, 2, 64).float()
    scale, mid = params.transpose(0, 1).float().unbind(dim=-1)
    assert torch.allclose(((y - 8) * scale[..., None] + mid[..., None]).view_as(x), x, atol=0.01)
    values, scales = symmetric(x)
    assert torch.allclose(values.float() * scales, x, atol=0.01)


@pytest.mark.parametrize("mode", ["decode", "prefix", "off", "compact", "adaptive"])
def test_decoder_agrees_with_model(offline_model_kernels, mode):
    torch = pytest.importorskip("torch")
    from transformers import Qwen3Config, Qwen3ForCausalLM

    from faraday_compute.efficiency.cuda import Cuda

    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(92)
        net = Qwen3ForCausalLM(
            Qwen3Config(
                vocab_size=128,
                hidden_size=32,
                head_dim=8,
                num_hidden_layers=2,
                num_attention_heads=4,
                num_key_value_heads=2,
                intermediate_size=64,
                pad_token_id=0,
                eos_token_id=None,
                attn_implementation="sdpa",
                use_cache=True,
            )
        ).eval()
    rows = [[14] * 20 + [i] * i for i in [4, 1, 5, 3]]
    decoded = {}
    for b in batches(rows, 4, mode):
        seqs = Cuda(net).decode(rows, b, 0, -1, 4, mode != "off")
        decoded.update(zip(b.indices, seqs, strict=True))
    for i, row in enumerate(rows):
        expected = net.generate(input_ids=torch.tensor([row]), do_sample=False, max_new_tokens=4)
        assert decoded[i] == expected[0, -4:].tolist()

    if mode in ("compact", "adaptive"):
        # Force early EOS on a subset and compare to the original untrimmed
        # token streams. This exercises a real Transformers cache on CPU too.
        eos = decoded[1][0]
        assert any(seq[0] != eos for seq in decoded.values())
        for block in batches(rows, 4, mode):
            seqs = Cuda(net).decode(rows, block, 0, eos, 4, True)
            for i, seq in zip(block.indices, seqs, strict=True):
                original = decoded[i]
                stop = original.index(eos) + 1 if eos in original else len(original)
                assert seq == original[:stop]


def test_compact_remaps_rows_on_successive_stops():
    from faraday_compute.efficiency.plan import Streams

    (block,) = batches([[1], [2], [3], [4]], 4, "compact")
    streams = Streams(block, eos=0)
    assert streams.advance([0, 8, 6, 4]) == [1, 2, 3]
    assert streams.advance([8, 0, 5]) == [0, 2]
    assert streams.advance([1, 2]) is None
    assert streams.advance([0, 0]) == []
    assert streams.answers == [[0], [8, 8, 1, 0], [6, 0], [4, 5, 2, 0]]

    (block,) = batches([[1], [2]], 2, "decode")
    streams = Streams(block, eos=0)
    assert streams.advance([0, 2]) is None
    assert streams.advance([1, 0]) == []
    assert streams.answers == [[0], [2, 0]]


def test_adaptive_limits_padding_and_only_shares_exact_tokens():
    rows = [[1] * 101, [1] * 20, [1] * 21, [2] * 22, [1] * 100]
    a, b = batches(rows, 8, "adaptive")
    assert a.indices == (1, 2, 3) and a.padding == (2, 1, 0) and a.prefix == 0
    assert b.indices == (4, 0) and b.prefix == 99
    assert a.compact and b.compact


def test_metal_compaction_keeps_the_correct_cache_after_successive_stops():
    mx = pytest.importorskip("mlx.core")
    qwen = pytest.importorskip("mlx_lm.models.qwen3")
    from faraday_compute.efficiency.metal import Metal

    mx.random.seed(145)
    model = qwen.Model(
        qwen.ModelArgs(
            model_type="qwen3",
            hidden_size=64,
            num_hidden_layers=2,
            intermediate_size=96,
            num_attention_heads=4,
            num_key_value_heads=2,
            head_dim=16,
            rms_norm_eps=1e-6,
            vocab_size=19,
            max_position_embeddings=128,
            rope_theta=10000,
            tie_word_embeddings=False,
        )
    )
    model.eval()
    runner = Metal(model)
    rows = [[3] * 18 + [i] * (1 + i % 6) for i in range(1, 17)]
    (block,) = batches(rows, 16, "adaptive")
    assert block.prefix == 18 and max(block.padding) == 5
    (single,) = batches([rows[0]], 1, "decode")
    control = [runner.decode([row], single, 0, -1, 8, True)[0] for row in rows]
    # Pick a stop ID with at least two different stop times and a survivor.
    eos = next(
        token
        for token in range(19)
        if len({seq.index(token) for seq in control if token in seq[:7]}) >= 2
        and any(token not in seq for seq in control)
    )
    actual = runner.decode(rows, block, 0, eos, 8, True)
    for i, answer in zip(block.indices, actual, strict=True):
        seq = control[i]
        assert answer == (seq[: seq.index(eos) + 1] if eos in seq else seq)
