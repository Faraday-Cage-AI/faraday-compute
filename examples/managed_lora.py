"""Run with uv run examples/managed_lora.py --help. Use a trusted operator shell."""

import argparse
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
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


def ready_session(client, run, wait_seconds):
    if type(wait_seconds) is not int or not 0 <= wait_seconds <= 3600:
        raise SessionError("Choose a wait from 0 to 3600 seconds.")
    deadline = time.monotonic() + wait_seconds
    url = "/v1/trained-models/" + UUID(str(run)).hex
    pinned = None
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
            raise SessionError("No ready session. Check the model in Studio. No GPU started.")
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


def warm_batch(client, run, prompts, parallel, max_tokens, wait_seconds=0, separate=False):
    """Resolve an already running model. Never provision or retry charged calls."""
    if not prompts or any(not isinstance(x, str) or not x.strip() for x in prompts):
        raise ValueError("Provide at least one nonempty text prompt")
    if parallel not in range(1, 5) or not 1 <= max_tokens <= 4096:
        raise ValueError("Invalid parallelism or output limit")
    start = time.perf_counter()
    session = ready_session(client, run, wait_seconds)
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
        "batch", help="Use a running session for a JSONL file of prompt strings"
    )
    batch.add_argument("run", type=UUID, help="Original training run ID")
    batch.add_argument("prompts", type=Path)
    batch.add_argument("--parallel", type=int, choices=range(1, 5), default=4)
    batch.add_argument(
        "--separate", action="store_true", help="Use individual chat calls instead of one GPU batch"
    )
    batch.add_argument("--max-tokens", type=int, default=96)
    batch.add_argument(
        "--wait-seconds",
        type=int,
        default=0,
        help="Wait for the current GPU startup and evaluation, up to 3600 seconds",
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
        raise SystemExit(
            "Request interrupted. Use status with the same plan before retrying."
        ) from None
    except FileExistsError:
        raise SystemExit("Plan already exists. Keep it for status and safe retries.") from None
    except (OSError, KeyError, ValueError, TypeError, httpx.InvalidURL):
        raise SystemExit("Check the HTTPS workspace, credentials, plan and API response.") from None


if __name__ == "__main__":
    main()
