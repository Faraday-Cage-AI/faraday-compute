import runpy
from pathlib import Path

import pytest


@pytest.fixture
def setup_model():
    torch = pytest.importorskip("torch")
    transformers = pytest.importorskip("transformers")
    probe = runpy.run_path(str(Path(__file__).parents[1] / "examples/fixed_batch_decode.py"))
    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(423)
        cfg = transformers.Qwen3Config(
            num_hidden_layers=2,
            num_attention_heads=4,
            num_key_value_heads=2,
            hidden_size=64,
            head_dim=16,
            intermediate_size=96,
            max_position_embeddings=256,
            vocab_size=200,
            attn_implementation="sdpa",
        )
        yield torch, transformers.Qwen3ForCausalLM(cfg).eval(), probe["FixedBatchDecode"]


def test_fixed_batch_reuses_cache_and_respects_left_padding(setup_model):
    torch, model, decoder = setup_model
    runtime = decoder(model, batch=5, prompt=17, output=12, prefill_rows=3)
    original = torch.randint(5, 190, (5, 17))
    first = runtime.generate(original)
    ids = torch.randint(5, 190, (5, 17))
    left = torch.tensor([0, 1, 5, 12, 16])
    once = []
    second = runtime.generate(ids, left=left, after_prefill=lambda: once.append(True))
    assert once == [True]
    assert torch.equal(first, runtime.generate(original))
    with torch.inference_mode():
        for prompts, padding, output in ((original, [0] * 5, first), (ids, left.tolist(), second)):
            for prompt, trim, actual in zip(prompts, padding, output, strict=True):
                # No cache and no padding. Recompute the entire prefix for every reference token.
                history = prompt[None, trim:]
                for token in actual:
                    expected = model(history, use_cache=False).logits[0, -1].argmax()
                    assert token == expected
                    history = torch.cat((history, expected.view(1, 1)), dim=1)


def test_fixed_batch_rejects_wrong_inputs_and_recovers(setup_model):
    torch, model, decoder = setup_model
    with pytest.raises(ValueError, match="context limit"):
        decoder(model, batch=1, prompt=250, output=8)
    runtime = decoder(model, batch=1, prompt=3, output=2)
    ids = torch.tensor([[1, 2, 3]])
    with pytest.raises(ValueError, match="input shape"):
        runtime.generate(ids[:, :2])
    for bad in (-1, 3):
        with pytest.raises(ValueError, match="left padding"):
            runtime.generate(ids, left=torch.tensor([bad]))
    with pytest.raises(RuntimeError, match="already running"):
        runtime.generate(ids, after_prefill=lambda: runtime.generate(ids))
    assert runtime.generate(ids).shape == (1, 2)
    with pytest.raises(ValueError, match="CUDA stream"):
        runtime.capture()
    model.train()
    with pytest.raises(ValueError, match="eval model"):
        runtime.generate(ids)


def test_comparison_catches_late_divergence_and_prices_full_interval(setup_model):
    torch, model, decoder = setup_model
    bench = runpy.run_path(str(Path(__file__).parents[1] / "examples/benchmark_fixed_batch.py"))
    ids = torch.randint(0, 199, (4, 7))
    with torch.inference_mode():
        events = []
        expected = bench["dynamic"](model, ids, 8, lambda: events.append(1))
        probe = decoder(model, batch=4, prompt=7, output=8, prefill_rows=2)
        generated = probe.generate(ids)
    compare = bench["compare_tokens"]
    assert events == [1]
    assert compare(expected, generated)["exact_replay"]
    other = generated.clone()
    other[2, -1] += 1
    assert compare(expected, other) == {
        "total_tokens": 32,
        "identical_tokens": 31,
        "total_sequences": 4,
        "identical_sequences": 3,
        "identical_first_tokens": 4,
        "exact_replay": False,
    }
    with pytest.raises(ValueError, match="matrix shape"):
        compare(expected, other[:3])
    cost = bench["rates"](36, 1000, 80, 20, 2)
    assert cost["estimated_gpu_usd"] == pytest.approx(0.02)
    assert cost["usd_per_million_combined"] == pytest.approx(0.2)
    assert cost["usd_per_million_generated"] == pytest.approx(1)


@pytest.mark.parametrize(
    "bad", [["--hourly", "nan"], ["--width", "0"], ["--requests", "513"], ["--output", "1"]]
)
def test_fixed_batch_cli_validates_before_loading(bad):
    bench = runpy.run_path(str(Path(__file__).parents[1] / "examples/benchmark_fixed_batch.py"))
    with pytest.raises(SystemExit) as exc:
        bench["main"](["unused", "--digest", "d" * 64, "--hourly", "1.5", *bad])
    assert exc.value.code == 2
