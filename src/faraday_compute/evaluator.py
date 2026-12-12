"""Dependency-free evaluation runner, also mounted into customer Kubernetes Jobs.

Dataset rows: {"id": "case-1", "input": "...", "expected": "..."}.
Only aggregate results are emitted. No prompts, completions, or credentials are logged.
"""

import argparse
import hashlib
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

MAX_DATASET_BYTES = 64 * 1024 * 1024
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


def score_answer(actual: str, expected: str, metric: str) -> bool:
    if metric == "exact_match":
        return actual.strip() == expected.strip()
    if metric == "contains":
        return expected.strip() in actual.strip()
    if metric == "json_match":
        try:
            # Canonical serialization preserves JSON boolean/number type distinctions.
            def canonical(text):
                return json.dumps(json.loads(text), sort_keys=True, separators=(",", ":"))

            return canonical(actual) == canonical(expected)
        except (ValueError, TypeError):
            return False
    raise ValueError("Unknown metric")


def load_cases(path: Path, expected_sha256: str, max_samples: int, metric: str) -> list[dict]:
    with path.open("rb") as handle:
        data = handle.read(MAX_DATASET_BYTES + 1)
    if len(data) > MAX_DATASET_BYTES:
        raise ValueError("Dataset exceeds 64 MiB")
    if hashlib.sha256(data).hexdigest() != expected_sha256:
        raise ValueError("Dataset SHA-256 does not match the reviewed dataset")
    cases, ids = [], set()
    for line in data.decode("utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if not isinstance(row, dict) or set(row) != {"id", "input", "expected"}:
            raise ValueError("Each dataset row must contain only id, input, and expected")
        if any(not isinstance(row[k], str) or not row[k].strip() for k in row):
            raise ValueError("Dataset fields must be nonempty strings")
        if row["id"] in ids:
            raise ValueError("Dataset case ids must be unique")
        if metric == "json_match":
            json.loads(row["expected"])
        ids.add(row["id"])
        cases.append(row)
        if len(cases) >= max_samples:
            break
    if not cases:
        raise ValueError("Dataset is empty")
    return cases


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("Inference endpoint redirects are disabled")


def completed_answer(result: dict) -> str:
    """Accept one finished text answer, never a partial answer or unfinished tool turn."""
    choices = result.get("choices")
    if not isinstance(choices, list) or len(choices) != 1:
        raise ValueError("Expected one completion")
    choice = choices[0]
    if not isinstance(choice, dict) or choice.get("finish_reason") != "stop":
        raise ValueError("Completion did not finish normally")
    message = choice.get("message")
    if not isinstance(message, dict) or message.get("role") != "assistant":
        raise ValueError("Expected an assistant completion")
    if (
        message.get("tool_calls") not in (None, [])
        or message.get("function_call") is not None
        or message.get("refusal") not in (None, "")
    ):
        raise ValueError("Expected a completed text answer")
    answer = message.get("content")
    if not isinstance(answer, str) or not answer.strip():
        raise ValueError("Expected a nonempty text completion")
    return answer


def evaluate(
    dataset: Path,
    dataset_sha256: str,
    base_url: str,
    model: str,
    api_key: str,
    metric: str = "exact_match",
    min_score: float = 0.9,
    max_samples: int = 100,
    max_tokens: int = 256,
    request_timeout_seconds: int = 60,
    before_request=None,
    completion=None,
) -> dict:
    if not api_key and completion is None:
        raise ValueError("Set FARADAY_INFERENCE_API_KEY")
    if not base_url.startswith(("http://", "https://")):
        raise ValueError("The inference endpoint must be HTTP or HTTPS")
    if metric not in ("exact_match", "contains", "json_match"):
        raise ValueError("Unknown metric")
    if not 0 <= min_score <= 1 or not 1 <= max_samples <= 10000:
        raise ValueError("Invalid evaluation threshold or sample count")
    if not 1 <= max_tokens <= 8192 or not 1 <= request_timeout_seconds <= 120:
        raise ValueError("Invalid token or request timeout limit")
    cases = load_cases(dataset, dataset_sha256, max_samples, metric)
    passed, errors, prompt_tokens, completion_tokens = 0, 0, 0, 0
    latencies = []
    # Ignore environment proxies so a customer's payload is not sent to a proxy unexpectedly.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    for case in cases:
        if before_request is not None:
            before_request()
        body = json.dumps(
            {
                "model": model,
                "messages": [{"role": "user", "content": case["input"]}],
                "temperature": 0,
                "max_tokens": max_tokens,
            }
        ).encode()
        request = urllib.request.Request(
            base_url.rstrip("/") + "/chat/completions",
            data=body,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        )
        start = time.perf_counter()
        try:
            if completion is not None:
                result = completion(json.loads(body))
            else:
                with opener.open(request, timeout=request_timeout_seconds) as response:
                    raw = response.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise ValueError("Response exceeds limit")
                result = json.loads(raw)
            if not isinstance(result, dict):
                raise ValueError("Expected a completion response")
            usage = result.get("usage")
            if usage is None:
                usage = {}
            if not isinstance(usage, dict):
                raise ValueError("Invalid token usage")
            prompt = usage.get("prompt_tokens", 0)
            output_tokens = usage.get("completion_tokens", 0)
            if any(type(n) is not int or n < 0 for n in (prompt, output_tokens)):
                raise ValueError("Invalid token usage")
            # A rejected/truncated reply can still consume tokens. Keep valid usage
            # even when the completion below cannot qualify for the release gate.
            prompt_tokens += prompt
            completion_tokens += output_tokens
            answer = completed_answer(result)
            passed += int(score_answer(answer, case["expected"], metric))
        except (urllib.error.URLError, OSError, ValueError, KeyError, IndexError, TypeError):
            errors += 1
        finally:
            latencies.append((time.perf_counter() - start) * 1000)
    latencies.sort()

    def percentile(p):
        return round(latencies[max(0, math.ceil(len(latencies) * p) - 1)], 2)

    score = passed / len(cases)
    return {
        "schema_version": 1,
        "model": model,
        "dataset_sha256": dataset_sha256,
        "metric": metric,
        "total": len(cases),
        "passed": passed,
        "errors": errors,
        "score": score,
        "min_score": min_score,
        "gate_passed": score >= min_score and errors == 0,
        "latency_ms": {"p50": percentile(0.5), "p95": percentile(0.95)},
        "tokens": {"prompt": prompt_tokens, "completion": completion_tokens},
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Evaluate a private OpenAI-compatible model endpoint"
    )
    parser.add_argument("--dataset", required=True, type=Path)
    parser.add_argument("--dataset-sha256", required=True)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument(
        "--metric", choices=["exact_match", "contains", "json_match"], default="exact_match"
    )
    parser.add_argument("--min-score", type=float, default=0.9)
    parser.add_argument("--max-samples", type=int, default=100)
    parser.add_argument("--max-tokens", type=int, default=256)
    parser.add_argument("--request-timeout-seconds", type=int, default=60)
    args = vars(parser.parse_args())
    try:
        report = evaluate(**args, api_key=os.getenv("FARADAY_INFERENCE_API_KEY", ""))
    except (OSError, ValueError) as exc:
        # Dataset parser errors may include data fragments; emit only the exception type.
        print(json.dumps({"error": type(exc).__name__, "detail": "Evaluation input invalid"}))
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0 if report["gate_passed"] else 2


if __name__ == "__main__":
    sys.exit(main())
