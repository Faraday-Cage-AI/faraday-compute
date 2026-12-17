"""Optional Apple GPU integration. The training CPU suite runs independently."""

import pytest

from faraday_compute.efficiency.plan import batches


@pytest.mark.parametrize("grouped", [False, True])
def test_metal_compaction_keeps_the_correct_cache_after_successive_stops(grouped):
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
    if grouped:
        for j in range(1, len(rows), 2):
            rows[j][:18] = [12] * 18
    (block,) = batches(rows, 16, "grouped" if grouped else "adaptive")
    assert bool(block.sources) == grouped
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

    # Fit observations and the calibrated correction use the same original-row indices.
    import numpy as np

    from faraday_compute.efficiency.numeric import Calibration

    adjusted = Calibration(
        ("A",),
        (3, 4),
        (1,),
        0,
        np.zeros((2, 64), dtype=np.float32),
        np.array([-500, 500], dtype=np.float32),
    )
    hook = adjusted.bind([f"A {-1 if i % 2 else 1}" for i in range(len(rows))])
    seen = []

    def observe(hidden, scores, indices):
        seen.append(tuple(indices))
        return hook(hidden, scores, indices)

    changed = runner.decode(rows, block, 0, -1, 2, True, prefill=observe)
    assert seen == [tuple(block.indices)]
    assert [x[0] for x in changed] == [3 if i % 2 else 4 for i in block.indices]


def tiny_decoder(name):
    mx = pytest.importorskip("mlx.core")
    family = pytest.importorskip("mlx_lm.models." + name)

    mx.random.seed(219)
    options = dict(
        model_type=name,
        hidden_size=64,
        num_hidden_layers=1,
        intermediate_size=128,
        num_attention_heads=4,
        num_key_value_heads=2,
        head_dim=16,
        vocab_size=64,
        max_position_embeddings=128,
        rope_theta=10000,
        tie_word_embeddings=False,
    )
    if name == "qwen3":
        options.update(rms_norm_eps=1e-6)
    else:
        options.update(norm_eps=1e-5, hidden_act="relu2")
    net = family.Model(family.ModelArgs(**options))
    net.eval()
    return net


@pytest.mark.parametrize("name", ["qwen3", "nemotron"])
def test_field_kernel_preserve_positions_and_repeated_offsets(name):
    mx = pytest.importorskip("mlx.core")
    from faraday_compute.efficiency.field_kernel import metal

    net = tiny_decoder(name)
    rows = [[4, 8, 1, 3, 4, 8, 1, 0], [8, 8, 4, 1, 0, 0, 0, 0]]
    i, j = [0, 1, 1, 0, 1, 0], [6, 2, 2, 1, 0, 5]
    actual = metal(net, rows, i, j)
    expected = net.model(mx.array(rows))[mx.array(i), mx.array(j)]
    assert mx.allclose(actual, expected, rtol=1e-4, atol=2e-5).item()
    block = net.model.layers[0]
    x = net.model.embed_tokens(mx.array(rows))
    residual = x + block.self_attn(block.input_layernorm(x), mask="causal")
    early = metal(net, rows, i, j, attention_only=True)
    assert mx.allclose(early, residual[mx.array(i), mx.array(j)], rtol=1e-4, atol=2e-5).item()


@pytest.mark.parametrize("name", ["qwen3", "nemotron"])
@pytest.mark.parametrize("mode", ["decode", "prefix", "grouped"])
def test_last_query_keeps_the_visible_context(name, mode):
    mx = pytest.importorskip("mlx.core")
    from faraday_compute.efficiency.metal import final_state

    net = tiny_decoder(name)
    rows = [[4 if mode == "prefix" or i % 2 else 23] * 18 + [i] * i for i in [1, 2, 3, 4, 5, 6]]
    (block,) = batches(rows, 8, mode, output=1)
    assert max(block.padding) > 0 and bool(block.sources) == (mode == "grouped")
    actual = final_state(net, rows, block, 0)
    expected = mx.stack([net.model(mx.array([rows[i]]))[0, -1] for i in block.indices])
    assert mx.allclose(actual, expected, rtol=1e-4, atol=2e-5).item()


@pytest.mark.parametrize("name", ["qwen3", "nemotron"])
def test_phrase_marker_uses_causal_context_before_right_padding(name):
    from types import SimpleNamespace

    from faraday_compute.efficiency import phrases

    engine = SimpleNamespace(model=tiny_decoder(name))

    def tok(texts, **kwargs):
        if isinstance(texts, str):
            return {"input_ids": [2]}
        return {"input_ids": [[ord(c) % 60 + 3 for c in t] for t in texts]}

    single, _, _ = phrases.encode(engine, tok, ["crate"], "metal")
    pair, count, pad = phrases.encode(engine, tok, ["crate", "tolerance"], "metal")
    assert count + pad == 66 and pad > 0
    np = pytest.importorskip("numpy")
    np.testing.assert_allclose(pair[0], single[0], atol=2e-5)


def test_deep_glossary_preserves_large_marker_states(tmp_path):
    """Exercise a state beyond the FP16 range through the 4-bit LoRA loader."""
    import json

    mx = pytest.importorskip("mlx.core")
    qwen = pytest.importorskip("mlx_lm.models.qwen3")
    if not mx.metal.is_available():
        pytest.skip("requires Apple GPU")
    from faraday_compute.efficiency.metal import load
    from faraday_compute.efficiency.operands import EarlyReadout
    from faraday_compute.efficiency.phrases import encode

    mx.random.seed(912)
    config = dict(
        model_type="qwen3",
        hidden_size=64,
        num_hidden_layers=11,
        intermediate_size=128,
        num_attention_heads=4,
        num_key_value_heads=2,
        head_dim=16,
        rms_norm_eps=1e-6,
        vocab_size=16,
        max_position_embeddings=128,
        rope_theta=10000,
        tie_word_embeddings=False,
    )
    model = qwen.Model(qwen.ModelArgs(**config))
    model.model.embed_tokens.weight[1, 0] = 131072.0
    base, adapter = tmp_path / "base", tmp_path / "adapter"
    base.mkdir()
    adapter.mkdir()
    (base / "config.json").write_text(json.dumps(config))
    model.save_weights(str(base / "model.safetensors"))
    (adapter / "adapter_config.json").write_text(
        json.dumps(dict(r=2, peft_type="LORA", lora_alpha=4, bias="none"))
    )
    key = "base_model.model.model.layers.0.self_attn.q_proj.lora_"
    mx.save_safetensors(
        str(adapter / "adapter_model.safetensors"),
        {key + "A.weight": mx.ones((2, 64)) * 0.05, key + "B.weight": mx.ones((64, 2)) * 0.1},
    )

    def tokenize(text, **kwargs):
        return {"input_ids": [1] if isinstance(text, str) else [[2] for _ in text]}

    runner, meta = load(base, adapter, 4, head=EarlyReadout(10, "glossary"))
    assert meta["compute"] == "bfloat16"
    assert runner.model.model.layers[0].self_attn.q_proj.scales.dtype == mx.bfloat16
    vectors, _, _ = encode(runner, tokenize, ["import", "imported"], "metal")
    assert vectors.shape == (2, 64)
    assert (vectors[:, 0] > 0.99).all()

    _, meta = load(base, adapter, 4, head=EarlyReadout(1, "glossary"))
    assert meta["compute"] == "float16"


@pytest.mark.parametrize("name", ["qwen3", "nemotron"])
def test_repeated_tables_keep_independent_gathers_and_suffixes(name):
    from faraday_compute.efficiency.metal import Metal
    from faraday_compute.efficiency.plan import Block, PrefixPool

    model = tiny_decoder(name)
    runner = Metal(model)
    rows = [[i] * 18 + [j + 10] * (j % 3 + 1) for j, i in enumerate([3, 3, 9, 9, 3, 9, 3, 9])]
    plan = [
        Block((0, 1, 2, 3), 18, (2, 1, 0, 2), True, (0, 0, 1, 1)),
        Block((4, 5, 6, 7), 18, (1, 0, 2, 1), True, (0, 1, 0, 1)),
    ]
    pool = PrefixPool(rows, plan)
    for block in plan:
        expected = runner.decode(rows, block, 0, -1, 4, True)
        assert runner.decode(rows, block, 0, -1, 4, True, prefixes=pool) == expected
    assert pool.reused == 36 and not pool.entries
