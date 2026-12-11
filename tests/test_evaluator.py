import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from faraday_compute.evaluator import evaluate, load_cases, score_answer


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
