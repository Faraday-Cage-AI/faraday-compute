"""Exercise the actual MLX model loader without downloading weights."""

import json

import pytest

from faraday_compute.efficiency.metal import load
from faraday_compute.efficiency.plan import batches


def test_nemotron_lora_merge_and_guard(tmp_path, monkeypatch):
    mx = pytest.importorskip("mlx.core")
    nm = pytest.importorskip("mlx_lm.models.nemotron")
    if not mx.metal.is_available():
        pytest.skip("requires Apple GPU")
    mx.random.seed(901)
    config = dict(
        model_type="nemotron",
        hidden_size=64,
        num_hidden_layers=2,
        intermediate_size=128,
        num_attention_heads=4,
        num_key_value_heads=2,
        head_dim=16,
        norm_eps=1e-5,
        vocab_size=32,
        hidden_act="relu2",
        tie_word_embeddings=False,
        partial_rotary_factor=0.5,
        rope_theta=2000000.0,
    )
    base = tmp_path / "base"
    base.mkdir()
    adapter = tmp_path / "adapter"
    adapter.mkdir()
    model = nm.Model(nm.ModelArgs(**config))
    (base / "config.json").write_text(json.dumps(config))
    model.save_weights(str(base / "model.safetensors"))
    (adapter / "adapter_config.json").write_text(
        json.dumps(dict(r=2, peft_type="LORA", lora_alpha=4, bias="none"))
    )
    key = "base_model.model.model.layers.1.self_attn.q_proj.lora_"
    mx.save_safetensors(
        str(adapter / "adapter_model.safetensors"),
        {
            key + "A.weight": mx.ones((2, 64)) * 0.05,
            key + "B.weight": mx.ones((64, 2)) * 0.1,
        },
    )
    # Two rank components, each 0.05 * 0.1, scaled by alpha / rank.
    merged, _ = load(base, adapter, 16)
    original = model.model.layers[1].self_attn
    actual_layer = merged.model.model.layers[1].self_attn
    expected = original.q_proj.weight.astype(mx.float16).astype(mx.float32) + 0.02
    assert mx.allclose(actual_layer.q_proj.weight, expected, atol=0.0001).item()
    assert mx.array_equal(
        actual_layer.k_proj.weight, original.k_proj.weight.astype(mx.float16)
    ).item()
    runner, meta = load(base, adapter, 4)
    assert meta["weight_bytes"] > 0
    rows = [[4] * 18 + [1, 3], [4] * 18 + [7]]
    (block,) = batches(rows, 4, "prefix")
    actual = runner.decode(rows, block, 0, -1, 4, True)
    for i, stream in zip(block.indices, actual, strict=True):
        (single,) = batches([rows[i]], 1, "decode")
        assert stream == runner.decode([rows[i]], single, 0, -1, 4, True)[0]

    head = runner.model.lm_head
    head.weight = mx.full(head.weight.shape, float("nan"), dtype=head.weight.dtype)
    with pytest.raises(ValueError, match="Non-finite"):
        runner.decode(rows, block, 0, -1, 4, True)

    with monkeypatch.context() as patch:
        patch.setattr(mx, "device_info", lambda: {"max_recommended_working_set_size": 10})
        with pytest.raises(ValueError, match="working set"):
            load(base, adapter, 4)
    (base / "config.json").write_text(json.dumps(dict(config, hidden_act="gelu")))
    with pytest.raises(ValueError, match="squared-ReLU"):
        load(base, adapter, 4)
