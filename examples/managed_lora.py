"""Run with uv run examples/managed_lora.py --help. Use a trusted operator shell."""

import argparse
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import UUID, uuid4

import httpx

RUNS = "/v1/managed-runs"


def connection():
    url = httpx.URL(os.environ.get("FARADAY_WORKSPACE", ""))
    if (
        url.scheme != "https"
        or not url.host
        or url.userinfo
        or url.raw_path != b"/"
        or url.fragment
    ):
        raise ValueError("Set FARADAY_WORKSPACE to the trusted HTTPS workspace origin")
    token = os.environ.get("FARADAY_API_TOKEN")
    if not token:
        raise ValueError("Set FARADAY_API_TOKEN in the operator environment")
    headers = {"Authorization": f"Bearer {token}"}
    client_id = os.environ.get("CF_ACCESS_CLIENT_ID")
    secret = os.environ.get("CF_ACCESS_CLIENT_SECRET")
    if bool(client_id) != bool(secret):
        raise ValueError("Provide both company access headers or neither")
    if client_id:
        headers.update({"CF-Access-Client-Id": client_id, "CF-Access-Client-Secret": secret})
    return httpx.Client(
        base_url=url, headers=headers, timeout=60, trust_env=False, follow_redirects=False
    )


def checked(response):
    response.raise_for_status()
    return response.json()


class SessionError(ValueError):
    """Safe, actionable CLI feedback before sending any prompts."""


def ready_session(client, run, wait_seconds, pinned=None):
    if type(wait_seconds) is not int or not 0 <= wait_seconds <= 3600:
        raise SessionError("Choose a wait from 0 to 3600 seconds.")
    deadline = time.monotonic() + wait_seconds
    url = "/v1/trained-models/" + UUID(str(run)).hex
    while True:
        item = checked(client.get(url))
        session = item["serving"]
        if not item["access"]["allowed"]:
            raise SessionError("Model access is blocked. No prompts sent.")
        if pinned and session.get("session_id") != pinned:
            raise SessionError("The session ended or changed. No prompts sent.")
        left = deadline - time.monotonic()
        if wait_seconds and left <= 0:
            raise SessionError("Wait timed out. Check Studio. No prompts sent.")
        if session["available"]:
            return session
        starting = session.get("session_phase") in ("queued", "staging", "candidate", "evaluating")
        if not wait_seconds or not session.get("session_id") or not starting:
            raise SessionError("No ready session. Check the model in Studio. No prompts sent.")
        pinned = session["session_id"]
        time.sleep(min(3, left))
        if time.monotonic() >= deadline:
            raise SessionError("Wait timed out. Check Studio. No prompts sent.")


def packed_group(client, model, prompts, max_tokens):
    items = [{"id": str(uuid4()), "prompt": prompt} for prompt in prompts]
    try:
        data = checked(
            client.post(
                "/v1/inference/batches",
                json={"items": items, "model": model, "max_tokens": max_tokens},
            )
        )
        rows = data["items"]
        if (
            data["model"] != model
            or not isinstance(rows, list)
            or len(rows) != len(items)
            or any(
                result["id"] != item["id"] or result["model"] != model
                for item, result in zip(items, rows, strict=True)
            )
        ):
            raise ValueError("Wrong batch response")
        return [{"id": row["id"], "response": row} for row in rows]
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return [{"id": row["id"], "error": "Check each receipt before retrying"} for row in items]


def money(value):
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise SessionError("Use a positive dollar amount.") from None
    if not number.is_finite() or number <= 0 or number > 1_000_000:
        raise SessionError("Use a positive dollar amount.")
    return number


def acquire(client, run, count, tokens, cap, requests, seconds, idle):
    """Prefer an existing lease. The server serializes competing cold starts."""
    cap = money(cap)
    parent = UUID(str(run)).hex
    path = RUNS + "/" + parent + "/serve"
    if not count <= requests <= 9999 or not 1 <= seconds <= 86400:
        raise SessionError("Choose enough request slots and a valid session length.")
    if idle and not 10 <= idle < seconds:
        raise SessionError("Use 0 or at least 10 idle seconds, below the session limit.")
    params = dict(
        prefer_warm=True, serving_seconds=seconds, serving_requests=requests, idle_seconds=idle
    )

    def resolve():
        result = checked(client.get(path, params=params))
        if result["run_id"] != parent or result.get("action") not in {"reuse", "wait", "start"}:
            raise SessionError("Could not verify the session offer.")
        return result

    offer = resolve()
    if offer["action"] == "start":
        hold = money(offer["max_serving_usd"])
        exposure = hold + requests * money(offer["inference_reserve_per_request_usd"])
        if exposure > cap:
            raise SessionError(f"Combined hold ${exposure} exceeds your cap. No GPU started.")
        if (
            offer["serving_seconds"] != seconds
            or offer["serving_requests"] != requests
            or offer.get("idle_seconds", 0) != idle
            or tokens > offer["max_output_tokens"]
        ):
            raise SessionError("Check session limits and output tokens. No GPU started.")
        identifier = uuid4()
        body = dict(
            id=str(identifier),
            serving_seconds=seconds,
            serving_requests=requests,
            idle_seconds=idle,
            max_serving_usd=str(hold),
            quote_sha256=offer["quote_sha256"],
        )
        print(f"Requesting session {identifier.hex} with up to ${exposure} held.", file=sys.stderr)
        response = client.post(path, json=body)
        if response.status_code != 409:
            new = checked(response)
            if new["id"] != identifier.hex or new["serving_from"] != parent:
                raise SessionError("Check the requested session in Studio. No prompts sent.")
            return identifier.hex, "started", hold
        # Another operator may have won the race. Read once, never POST twice.
        offer = resolve()
        if offer["action"] == "start":
            raise SessionError("Session conflict. No prompts sent.")
    return UUID(offer["serving"]["session_id"]).hex, offer["action"], Decimal(0)


def warm_batch(
    client,
    run,
    prompts,
    parallel,
    max_tokens,
    wait_seconds=0,
    separate=False,
    *,
    start_within_usd=None,
    requests=None,
    seconds=900,
    idle_seconds=0,
):
    """Reuse a ready session. Only an explicit cap can authorize one cold start."""
    if not prompts or any(not isinstance(x, str) or not x.strip() for x in prompts):
        raise ValueError("Provide at least one nonempty text prompt")
    if parallel not in range(1, 5) or not 1 <= max_tokens <= 4096:
        raise ValueError("Invalid parallelism or output limit")
    start = time.perf_counter()
    if type(wait_seconds) is not int or not 0 <= wait_seconds <= 3600:
        raise SessionError("Choose a wait from 0 to 3600 seconds.")
    pin, action, hold = None, "reuse", Decimal(0)
    if start_within_usd is not None:
        if not wait_seconds:
            raise SessionError("Allow time for startup and evaluation.")
        pin, action, hold = acquire(
            client,
            run,
            len(prompts),
            max_tokens,
            start_within_usd,
            len(prompts) if requests is None else requests,
            seconds,
            idle_seconds,
        )
    elif requests is not None or idle_seconds or seconds != 900:
        raise SessionError(
            "New limits require --start-within-usd. Existing sessions stay unchanged."
        )
    session = ready_session(client, run, wait_seconds, pinned=pin)
    if start_within_usd is not None and (
        hold + len(prompts) * money(session["request_hold_usd"]) > money(start_within_usd)
    ):
        raise SessionError("Request holds exceed the cap. No prompts sent.")
    if max_tokens > session.get("max_output_tokens", 4096):
        raise SessionError("Output limit exceeds this model's allowance. No prompts sent.")
    if len(prompts) > min(
        session["requests_remaining"], session.get("budget_requests_remaining", len(prompts))
    ):
        raise SessionError("Too few requests left in this session. No prompts sent.")
    width = min(parallel, session["max_concurrency"], len(prompts))
    if width < 1 or session["model"] != "managed-" + UUID(session["session_id"]).hex:
        raise ValueError("Could not verify the managed session")
    ready = time.perf_counter()

    def ask(prompt):
        key = str(uuid4())
        request = {
            "model": session["model"],
            "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": prompt}],
        }
        try:
            response = checked(
                client.post(
                    "/v1/chat/completions",
                    json=request,
                    headers={"Idempotency-Key": key, "X-Faraday-Queue-Seconds": "15"},
                )
            )
        except (httpx.HTTPError, ValueError):
            return {"id": key, "error": "Check the request receipt before retrying"}
        return {"id": key, "response": response}

    packed = 1 if separate else min(width, session.get("max_batch_size", 1))
    if packed >= 2:
        width = packed
        results = []
        for i in range(0, len(prompts), width):
            group = prompts[i : i + width]
            rows = (
                packed_group(client, session["model"], group, max_tokens)
                if len(group) > 1
                else [ask(group[0])]
            )
            results.extend(rows)
            if any("error" in row for row in rows):
                break
    else:
        with ThreadPoolExecutor(max_workers=width) as pool:
            results = list(pool.map(ask, prompts))
    return {
        "session": session["session_id"],
        "session_action": action,
        "new_compute_hold_usd": str(hold),
        "mode": "packed" if packed >= 2 else "individual",
        "unsent": len(prompts) - len(results),
        "parallel": width,
        "lookup_ms": round((ready - start) * 1000, 2),
        "batch_ms": round((time.perf_counter() - ready) * 1000, 2),
        "items": results,
    }


def execute(client, args):
    if args.action == "batch":
        prompts = [json.loads(row) for row in args.prompts.read_text().splitlines() if row.strip()]
        return warm_batch(
            client,
            args.run,
            prompts,
            args.parallel,
            args.max_tokens,
            args.wait_seconds,
            args.separate,
            start_within_usd=args.start_within_usd,
            requests=args.requests,
            seconds=args.seconds,
            idle_seconds=args.idle_seconds,
        )
    if args.action == "catalog":
        return checked(client.get(RUNS + "/catalog"))
    if args.action == "preview":
        options = {
            "name": args.name,
            "dataset": args.dataset,
            "method": args.method,
            "lora_rank": args.rank,
            "max_steps": args.steps,
            "batch_size": args.batch_size,
            "gradient_accumulation_steps": args.gradient_accumulation_steps,
            "metric": args.metric,
            "serving_requests": args.requests,
        }
        for key in ("feedback_origin", "feedback_ref", "reward_model"):
            if value := getattr(args, key, None):
                options[key] = value
        if args.model:
            options["model"] = args.model
        preview = checked(client.post(RUNS + "/prepare", json=options))
        if preview["reserved"] is not False or preview["adapter"] != "lora":
            raise ValueError("Unexpected preview response")
        plan = {"workspace": str(client.base_url), "preview": preview}
        fd = os.open(args.plan, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(plan, stream, indent=2)
        return preview

    plan = json.loads(args.plan.read_bytes())
    if plan["workspace"] != str(client.base_url):
        raise ValueError("This plan belongs to another workspace")
    body = plan["preview"]["request"]
    path = RUNS + "/" + UUID(body["id"]).hex
    if args.action == "submit":
        # Send the saved UUID and limits unchanged, including after a lost response.
        return checked(client.post(RUNS, json=body))
    if args.action == "stop":
        return checked(client.post(path + "/stop"))
    return checked(client.get(path + ("/metrics" if args.action == "metrics" else "")))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("catalog", help="List permitted models, methods and allowances")
    batch = actions.add_parser(
        "batch", help="Reuse a session for JSONL prompts or allow one capped GPU start"
    )
    batch.add_argument("run", type=UUID, help="Original training run ID")
    batch.add_argument("prompts", type=Path)
    batch.add_argument("--parallel", type=int, choices=range(1, 5), default=4)
    batch.add_argument(
        "--separate", action="store_true", help="Use individual chat calls instead of one GPU batch"
    )
    batch.add_argument("--max-tokens", type=int, default=96)
    batch.add_argument(
        "--start-within-usd",
        help="Allow one GPU start under a combined compute and request hold in USD",
    )
    batch.add_argument(
        "--requests",
        type=int,
        help="Slots on a new GPU, including later batches (default: this file only)",
    )
    batch.add_argument(
        "--seconds", type=int, default=900, help="New GPU lifetime including startup"
    )
    batch.add_argument(
        "--idle-seconds",
        type=int,
        default=0,
        help="Release a new GPU after inactivity (0 disables)",
    )
    batch.add_argument(
        "--wait-seconds",
        type=int,
        default=None,
        help="Wait up to 3600 seconds (default 600 with a start cap, otherwise 0)",
    )
    preview = actions.add_parser("preview", help="Check a dataset and save a new plan for review")
    preview.add_argument("plan", type=Path)
    preview.add_argument("dataset", help="Prepared dataset ID")
    preview.add_argument("--name", default="lora-run")
    preview.add_argument("--method", choices=["sft", "dpo", "reward", "grpo"], required=True)
    preview.add_argument("--model")
    preview.add_argument("--feedback-origin", choices=["human", "synthetic"])
    preview.add_argument("--feedback-ref", help="Review record reference for reward training")
    preview.add_argument("--reward-model", help="Reward name from catalog for GRPO")
    preview.add_argument("--rank", type=int, default=16)
    preview.add_argument("--steps", type=int, default=64)
    preview.add_argument("--batch-size", type=int, default=1)
    preview.add_argument("--gradient-accumulation-steps", type=int, default=2)
    preview.add_argument("--requests", type=int, default=5, help="Maximum serving requests")
    preview.add_argument("--metric", choices=["exact_match", "json_match"], default="exact_match")
    for action, help_text in (
        ("submit", "Start billable work using the reviewed plan"),
        ("status", "Read the run and evaluation"),
        ("metrics", "Read training metrics"),
        ("stop", "Request shutdown"),
    ):
        actions.add_parser(action, help=help_text).add_argument("plan", type=Path)
    args = parser.parse_args()
    if args.action == "batch" and args.wait_seconds is None:
        args.wait_seconds = 600 if args.start_within_usd is not None else 0
    try:
        with connection() as client:
            result = execute(client, args)
            print(json.dumps(result, indent=2))
            if args.action == "batch" and any("error" in x for x in result["items"]):
                raise SystemExit(1)
    except SessionError as exc:
        raise SystemExit(str(exc)) from None
    except httpx.HTTPStatusError as exc:
        raise SystemExit(
            f"Workspace returned HTTP {exc.response.status_code}. Check Studio."
        ) from None
    except httpx.RequestError:
        if args.action == "batch":
            raise SystemExit(
                "Request interrupted. Check the session in Studio before retrying."
            ) from None
        raise SystemExit(
            "Request interrupted. Use status with the same plan before retrying."
        ) from None
    except FileExistsError:
        raise SystemExit("Plan already exists. Keep it for status and safe retries.") from None
    except (OSError, KeyError, ValueError, TypeError, httpx.InvalidURL):
        raise SystemExit("Check the HTTPS workspace, credentials, plan and API response.") from None


if __name__ == "__main__":
    main()
