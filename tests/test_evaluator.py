import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from faraday_compute.evaluator import _batch_order, evaluate, load_cases, score_answer


@pytest.mark.parametrize(
    "actual,expected,metric,result",
    [
        (" yes ", "yes", "exact_match", True),
        ("Yes", "yes", "exact_match", False),
        ("The answer is yes", "yes", "contains", True),
        ('{"a":1,"b":2}', '{"b":2,"a":1}', "json_match", True),
        ('{"a":true}', '{"a":1}', "json_match", False),
        ("not json", '{"a":1}', "json_match", False),
    ],
)
def test_scoring(actual, expected, metric, result):
    assert score_answer(actual, expected, metric) == result


def dataset(tmp_path):
    path = tmp_path / "eval.jsonl"
    path.write_text(
        "\n".join(json.dumps({"id": str(i), "input": str(i), "expected": "yes"}) for i in range(3))
    )
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def test_dataset_mismatch_is_rejected_before_requests(tmp_path):
    path, _ = dataset(tmp_path)
    with pytest.raises(ValueError, match="SHA-256"):
        load_cases(path, "0" * 64, 100, "exact_match")


def test_mixed_lengths_keep_selection_answers_and_guard_per_batch(tmp_path):
    path = tmp_path / "mixed.jsonl"
    prompts = ["x" * 200, "ab", "z" * 80, "cd", "d" * 120, "e"]
    cases = [
        {"id": str(i), "input": text, "expected": f"answer {i}"} for i, text in enumerate(prompts)
    ]
    path.write_text("\n".join(map(json.dumps, cases)))
    calls = []
    guards = []

    def complete(body):
        batch = body if isinstance(body, list) else [body]
        indexes = [prompts.index(b["messages"][0]["content"]) for b in batch]
        calls.append(indexes)
        answers = [
            {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": f"answer {i}"},
                    }
                ],
                "usage": {"prompt_tokens": i + 1, "completion_tokens": 1},
            }
            for i in indexes
        ]
        return answers if isinstance(body, list) else answers[0]

    result = evaluate(
        path,
        hashlib.sha256(path.read_bytes()).hexdigest(),
        "https://test",
        "model",
        "",
        max_samples=5,
        batch_size=2,
        before_request=lambda: guards.append(len(calls)),
        completion=complete,
    )
    assert calls == [[1, 3], [2, 4], [0]]
    assert guards == [0, 1, 2]
    assert result["gate_passed"] and result["passed"] == 5
    assert result["tokens"] == {"prompt": 15, "completion": 5}


@pytest.mark.parametrize("diagnostics", [False, True])
def test_synthetic_positions_follow_file_and_separate_errors(tmp_path, diagnostics):
    prompts = ["x" * 200, "ab", "z" * 80, "cd", "d" * 120, "e"]
    path = tmp_path / "mixed.jsonl"
    path.write_text(
        "\n\n".join(
            json.dumps({"id": f"private-id-{i}", "input": prompt, "expected": "correct"})
            for i, prompt in enumerate(prompts)
        )
    )
    calls = []

    def complete(body):
        batch = body if isinstance(body, list) else [body]
        indexes = [prompts.index(b["messages"][0]["content"]) for b in batch]
        calls.append(indexes)
        if indexes == [2, 4]:
            raise TimeoutError("private error")
        answers = [
            {
                "choices": [
                    {
                        "finish_reason": "length" if i == 3 else "stop",
                        "message": {
                            "role": "assistant",
                            "content": "correct" if i == 1 else "private answer",
                        },
                    }
                ]
            }
            for i in indexes
        ]
        return answers if isinstance(body, list) else answers[0]

    result = evaluate(
        path,
        hashlib.sha256(path.read_bytes()).hexdigest(),
        "https://test",
        "model",
        "",
        max_samples=5,
        batch_size=2,
        completion=complete,
        synthetic_diagnostics=diagnostics,
    )
    assert calls == [[1, 3], [2, 4], [0]]
    assert result["passed"] == 1 and result["errors"] == 3 and not result["gate_passed"]
    assert result["failure_counts"] == {"timeout": 2, "length_limit": 1}
    assert "private" not in json.dumps(result)
    if diagnostics:
        assert result["synthetic_test_rows"] == {"incorrect": [1], "errors": [3, 4, 5]}
        assert [b["rows"] for b in result["synthetic_batches"]] == [[2, 4], [3, 5], [1]]
        assert all(b["latency_ms"] >= 0 for b in result["synthetic_batches"])
    else:
        assert "synthetic_test_rows" not in result
        assert "synthetic_batches" not in result


def test_preserve_order_for_single_calls_no_gain_or_oversized_json():
    mixed = [{"input": text} for text in ("xxxx", "a", "yy", "b")]
    assert _batch_order(mixed, 1) == mixed
    assert _batch_order(mixed, 4) == mixed
    same_work = [mixed[i] for i in (0, 2, 1, 3)]
    assert _batch_order(same_work, 2) == same_work
    # Each large string fits by itself but two escaped strings exceed the envelope.
    large = [{"input": text} for text in ("🧪" * 90_000, "a", "🌎" * 90_000, "b")]
    assert _batch_order(large, 2) == large


@pytest.mark.parametrize("failure", [None, "timeout", "partial", "truncated"])
def test_batch_gate_counts_each_case_and_never_replays(tmp_path, failure):
    path, digest = dataset(tmp_path)
    calls, guards = [], []

    def complete(body):
        group = body if isinstance(body, list) else [body]
        calls.append([r["messages"][0]["content"] for r in group])
        assert all(set(r) == {"messages", "model", "temperature", "max_tokens"} for r in group)
        answer = {
            "choices": [
                {"finish_reason": "stop", "message": {"role": "assistant", "content": "yes"}}
            ],
            "usage": {"prompt_tokens": 5, "completion_tokens": 2},
        }
        if not isinstance(body, list):
            return answer
        if failure == "timeout":
            raise TimeoutError("private")
        if failure == "partial":
            return [answer]
        if failure == "truncated":
            return [answer, {**answer, "choices": [{"finish_reason": "length"}]}]
        return [answer, answer]

    result = evaluate(
        path,
        digest,
        "https://test",
        "model",
        "",
        min_score=0,
        before_request=lambda: guards.append(True),
        completion=complete,
        batch_size=2,
    )
    assert calls == [["0", "1"], ["2"]] and len(guards) == 2
    assert result["total"] == 3 and result["batch_size"] == 2
    assert result["batches"] == 2 and result["evaluation_elapsed_ms"] >= 0
    assert result["errors"] == {None: 0, "timeout": 2, "partial": 2, "truncated": 1}[failure]
    assert (
        result.get("failure_counts")
        == {
            None: None,
            "timeout": {"timeout": 2},
            "partial": {"incomplete_batch": 2},
            "truncated": {"length_limit": 1},
        }[failure]
    )
    assert result["passed"] == 3 - result["errors"]
    assert result["gate_passed"] is (failure is None)
    counted = 1 if failure in ("timeout", "partial") else 3
    assert result["tokens"] == {"prompt": 5 * counted, "completion": 2 * counted}
    assert "private" not in json.dumps(result)


def test_reply_errors_do_not_leak_or_count_finished_misses(tmp_path):
    path, digest = dataset(tmp_path)
    replies = iter(
        [
            {"choices": [{"finish_reason": "private-value"}]},
            {
                "choices": [
                    {"finish_reason": "stop", "message": {"role": "assistant", "content": " "}}
                ]
            },
            {
                "choices": [
                    {"finish_reason": "stop", "message": {"role": "assistant", "content": "no"}}
                ]
            },
        ]
    )
    result = evaluate(
        path, digest, "https://test", "model", "", min_score=0, completion=lambda _: next(replies)
    )
    assert result["passed"] == 0 and result["errors"] == 2 and not result["gate_passed"]
    assert result["failure_counts"] == {"invalid_response": 1, "empty_reply": 1}
    assert "private-value" not in json.dumps(result)


def test_stop_before_next_batch_prevents_dispatch(tmp_path):
    path, digest = dataset(tmp_path)
    sent = []

    def guard():
        if sent:
            raise RuntimeError("stopped")

    with pytest.raises(RuntimeError, match="stopped"):
        evaluate(
            path,
            digest,
            "https://test",
            "model",
            "",
            batch_size=2,
            before_request=guard,
            completion=sent.append,
        )
    assert len(sent) == 1 and len(sent[0]) == 2
    with pytest.raises(ValueError, match="managed evaluation worker"):
        evaluate(path, digest, "https://test", "model", "secret", batch_size=2)


def test_evaluation_over_real_http_counts_failures_and_emits_only_aggregates(tmp_path):
    path, digest = dataset(tmp_path)
    captured = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            captured.append((self.path, body, self.headers["Authorization"]))
            if len(captured) == 3:
                self.send_error(503)
                return
            answer = "yes" if len(captured) == 1 else "no"
            self.send_response(200)
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "choices": [
                            {
                                "finish_reason": "stop",
                                "message": {"role": "assistant", "content": answer},
                            }
                        ],
                        "usage": {"prompt_tokens": 5, "completion_tokens": 1},
                    }
                ).encode()
            )

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        report = evaluate(
            path,
            digest,
            f"http://127.0.0.1:{server.server_port}/v1",
            "test-model",
            "test-key",
            min_score=0.3,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert report["total"] == 3 and report["passed"] == 1 and report["errors"] == 1
    assert report["evaluation_elapsed_ms"] > 0
    assert report["score"] == 1 / 3
    assert report["gate_passed"] is False  # Errors block even if score clears the threshold.
    assert report["tokens"] == {"prompt": 10, "completion": 2}
    assert captured[0][0] == "/v1/chat/completions"
    assert captured[0][2] == "Bearer test-key"
    assert "test-key" not in json.dumps(report) and "choices" not in report


@pytest.mark.parametrize(
    "change",
    [
        {"finish_reason": "length"},
        {"finish_reason": "content_filter"},
        {"finish_reason": "tool_calls"},
        {"finish_reason": None},
        {"message": {"role": "assistant", "content": "yes", "refusal": "refused"}},
        {"message": {"role": "assistant", "content": "yes", "tool_calls": [{}]}},
        {"message": {"role": "assistant", "content": "yes", "function_call": {}}},
        {"message": {"role": "user", "content": "yes"}},
        {"message": None},
        {"message": {"role": "assistant", "content": ""}},
    ],
)
def test_incomplete_answer_never_passes_gate_but_keeps_token_usage(tmp_path, change):
    path, digest = dataset(tmp_path)
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            calls.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "choices": [
                            {
                                "finish_reason": "stop",
                                "message": {"role": "assistant", "content": "yes"},
                                **change,
                            }
                        ],
                        "usage": {"prompt_tokens": 5, "completion_tokens": 1},
                    }
                ).encode()
            )

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()
    try:
        report = evaluate(
            path,
            digest,
            f"http://127.0.0.1:{server.server_port}/v1",
            "test-model",
            "test-key",
            min_score=0,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert report["passed"] == 0 and report["errors"] == 3
    assert report["gate_passed"] is False
    assert report["tokens"] == {"prompt": 15, "completion": 3}
    assert len(calls) == 3  # No hidden retries or extra provider charges.
