"""Bounded text benchmarks on the native Responses and Messages APIs."""

import hashlib
import json
import os
import re
import time
from dataclasses import asdict, dataclass
from decimal import Decimal
from http.client import HTTPException, HTTPSConnection
from pathlib import Path

from pydantic import SecretStr

from .evaluator import MAX_RESPONSE_BYTES
from .provider_config import PROVIDERS


@dataclass(frozen=True)
class Model:
    provider: str
    # Standard short-context prices in billionths of a USD per token.
    prompt: int
    completion: int
    cached: int
    effort: str


# Reviewed 2026-12-18. No priority tier, tools, prompt cache writes or long contexts.
MODELS = {
    "gpt-6-luna": Model("openai", 100, 500, 10, "none"),
    "gpt-6.2-sol": Model("openai", 2000, 10000, 100, "low"),
    "claude-haiku-5-5": Model("anthropic", 100, 500, 10, "disabled"),
    "claude-sonnet-5-5": Model("anthropic", 2000, 10000, 100, "low"),
}
NANO = 1_000_000_000


def _sha(data):
    return hashlib.sha256(data.encode()).hexdigest()


def _tokens(value):
    if type(value) is not int or not 0 <= value <= 1_000_000:
        raise ValueError("Invalid provider usage")
    return value


def _payload(model, prompt, limit):
    spec = MODELS[model]
    if spec.provider == "openai":
        return "/v1/responses", {
            "model": model,
            "input": prompt,
            "store": False,
            "service_tier": "default",
            "reasoning": {"effort": spec.effort},
            "max_output_tokens": limit,
        }
    body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": limit,
    }
    if spec.effort == "disabled":
        body["thinking"] = {"type": "disabled"}
    else:
        body.update(thinking={"type": "adaptive"}, output_config={"effort": spec.effort})
    return "/v1/messages", body


def _score(model, raw, expected, limit, prompt_limit):
    spec = MODELS[model]
    usage = raw["usage"]
    incoming = _tokens(usage["input_tokens"])
    generated = _tokens(usage["output_tokens"])
    if spec.provider == "openai":
        if raw.get("service_tier") not in ("default", "standard", None):
            raise ValueError("Unexpected service tier")
        info = usage.get("input_tokens_details") or {}
        cached = _tokens(info.get("cached_tokens", 0))
        created = _tokens(info.get("cache_write_tokens", 0))
        text = "".join(
            c["text"]
            for m in raw["output"]
            if m["type"] == "message"
            for c in m["content"]
            if c["type"] == "output_text"
        )
        finished = raw["status"] == "completed"
    else:
        cached = _tokens(usage.get("cache_read_input_tokens", 0))
        created = _tokens(usage.get("cache_creation_input_tokens", 0))
        incoming += cached
        text = "".join(c["text"] for c in raw["content"] if c["type"] == "text")
        finished = raw["stop_reason"] == "end_turn"
    if created or cached > incoming or not 0 < incoming <= prompt_limit or generated > limit:
        raise ValueError("Usage outside the quoted envelope")
    if not re.fullmatch(re.escape(model) + r"(?:-\d{4}-?\d{2}-?\d{2})?", raw["model"]):
        raise ValueError("Unexpected model revision")
    expected = expected.strip()
    label = re.match(r"^[^a-zA-Z]*([a-z]+)\b", text.lower())
    return {
        "revision": raw["model"],
        "finished": finished,
        "correct": finished and text.strip() == expected,
        "first_label_correct": (
            bool(label and label[1] == expected) if re.fullmatch(r"[a-z]+", expected) else None
        ),
        "input_tokens": incoming,
        "cached_tokens": cached,
        "output_tokens": generated,
        "cost_nanousd": (
            (incoming - cached) * spec.prompt + cached * spec.cached + generated * spec.completion
        ),
    }


_REQUEST_ERRORS = (
    ValueError,
    TypeError,
    AttributeError,
    KeyError,
    IndexError,
    HTTPException,
    OSError,
    RecursionError,
)


class NativeClient:
    """One TLS connection per model. No alternate destinations, redirects or retries."""

    def __init__(self, model: str, key: SecretStr):
        provider = MODELS[model].provider
        self.model = model
        self.key = key
        domain = "api.openai.com" if provider == "openai" else "api.anthropic.com"
        self.connection = HTTPSConnection(domain, timeout=45)

    def measure(self, prompt, expected, limit):
        key = self.key.get_secret_value()
        path, body = _payload(self.model, prompt, limit)
        headers = {"Content-Type": "application/json"}
        if MODELS[self.model].provider == "openai":
            headers["Authorization"] = "Bearer " + key
        else:
            headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
        start = time.perf_counter()
        self.connection.request("POST", path, json.dumps(body).encode(), headers)
        trace = {}
        with self.connection.getresponse() as response:
            header = "x-request-id" if MODELS[self.model].provider == "openai" else "request-id"
            request_id = response.getheader(header)
            # Do not persist arbitrary headers, including reflected credentials.
            if (
                isinstance(request_id, str)
                and re.fullmatch(r"req_[A-Za-z0-9_-]{8,120}|[a-fA-F0-9-]{32,36}", request_id)
                and key not in request_id
            ):
                trace["request_id"] = request_id
            if response.status != 200:
                return {**trace, "error": "http", "status": response.status}
            try:
                data = response.read(MAX_RESPONSE_BYTES + 1)
                elapsed = round(1000 * (time.perf_counter() - start), 2)
                if len(data) > MAX_RESPONSE_BYTES:
                    raise ValueError("Response too large")
                score = _score(
                    self.model, json.loads(data), expected, limit, len(prompt.encode()) + 256
                )
            except _REQUEST_ERRORS:
                return {**trace, "error": "unknown_usage"}
        return {**trace, **score, "latency_ms": elapsed}

    def close(self):
        self.connection.close()


def preview(cases, models, budget: Decimal, limit=192):
    if not models or len(set(models)) != len(models) or not set(models) <= MODELS.keys():
        raise ValueError("Choose unique supported models")
    if not 1 <= len(cases) <= 10000 or type(limit) is not int or not 16 <= limit <= 4096:
        raise ValueError("Check case count and output token limit")
    if not budget.is_finite() or not 0 < budget <= 1000:
        raise ValueError("Supply a positive USD limit up to 1000")
    for row in cases:
        if (
            not isinstance(row, dict)
            or set(row) != {"input", "expected"}
            or not all(
                isinstance(x, str) and x.strip() and len(x.encode()) <= 8192 for x in row.values()
            )
        ):
            raise ValueError("Each JSONL row needs only nonempty input and expected strings")
    plan = {
        "cases": len(cases),
        "dataset_sha256": _sha(json.dumps(cases, sort_keys=True)),
        "models": {m: asdict(MODELS[m]) for m in models},
        "order": list(models),
        "max_output_tokens": limit,
        "cap_nanousd": int(budget * NANO),
        "max_calls": len(cases) * len(models),
        "rate_unit": "nano-USD per token",
    }
    return {**plan, "digest": _sha(json.dumps(plan, sort_keys=True))}


def run(cases, models, budget, limit, approved, output: Path, keys=None):
    """Only the prompt leaves for each inference. Persist a hold before each call."""
    cases = [dict(case) for case in cases]
    models = list(models)
    plan = preview(cases, models, budget, limit)
    if approved != plan["digest"]:
        raise ValueError("Review the current benchmark plan before running it")
    clients = {}
    for model in models:
        provider = MODELS[model].provider
        value = (
            keys.get(provider)
            if keys is not None
            else SecretStr(os.environ.get(PROVIDERS[provider]["api_key_env"], ""))
        )
        if not isinstance(value, SecretStr) or not re.fullmatch(
            r"[!-~]{1,1024}", value.get_secret_value()
        ):
            raise ValueError(f"Missing or invalid {provider} key")
        clients[model] = NativeClient(model, value)
    remaining = plan["cap_nanousd"]
    count = 0
    fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w") as stream:

            def append(record):
                stream.write(json.dumps(record) + "\n")
                stream.flush()
                os.fsync(stream.fileno())

            append({"event": "plan", **plan})
            for i, row in enumerate(cases):
                # Reserve a complete round, so a low balance never favors one model.
                prompt = row["input"]
                holds = {
                    m: (len(prompt.encode()) + 256) * MODELS[m].prompt
                    + limit * MODELS[m].completion
                    for m in models
                }
                if sum(holds.values()) > remaining:
                    append({"event": "budget_stop", "completed_rounds": i})
                    return {"state": "budget_stop", "calls": count, "remaining_nanousd": remaining}
                for model, hold in holds.items():
                    ref = {"case": _sha(prompt), "index": i, "model": model}
                    append({"event": "hold", **ref, "reserved_nanousd": hold})
                    remaining -= hold
                    try:
                        result = clients[model].measure(prompt, row["expected"], limit)
                    except _REQUEST_ERRORS:
                        result = {"error": "unknown_usage"}
                    count += 1
                    append({"event": "result", **ref, **result})
                    if "error" in result:
                        return {"state": "stopped", "calls": count, "remaining_nanousd": remaining}
                    remaining += hold - result["cost_nanousd"]
            append({"event": "completed", "calls": count, "remaining_nanousd": remaining})
            return {"state": "completed", "calls": count, "remaining_nanousd": remaining}
    finally:
        for client in clients.values():
            client.close()
