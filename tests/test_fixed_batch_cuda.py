"""Run on a CUDA worker, in addition to the required CPU integration tests."""

import runpy
from pathlib import Path

import pytest


def check_graph(torch, transformers, decoder):
    """Build a tiny local model and check graph replay against uncached greedy generation."""
    with torch.inference_mode(), torch.random.fork_rng(devices=[torch.cuda.current_device()]):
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
        model = transformers.Qwen3ForCausalLM(cfg).eval().cuda()
        runtime = decoder(model, batch=5, prompt=17, output=12, prefill_rows=3)
        runtime.capture()
        assert runtime.graph is not None
        source = torch.Generator().manual_seed(670)
        original = torch.randint(5, 190, (5, 17), generator=source).cuda()
        baseline = runtime.generate(original)
        for pads in ([0, 1, 5, 12, 16], [9, 0, 3, 0, 7], [0] * 5):
            ids = torch.randint(5, 190, (5, 17), generator=source).cuda()
            left = torch.tensor(pads, device="cuda")
            result = runtime.generate(ids, left=left)
            for prompt, trim, actual in zip(ids, pads, result, strict=True):
                history = prompt[None, trim:]
                for token in actual:
                    expected = model(history, use_cache=False).logits[0, -1].argmax()
                    assert token == expected
                    history = torch.cat((history, expected.view(1, 1)), dim=1)
        assert torch.equal(runtime.generate(original), baseline)


def test_cuda_graph_replay():
    torch = pytest.importorskip("torch")
    if not torch.cuda.is_available():
        pytest.skip("CUDA graph replay requires an actual GPU")
    transformers = pytest.importorskip("transformers")
    scope = runpy.run_path(str(Path(__file__).parents[1] / "examples/fixed_batch_decode.py"))
    check_graph(torch, transformers, scope["FixedBatchDecode"])
