import sys
from itertools import product
from random import Random
from types import SimpleNamespace

import pytest

from faraday_compute.mlx_batch import _encode, _prefix_groups, generate_local


def test_exact_shared_work_thresholds_and_last_input_token():
    assert not _prefix_groups([[2] * 64] * 20)
    assert not _prefix_groups([[2] * 65] * 7)
    assert not _prefix_groups([[2] * 448] * 2)
    assert _prefix_groups([[2] * 449] * 2) == [(448, [0, 1])]
    assert _prefix_groups([[2] * 65] * 8) == [(64, list(range(8)))]
    assert not _prefix_groups([[0], [0] * 500, [0] * 447 + [1] * 53])


def test_disjoint_groups_with_different_prefixes_under_one_shorter_match():
    a = [1] * 200
    b = a + [2] * 300
    c = a + [3] * 300
    rows = [b + [8], c + [0], [1, 2], c + [9], b + [1], a + [4]]
    assert _prefix_groups(rows) == [(500, [1, 3]), (500, [4, 0])]


def _brute_force(rows):
    ordered = sorted(rows)
    best = 0, 0
    for cuts in product([False, True], repeat=len(rows) - 1):
        start = saved = groups = 0
        for i, cut in enumerate((*cuts, True)):
            if not cut:
                continue
            block = ordered[start : i + 1]
            start = i + 1
            # Enumerate all legal partitions, including singleton rows.
            if len(block) == 1:
                continue
            width = 0
            for column in zip(*(r[:-1] for r in block), strict=False):
                if len(set(column)) > 1:
                    break
                width += 1
            work = width * (len(block) - 1)
            if width < 64 or work < 448:
                break
            saved += work
            groups += 1
        else:
            best = max(best, (saved, -groups))
    return best


def test_against_exhaustive_partitions():
    rng = Random(8923)
    for _ in range(65):
        rows = [
            [2] * rng.choice((0, 64, 64, 64))
            + [rng.randrange(2)] * 245
            + [rng.randrange(3)] * 200
            + [rng.randrange(5)]
            for _ in range(rng.randint(3, 8))
        ]
        groups = _prefix_groups(rows)
        seen = set()
        saved = 0
        for width, members in groups:
            for i in members:
                assert i not in seen
                assert width < len(rows[i])
                assert rows[i][:width] == rows[members[0]][:width]
                seen.add(i)
            saved += width * (len(members) - 1)
        assert (saved, -len(groups)) == _brute_force(rows)


class Tokenizer:
    eos_token_id = 19

    def convert_tokens_to_ids(self, token):
        return {"<|im_end|>": 19, "<|endoftext|>": 20}[token]

    def apply_chat_template(self, chat, **options):
        assert options == dict(tokenize=False, add_generation_prompt=True, enable_thinking=False)
        return chat[-1]["content"]

    def encode(self, text, *, add_special_tokens):
        assert not add_special_tokens
        return [int(c) for c in text]

    def decode(self, ids):
        return "".join(map(str, ids))


def _chat(text):
    return [{"role": "user", "content": text}]


MODEL = SimpleNamespace(
    model_type="qwen3", args=SimpleNamespace(max_position_embeddings=2048, vocab_size=32)
)


@pytest.mark.parametrize(
    "chats",
    [
        [],
        [_chat("1")] * 65,
        [[]],
        [_chat(" ")],
        [_chat("1") * 2],
        [_chat("111")],
        [_chat("1" * 511)] * 64,
    ],
)
def test_limits(chats):
    with pytest.raises(ValueError):
        _encode(Tokenizer(), chats, 2, 1024 if len(chats) == 64 else 4)


@pytest.mark.parametrize(
    "bad",
    [
        dict(reuse_prefix=1),
        dict(direct_labels=1),
        dict(prefill_order="invalid"),
        dict(prefill_order=False),
        dict(batch_size=65),
        dict(max_tokens=False),
        dict(prefill_size=0),
        dict(prefill_size=20, batch_size=19),
    ],
)
def test_fail_before_loading_gpu_modules(bad):
    with pytest.raises(ValueError):
        generate_local(MODEL, Tokenizer(), [_chat("10")], **{"max_tokens": 2, **bad})


def test_incompatible_model_or_tokenizer():
    tok = Tokenizer()
    for model in (None, SimpleNamespace(model_type="qwen3")):
        with pytest.raises(ValueError):
            generate_local(model, tok, [_chat("1")], max_tokens=1)
    tok.unk_token_id = 20
    with pytest.raises(ValueError):
        generate_local(MODEL, tok, [_chat("1")], max_tokens=1)


def test_mixed_batch_preserves_order_lifetime_and_counts(monkeypatch):
    calls = []
    closed = []
    created = []

    class Generator:
        def __init__(self, model, **kw):
            assert kw["stop_tokens"] == [[19], [20]]

        def insert(self, rows, caps, caches):
            assert caps == [1] * 3
            calls.append((rows, caches))
            self.events = [
                SimpleNamespace(uid=11, token=19, finish_reason="stop"),
                SimpleNamespace(uid=10, token=3, finish_reason="length"),
                SimpleNamespace(uid=9, token=2, finish_reason="length"),
            ]
            return [9, 10, 11]

        def next_generated(self):
            batch, self.events = self.events, []
            return batch

        def close(self):
            closed.append(True)

    class Model:
        model_type = MODEL.model_type
        args = MODEL.args

        def __call__(self, prompt, *, cache):
            assert prompt == [[1] * 450]
            created.append(cache)

    mx = SimpleNamespace(synchronize=lambda: None, array=lambda x: x, eval=lambda x: None)
    cache_module = SimpleNamespace(make_prompt_cache=lambda m: [SimpleNamespace(state=[])])
    for key, value in {
        "mlx": SimpleNamespace(core=mx),
        "mlx.core": mx,
        "mlx_lm": SimpleNamespace(),
        "mlx_lm.generate": SimpleNamespace(BatchGenerator=Generator),
        "mlx_lm.models.cache": cache_module,
    }.items():
        monkeypatch.setitem(sys.modules, key, value)
    data = [_chat("1" * 450 + "4"), _chat("2"), _chat("1" * 450 + "3")]
    for share in (False, True, True):
        batch = generate_local(Model(), Tokenizer(), data, max_tokens=1, reuse_prefix=share)
        assert [r.text for r in batch.rows] == ["3", "2", ""]
        assert [r.finish for r in batch.rows] == ["length", "length", "stop"]
        assert [r.output_tokens for r in batch.rows] == [1, 1, 0]
        assert [r.input_tokens for r in batch.rows] == [451, 1, 451]
        assert [r.cached_tokens for r in batch.rows] == [450 if share else 0, 0, 0]
        assert batch.prefill_tokens == (453 if share else 903)
        assert batch.shared_groups == int(share)
        rows, caches = calls[-1]
        if share:
            assert rows == [[2], [4], [3]]
            assert caches[0] is None and caches[1] is caches[2] is created[-1]
        else:
            assert caches is None and rows == [[2], [1] * 450 + [4], [1] * 450 + [3]]
    assert len(created) == 2 and created[0] is not created[1]
    assert len(closed) == 3

    # The independent three-token prompt came first by full length.
    # After the shared prefix is removed, both other inputs are shorter.
    mixed = [_chat("1" * 450 + "4"), _chat("222"), _chat("1" * 450 + "3")]
    result = generate_local(
        Model(), Tokenizer(), mixed, max_tokens=1, reuse_prefix=True, prefill_order="remaining"
    )
    rows, caches = calls[-1]
    assert rows == [[4], [3], [2, 2, 2]]
    assert caches[0] is caches[1] is created[-1] and caches[2] is None
    assert [r.text for r in result.rows] == ["2", "", "3"]
    assert [r.input_tokens for r in result.rows] == [451, 3, 451]


def test_direct_label_menu_requires_one_shared_single_token_choice_set():
    from faraday_compute.mlx_batch import _single_token_menu

    tok = Tokenizer()
    assert _single_token_menu(tok, [("8", "2")] * 2) == [(2, "2"), (8, "8")]
    for menus in (
        [None],
        ["integer"],
        [("8", "2"), None],
        [("8", "2"), ("8", "3")],
        [("2", "23")],
        [("10", "20")],
    ):
        assert _single_token_menu(tok, menus) is None


def _label_model(tied):
    mx = pytest.importorskip("mlx.core")
    qwen = pytest.importorskip("mlx_lm.models.qwen3")

    mx.random.seed(317)
    model = qwen.Model(
        qwen.ModelArgs(
            model_type="qwen3",
            hidden_size=64,
            num_hidden_layers=2,
            intermediate_size=128,
            num_attention_heads=2,
            rms_norm_eps=1e-6,
            vocab_size=96,
            num_key_value_heads=1,
            max_position_embeddings=1024,
            head_dim=32,
            tie_word_embeddings=tied,
            rope_theta=10000.0,
        )
    )
    model.eval()
    return model


def _worker_model(monkeypatch, tied):
    model = _label_model(tied)
    from faraday_compute.local_lora import worker

    # Supply only the tiny weights. Exercise the actual worker precision and layer selection.
    monkeypatch.setattr(worker, "snapshot", lambda: None)
    monkeypatch.setattr(worker, "load_model", lambda *args, **kwargs: (model, None))
    result = worker.load()
    assert result.model.embed_tokens.weight.dtype == worker.mx.float16
    assert isinstance(result.layers[0].self_attn.q_proj, worker.nn.QuantizedLinear)
    return result


@pytest.mark.parametrize("labels", [("9", "3"), ("97", "93", "4")])
@pytest.mark.parametrize("count", [1, 2, 8])
def test_prediction_uses_one_pass_per_model_and_matches_single_inputs(monkeypatch, labels, count):
    pytest.importorskip("mlx.core")
    from faraday_compute.local_lora import worker

    model = _worker_model(monkeypatch, tied=False)
    tok = Tokenizer()
    tok.pad_token_id = 20
    prompts = ["14", "25", "2235", "1253910", "12123", "10349", "383", "8"][:count]
    inputs = worker.InferenceInput(adapter_sha256="a" * 64, labels=labels, prompts=prompts)
    expected = [worker.generate(model, tok, p, labels, worker.MAX_LABEL + 1).index for p in prompts]
    calls = []

    def decode(model, tokenizer, chats, **options):
        calls.append(([row[0]["content"] for row in chats], options.get("direct_labels", False)))
        return generate_local(model, tokenizer, chats, **options)

    monkeypatch.setattr(worker, "generate_local", decode)
    monkeypatch.setattr(worker, "checked_adapter", lambda *args: b"adapter")
    monkeypatch.setattr(worker, "reload_adapter", lambda model, data: calls.append(data))

    output = worker.infer(model, tok, inputs)
    assert calls == [(prompts, count > 1), b"adapter", (prompts, count > 1)]
    assert None not in expected
    assert [pair.base.index for pair in output.predictions] == expected
    assert [pair.tuned.index for pair in output.predictions] == expected


def test_direct_labels_use_worker_precision_for_ties_and_close_scores(monkeypatch):
    mx = pytest.importorskip("mlx.core")
    model = _worker_model(monkeypatch, tied=False)
    tok = Tokenizer()
    tok.pad_token_id = 20
    data = [_chat("14")]
    opts = dict(max_tokens=4, allowed_answers=[("9", "3")])
    prompt = mx.array([[1, 4]])
    last = model.model(prompt)[0, -1]
    # Only token 9 has a nonzero weight. A tiny lead disappears when normalizing
    # the half-precision logits. The decoder then picks the smaller token ID.
    for lead, answer in [(0.0, "3"), (2**-14, "3"), (2**-7, "9")]:
        weight = mx.zeros_like(model.lm_head.weight)
        weight[9] = last * (lead / last.size)
        model.lm_head.weight = weight
        logits = model(prompt)[0, -1]
        assert logits.dtype == mx.float16
        assert (logits[9] > logits[3]).item() == bool(lead)
        normalized = logits - mx.logsumexp(logits)
        assert (normalized[9] == normalized[3]).item() == (answer == "3")
        reference = generate_local(model, tok, data, **opts)
        actual = generate_local(model, tok, data, direct_labels=True, **opts)
        assert reference.rows[0].text == answer
        assert actual.rows == reference.rows


@pytest.mark.parametrize("quantized", [True, False])
@pytest.mark.parametrize("tied", [True, False])
def test_direct_scores_match_qwen3_with_padding_and_a_partial_batch(tied, quantized, monkeypatch):
    from faraday_compute import mlx_batch

    model = _worker_model(monkeypatch, tied) if quantized else _label_model(tied)
    tok = Tokenizer()
    tok.pad_token_id = 20
    data = [_chat(s) for s in ("111111", "2", "143", "87912", "01")]
    opts = dict(max_tokens=4, prefill_size=2, batch_size=4, cache_step=32)
    calls = []
    score = mlx_batch._score_labels

    def observe(*args):
        calls.append(True)
        return score(*args)

    monkeypatch.setattr(mlx_batch, "_score_labels", observe)
    for labels, direct in [
        ([("9", "3", "2")] * len(data), True),
        ([("1", "19")] * len(data), False),
        ([("2", "3"), ("8", "9")] + [None] * 3, False),
    ]:
        calls.clear()
        expected = generate_local(model, tok, data, allowed_answers=labels, **opts)
        actual = generate_local(
            model, tok, data, allowed_answers=labels, direct_labels=True, **opts
        )
        assert len(calls) == int(direct)
        assert actual.rows == expected.rows
        assert actual.prefill_tokens == expected.prefill_tokens
        assert all(0 <= t <= actual.elapsed_seconds for t in actual.completion_seconds)
    with pytest.raises(ValueError, match="distinct"):
        generate_local(
            model, tok, data, allowed_answers=[("1", "1")] * len(data), direct_labels=True, **opts
        )
    # Request prefix sharing to force the decoder even with a one-token menu.
    calls.clear()
    generate_local(
        model,
        tok,
        data,
        allowed_answers=[("8", "1")] * len(data),
        direct_labels=True,
        reuse_prefix=True,
        **opts,
    )
    assert not calls


def test_real_qwen3_cache_matches_independent_decoding():
    """Optional MLX integration. Tiny local random model, no files or network."""
    mx = pytest.importorskip("mlx.core")
    qwen = pytest.importorskip("mlx_lm.models.qwen3")
    mx.random.seed(411)
    model = qwen.Model(
        qwen.ModelArgs(
            model_type="qwen3",
            hidden_size=64,
            num_hidden_layers=2,
            intermediate_size=128,
            num_attention_heads=2,
            rms_norm_eps=1e-6,
            vocab_size=96,
            num_key_value_heads=1,
            max_position_embeddings=1024,
            head_dim=32,
            tie_word_embeddings=False,
            rope_theta=10000.0,
        )
    )
    model.eval()
    tok = Tokenizer()
    data = [_chat("1" * 450 + "7"), _chat("45"), _chat("1" * 450 + "32"), _chat("1" * 450 + "5")]
    opts = dict(max_tokens=6, prefill_size=2, batch_size=4)
    individual = [generate_local(model, tok, [chat], **opts).rows[0] for chat in data]
    reference = generate_local(model, tok, data, **opts)
    assert list(reference.rows) == individual
    shared = generate_local(model, tok, data, reuse_prefix=True, **opts)
    assert shared.shared_groups == 1
    assert shared.prefill_tokens == reference.prefill_tokens - 900
    assert shared.rows[1] == individual[1]
    assert max(row.output_tokens for row in individual) >= 3
    for i, row in enumerate(shared.rows):
        other = individual[i]
        assert row.text == other.text
        assert row.finish == other.finish
        assert row.input_tokens == other.input_tokens
        assert row.output_tokens == other.output_tokens

    # Mixed free text and exact labels. Caches, sampling states and the
    # original order must survive changes to scheduling and differing stops.
    menus = [("2", "27", "283"), None, ("901", "911"), ("2", "27", "283")]
    labels = [
        generate_local(model, tok, [chat], allowed_answers=[menu], **opts).rows[0]
        for chat, menu in zip(data, menus, strict=True)
    ]
    for order in ("length", "remaining"):
        result = generate_local(
            model, tok, data, reuse_prefix=True, prefill_order=order, allowed_answers=menus, **opts
        )
        for actual, expected, choices in zip(result.rows, labels, menus, strict=True):
            assert (actual.text, actual.finish) == (expected.text, expected.finish)
            if choices:
                assert actual.text in choices and actual.finish == "stop"
            else:
                assert actual == individual[1]

    for use_prefix in (True, False):
        for constraints in (None, menus):
            kwargs = dict(
                reuse_prefix=use_prefix, prefill_order="remaining", allowed_answers=constraints
            )
            default = generate_local(model, tok, data, **kwargs, **opts)
            sized = generate_local(model, tok, data, cache_step=32, **kwargs, **opts)
            assert sized.rows == default.rows
            assert sized.shared_groups == default.shared_groups
            assert sized.prefill_tokens == default.prefill_tokens


@pytest.mark.parametrize("step", [True, 0, 8, 16.0, -1, "32", 30, 512])
def test_reject_cache_step(step):
    with pytest.raises(ValueError, match="cache step"):
        generate_local(None, None, [], max_tokens=1, cache_step=step)


def test_cache_growth_is_local_to_both_single_and_batched_caches():
    mx = pytest.importorskip("mlx.core")
    cache = pytest.importorskip("mlx_lm.models.cache")
    from faraday_compute.mlx_batch import _cache_factory

    model = SimpleNamespace(layers=[None])
    original = (cache.KVCache.step, cache.BatchKVCache.step)
    for interval in (32, 64):
        make = _cache_factory(model, interval)
        left, right = make()[0], make()[0]
        data = mx.ones((1, 1, 7, 4))
        left.update_and_fetch(data, data)
        assert left.keys.shape[2] == interval
        assert right.empty()
        pair = left.merge([left, right])
        next_data = mx.ones((2, 1, 1, 4))
        pair.update_and_fetch(next_data, next_data)
        assert pair.keys.shape[2] == 7 + interval
        assert pair.size() == 8
        # Cross the growth boundary. Both the shared history and the
        # suffix of the independent row must survive the allocation.
        later = mx.full((2, 1, interval, 4), 2.0)
        k, v = pair.update_and_fetch(later, later)
        assert pair.size() == 8 + interval
        for data in (k, v):
            assert mx.all(data[0, :, :8] == 1).item()
            assert mx.all(data[1, :, :7] == 0).item()
            assert mx.all(data[1, :, 7] == 1).item()
            assert mx.all(data[:, :, 8:] == 2).item()
    assert (cache.KVCache.step, cache.BatchKVCache.step) == original
    assert type(_cache_factory(model, None)()[0]) is cache.KVCache
    model.make_cache = lambda: [cache.RotatingKVCache(max_size=64)]
    with pytest.raises(ValueError, match="ordinary empty"):
        _cache_factory(model, 32)
