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


@pytest.mark.parametrize("mode", ["decode", "prefix", "off", "compact", "adaptive", "grouped"])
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
    if mode == "grouped":
        rows[1][:20] = rows[3][:20] = [77] * 20
    decoded = {}
    for b in batches(rows, 4, mode):
        if mode == "grouped":
            assert b.sources and len(b.initial(rows)) == 2
        seqs = Cuda(net).decode(rows, b, 0, -1, 4, mode != "off")
        decoded.update(zip(b.indices, seqs, strict=True))
    for i, row in enumerate(rows):
        expected = net.generate(input_ids=torch.tensor([row]), do_sample=False, max_new_tokens=4)
        assert decoded[i] == expected[0, -4:].tolist()

    if mode in ("compact", "adaptive", "grouped"):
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


def test_numeric_fit_uses_real_qwen_states_and_leaves_other_tokens_available(offline_model_kernels):
    torch = pytest.importorskip("torch")
    from transformers import Qwen3Config, Qwen3ForCausalLM

    from faraday_compute.efficiency.cuda import Cuda
    from faraday_compute.efficiency.numeric import train
    from faraday_compute.efficiency.study import NumericSpec

    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(5)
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

    class Tokens:
        pad_token_id = 0
        eos_token_id = 1
        all_special_ids = [0, 1]

        def encode(self, text, **kwargs):
            return [{"no": 2, "yes": 3}[text]]

        def apply_chat_template(self, inputs, **kwargs):
            return [x[0]["content"] for x in inputs]

        def __call__(self, rows, **kwargs):
            return {"input_ids": [[4] * 18 + [5] * len(row) for row in rows]}

        def batch_decode(self, seq, **kwargs):
            return [str(i[0]) for i in seq]

    sample = [
        dict(input=f"A {i} | B 20", expected="yes" if i >= 20 else "no") for i in range(5, 37)
    ]
    spec = NumericSpec(sha256="b" * 64, fields=["A", "B"], labels=["no", "yes"])
    tok = Tokens()
    engine = Cuda(net)
    f = train(engine, tok, spec, sample)
    assert f.weights == (1, -1) and f.threshold == 0
    assert not net.lm_head._forward_pre_hooks
    assert abs(f.vectors).sum() > 0
    for mode in ("adaptive", "off"):
        result = measure(
            engine, tok, ["B 10 | A 10", "A 3 | B 4", "A 11 | B 9"], 4, mode, 2, calibration=f
        )
        assert [x["output"] for x in result["answers"]] == ["3", "2", "3"]
    scores = torch.zeros((1, 128))
    scores[:, 27] = 1e6
    # Unrelated tokens are never masked or forced to either of the fitted labels.
    updated = f.bind(["A 1 | B 3"])(torch.zeros((1, 32)), scores, [0])
    assert updated.argmax().item() == 27
    assert not net.lm_head._forward_pre_hooks

    # Both sides contain both categories. The inputs have equal-length category
    # strings so this tokenizer cannot tell their hidden states apart.
    graded = [
        dict(input=f"A {i} | B 20 | QA {qa}", expected="yes" if i >= 20 and qa == "A" else "no")
        for i in range(4, 36)
        for qa in ("A", "B")
    ]
    tagged = spec.model_copy(update={"category": "QA"})
    tuned = train(engine, tok, tagged, graded)
    assert tuned.symbols == ("A", "B") and tuned.offsets.shape == (2, 2)
    queries = ["QA B | B 3 | A 9", "A 9 | B 3 | QA A", "A 1 | B 7 | QA A"]
    adjusted = measure(engine, tok, queries, 4, "adaptive", 2, calibration=tuned)
    assert [x["output"] for x in adjusted["answers"]] == ["2", "3", "2"]
    with pytest.raises(ValueError):
        tuned.bind(["A 1 | B 7 | QA C"])
    # Learn different integer boundaries per category. The hidden states alone
    # cannot distinguish these rows with the length-only test tokenizer.
    deadlines = [
        dict(input=f"A {i} | B {j} | QA {qa}", expected="yes" if i - j >= limit else "no")
        for qa, limit in (("A", 15), ("B", 45))
        for j in (120, 280, 460)
        for i in range(j + limit - 6, j + limit + 6)
    ]
    learned = train(engine, tok, tagged.model_copy(update={"learn_cutoffs": True}), deadlines)
    assert learned.weights == (1, -1) and learned.cutoffs == (15, 45)
    cases = ["QA B | A 140 | B 125", "QA A | A 140 | B 125", "B 125 | A 170 | QA B"]
    result = measure(engine, tok, cases, 4, "adaptive", 2, calibration=learned)
    assert [x["output"] for x in result["answers"]] == ["2", "3", "3"]
    with pytest.raises(ValueError):
        learned.bind(["QA X | A 140 | B 125"])

    sparse = [
        row for row in graded if "QA B" not in row["input"] or int(row["input"].split()[1]) < 20
    ]
    with pytest.raises(ValueError, match="both sides"):
        train(engine, tok, tagged, sparse)


@pytest.mark.parametrize("tied", [True, False])
@pytest.mark.parametrize("depth", [1, "all"])
@pytest.mark.parametrize("mode", ["decode", "prefix", "grouped"])
def test_projection_agrees_with_reference(offline_model_kernels, tied, depth, mode):
    torch = pytest.importorskip("torch")
    from types import SimpleNamespace

    from transformers import Qwen3Config, Qwen3ForCausalLM

    from faraday_compute.efficiency.classifier import Head, Restrict
    from faraday_compute.efficiency.cuda import Cuda, final_state

    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(81)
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
                tie_word_embeddings=tied,
                attn_implementation="sdpa",
                use_cache=True,
            )
        ).eval()
    rows = [[14 if i % 2 else 32] * 20 + [x] * x for i, x in enumerate([5, 2, 4, 7])]
    if mode == "prefix":
        rows = [[15] * 20 + row[20:] for row in rows]
    head = Head(depth, (17, 37, 57))
    base = net.get_output_embeddings().weight.detach().clone()
    info = head.torch(net)
    assert info["total_layers"] == 2
    assert len(net.model.layers) == (1 if depth == 1 else 2)
    assert net.model.embed_tokens.weight.shape[0] == 128
    fit = SimpleNamespace(tokens=(0, 2))
    bound = Restrict(fit, False).bind(rows)
    runner = Cuda(net, head)
    (block,) = batches(rows, 4, mode, output=1)
    with pytest.raises(ValueError, match="classifier"):
        runner.decode(rows, block, 0, -1, 2, True, prefill=bound)
    got = runner.decode(rows, block, 0, -1, 1, True, prefill=bound)
    with torch.inference_mode():
        if depth == 1:
            actual = final_state(net, rows, block, 0)
            expected = torch.stack(
                [net.model(torch.tensor([rows[i]])).last_hidden_state[0, -1] for i in block.indices]
            )
            torch.testing.assert_close(actual, expected, rtol=1e-4, atol=1e-5)
        for i, seq in zip(block.indices, got, strict=True):
            state = net.model(torch.tensor([rows[i]])).last_hidden_state[0, -1]
            best = (base[[17, 57]] @ state).argmax().item()
            assert seq == [[17], [57]][best]


def test_prefix_pool_is_bounded_and_matches_the_entire_ordered_table():
    from faraday_compute.efficiency.plan import Block, PrefixPool

    rows = [[i] * 20 + [1] for i in range(7)]
    plan = [Block((i,), 20, (0,)) for i in range(7)] * 2
    a, b, *rest = [p.initial(rows) for p in plan[:7]]
    pool = PrefixPool(rows, plan, limit=10)
    assert pool.take(a) is None
    pool.remember(a, "A", 6)
    assert pool.take(b) is None
    pool.remember(b, "B", 6)
    assert pool.take(a) is None  # Byte limit evicted A.
    assert pool.take(b) == "B" and not pool.entries
    assert pool.reused == 20
    assert pool.take(rest[0]) is None
    pool.remember(rest[0], "too large", 11)
    assert pool.take(rest[0]) is None and not pool.entries
    pool = PrefixPool(rows, plan)
    for key in [a, b, *rest]:
        assert pool.take(key) is None
        pool.remember(key, "state", 1)
    assert len(pool.entries) == 4 and pool.take(a) is None
    assert pool.take([rest[-1][0][:-1] + [2]]) is None
    multi = Block((0, 1), 20, (0, 0), True, (0, 1))
    pool = PrefixPool(rows, [multi, multi])
    assert pool.take(a + b) is None
    pool.remember(a + b, "AB", 10)
    assert pool.take(b + a) is None
    assert pool.take(a + b) == "AB" and pool.reused == 40


def test_grouped_cache_reuses_only_prefill_between_materialized_blocks(offline_model_kernels):
    import torch
    from transformers import Qwen3Config, Qwen3ForCausalLM

    from faraday_compute.efficiency.cuda import Cuda

    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(345)
        model = Qwen3ForCausalLM(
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
                use_cache=True,
            )
        ).eval()

    class Tok:
        pad_token_id = 0
        eos_token_id = -1

        def apply_chat_template(self, inputs, **kwargs):
            return [int(x[0]["content"]) for x in inputs]

        def __call__(self, ids, **kwargs):
            return {"input_ids": [[i % 2 + 7] * 20 + [i] * (1 + i // 4) for i in ids]}

        def batch_decode(self, seq, **kwargs):
            return seq

    prompts = list(map(str, range(12)))
    tok = Tok()
    runner = Cuda(model)
    expected = measure(runner, tok, prompts, 4, "decode", 4)
    shapes = []

    def observe(module, args, kw):
        shapes.append(tuple(kw["input_ids"].shape))

    model.model.register_forward_pre_hook(observe, with_kwargs=True)
    for _ in range(2):
        shapes.clear()
        result = measure(runner, tok, prompts, 4, "grouped", 4)
        assert shapes.count((2, 20)) == 1
        assert [x["kv_reuse"] for x in result["batches"]] == [40, 80, 80]
        assert result["answers"] == expected["answers"]
        assert result["prompt_tokens"] == expected["prompt_tokens"]


@pytest.mark.parametrize("bits", [4, 8])
@pytest.mark.parametrize("rows", [1, 3, 16])
def test_chunked_projection_is_bit_exact(monkeypatch, bits, rows):
    torch = pytest.importorskip("torch")
    from faraday_compute.efficiency import precision

    # Include a constant row, a non-contiguous source and a short final block.
    x = torch.linspace(-3, 4, 256 * 16).reshape(256, 16).T.to(torch.bfloat16)
    x[1] = 0
    original = x.clone()
    which = "groups_of_64" if bits == 4 else "symmetric"
    encode = getattr(precision, which)
    expected = encode(x)
    sizes = []

    def observe(block):
        sizes.append(block.shape[0])
        return encode(block)

    monkeypatch.setattr(precision, "_PACK_ELEMENTS", rows * 256)
    monkeypatch.setattr(precision, which, observe)
    actual = precision.pack_projection(x, bits)
    assert max(sizes) <= rows and sum(sizes) == 16
    for result, reference in zip(actual, expected, strict=True):
        assert result.dtype == reference.dtype
        assert torch.equal(result, reference)
    assert torch.equal(x, original)


@pytest.mark.parametrize("devices", [0, 2])
def test_host_packing_requires_exactly_one_visible_device(monkeypatch, devices):
    from types import SimpleNamespace

    torch = pytest.importorskip("torch")
    from faraday_compute.efficiency.precision import quantize_decoder

    model = SimpleNamespace(
        training=False, device=torch.device("cpu"), config=SimpleNamespace(model_type="qwen3")
    )
    monkeypatch.setattr(torch.cuda, "device_count", lambda: devices)
    with pytest.raises(ValueError, match="Packed inference"):
        quantize_decoder(model, 4, stage_from_host=True)


@pytest.mark.parametrize(
    ("free_gib", "bits", "actions"),
    [(24, 4, ["stage"]), (96, 4, ["cuda", "resident"]), (96, 16, ["cuda"])],
)
def test_cuda_load_orders_packing_before_whole_model_transfer_if_needed(
    monkeypatch, free_gib, bits, actions
):
    import sys
    from types import SimpleNamespace

    from faraday_compute.efficiency import precision

    calls = []
    cuda = SimpleNamespace(
        device_count=lambda: 1, mem_get_info=lambda _: (free_gib * 1024**3, 96 * 1024**3)
    )
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(cuda=cuda))
    param = SimpleNamespace(numel=lambda: 32_000_000_000, element_size=lambda: 2)
    net = SimpleNamespace(
        eval=lambda: None,
        device=SimpleNamespace(type="cpu"),
        parameters=lambda: iter([param]),
        to=lambda where: calls.append(where) or net,
    )

    def pack(model, nbits, *, stage_from_host=False):
        assert model is net and nbits == bits
        calls.append("stage" if stage_from_host else "resident")

    monkeypatch.setattr(precision, "quantize_decoder", pack)
    assert precision.prepare_decoder(net, bits) is net
    assert calls == actions
