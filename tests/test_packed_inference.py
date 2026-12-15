import sys
from types import SimpleNamespace

import pytest

from faraday_compute.packed_inference import generate_packed


class Engine:
    def __init__(self):
        self.calls = []
        self.mutate = lambda rows: rows

    def get_tokenizer(self):
        return self

    def apply_chat_template(self, chat, **kwargs):
        assert kwargs == dict(tokenize=False, add_generation_prompt=True, enable_thinking=False)
        return chat[-1]["content"]

    def __call__(self, prompts, **kwargs):
        assert kwargs == dict(add_special_tokens=False, return_attention_mask=False)
        return {"input_ids": [list(s.encode()) for s in prompts]}

    def generate(self, inputs, params, *, use_tqdm):
        assert not use_tqdm and params.temperature == 0 and params.max_tokens == 32
        self.calls.append(inputs)
        result = []
        for row in inputs:
            ids = row["prompt_token_ids"]
            item = SimpleNamespace(text=bytes(ids).decode(), finish_reason="stop", token_ids=[2, 3])
            result.append(
                SimpleNamespace(
                    prompt_token_ids=ids,
                    outputs=[item],
                    finished=True,
                    num_cached_tokens=len(ids) - 1,
                )
            )
        return self.mutate(result)


@pytest.fixture
def engine(monkeypatch):
    monkeypatch.setitem(sys.modules, "vllm", SimpleNamespace(SamplingParams=SimpleNamespace))
    return Engine()


def chat(prompt):
    return [{"role": "user", "content": prompt}]


def test_token_order_cache_scope_and_output_accounting(engine):
    inputs = [chat(s) for s in ["za", "ac", "ad", "ab", "ac"]]
    inputs[0] = [
        {"role": "system", "content": "A"},
        *chat("demo"),
        {"role": "assistant", "content": "B"},
        *inputs[0],
    ]
    run = generate_packed(engine, inputs, width=2, context_limit=34)
    assert len(run.batch_seconds) == 3 and run.preparation_seconds >= 0
    assert [v.text for v in run.rows] == ["za", "ac", "ad", "ab", "ac"]
    assert all((v.input_tokens, v.output_tokens, v.cached_tokens) == (2, 2, 1) for v in run.rows)
    assert [[bytes(t["prompt_token_ids"]) for t in b] for b in engine.calls] == [
        [b"ab", b"ac"],
        [b"ac", b"ad"],
        [b"za"],
    ]
    salts = {t["cache_salt"] for b in engine.calls for t in b}
    assert len(salts) == 1 and all(salts)
    generate_packed(engine, inputs, context_limit=34)
    assert not salts.intersection(t["cache_salt"] for t in engine.calls[-1])


def test_length_groups_use_encoded_lengths_and_restore_order(engine):
    # The tokenizer maps é to two bytes. Equal lengths preserve arrival order.
    prompts = ["abc", "z", "é", "a", "a", "aa", "longer"]
    inputs = [chat(s) for s in prompts]
    run = generate_packed(engine, inputs, width=3, context_limit=38, batch_order="length")
    assert [r.text for r in run.rows] == prompts
    assert [[bytes(r["prompt_token_ids"]).decode() for r in b] for b in engine.calls] == [
        ["z", "a", "a"],
        ["é", "aa", "abc"],
        ["longer"],
    ]
    assert len(run.batch_seconds) == 3
    salts = {r["cache_salt"] for batch in engine.calls for r in batch}
    assert len(salts) == 1 and all(salts)
    generate_packed(engine, [chat("a")], context_limit=38, batch_order="length")
    assert engine.calls[-1][0]["cache_salt"] not in salts


@pytest.mark.parametrize("issue", ["extra", "missing", "order", "incomplete", "error", "multiple"])
def test_malformed_predictions_are_rejected(engine, issue):
    def mutate(rows):
        if issue == "extra":
            return rows + rows
        if issue == "missing":
            return rows[:1]
        if issue == "order":
            return rows[::-1]
        if issue == "incomplete":
            rows[0].finished = False
        if issue == "error":
            rows[0].outputs[0].finish_reason = "error"
        if issue == "multiple":
            rows[0].outputs *= 2
        return rows

    engine.mutate = mutate
    with pytest.raises(ValueError):
        generate_packed(engine, [chat("a"), chat("b")], context_limit=33)


def test_length_limit_is_preserved(engine):
    def length(rows):
        rows[0].outputs[0].finish_reason = "length"
        del rows[0].num_cached_tokens
        return rows

    engine.mutate = length
    result = generate_packed(engine, [chat("a")], context_limit=33)
    assert result.rows[0].finish == "length" and result.rows[0].cached_tokens is None


@pytest.mark.parametrize(
    "bad",
    [
        [],
        [chat("a")] * 1025,
        [chat("")],
        [chat(" ")],
        [chat("x" * 128001)],
        [chat("u") + chat("v")],
        [[{"role": "system", "content": "a"}]],
        [[{"role": "user", "content": "u", "tool_calls": []}]],
        [chat("a"), chat("too long")],
    ],
)
def test_invalid_file_makes_no_calls(engine, bad):
    with pytest.raises(ValueError):
        generate_packed(engine, bad, width=1, context_limit=33)
    assert not engine.calls


@pytest.mark.parametrize(
    "opts",
    [
        {"width": 0},
        {"width": 513},
        {"width": True},
        {"batch_order": "unsupported"},
        {"batch_order": None},
        {"batch_order": []},
        {"enable_thinking": 0},
        {"max_tokens": 0},
        {"max_tokens": 33},
        {"max_tokens": True},
    ],
)
def test_limits_checked_before_dispatch(engine, opts):
    with pytest.raises(ValueError):
        generate_packed(engine, [chat("a")], context_limit=33, **opts)
    assert not engine.calls


@pytest.fixture
def loads(engine, monkeypatch):
    options = []

    def load(**kwargs):
        options.append(kwargs)
        return engine

    monkeypatch.setattr(sys.modules["vllm"], "LLM", load, raising=False)
    return options


def test_worker_reuses_engine_without_reusing_file_salt(engine, loads, tmp_path):
    from faraday_compute.short_file_worker import ShortFileWorker

    worker = ShortFileWorker(tmp_path)
    files = [worker.run([chat("one"), chat("two"), chat("four")]) for _ in range(2)]
    assert worker.startup_seconds >= 0
    assert len(loads) == 1
    assert loads[0] == dict(
        model=str(tmp_path.resolve()),
        tensor_parallel_size=1,
        trust_remote_code=False,
        max_model_len=640,
        max_num_seqs=96,
        max_num_batched_tokens=8192,
        enable_prefix_caching=True,
        block_size=16,
        language_model_only=True,
        enforce_eager=True,
        disable_log_stats=True,
        gpu_memory_utilization=0.92,
        seed=1729,
    )
    assert len(engine.calls) == 2
    assert engine.calls[0][0]["cache_salt"] != engine.calls[1][0]["cache_salt"]
    for run in files:
        assert run.elapsed_seconds >= 0
        assert [v.text for v in run.result.rows] == ["one", "two", "four"]
        assert (run.input_tokens, run.output_tokens) == (10, 6)
        assert (run.cached_tokens, run.uncached_tokens) == (7, 3)


def test_worker_uses_runtime_default_and_preserves_missing_usage(engine, loads, tmp_path):
    from faraday_compute.short_file_worker import ShortFileWorker

    def missing(rows):
        del rows[0].num_cached_tokens
        rows[0].outputs[0].finish_reason = "length"
        return rows

    engine.mutate = missing
    worker = ShortFileWorker(tmp_path, small_blocks=False)
    assert "block_size" not in loads[0]
    run = worker.run([chat("one"), chat("two")])
    assert run.result.rows[0].finish == "length"
    assert run.cached_tokens is None and run.uncached_tokens is None


@pytest.mark.parametrize("value", [-1, 4, True, "3"])
def test_worker_fails_on_impossible_cache_counts(engine, loads, tmp_path, value):
    from faraday_compute.short_file_worker import ShortFileWorker

    def corrupt(rows):
        rows[0].num_cached_tokens = value
        return rows

    engine.mutate = corrupt
    with pytest.raises(ValueError, match="cache"):
        ShortFileWorker(tmp_path).run([chat("one")])
    assert len(engine.calls) == 1


def test_worker_only_accepts_local_snapshots(loads, tmp_path, engine):
    from faraday_compute.short_file_worker import ShortFileWorker

    with pytest.raises(ValueError):
        ShortFileWorker(tmp_path / "missing")
    with pytest.raises(ValueError):
        ShortFileWorker("remote/model")
    with pytest.raises(ValueError):
        ShortFileWorker(tmp_path, small_blocks=1)
    assert not loads
    with pytest.raises(ValueError, match="context"):
        ShortFileWorker(tmp_path).run([chat("x" * 609)])
    assert not engine.calls
