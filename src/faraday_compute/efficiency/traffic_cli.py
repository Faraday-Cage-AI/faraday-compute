"""Run a seeded synthetic order workload on a loopback vLLM server."""

import argparse
import asyncio
import hashlib
import json
import math
import random
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from faraday_compute.efficiency.traffic import Completion, arrivals, margin, replay, summarize


@dataclass(frozen=True)
class Case:
    kind: str
    prompt: str
    answer: str
    limit: int
    tenant: int


def cases(count: int, seed: int, mixed: bool) -> list[Case]:
    """Independent oracle. No order or answer is drawn from a customer system."""
    rng = random.Random(seed)
    items = []
    for _ in range(count):
        tenant = rng.choices(range(4), weights=[5, 3, 1, 1])[0]
        draw = rng.random()
        if mixed and draw < 0.3:
            size = rng.choice((3, 6, 12, 24))
            lines = []
            expected = []
            for index in range(size):
                sku = f"SKU-{rng.randrange(10000, 99999)}-{index}"
                count_on_hand = rng.randrange(10, 1000)
                lines.append(f"{sku} | {count_on_hand} units")
                expected.append({"sku": sku, "units": count_on_hand})
            chosen = rng.sample(range(size), 2)
            orders = ", ".join(expected[i]["sku"] for i in chosen)
            instruction = (
                f"Look up {orders} in that order. Return only a JSON array of two "
                'objects, each with "sku" (string) and "units" (integer).\n'
            )
            items.append(
                Case(
                    "lookup",
                    instruction + "\n".join(lines),
                    json.dumps([expected[i] for i in chosen]),
                    96,
                    tenant,
                )
            )
            continue
        order = rng.randrange(10000, 99999)
        reserved = rng.randrange(100, 2000)
        qa = rng.choice("AABBC")
        diff = rng.choice((-1, 0, rng.randint(-600, 1000), rng.randint(1, 300)))
        stock = order + reserved + diff
        if rng.random() < 0.3:
            prompt = (
                "Return ship when Available is at least Required, otherwise hold. Label only.\n"
                f"Available = {stock - reserved}, Required = {order}"
            )
            kind = "available"
            ok = stock - reserved >= order
        else:
            fields = [f"Stock {stock}", f"Reserved {reserved}", f"QA {qa}", f"Order {order}"]
            rng.shuffle(fields)
            prompt = (
                "Return ship only if QA is A or B and Stock minus Reserved covers the Order. "
                "Otherwise return hold. Label only.\n" + " | ".join(fields)
            )
            kind = "release"
            ok = qa in "AB" and stock - reserved >= order
        items.append(Case(kind, prompt, "ship" if ok else "hold", 8, tenant))
    return items


def matches(case: Case, text: str) -> bool:
    if case.kind != "lookup":
        return text.strip().casefold() == case.answer
    try:
        result = json.loads(text)
        return result == json.loads(case.answer) and all(
            type(item["units"]) is int for item in result
        )
    except (ValueError, RecursionError):
        return False


# The grammar fixes serialization only. No inventory values or labels enter it.
_ITEM = r'\{"sku":"[A-Za-z0-9-]+","units":(0|[1-9][0-9]*)\}'
_LOOKUP = rf"\[{_ITEM},{_ITEM}\]"


async def measure(
    client, model, items, offsets, seconds, reuse, salt, *, compact=False, concurrency=256
):
    """Only share prompt cache blocks inside a single synthetic tenant and run."""
    import httpx

    details = [{} for _ in items]

    async def send(i):
        case = items[i]
        key = f"{salt}:{case.tenant}" if reuse else f"{salt}:{case.tenant}:{i}"
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": case.prompt}],
            "temperature": 0,
            "max_tokens": case.limit,
            "chat_template_kwargs": {"enable_thinking": False},
            "cache_salt": hashlib.sha256(key.encode()).hexdigest(),
        }
        if compact and case.kind == "lookup":
            payload["structured_outputs"] = {"regex": _LOOKUP}
        try:
            response = await client.post("/v1/chat/completions", json=payload)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            details[i]["error"] = type(exc).__name__
            return None
        try:
            data = response.json()
            choice, usage = data["choices"][0], data["usage"]
            text = choice["message"]["content"]
            if not isinstance(text, str):
                raise ValueError("missing response text")
            details[i].update(reason=choice["finish_reason"], text=text)
            if choice["finish_reason"] != "stop" or not text.strip():
                return None
            stats = usage.get("prompt_tokens_details")
            cached = stats.get("cached_tokens") if stats is not None else None
            return Completion(
                usage["prompt_tokens"], usage["completion_tokens"], cached, matches(case, text)
            )
        except (ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError):
            details[i]["error"] = "invalid_response"
            return None

    rows = await replay(offsets, send, concurrency=concurrency)
    summary = summarize(rows, seconds)
    summary["false_ship"] = sum(
        row.result is not None
        and item.answer == "hold"
        and d.get("text", "").strip().casefold() == "ship"
        for item, d, row in zip(items, details, rows, strict=True)
    )
    summary["by_task"] = {}
    for kind in sorted({item.kind for item in items}):
        group = [row for row, item in zip(rows, items, strict=True) if item.kind == kind]
        summary["by_task"][kind] = {
            k: v
            for k, v in summarize(group, seconds).items()
            if k in ("offered", "correct", "failed", "p95_ms")
        }
    return summary, [
        dict(asdict(row), **d, kind=item.kind, tenant=item.tenant)
        for row, d, item in zip(rows, details, items, strict=True)
    ]


def workload(seconds: int, rps: int, seed: int, mixed: bool, pool_test: str | None):
    """The pooled replay is exactly the time-ordered union of four dedicated runs."""
    count = seconds * rps
    if pool_test is None:
        return arrivals(count, seconds, seed=seed + 457), cases(count, seed, mixed)
    if pool_test not in ("1", "2", "3", "4", "together") or not 1 <= count <= 25_000:
        raise ValueError("choose a pool run with 1 to 25,000 requests per tenant")
    streams = []
    for tenant in range(4):
        if pool_test != "together" and pool_test != str(tenant + 1):
            continue
        tenant_seed = seed + rps * 100 + tenant
        offsets = arrivals(count, seconds, seed=tenant_seed + 300)
        items = cases(count, tenant_seed, mixed)
        for t, case in zip(offsets, items, strict=True):
            # Stagger bursts without changing any arrival between comparison arms.
            arrival = (t + seconds * tenant / 4) % seconds
            streams.append((arrival, replace(case, tenant=tenant)))
    streams.sort(key=lambda x: x[0])
    return [t for t, _ in streams], [case for _, case in streams]


def pricing_usage(items, records, *, correct_only=False, encode=None):
    """Use one visible-text encoder across models or the endpoint's delivered counts."""
    prompt = output = 0
    for case, row in zip(items, records, strict=True):
        result = row["result"]
        if result is None or (correct_only and result["correct"] is not True):
            continue
        if encode is None:
            prompt += result["prompt"]
            output += result["output"]
        else:
            prompt += len(encode(case.prompt))
            output += len(encode(row["text"]))
    return {"prompt": prompt, "output": output}


def missed_targets(
    summary, *, require_margin=False, min_accuracy=None, max_p95_ms=None, no_false_ships=False
):
    """Keep transport failures separate from the explicit serving requirements."""
    missed = []
    if summary["failed"]:
        missed.append("failed_requests")
    if require_margin and not summary["economics"]["meets_cost_target"]:
        missed.append("margin")
    if min_accuracy is not None and (
        summary["accuracy"] is None or summary["accuracy"] < min_accuracy
    ):
        missed.append("accuracy")
    if max_p95_ms is not None and summary["p95_ms"] > max_p95_ms:
        missed.append("p95_ms")
    if no_false_ships and summary["false_ship"]:
        missed.append("false_ship")
    return missed


async def main():
    import secrets

    import httpx

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--model", required=True)
    parser.add_argument("--seed", type=int, default=173)
    parser.add_argument("--seconds", type=int, default=30)
    parser.add_argument("--rps", type=int, default=25)
    parser.add_argument("--mixed", action="store_true")
    parser.add_argument("--reuse", action="store_true")
    parser.add_argument("--compact", action="store_true", help="Constrain JSON lookup syntax")
    parser.add_argument(
        "--pool-test",
        choices=["1", "2", "3", "4", "together"],
        help="One dedicated tenant or all four together. RPS is per tenant.",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=256,
        help="In-flight limit. Queue time still counts toward latency.",
    )
    parser.add_argument("--startup-seconds", type=float, default=0)
    parser.add_argument("--session-seconds", type=float)
    parser.add_argument("--correct-only", action="store_true", help="Bill exact answers only")
    parser.add_argument("--require-margin", action="store_true", help="Require 70%% at half price")
    parser.add_argument("--min-accuracy", type=float, help="Minimum fraction correct, from 0 to 1")
    parser.add_argument("--max-p95-ms", type=float, help="Maximum p95 including queue time")
    parser.add_argument("--no-false-ships", action="store_true", help="Fail on any false ship")
    parser.add_argument(
        "--visible-tokens",
        action="store_true",
        help="Reprice user text with o200k_base. Requires tiktoken.",
    )
    parser.add_argument("--gpu-hour", type=float, required=True)
    parser.add_argument("--other-hour", type=float, required=True)
    parser.add_argument("--reference-input", type=float, required=True)
    parser.add_argument("--reference-output", type=float, required=True)
    parser.add_argument("--save", type=Path)
    args = parser.parse_args()
    if args.min_accuracy is not None and not 0 <= args.min_accuracy <= 1:
        parser.error("--min-accuracy must be between 0 and 1")
    if args.max_p95_ms is not None and (not math.isfinite(args.max_p95_ms) or args.max_p95_ms <= 0):
        parser.error("--max-p95-ms must be positive and finite")
    if args.save and args.save.exists():
        parser.error("choose a new file for --save")
    seconds = args.seconds
    if args.compact and not args.mixed:
        parser.error("--compact requires --mixed")
    if not 1 <= args.concurrency <= 256:
        parser.error("--concurrency must be between 1 and 256")
    if args.session_seconds is not None and args.startup_seconds <= 0:
        parser.error("--session-seconds requires a positive --startup-seconds")
    encode = None
    if args.visible_tokens:
        try:
            import tiktoken
        except ImportError:
            parser.error("--visible-tokens requires tiktoken. Use uv run --with tiktoken.")
        encode = tiktoken.get_encoding("o200k_base").encode_ordinary
    offsets, items = workload(seconds, args.rps, args.seed, args.mixed, args.pool_test)
    rates = dict(
        startup_s=args.startup_seconds,
        session_s=args.session_seconds,
        gpu_hour=args.gpu_hour,
        other_hour=args.other_hour,
        reference_input=args.reference_input,
        reference_output=args.reference_output,
    )
    margin(dict(prompt=1, output=1, seconds=seconds), **rates)
    async with httpx.AsyncClient(
        base_url=f"http://127.0.0.1:{args.port}",
        trust_env=False,
        limits=httpx.Limits(max_connections=256, max_keepalive_connections=256),
        timeout=15,
    ) as client:
        summary, records = await measure(
            client,
            args.model,
            items,
            offsets,
            seconds,
            args.reuse,
            secrets.token_hex(16),
            compact=args.compact,
            concurrency=args.concurrency,
        )
    usage = pricing_usage(items, records, correct_only=args.correct_only, encode=encode)
    summary["pricing_usage"] = dict(
        **usage, token_basis="o200k_base" if encode else "engine", correct_only=args.correct_only
    )
    summary["economics"] = margin(dict(seconds=summary["seconds"], **usage), **rates)
    summary["missed_targets"] = missed_targets(
        summary,
        require_margin=args.require_margin,
        min_accuracy=args.min_accuracy,
        max_p95_ms=args.max_p95_ms,
        no_false_ships=args.no_false_ships,
    )
    print(json.dumps(summary, indent=2))
    if args.save:
        with args.save.open("x") as out:
            json.dump(
                {"config": vars(args), "summary": summary, "records": records}, out, default=str
            )
    if summary["missed_targets"]:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
