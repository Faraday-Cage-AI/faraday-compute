from types import SimpleNamespace

import pytest

from faraday_compute.serving_devices import decoder_map, verify_shards
from faraday_compute.trained_serving import ServingLimits


@pytest.mark.parametrize(
    ("architecture", "count", "depth"), [("llama", 4, 80), ("qwen3", 2, 64), ("qwen3_next", 2, 48)]
)
def test_decoder_shards_are_contiguous_and_verified(architecture, count, depth):
    config = SimpleNamespace(
        model_type=architecture, num_hidden_layers=depth, tie_word_embeddings=False
    )
    placement = decoder_map(config, count)
    assert placement["lm_head"] == placement["model.norm"] == count - 1
    assert placement["model.embed_tokens"] == 0
    assert [placement[f"model.layers.{i}"] for i in range(depth)] == [
        j for j in range(count) for _ in range(depth // count)
    ]
    weights = [
        (k + ".weight", SimpleNamespace(device=SimpleNamespace(type="cuda", index=g)))
        for k, g in placement.items()
    ]
    model = SimpleNamespace(config=config, named_parameters=lambda: iter(weights))
    verify_shards(model, count)
    weights[2][1].device.type = "cpu"
    with pytest.raises(RuntimeError, match="placement"):
        verify_shards(model, count)
    weights[2][1].device.type = "cuda"
    weights[2][1].device.index = 1
    with pytest.raises(RuntimeError, match="placement"):
        verify_shards(model, count)
    config.tie_word_embeddings = True
    assert decoder_map(config, count)["lm_head"] == 0
    config.quantization_config = {"method": "unsupported"}
    with pytest.raises(ValueError, match="uncompressed"):
        decoder_map(config, count)


def test_shards_reject_unreviewed_layouts():
    for params in (
        dict(gpu_count=3),
        dict(gpu_count=2, reuse_batch_prefix=True),
        dict(gpu_count=4, continuous_batching=True),
    ):
        with pytest.raises(ValueError):
            ServingLimits(model="test", expires_at=1000, **params)
    assert ServingLimits(model="test", expires_at=1000).gpu_count == 1
