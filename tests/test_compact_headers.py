"""Both backends must agree with independent causal LM prompts."""

from dataclasses import replace

import pytest

from faraday_compute.header_scorer import DecoderHeaderScorer
from faraday_compute.mlx_header_scorer import MLXHeaderScorer
from faraday_compute.quantity_scoring import HeaderQuery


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
    for share in (True, False):
        scorer = replace(worker, reuse_prefix=share)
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
