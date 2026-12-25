from types import SimpleNamespace

import pytest

from faraday_compute.serving_devices import SHARDED_HOSTS, pack_next_experts


def test_expert_packing_requires_known_layout_and_explicit_precision():
    config = SimpleNamespace(
        model_type="qwen3_next",
        num_hidden_layers=48,
        hidden_size=2048,
        moe_intermediate_size=512,
        num_experts=512,
        num_experts_per_tok=10,
        decoder_sparse_step=1,
        mlp_only_layers=[],
        tie_word_embeddings=False,
    )
    for instance in ("ml.g5.12xlarge", "ml.g6.12xlarge"):
        assert pack_next_experts(config, SHARDED_HOSTS[instance], "int8")
    assert not pack_next_experts(config, 4, "native")
    assert not pack_next_experts(SimpleNamespace(model_type="qwen3"), 4, "int8")
    with pytest.raises(ValueError, match="four GPUs"):
        pack_next_experts(config, 2, "int8")
    with pytest.raises(ValueError):
        pack_next_experts(config, 4, "int4")
    for key in vars(config):
        if key == "model_type":
            continue
        with pytest.raises(ValueError):
            pack_next_experts(SimpleNamespace(**{**vars(config), key: None}), 4, "int8")


@pytest.mark.parametrize("tokens", [1, 8, 9, 131])
def test_packed_router_agrees_with_independent_expert_loop(tokens):
    torch = pytest.importorskip("torch")
    from faraday_compute.efficiency.next_experts import RoutedInt8

    gen = torch.Generator(device="cpu").manual_seed(145)
    count, width, depth = 19, 24, 16

    def rand(*shape):
        return (torch.randn(*shape, generator=gen) * 0.12).bfloat16()

    act = torch.nn.functional.silu
    experts = SimpleNamespace(
        num_experts=count,
        act_fn=act,
        gate_up_proj=rand(count, depth * 2, width),
        down_proj=rand(count, width, depth),
    )
    experts.gate_up_proj[0].zero_()
    router = RoutedInt8(experts, "cpu")
    assert router.gate_up_proj.dtype == router.down_proj.dtype == torch.int8
    assert all(not p.requires_grad for p in router.parameters())
    x = rand(tokens, width)
    # Ignored routes use the extra expert index. Include one even for single-token decode.
    choices = torch.topk(torch.randn(tokens, count, generator=gen), 6).indices
    choices[0, 0] = count
    weights = torch.randn(tokens, 6, generator=gen).softmax(-1)
    got = router(x, choices, weights)
    assert torch.isfinite(got).all()
    reference = torch.zeros_like(x)
    for idx in range(count):
        row, route = torch.where(choices == idx)
        if not len(row):
            continue
        gate, up = (x[row] @ experts.gate_up_proj[idx].T).chunk(2, dim=-1)
        out = (act(gate) * up) @ experts.down_proj[idx].T
        reference.index_add_(0, row, out * weights[row, route, None].bfloat16())
    similarity = torch.nn.functional.cosine_similarity(
        got.flatten().float(), reference.flatten().float(), dim=0
    )
    assert similarity > 0.999
    torch.testing.assert_close(got.float(), reference.float(), rtol=0.05, atol=0.004)
    with pytest.raises(ValueError, match="routing"):
        router(x, choices, weights[:, :-1])


def test_sharded_verification_preserves_identity_and_rejects_replaced_input(tmp_path):
    from faraday_compute.model_snapshot import inspect_model

    for name in ("config.json", "tokenizer.json", "tokenizer_config.json"):
        (tmp_path / name).write_text("{}")
    for i in range(19):
        (tmp_path / f"weights-{i}.safetensors").write_bytes(bytes([i]) * 111)
    canonical = inspect_model(tmp_path)
    digest = canonical["sha256"]
    assert inspect_model(tmp_path, digest, parallel_shards=True) == canonical
    shard = tmp_path / "weights-2.safetensors"
    shard.write_bytes(b"x" * 111)
    with pytest.raises(ValueError, match="mismatch"):
        inspect_model(tmp_path, digest, parallel_shards=True)
    shard.unlink()
    shard.symlink_to(tmp_path / "weights-1.safetensors")
    with pytest.raises(ValueError, match="symbolic links"):
        inspect_model(tmp_path, digest, parallel_shards=True)
