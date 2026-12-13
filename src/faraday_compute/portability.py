"""Paired evaluations of the same task with and without reviewed lessons."""

import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

from .chat_contract import ChatMessage
from .completion_text import completion_text
from .evaluator import MAX_RESPONSE_BYTES, NoRedirect, score_answer
from .learning_models import ComparisonSpec, EvaluationSuite, Target
from .portable_runtime import build_messages, content_digest, matching_lessons, verify_bundle


@dataclass(frozen=True)
class Completion:
    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    usage_reported: bool = False
    request_id: str | None = None
    response_model: str | None = None
    cached_prompt_tokens: int | None = None
    reasoning_tokens: int | None = None
    finish_reason: str | None = None
    tool_calls: tuple[dict, ...] = ()
    worker_metrics: dict | None = None


@dataclass(frozen=True)
class CompletionSettings:
    targets: tuple[Target, ...]
    max_tokens: int
    timeout_seconds: int


def _identifier(value, limit=200):
    # Keep only bounded identifiers, never arbitrary provider metadata or error text.
    return (
        value
        if isinstance(value, str)
        and len(value) <= limit
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@-]*", value)
        else None
    )


def _request_id(headers, target):
    if getattr(target, "provider", None) == "river":
        identifier = _identifier(headers.get("x-river-request-id"))
        if identifier:
            return identifier
    return _identifier(headers.get("x-request-id")) or _identifier(headers.get("x-amzn-requestid"))


def _token_detail(usage: dict, group: str, key: str, total_key: str) -> int | None:
    detail = usage.get(group)
    if detail is None:
        return None
    if not isinstance(detail, dict):
        raise ValueError("Invalid token usage details")
    value = detail.get(key)
    if value is not None and (
        type(value) is not int
        or value < 0
        or value > 10**12
        or (total_key in usage and value > usage[total_key])
    ):
        raise ValueError("Invalid token usage details")
    return value


class HTTPCompleter:
    def __init__(self, spec: ComparisonSpec | CompletionSettings, *, request_key=None):
        self.spec = spec
        self.keys = {}
        if request_key is not None and len(spec.targets) != 1:
            raise ValueError("A request key is limited to a single endpoint")
        for target in spec.targets:
            key = (
                request_key.get_secret_value()
                if request_key is not None
                else os.getenv(target.api_key_env, "")
            )
            if not key:
                raise ValueError(
                    f"Set {target.api_key_env} before starting any evaluation requests"
                )
            if key != key.strip() or any(ord(c) < 32 or ord(c) > 126 for c in key):
                raise ValueError(f"Invalid credential format in {target.api_key_env}")
            self.keys[target.name] = key
        self._openers = threading.local()

    @property
    def opener(self):
        # Each load-run worker has its own urllib handlers; credentials were checked together.
        if not hasattr(self._openers, "value"):
            self._openers.value = urllib.request.build_opener(
                urllib.request.ProxyHandler({}), NoRedirect()
            )
        return self._openers.value

    def payload(self, target, messages, tools=None):
        body = {
            "model": target.model,
            "messages": messages,
            target.completion_limit_parameter: self.spec.max_tokens,
        }
        if target.temperature is not None:
            body["temperature"] = target.temperature
        if target.reasoning_effort is not None:
            body["reasoning_effort"] = target.reasoning_effort
        if target.provider == "openai":
            body["store"] = False
        if target.provider == "fireworks":
            body["context_length_exceeded_behavior"] = "error"
        if tools:
            body.update(tools=tools, tool_choice="auto", parallel_tool_calls=False)
        return body

    def __call__(self, target: Target, messages: list[dict], *, tools=None) -> Completion:
        body = self.payload(target, messages, tools)
        data = json.dumps(body).encode()
        request = urllib.request.Request(
            self.request_url(target),
            data=data,
            headers=self.request_headers(target, data),
        )
        with self.open_request(request) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            headers = getattr(response, "headers", {})
            request_id = _request_id(headers, target)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError("Response exceeds limit")
        return self.parse_reply(
            target, messages, json.loads(raw), tools=tools, request_id=request_id
        )

    @staticmethod
    def parse_reply(target, messages, response, *, tools=None, request_id=None) -> Completion:
        if not isinstance(response, dict):
            raise ValueError("Expected a completion object")
        raw_message = response["choices"][0]["message"]
        if not isinstance(raw_message, dict):
            raise ValueError("Expected an assistant message")
        text, calls = raw_message.get("content"), ()
        if isinstance(text, str):
            text = completion_text(target, text)
        if raw_message.get("tool_calls"):
            if not tools or raw_message.get("role", "assistant") != "assistant":
                raise ValueError("Unexpected tool completion")
            message = ChatMessage(
                role="assistant", content=text, tool_calls=raw_message["tool_calls"]
            )
            call = message.tool_calls[0]
            names = {t["function"]["name"] for t in tools}
            seen = {c["id"] for m in messages for c in m.get("tool_calls", [])}
            if call.function.name not in names or call.id in seen:
                raise ValueError("Undeclared tool or repeated call ID")
            calls = tuple(c.model_dump() for c in message.tool_calls)
        elif not isinstance(text, str):
            raise ValueError("Expected a text or tool completion")
        usage = response.get("usage")
        if usage is None:
            usage = {}
        if not isinstance(usage, dict):
            raise ValueError("Invalid token usage")
        prompt, completion = usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)
        if any(
            type(value) is not int or not 0 <= value <= 10**12 for value in (prompt, completion)
        ):
            raise ValueError("Invalid token usage")
        return Completion(
            text=text if text is not None else "",
            tool_calls=calls,
            prompt_tokens=prompt,
            completion_tokens=completion,
            usage_reported="prompt_tokens" in usage and "completion_tokens" in usage,
            request_id=request_id or _identifier(response.get("id")),
            response_model=_identifier(response.get("model")),
            cached_prompt_tokens=_token_detail(
                usage, "prompt_tokens_details", "cached_tokens", "prompt_tokens"
            ),
            reasoning_tokens=_token_detail(
                usage, "completion_tokens_details", "reasoning_tokens", "completion_tokens"
            ),
            finish_reason=_identifier(response["choices"][0].get("finish_reason")),
            worker_metrics=response.get("worker_metrics")
            if getattr(getattr(target, "aws", None), "service", None) == "sagemaker"
            else None,
        )

    def request_url(self, target):
        return target.base_url + "/chat/completions"

    def request_headers(self, target, data):
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.keys[target.name]}",
        }

    def open_request(self, request):
        return self.opener.open(request, timeout=self.spec.timeout_seconds)


def measure_completion(complete, target, messages, case) -> dict:
    """One measured attempt; never retain prompts, completions or provider error bodies."""
    start = time.perf_counter()
    result = {
        "passed": False,
        "error": None,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "usage_reported": False,
    }
    try:
        response = complete(target, messages)
        result.update(
            passed=(
                response.finish_reason not in ("length", "tool_calls", "content_filter")
                and score_answer(response.text, case.expected, case.metric)
            ),
            prompt_tokens=response.prompt_tokens,
            completion_tokens=response.completion_tokens,
            usage_reported=response.usage_reported,
            provider_request_id=response.request_id,
            response_model=response.response_model,
            cached_prompt_tokens=response.cached_prompt_tokens,
            reasoning_tokens=response.reasoning_tokens,
            finish_reason=response.finish_reason,
        )
    except (urllib.error.URLError, OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        result["error"] = type(exc).__name__
    result["latency_ms"] = round((time.perf_counter() - start) * 1000, 3)
    return result


def _summary(rows: list[dict], arm: str) -> dict:
    selected = [row[arm] for row in rows]
    times = sorted(item["latency_ms"] for item in selected)
    slices = {}
    for name in sorted({row["slice"] for row in rows}):
        group = [row for row in rows if row["slice"] == name]
        slices[name] = {"total": len(group), "passed": sum(row[arm]["passed"] for row in group)}
        slices[name]["score"] = slices[name]["passed"] / len(group)
    passed = sum(item["passed"] for item in selected)
    return {
        "total": len(rows),
        "passed": passed,
        "score": passed / len(rows),
        "errors": sum(item["error"] is not None for item in selected),
        "critical_failures": [
            row["id"] for row in rows if row["critical"] and not row[arm]["passed"]
        ],
        "latency_ms": {
            "p50": times[math.ceil(len(times) * 0.5) - 1],
            "p95": times[math.ceil(len(times) * 0.95) - 1],
        },
        "tokens": {
            "prompt": sum(item["prompt_tokens"] for item in selected),
            "completion": sum(item["completion_tokens"] for item in selected),
        },
        "usage_complete": all(item["usage_reported"] for item in selected),
        "slices": slices,
    }


def validate_comparison(bundle: dict, suite: EvaluationSuite) -> tuple[dict, list[str]]:
    """Validate the source and holdout before credentials or network activity are touched."""
    content = verify_bundle(bundle)
    if suite.workflow != content["workflow"]:
        raise ValueError("Evaluation suite belongs to a different workflow")

    def normalize(value):
        return " ".join(value.split()).casefold()

    seen = {normalize(example["input"]) for example in content["examples"]}
    if any(normalize(case.input) in seen for case in suite.cases):
        raise ValueError(
            "Held-out suite overlaps a correction input; use independent evaluation cases"
        )
    matches = {
        case.id: matching_lessons(bundle, suite.workflow, case.scope) for case in suite.cases
    }
    covered = {lesson["correction_id"] for group in matches.values() for lesson in group}
    uncovered = sorted({lesson["correction_id"] for lesson in content["lessons"]} - covered)
    return matches, uncovered


def comparison_preview(
    bundle: dict, suite: EvaluationSuite, spec: ComparisonSpec, max_requests: int = 2000
) -> dict:
    validate_comparison(bundle, suite)
    if type(max_requests) is not int or not 1 <= max_requests <= 5000:
        raise ValueError("Request ceiling must be between 1 and 5000")
    request_count = 2 * len(suite.cases) * len(spec.targets)
    plan = {
        "schema_version": 1,
        "capability_digest": bundle["digest"],
        "suite_digest": content_digest(suite.model_dump()),
        "comparison_digest": content_digest(spec.model_dump()),
        "decision_policy_digest": spec.decision_policy_digest,
        "evidence_kind": suite.evidence_kind,
        "evaluation_split": suite.evaluation_split,
        "cases": len(suite.cases),
        "requests_planned": request_count,
        "max_requests": max_requests,
        "retries": 0,
        "max_output_tokens_per_request": spec.max_tokens,
        "timeout_seconds_per_request": spec.timeout_seconds,
        "targets": [
            {
                "name": target.name,
                "provider": target.provider,
                "model": target.model,
                "model_revision": target.model_revision,
                "destination": target.base_url + "/chat/completions",
                "credential_variable": target.api_key_env,
                "requests_planned": 2 * len(suite.cases),
                "completion_limit_parameter": target.completion_limit_parameter,
                "temperature": target.temperature,
                "encrypted_transport": target.base_url.startswith("https://"),
            }
            for target in spec.targets
        ],
        "data_sent": [
            "System prompt and reference context",
            "Evaluation inputs and case scope",
            "Matching approved lessons in the with-lessons arm",
        ],
    }
    # Approval binds inputs, destinations and limits, not the current presence/value of secrets.
    digest = content_digest(plan)
    missing = [t.api_key_env for t in spec.targets if not os.getenv(t.api_key_env, "")]
    blocks = (["request_limit_exceeded"] if request_count > max_requests else []) + (
        ["missing_credentials"] if missing else []
    )
    return {
        **plan,
        "plan_digest": digest,
        "missing_credential_variables": sorted(set(missing)),
        "ready": not blocks,
        "block_reasons": blocks,
        "provider_requests_made": 0,
        "limitations": [
            "No connectivity, model availability, permissions or residency check was made.",
            "A request ceiling is not a currency billing cap. Review provider prices and limits.",
            "Only provider-reported usage is available; missing usage remains unknown.",
            "Review the source files for sensitive content; this preview does not classify data.",
        ],
    }


def compare(
    bundle: dict,
    suite: EvaluationSuite,
    spec: ComparisonSpec,
    completer: Callable[[Target, list[dict]], Completion] | None = None,
    *,
    max_requests: int = 2000,
) -> dict:
    matches, uncovered = validate_comparison(bundle, suite)
    if type(max_requests) is not int or not 1 <= max_requests <= 5000:
        raise ValueError("Request ceiling must be between 1 and 5000")
    if 2 * len(suite.cases) * len(spec.targets) > max_requests:
        raise ValueError("Comparison exceeds the reviewed request ceiling")
    transport = "fixture" if completer is not None else "http"
    complete = completer if completer is not None else HTTPCompleter(spec)
    targets = {}
    for target in spec.targets:
        rows = []
        for index, case in enumerate(suite.cases):
            row = {
                "id": case.id,
                "slice": case.slice,
                "critical": case.critical,
                "lesson_ids": [lesson["correction_id"] for lesson in matches[case.id]],
            }
            # Alternate arm order to avoid always warming caches for the same arm.
            arms = ("baseline", "with_lessons") if index % 2 == 0 else ("with_lessons", "baseline")
            for arm in arms:
                messages = build_messages(
                    bundle,
                    suite.workflow,
                    case.scope,
                    case.input,
                    suite.system_prompt,
                    suite.reference_context,
                    use_lessons=arm == "with_lessons",
                )
                row[arm] = measure_completion(complete, target, messages, case)
            rows.append(row)
        baseline, learned = _summary(rows, "baseline"), _summary(rows, "with_lessons")
        regressions = [
            row["id"]
            for row in rows
            if row["baseline"]["passed"] and not row["with_lessons"]["passed"]
        ]
        targets[target.name] = {
            "provider": target.provider,
            "model": target.model,
            "model_revision": target.model_revision,
            "base_url": target.base_url,
            "baseline": baseline,
            "with_lessons": learned,
            "score_gain": learned["score"] - baseline["score"],
            "new_failures": regressions,
            "cases": rows,
        }
    source = targets[spec.source_target]["with_lessons"]
    for target in targets.values():
        learned = target["with_lessons"]
        reasons = []
        if learned["score"] < spec.min_score:
            reasons.append("below_min_score")
        if learned["errors"] or target["baseline"]["errors"]:
            reasons.append("request_errors")
        if learned["critical_failures"]:
            reasons.append("critical_case_failed")
        if target["new_failures"]:
            reasons.append("lessons_introduced_regressions")
        if learned["score"] + spec.max_regression + 1e-12 < source["score"]:
            reasons.append("regressed_against_source")
        for name, result in learned["slices"].items():
            if result["score"] < spec.min_score:
                reasons.append(f"slice_below_min_score:{name}")
            if result["score"] + spec.max_regression + 1e-12 < source["slices"][name]["score"]:
                reasons.append(f"slice_regressed_against_source:{name}")
        target["gate_reasons"] = reasons
        target["gate_passed"] = not reasons
    coverage_reasons = []
    if uncovered:
        coverage_reasons.append("untested_lessons")
    if all(matches.values()):
        coverage_reasons.append("missing_out_of_scope_cases")
    passed = not coverage_reasons and all(target["gate_passed"] for target in targets.values())
    return {
        "schema_version": 1,
        "capability_digest": bundle["digest"],
        "suite_digest": content_digest(suite.model_dump()),
        "comparison_digest": content_digest(spec.model_dump()),
        "evidence_kind": suite.evidence_kind,
        "evaluation_split": suite.evaluation_split,
        "decision_policy_digest": spec.decision_policy_digest,
        "request_limit": max_requests,
        "transport": transport,
        "source_target": spec.source_target,
        "thresholds": {"min_score": spec.min_score, "max_regression": spec.max_regression},
        "coverage": {
            "uncovered_lesson_ids": uncovered,
            "out_of_scope_cases": sum(not value for value in matches.values()),
            "gate_reasons": coverage_reasons,
        },
        "targets": targets,
        "gate_passed": passed,
        "activation_eligible": passed and transport == "http" and suite.evidence_kind == "customer",
        "limitations": [
            "One sample per case per arm; no statistical guarantee of generalization or retention.",
            "Leakage detection checks normalized exact inputs, not semantic duplication.",
            "Customer evidence labels and provider model identities are operator assertions.",
            "Token counts and latency exclude review effort, training and hosting costs.",
        ],
    }
