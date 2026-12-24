"""Dependency-free evaluation runner, also mounted into customer Kubernetes Jobs.

Dataset rows: {"id": "case-1", "input": "...", "expected": "..."}.
The CLI emits only aggregates. Managed synthetic checks may include test positions.
No prompts, completions, case identifiers or credentials are logged.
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
from collections import Counter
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


_FAILURE_KINDS = frozenset(
    {
        "length_limit",
        "empty_reply",
        "non_text",
        "invalid_response",
        "invalid_usage",
        "incomplete_batch",
        "timeout",
        "request_failed",
    }
)


def valid_failure_counts(report: dict) -> bool:
    """Only allow a complete partition of failed cases with fixed, non-sensitive labels."""
    counts, errors = report.get("failure_counts"), report.get("errors")
    return (
        isinstance(counts, dict)
        and type(errors) is int
        and counts.keys() <= _FAILURE_KINDS
        and all(type(n) is int and n > 0 for n in counts.values())
        and sum(counts.values()) == errors
    )


class EvaluationFailure(ValueError):
    """Carry an aggregate category through callbacks without parsing provider messages."""

    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind if kind in _FAILURE_KINDS else "request_failed"


def completed_answer(result: dict) -> str:
    """Accept one finished text answer, never a partial answer or unfinished tool turn."""
    choices = result.get("choices")
    if not isinstance(choices, list) or len(choices) != 1:
        raise ValueError("Expected one completion")
    choice = choices[0]
    reason = choice.get("finish_reason") if isinstance(choice, dict) else None
    if reason != "stop":
        kind = "invalid_response"
        if reason == "length":
            kind = "length_limit"
        elif reason in ("tool_calls", "function_call", "content_filter"):
            kind = "non_text"
        raise EvaluationFailure(kind, "Completion did not finish normally")
    message = choice.get("message")
    if not isinstance(message, dict) or message.get("role") != "assistant":
        raise ValueError("Expected an assistant completion")
    if (
        message.get("tool_calls") not in (None, [])
        or message.get("function_call") is not None
        or message.get("refusal") not in (None, "")
    ):
        raise EvaluationFailure("non_text", "Expected a completed text answer")
    answer = message.get("content")
    if not isinstance(answer, str) or not answer.strip():
        raise EvaluationFailure("empty_reply", "Expected a nonempty text completion")
    return answer


def prompt_order(prompts: list[str], width: int) -> list[int]:
    """Plan one set of independent prompts, retaining each original position."""
    original = list(range(len(prompts)))
    if width <= 1 or len(prompts) <= width:
        return original
    # The controller has no tokenizer. UTF-8 lengths approximate prefill work.
    # Keep the largest prompts in the last (potentially partial) batch.
    lengths = [len(text.encode("utf-8", "surrogatepass")) for text in prompts]
    order = sorted(original, key=lengths.__getitem__)

    def padded(sizes):
        total = 0
        for offset in range(0, len(sizes), width):
            group = sizes[offset : offset + width]
            total += max(group) * len(group)
        return total

    if padded([lengths[i] for i in order]) >= padded(lengths):
        return original
    # Clustering large or escape-heavy prompts must not turn legal requests
    # into oversized ones. Leave room for the envelope under the 2 MiB limit.
    for offset in range(0, len(order), width):
        group = order[offset : offset + width]
        if len(group) > 1 and sum(len(json.dumps(prompts[i])) for i in group) > 2_000_000:
            return original
    return order


def _batch_order(cases: list[dict], width: int) -> list[dict]:
    """Group similarly sized inputs within one already selected, independent evaluation."""
    if width == 1 or len(cases) <= width:
        return cases
    return [cases[i] for i in prompt_order([case["input"] for case in cases], width)]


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
    batch_size: int = 1,
    on_answer=None,
    synthetic_diagnostics: bool = False,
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
    if type(batch_size) is not int or not 1 <= batch_size <= 32:
        raise ValueError("Evaluation batch size must be between 1 and 32")
    if batch_size > 1 and completion is None:
        raise ValueError("Batching requires a managed evaluation worker")
    cases = load_cases(dataset, dataset_sha256, max_samples, metric)
    # Index the selected file before length-based batching. Only a successfully
    # scored answer can move a row out of the error set, even on a partial batch.
    positions = {case["id"]: n for n, case in enumerate(cases, 1)} if synthetic_diagnostics else {}
    batch_timings = []
    unscored = set(positions.values())
    incorrect = []
    passed, prompt_tokens, completion_tokens = 0, 0, 0
    failure_counts = Counter()
    latencies = []
    # Ignore environment proxies so a customer's payload is not sent to a proxy unexpectedly.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def invoke(group):
        bodies = [
            {
                "model": model,
                "messages": [{"role": "user", "content": case["input"]}],
                "temperature": 0,
                "max_tokens": max_tokens,
            }
            for case in group
        ]
        if len(group) > 1:
            responses = completion(bodies)
            if not isinstance(responses, list) or len(responses) != len(group):
                raise EvaluationFailure("incomplete_batch", "Incomplete evaluation batch")
            return responses
        if completion is not None:
            return [completion(bodies[0])]
        request = urllib.request.Request(
            base_url.rstrip("/") + "/chat/completions",
            data=json.dumps(bodies[0]).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        )
        with opener.open(request, timeout=request_timeout_seconds) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError("Response exceeds limit")
        return [json.loads(raw)]

    failures = (urllib.error.URLError, OSError, ValueError, KeyError, IndexError, TypeError)
    measurements = {}
    complete_usage = True
    evaluation_started = time.perf_counter()
    cases = _batch_order(cases, batch_size)
    for offset in range(0, len(cases), batch_size):
        group = cases[offset : offset + batch_size]
        if before_request is not None:
            before_request()
        start = time.perf_counter()
        try:
            responses = invoke(group)
        except failures as exc:
            # Never retry a batch whose execution is unknown, including as individual prompts.
            kind = "request_failed"
            if isinstance(exc, EvaluationFailure):
                kind = exc.kind
            elif isinstance(exc, json.JSONDecodeError):
                kind = "invalid_response"
            elif isinstance(exc, TimeoutError) or isinstance(
                getattr(exc, "reason", None), TimeoutError
            ):
                kind = "timeout"
            failure_counts[kind] += len(group)
            continue
        finally:
            # Every case waits for the full invocation, even when sharing one GPU pass.
            elapsed = (time.perf_counter() - start) * 1000
            latencies.extend([elapsed] * len(group))
            if positions and len(positions) <= 1000:
                # Preserve batch membership on timeouts too. Never persist prompt or reply text.
                batch_timings.append(
                    {
                        "rows": [positions[c["id"]] for c in group],
                        "latency_ms": round(elapsed, 3),
                    }
                )
        for case, result in zip(group, responses, strict=True):
            try:
                if not isinstance(result, dict):
                    raise ValueError("Expected a completion response")
                worker = result.get("worker_metrics")
                if completion is not None and isinstance(worker, dict):
                    # Retain only bounded numeric measurements from the managed worker.
                    for key, bound in (
                        ("runtime_load_ms", 86_400_000),
                        ("weights_load_ms", 86_400_000),
                        ("peak_allocated_bytes", 2**40),
                    ):
                        value = worker.get(key)
                        if type(value) is int and 0 < value <= bound:
                            measurements[key] = max(measurements.get(key, 0), value)
                usage = result.get("usage")
                if usage is None:
                    usage = {}
                if not isinstance(usage, dict):
                    raise EvaluationFailure("invalid_usage", "Invalid token usage")
                prompt = usage.get("prompt_tokens", 0)
                output_tokens = usage.get("completion_tokens", 0)
                if any(type(n) is not int or n < 0 for n in (prompt, output_tokens)):
                    raise EvaluationFailure("invalid_usage", "Invalid token usage")
                # A rejected/truncated reply can still consume tokens. Keep valid usage
                # even when the completion below cannot qualify for the release gate.
                complete_usage &= prompt > 0 and output_tokens > 0
                prompt_tokens += prompt
                completion_tokens += output_tokens
                answer = completed_answer(result)
                if on_answer is not None:
                    on_answer(case, answer)
                correct = score_answer(answer, case["expected"], metric)
                passed += int(correct)
                if positions:
                    position = positions[case["id"]]
                    unscored.remove(position)
                    if not correct:
                        incorrect.append(position)
            except EvaluationFailure as exc:
                failure_counts[exc.kind] += 1
            except failures:
                failure_counts["invalid_response"] += 1
    errors = sum(failure_counts.values())
    latencies.sort()

    def percentile(p):
        return round(latencies[max(0, math.ceil(len(latencies) * p) - 1)], 2)

    score = passed / len(cases)
    diagnostics = {}
    if batch_timings:
        diagnostics["synthetic_batches"] = batch_timings
    if positions and (unscored or incorrect):
        diagnostics["synthetic_test_rows"] = {
            "incorrect": sorted(incorrect),
            "errors": sorted(unscored),
        }
    return {
        "schema_version": 1,
        **diagnostics,
        **({"worker_metrics": measurements} if measurements else {}),
        **(
            {
                "batch_size": batch_size,
                "batches": math.ceil(len(cases) / batch_size),
            }
            if batch_size > 1
            else {}
        ),
        # Time the full window for both cluster HTTP requests and managed batches.
        # Summing request latencies would count each batch once per answer.
        "evaluation_elapsed_ms": round((time.perf_counter() - evaluation_started) * 1000, 2),
        **({"usage_incomplete": True} if not complete_usage else {}),
        "model": model,
        "dataset_sha256": dataset_sha256,
        "metric": metric,
        "total": len(cases),
        "passed": passed,
        "errors": errors,
        **({"failure_counts": dict(failure_counts)} if errors else {}),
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
