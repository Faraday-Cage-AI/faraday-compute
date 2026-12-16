import pytest

from faraday_compute.mlx_batch import generate_local
from faraday_compute.mlx_choices import _integer
from faraday_compute.scalar_completion import ScalarFormat


class Alphabet:
    eos_token_id = 1

    def convert_tokens_to_ids(self, token):
        return {"<|im_end|>": 1, "<|endoftext|>": 2}[token]

    def encode(self, text, *, add_special_tokens):
        assert not add_special_tokens
        return list(map(ord, text))

    def decode(self, ids):
        return "".join(map(chr, ids))

    def apply_chat_template(self, chat, **kwargs):
        return chat[-1]["content"]


def test_decimal_prefixes_and_all_stop_positions():
    stops = {1, 2}
    legal, after = _integer(Alphabet(), stops, 128, 20)

    def walk(text):
        s = 0
        for x in map(ord, text):
            if x not in legal[s]:
                return set()
            s = after[s][legal[s].index(x)]
        return set(legal[s])

    digits = set(range(48, 58))
    assert walk("") == digits | {45}
    assert walk("-") == digits - {48}
    assert walk("0") == stops
    assert walk("01") == walk("-0") == walk("+1") == walk("3.") == set()
    for sign in ("", "-"):
        for first in map(str, range(1, 10)):
            for n in range(18):
                text = sign + first + "01234567890123456"[:n]
                assert walk(text) == (stops if n == 17 else digits | stops)
                assert walk(text + chr(1)) == stops
                assert walk(text + chr(2)) == stops
            assert not walk(sign + first * 19)


def test_reject_incompatible_numeric_tokenizers_and_limits():
    with pytest.raises(ValueError, match="18 digits"):
        _integer(Alphabet(), {1, 2}, 128, 19)
    for args in (({45, 1}, 128), ({1, 2}, 57)):
        with pytest.raises(ValueError, match="round-trip"):
            _integer(Alphabet(), *args, 20)
    for ids in ([], [45, 45], [True], [48]):
        tokenizer = Alphabet()
        tokenizer.encode = lambda *a, ids=ids, **kw: ids
        with pytest.raises(ValueError, match="round-trip"):
            _integer(tokenizer, {1, 2}, 128, 20)


def test_numeric_and_unrestricted_prompts_with_real_qwen3():
    mx = pytest.importorskip("mlx.core")
    qwen = pytest.importorskip("mlx_lm.models.qwen3")
    mx.random.seed(771)
    model = qwen.Model(
        qwen.ModelArgs(
            model_type="qwen3",
            hidden_size=64,
            num_hidden_layers=2,
            intermediate_size=128,
            num_attention_heads=2,
            rms_norm_eps=1e-6,
            vocab_size=128,
            num_key_value_heads=1,
            max_position_embeddings=1024,
            head_dim=32,
            tie_word_embeddings=False,
            rope_theta=10000.0,
        )
    )
    model.eval()
    rows = [[dict(role="user", content=x)] for x in ["a" * 450 + "7", "c", "a" * 450 + "492", "d"]]
    formats = ["integer", None, "integer", ("x", "y")]
    opts = dict(
        max_tokens=20, prefill_size=2, batch_size=4, prefill_order="remaining", reuse_prefix=True
    )
    batch = generate_local(model, Alphabet(), rows, allowed_answers=formats, **opts)
    assert batch.shared_groups == 1
    for v, chat, kind in zip(batch.rows, rows, formats, strict=True):
        single = generate_local(model, Alphabet(), [chat], allowed_answers=[kind], **opts).rows[0]
        assert (single.text, single.finish) == (v.text, v.finish)
        if kind == "integer":
            assert v.finish == "stop"
            assert ScalarFormat("integer").match_literal(v.text) == v.text
        elif kind:
            assert v.finish == "stop" and v.text in kind
