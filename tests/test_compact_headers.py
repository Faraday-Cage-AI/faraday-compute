"""Both backends must agree with independent causal LM prompts."""

from dataclasses import replace

import pytest

from faraday_compute.header_scorer import DecoderHeaderScorer
from faraday_compute.mlx_header_scorer import MLXHeaderScorer
from faraday_compute.quantity_scoring import HeaderQuery

pytestmark = pytest.mark.benchmark


class Tokenizer:
    pad_token_id = 0

    def __init__(self):
        self.prompts = []

    def apply_chat_template(self, messages, **kwargs):
        self.prompts.append(messages)
        return messages[0]["content"] + " | " + messages[1]["content"] + "!"

    def __call__(self, texts, **kwargs):
        return {"input_ids": [[ord(c) % 90 + 2 for c in s] for s in texts]}


names = ("new", "return", "latest returns " + "x" * 35, "site")
queries = (
    HeaderQuery("short", names, "ABC"),
    HeaderQuery("a longer instruction", tuple(reversed(names)), "ABCD"),
    HeaderQuery("one column", ("new",), "ABC"),
)


@pytest.mark.parametrize("cls", [DecoderHeaderScorer, MLXHeaderScorer])
def test_only_the_name_is_inserted_into_the_answer_form(cls):
    tok = Tokenizer()
    query = queries[0]
    worker = cls(None, tok, answer_form=True)
    rows = worker._encode(query)
    (prompt,) = tok.prompts
    assert prompt == [
        {"role": "system", "content": "short"},
        {
            "role": "user",
            "content": "Classify the following column. Complete the line with its letter.",
        },
    ]
    start = "short | " + prompt[1]["content"] + "!"
    assert rows == tok([f"{start}Column: {n}\nAnswer:" for n in names])["input_ids"]
    strict = replace(worker, answer_form="strict")
    strict_rows = strict._encode(query)
    assert len(tok.prompts) == 2
    text = tok.prompts[-1][1]["content"]
    assert "key qualifier differs" in text
    assert strict_rows == tok([f"short | {text}!Column: {n}\nAnswer:" for n in names])["input_ids"]
    with pytest.raises(ValueError, match="plain column"):
        strict._encode(replace(query, names=("a\nB",)))
    with pytest.raises(ValueError, match="answer_form"):
        replace(worker, answer_form="unknown")
    default = cls(None, tok)
    assert default._encode(query) == tok([f"short | {n}!" for n in names])["input_ids"]
    with pytest.raises(ValueError, match="boolean"):
        cls(None, tok, answer_form=1)
    for invalid in ("new\nAnswer", "bad<|im_end|>", " padded"):
        with pytest.raises(ValueError, match="plain column"):
            worker.score_many((replace(query, names=(invalid,)),))


def test_torch_answer_form_matches_individual_prompts():
    torch = pytest.importorskip("torch")
    pytest.importorskip("transformers")
    from transformers import Qwen3Config, Qwen3ForCausalLM

    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(271)
        model = Qwen3ForCausalLM(
            Qwen3Config(
                vocab_size=128,
                hidden_size=64,
                intermediate_size=128,
                num_attention_heads=4,
                head_dim=16,
                num_key_value_heads=2,
                num_hidden_layers=2,
                max_position_embeddings=512,
            )
        ).eval()
    tok = Tokenizer()
    scorer = DecoderHeaderScorer(
        model, tok, answer_form=True, bucket_by_length=True, extra_pass_tokens=0
    )
    with torch.inference_mode():
        results = scorer.score_many(queries)
        for query, scores in zip(queries, results, strict=True):
            ids = [x[0] for x in tok(query.codes)["input_ids"]]
            for name, row in zip(query.names, scorer._encode(query), strict=True):
                direct = model(input_ids=torch.tensor([row])).logits[0, -1, ids]
                assert scores[name] == pytest.approx(direct.tolist(), abs=1e-5)


@pytest.mark.parametrize("bits,tied", [(None, False), (None, True), (4, False), (8, True)])
@pytest.mark.parametrize("form", [False, True])
def test_mlx_matches_full_vocabulary_with_and_without_prefix_sharing(bits, tied, form):
    mx = pytest.importorskip("mlx.core")
    nn = pytest.importorskip("mlx.nn")
    pytest.importorskip("mlx_lm")
    from mlx_lm.models.qwen3 import Model, ModelArgs

    model = Model(
        ModelArgs(
            model_type="qwen3",
            hidden_size=64,
            num_hidden_layers=2,
            intermediate_size=128,
            num_attention_heads=4,
            num_key_value_heads=2,
            head_dim=16,
            max_position_embeddings=512,
            vocab_size=128,
            tie_word_embeddings=tied,
            rms_norm_eps=1e-6,
            rope_theta=10000,
        )
    )
    if bits:
        nn.quantize(model, bits=bits, group_size=64)
    tok = Tokenizer()
    worker = MLXHeaderScorer(model, tok, True, True, 1600, 0, answer_form=form)
    model.train()
    with pytest.raises(ValueError, match="evaluation mode"):
        worker.score_many(queries)
    model.eval()
    with pytest.raises(ValueError, match="exceeds"):
        replace(worker, max_batch_tokens=4).score_many(queries)
    tree = replace(worker, tree_attention=True, bucket_by_length=False, extra_pass_tokens=None)
    for scorer in (worker, replace(worker, reuse_prefix=False), tree):
        results = scorer.score_many(queries)
        for query, scores in zip(queries, results, strict=True):
            ids = mx.array([x[0] for x in tok(query.codes)["input_ids"]])
            assert list(scores) == list(query.names)
            for name, row in zip(query.names, scorer._encode(query), strict=True):
                direct = model(mx.array([row]))[0, -1, ids]
                assert scores[name] == pytest.approx(direct.tolist(), abs=1e-4)
    tok.pad_token_id = 128
    with pytest.raises(ValueError, match="outside"):
        worker.score_many(queries)


@pytest.mark.parametrize("cls", [DecoderHeaderScorer, MLXHeaderScorer])
@pytest.mark.parametrize("invalid", [False, True, 0, -1, 1.5, "2"])
def test_depth_must_be_whole_and_positive(cls, invalid):
    with pytest.raises(ValueError, match="positive integer"):
        cls(None, Tokenizer(), decoder_depth=invalid)


@pytest.mark.parametrize("family", ["qwen3", "llama"])
@pytest.mark.parametrize("reuse", [False, True])
def test_torch_depth_matches_independent_prefix_and_preserves_base(
    offline_model_kernels, family, reuse
):
    import torch
    from transformers import LlamaConfig, LlamaForCausalLM, Qwen3Config, Qwen3ForCausalLM

    config, lm = (
        (Qwen3Config, Qwen3ForCausalLM) if family == "qwen3" else (LlamaConfig, LlamaForCausalLM)
    )
    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(308)
        settings = dict(
            vocab_size=128,
            hidden_size=32,
            head_dim=8,
            intermediate_size=64,
            num_attention_heads=4,
            num_key_value_heads=2,
            max_position_embeddings=512,
            attn_implementation="sdpa",
        )
        base = lm(config(num_hidden_layers=3, **settings)).eval()
        reference = lm(config(num_hidden_layers=2, **settings)).eval()
        weights = base.state_dict()
        reference.load_state_dict({k: weights[k] for k in reference.state_dict()})

    original = base.model.layers
    types = getattr(base.config, "layer_types", None)
    if types is not None:
        types = list(types)
    tok = Tokenizer()
    worker = DecoderHeaderScorer(
        base,
        tok,
        decoder_depth=2,
        bucket_by_length=True,
        extra_pass_tokens=0,
        reuse_prefix=reuse,
        answer_form=True,
    )
    full = replace(worker, decoder_depth=None)
    before = full.score_many(queries)

    def forbidden(*args):
        raise AssertionError("The last block should not run")

    handle = original[2].register_forward_pre_hook(forbidden)
    try:
        with pytest.raises(ValueError, match="exceeds"):
            replace(worker, decoder_depth=4).score_many(queries)
        observed = worker.score_many(queries)
    finally:
        handle.remove()
    with torch.inference_mode():
        for query, scores in zip(queries, observed, strict=True):
            letters = [x[0] for x in tok(query.codes)["input_ids"]]
            for name, row in zip(query.names, worker._encode(query), strict=True):
                direct = reference(input_ids=torch.tensor([row])).logits[0, -1, letters]
                assert scores[name] == pytest.approx(direct.tolist(), abs=1e-5)
    assert original is base.model.layers
    assert len(original) == base.config.num_hidden_layers == 3
    assert getattr(base.config, "layer_types", None) == types
    assert replace(worker, decoder_depth=3).score_many(queries) == before
    assert full.score_many(queries) == before


@pytest.mark.parametrize("tied", [True, False])
def test_mlx_depth_runs_only_the_requested_layers(tied):
    mx = pytest.importorskip("mlx.core")
    nn = pytest.importorskip("mlx.nn")
    pytest.importorskip("mlx_lm")
    from mlx_lm.models.qwen3 import Model, ModelArgs

    args = ModelArgs(
        model_type="qwen3",
        hidden_size=64,
        num_hidden_layers=3,
        intermediate_size=128,
        num_attention_heads=4,
        num_key_value_heads=2,
        head_dim=16,
        max_position_embeddings=512,
        vocab_size=128,
        tie_word_embeddings=tied,
        rms_norm_eps=1e-6,
        rope_theta=10000,
    )
    model = Model(args)
    nn.quantize(model, bits=4, group_size=64)
    model.eval()
    tok = Tokenizer()
    full = MLXHeaderScorer(model, tok, bucket_by_length=True, extra_pass_tokens=0)
    before = full.score_many(queries)
    layers = model.model.layers
    with pytest.raises(ValueError, match="exceeds"):
        replace(full, decoder_depth=4).score_many(queries)
    small = Model(replace(args, num_hidden_layers=2))
    small.model.layers = layers[:2]
    small.model.embed_tokens = model.model.embed_tokens
    small.model.norm = model.model.norm
    if not tied:
        small.lm_head = model.lm_head
    small.eval()
    partial = replace(full, decoder_depth=2)
    tree = replace(partial, tree_attention=True, bucket_by_length=False, extra_pass_tokens=None)
    for worker in (partial, replace(partial, reuse_prefix=False), tree):
        for q, scores in zip(queries, worker.score_many(queries), strict=True):
            ids = mx.array([x[0] for x in tok(q.codes)["input_ids"]])
            for name, row in zip(q.names, worker._encode(q), strict=True):
                direct = small(mx.array([row]))[0, -1, ids]
                assert scores[name] == pytest.approx(direct.tolist(), abs=1e-4)
    assert model.model.layers is layers and len(layers) == 3
    assert replace(full, decoder_depth=3).score_many(queries) == before
    assert full.score_many(queries) == before


def test_mlx_tree_isolates_neighbors_and_resets_positions_after_splitting():
    mx = pytest.importorskip("mlx.core")
    pytest.importorskip("mlx_lm")
    from mlx_lm.models.qwen3 import Model, ModelArgs

    model = Model(
        ModelArgs(
            model_type="qwen3",
            hidden_size=64,
            num_hidden_layers=2,
            intermediate_size=128,
            num_attention_heads=4,
            num_key_value_heads=2,
            head_dim=16,
            max_position_embeddings=1024,
            vocab_size=128,
            tie_word_embeddings=False,
            rms_norm_eps=1e-6,
            rope_theta=10000,
        )
    )
    model.eval()
    worker = MLXHeaderScorer(model, Tokenizer(), tree_attention=True)
    labels = ("aa", "aab", *[c * 63 for c in "abcdefghijkl"], "z")
    tasks = (HeaderQuery("first", labels, "ABC"), *queries)
    baseline = worker.score_many(tasks)
    split = replace(worker, max_batch_tokens=360).score_many(tasks)
    changed = replace(tasks[0], names=("different", *labels[1:]))
    perturbed = worker.score_many((changed, *tasks[1:]))
    for i, task in enumerate(tasks):
        assert list(baseline[i]) == list(split[i]) == list(task.names)
        ids = mx.array([x[0] for x in worker.tokenizer(task.codes)["input_ids"]])
        for name, row in zip(task.names, worker._encode(task), strict=True):
            expected = model(mx.array([row]))[0, -1, ids].tolist()
            assert baseline[i][name] == pytest.approx(expected, abs=1e-4)
            assert split[i][name] == pytest.approx(expected, abs=1e-4)
            if i or name != "aa":
                assert perturbed[i][name] == pytest.approx(expected, abs=1e-4)

    for options in ({"reuse_prefix": False}, {"bucket_by_length": True}, {"tree_attention": 1}):
        with pytest.raises(ValueError, match="Tree scoring|tree_attention"):
            replace(worker, **options).score_many(tasks)
    model.args.rope_scaling = {"rope_type": "yarn"}
    with pytest.raises(ValueError, match="rotary"):
        worker.score_many(tasks)


@pytest.mark.parametrize("cls", [DecoderHeaderScorer, MLXHeaderScorer])
@pytest.mark.parametrize("form", [False, True, "strict"])
def test_identifier_words_only_change_prompt_names(cls, form, monkeypatch):
    tokenizer = Tokenizer()
    original = cls(None, tokenizer, answer_form=form)
    candidate = replace(original, normalize_headers=True)
    query = HeaderQuery("Find Net_KG", ("netWeightKg", "USDPerUnit", "IN__STOCK-A"), "ABC")
    expected = replace(query, names=("net weight kg", "usd per unit", "in stock a"))
    assert candidate._encode(query) == original._encode(expected)
    assert all(msg[0]["content"] == query.instruction for msg in tokenizer.prompts)
    assert original._encode(query) != candidate._encode(query)

    def compute(self, packs, letters, pad):
        return [
            [float(i), 2.0, 3.0] for pack in packs for _, group in pack for i in range(len(group))
        ]

    monkeypatch.setattr(cls, "_compute", compute)
    # A spelling collision in another independent query is harmless.
    first, second = candidate.score_many((query, expected))
    assert tuple(first) == query.names
    assert tuple(second) == expected.names
    assert list(first.values()) == list(second.values())
    assert [v[0] for v in first.values()] == [0.0, 1.0, 2.0]


@pytest.mark.parametrize("cls", [DecoderHeaderScorer, MLXHeaderScorer])
def test_validate_normalized_labels_before_inference(cls):
    tokenizer = Tokenizer()
    with pytest.raises(ValueError, match="normalize_headers"):
        cls(None, tokenizer, normalize_headers=1)
    candidate = cls(None, tokenizer, normalize_headers=True)
    for bad in ("unexpected\nline", "padded ", "<|im_end|>", "-"):
        with pytest.raises(ValueError, match="plain column"):
            candidate.score_many((queries[0], HeaderQuery("second", (bad,), "ABC")))
    collision = HeaderQuery("second", ("netWeight", "net_weight"), "ABC")
    with pytest.raises(ValueError, match="coincide"):
        candidate.score_many((queries[0], collision))
    assert len(replace(candidate, normalize_headers=False)._encode(collision)) == 2
