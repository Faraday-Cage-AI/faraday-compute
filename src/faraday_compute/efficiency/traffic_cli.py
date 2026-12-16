"""Run a seeded synthetic order workload on a loopback vLLM server."""

import argparse
import asyncio
import hashlib
import json
import random
from dataclasses import asdict, dataclass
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


async def measure(client, model, items, offsets, seconds, reuse, salt):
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

    rows = await replay(offsets, send)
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
    parser.add_argument("--gpu-hour", type=float, required=True)
    parser.add_argument("--other-hour", type=float, required=True)
    parser.add_argument("--reference-input", type=float, required=True)
    parser.add_argument("--reference-output", type=float, required=True)
    parser.add_argument("--save", type=Path)
    args = parser.parse_args()
    if args.save and args.save.exists():
        parser.error("choose a new file for --save")
    seconds = args.seconds
    count = seconds * args.rps
    offsets = arrivals(count, seconds, seed=args.seed + 457)
    items = cases(count, args.seed, args.mixed)
    rates = dict(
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
            client, args.model, items, offsets, seconds, args.reuse, secrets.token_hex(16)
        )
    summary["economics"] = margin(summary, **rates)
    print(json.dumps(summary, indent=2))
    if args.save:
        with args.save.open("x") as out:
            json.dump(
                {"config": vars(args), "summary": summary, "records": records}, out, default=str
            )
    if summary["failed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
