"""Run with uv run examples/managed_lora.py --help. Use a trusted operator shell."""

import argparse
import hashlib
import json
import math
import os
import re
import statistics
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


def single_request(client, model, messages, max_tokens, *, queue_seconds=15):
    key = str(uuid4())
    request = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": messages,
    }
    try:
        response = checked(
            client.post(
                "/v1/chat/completions",
                json=request,
                headers={"Idempotency-Key": key, "X-Faraday-Queue-Seconds": str(queue_seconds)},
            )
        )
    except (httpx.HTTPError, ValueError):
        return {"id": key, "error": "Check the request receipt before retrying"}
    return {"id": key, "response": response}


def packed_group(client, model, prompts, max_tokens, *, conversations=False, queue_seconds=0):
    field = "messages" if conversations else "prompt"
    items = [{"id": str(uuid4()), field: prompt} for prompt in prompts]
    try:
        data = checked(
            client.post(
                "/v1/inference/batches",
                headers={"X-Faraday-Queue-Seconds": str(queue_seconds)} if queue_seconds else {},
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


def acquire(
    client,
    run,
    count,
    tokens,
    cap,
    requests,
    seconds,
    idle,
    *,
    ready_at=None,
    l4_only=False,
    min_start_prompts=1,
):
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
    options = {}
    if ready_at is not None:
        options["ready_at"] = ready_at
    if l4_only:
        options["l4_only"] = True
    params.update(options)

    def resolve():
        result = checked(client.get(path, params=params))
        if result["run_id"] != parent or result.get("action") not in {"reuse", "wait", "start"}:
            raise SessionError("Could not verify the session offer.")
        return result

    offer = resolve()
    if offer["action"] == "start":
        # Count work available now, never unused slots reserved for later.
        if count < min_start_prompts:
            raise SessionError(
                f"Only {count} prompts ready. Combine files to reach {min_start_prompts} "
                "or reuse a warm session. No GPU started or prompts sent."
            )
        hold = money(offer["max_serving_usd"])
        exposure = hold + requests * money(offer["inference_reserve_per_request_usd"])
        if exposure > cap:
            raise SessionError(f"Combined hold ${exposure} exceeds your cap. No GPU started.")
        timer = offer.get("idle_seconds", 0)
        if type(timer) is not int or (
            timer != idle and (idle != 0 or not 10 <= timer <= min(300, seconds - 1))
        ):
            raise SessionError("Check the returned idle limit. No GPU started.")
        if (
            offer["serving_seconds"] != seconds
            or offer["serving_requests"] != requests
            or any(offer.get(key) != value for key, value in options.items())
            or tokens > offer["max_output_tokens"]
        ):
            raise SessionError("Check session limits and output tokens. No GPU started.")
        identifier = uuid4()
        body = dict(
            id=str(identifier),
            serving_seconds=seconds,
            serving_requests=requests,
            idle_seconds=timer,
            max_serving_usd=str(hold),
            quote_sha256=offer["quote_sha256"],
            **options,
        )
        print(f"Requesting session {identifier.hex} with up to ${exposure} held.", file=sys.stderr)
        response = client.post(path, json=body)
        if response.status_code != 409:
            new = checked(response)
            if new["id"] != identifier.hex or new["serving_from"] != parent:
                raise SessionError("Check the requested session in Studio. No prompts sent.")
            return identifier.hex, "scheduled" if ready_at else "started", hold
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
    min_start_prompts=None,
    group_by_length=False,
):
    """Reuse a ready session. Only an explicit cap can authorize one cold start."""
    if not prompts or any(not isinstance(x, str) or not x.strip() for x in prompts):
        raise ValueError("Provide at least one nonempty text prompt")
    if type(parallel) is not int or parallel not in range(1, 9) or not 1 <= max_tokens <= 4096:
        raise ValueError("Invalid parallelism or output limit")
    if separate and parallel > 4:
        raise SessionError("Use at most four individual chat requests at once.")
    if group_by_length:
        if separate or parallel < 2:
            raise SessionError("Grouping by length requires packed batches of two or more.")
        from faraday_compute.evaluator import prompt_order
    if min_start_prompts is not None:
        if type(min_start_prompts) is not int or not 1 <= min_start_prompts <= 9999:
            raise SessionError("Choose a cold start minimum from 1 to 9999 prompts.")
        if start_within_usd is None:
            raise SessionError("A cold start minimum requires --start-within-usd.")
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
            min_start_prompts=min_start_prompts or 1,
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
        return single_request(
            client, session["model"], [{"role": "user", "content": prompt}], max_tokens
        )

    packed = 1 if separate else min(width, session.get("max_batch_size", 1))
    if packed >= 2:
        width = packed
        order = prompt_order(prompts, width) if group_by_length else range(len(prompts))
        results = []
        for i in range(0, len(prompts), width):
            positions = order[i : i + width]
            group = [prompts[pos] for pos in positions]
            rows = (
                packed_group(client, session["model"], group, max_tokens)
                if len(group) > 1
                else [ask(group[0])]
            )
            if group_by_length:
                for pos, row in zip(positions, rows, strict=True):
                    row["prompt_number"] = pos + 1
            results.extend(rows)
            if any("error" in row for row in rows):
                break
        if group_by_length:
            results.sort(key=lambda row: row["prompt_number"])
    else:
        # Increasing packed width must never fan out more independent chat requests.
        width = min(width, 4)
        with ThreadPoolExecutor(max_workers=width) as pool:
            results = list(pool.map(ask, prompts))
    return {
        "session": session["session_id"],
        "session_action": action,
        "new_compute_hold_usd": str(hold),
        "mode": "packed" if packed >= 2 else "individual",
        "unsent": len(prompts) - len(results),
        **(
            {"unsent_prompts": sorted(i + 1 for i in order[len(results) :])}
            if group_by_length and packed >= 2
            else {}
        ),
        "parallel": width,
        "lookup_ms": round((ready - start) * 1000, 2),
        "batch_ms": round((time.perf_counter() - ready) * 1000, 2),
        "items": results,
    }


def benchmark_window(client, model, rows, width, args, passes, report, remaining, rate):
    """Time back-to-back batches including client work. Keep receipts even on failure."""
    from faraday_compute.evaluator import completed_answer, score_answer

    cases = report["cases"]
    latency = []
    inputs = outputs = metered = 0
    per_pass = []

    def send(group):
        receipts = packed_group(client, model, [r["input"] for r in group], args.max_tokens)
        remaining["unsent"] -= width
        return receipts

    if passes is not None:
        warm = send(rows[:width])
        report["warmup_receipts"] = [r["id"] for r in warm]
        for reply in warm:
            if "error" in reply:
                return "Uncertain warmup. Check receipts before retrying."
            try:
                completed_answer(reply["response"])
            except ValueError:
                return "Warmup did not finish normally. Check receipts and output limit."

    started = time.perf_counter()
    for _ in range(passes or 1):
        hits = 0
        for offset in range(0, len(rows), width):
            group = rows[offset : offset + width]
            before = time.perf_counter()
            replies = send(group)
            latency.append((time.perf_counter() - before) * 1000)
            for row, reply in zip(group, replies, strict=True):
                record = {"receipt": reply["id"]}
                if passes is None:
                    cases[row["id"]] = record
                else:
                    cases.setdefault(row["id"], {"attempts": []})["attempts"].append(record)
                if "error" in reply:
                    record["uncertain"] = True
                    continue
                response = reply["response"]
                try:
                    answer = completed_answer(response)
                    record["passed"] = score_answer(answer, row["expected"], args.metric)
                except ValueError:
                    record["passed"] = False
                hits += int(record["passed"])
                usage = response.get("usage")
                if isinstance(usage, dict):
                    p, c = usage.get("prompt_tokens"), usage.get("completion_tokens")
                    if (
                        type(p) is int
                        and type(c) is int
                        and p > 0
                        and c > 0
                        and usage.get("total_tokens", p + c) == p + c
                    ):
                        inputs += p
                        outputs += c
                        metered += 1
            if any("error" in r for r in replies):
                return "Uncertain batch. Check receipts before retrying."
        per_pass.append(hits)
    seconds = time.perf_counter() - started
    if seconds <= 0:
        return "No measurable elapsed time."
    correct = sum(per_pass)
    count = len(rows) * len(per_pass)
    estimate = float(rate) * seconds / 3600 if rate else None
    report.update(
        correct=correct,
        seconds=seconds,
        prompts_per_second=count / seconds,
        active_compute_usd=estimate,
        active_usd_per_correct=estimate / correct if estimate and correct else None,
    )
    if passes is not None:
        for case in cases.values():
            case["passed"] = all(a["passed"] for a in case["attempts"])
        report.update(
            sustained=seconds >= 60 and len(latency) >= 20,
            batches=len(latency),
            requests=count,
            correct_per_pass=per_pass,
            correct_per_second=correct / seconds,
            batch_p50_ms=statistics.median(latency),
            batch_p95_ms=sorted(latency)[math.ceil(0.95 * len(latency)) - 1],
            prompt_tokens=inputs if metered == count else None,
            completion_tokens=outputs if metered == count else None,
            output_tokens_per_second=outputs / seconds if metered == count else None,
            active_usd_per_1000_requests=1000 * estimate / count if estimate else None,
            active_usd_per_1000_correct=1000 * estimate / correct if estimate and correct else None,
            active_usd_per_million_tokens=(
                1e6 * estimate / (inputs + outputs) if estimate and metered == count else None
            ),
        )


def benchmark(client, args):
    """Compare two explicit widths against the same answers on one existing GPU."""
    from faraday_compute.evaluator import MAX_DATASET_BYTES, load_cases

    a, b = args.baseline, args.candidate
    if not 2 <= a < b <= 8 or not 1 <= args.max_tokens <= 4096:
        raise SessionError("Choose increasing batch sizes from 2 to 8 and a valid token limit.")
    if args.cases.stat().st_size > MAX_DATASET_BYTES:
        raise SessionError("Use an evaluation file up to 64 MiB.")
    with args.cases.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    # Refuse a partial sample. The maximum session allowance is 9,999 prompts.
    try:
        rows = load_cases(args.cases, digest, 5000, args.metric)
    except ValueError:
        raise SessionError(
            "Check the evaluation JSONL. Use unique ids, inputs and expected answers."
        ) from None
    count = len(rows)
    if count >= 5000 or count % a or count % b:
        raise SessionError("Use fewer than 5000 cases in complete groups for both batch sizes.")
    identity = dict(
        training_run=args.run.hex,
        cases_sha256=digest,
        metric=args.metric,
        max_tokens=args.max_tokens,
    )
    passes = getattr(args, "sustained_passes", None)
    if passes is not None and (type(passes) is not int or not 1 <= passes <= 9999):
        raise SessionError("Choose a positive number of complete passes per width.")
    needed = 2 * count * (passes or 1) + (a + b if passes else 0)
    if needed > 9999:
        raise SessionError("Use at most 9999 requests including warmups. No prompts sent.")
    case_ids = {row["id"] for row in rows}
    reference = set()
    if args.reference:
        previous = json.loads(args.reference.read_bytes())
        if (
            any(previous.get(k) != v for k, v in identity.items())
            or previous.get("complete") is not True
            or set(previous["candidate"]["cases"]) != case_ids
            or any(type(x["passed"]) is not bool for x in previous["candidate"]["cases"].values())
        ):
            raise SessionError("Use a complete reference for the same model, cases and settings.")
        reference = {k for k, v in previous["candidate"]["cases"].items() if v["passed"]}
    session = ready_session(client, args.run, 0)
    sid = session["session_id"]
    model = "managed-" + UUID(sid).hex
    hold = money(session["request_hold_usd"])
    if needed * hold > money(args.max_hold_usd):
        raise SessionError("Both widths together exceed the request hold cap. No prompts sent.")

    def fits(current, needed):
        return (
            current["model"] == model
            and money(current["request_hold_usd"]) == hold
            and min(current["max_concurrency"], current.get("max_batch_size", 0)) >= b
            and args.max_tokens <= current["max_output_tokens"]
            and min(current["requests_remaining"], current["budget_requests_remaining"]) >= needed
        )

    if not fits(session, needed):
        raise SessionError("The ready session cannot fit this comparison. No prompts sent.")
    rate = money(session["hourly_usd"]) if session.get("hourly_usd") else None
    result = dict(
        **identity,
        session=sid,
        instance=session.get("instance"),
        complete=False,
        request_hold_limit_usd=str(needed * hold),
        unsent=needed,
    )
    if passes:
        result.update(
            sustained_passes=passes, sustained=False, hourly_usd=str(rate) if rate else None
        )
    passed = {}
    for name, width in (("baseline", a), ("candidate", b)):
        if name == "candidate":
            try:
                current = ready_session(client, args.run, 0, pinned=sid)
                if not fits(current, result["unsent"]) or (
                    passes
                    and any(current.get(k) != session.get(k) for k in ("hourly_usd", "instance"))
                ):
                    raise SessionError("Session limits changed")
            except (httpx.HTTPError, ValueError, TypeError, KeyError):
                return {**result, "error": "Session or limits changed. Candidate not sent."}
        cases = {}
        result[name] = dict(width=width, cases=cases)
        error = benchmark_window(
            client, model, rows, width, args, passes, result[name], result, rate
        )
        if error:
            return {**result, "error": error}
        passed[name] = {k for k, v in cases.items() if v["passed"]}
    if passes:
        result["sustained"] = result["baseline"]["sustained"] and result["candidate"]["sustained"]
        # A case that sometimes succeeds at the baseline must not regress on any repeat.
        passed["baseline"] = {
            k
            for k, v in result["baseline"]["cases"].items()
            if any(a["passed"] for a in v["attempts"])
        }
    regressions = sorted(passed["baseline"] - passed["candidate"])
    lost = sorted(reference - passed["candidate"])
    if passes:
        base = result["baseline"]["correct_per_second"]
        candidate = result["candidate"]["correct_per_second"]
        # The same device rate cancels. Negative savings mean the candidate cost more.
        result["compute_time_saved_fraction_per_correct"] = (
            1 - base / candidate
            if result["sustained"] and base and candidate and not regressions and not lost
            else None
        )
    return {
        **result,
        "complete": True,
        "regressions": regressions,
        "lost_from_reference": lost,
        "improvements": sorted(passed["candidate"] - passed["baseline"]),
        "no_new_errors": not regressions and not lost,
    }


def check_workflow(path):
    """Validate the actual import contract offline without echoing company records."""
    from faraday_compute.connectors import strict_json
    from faraday_compute.environment_data import EnvironmentStore
    from faraday_compute.environment_models import EnvironmentImport, EnvironmentSpec

    try:
        with path.open("rb") as stream:
            raw = stream.read(2_097_153)
        if len(raw) > 2_097_152:
            raise SessionError("Split this import into packages of at most 2 MiB.")
        package = EnvironmentImport.model_validate(strict_json(raw.decode()))
    except SessionError:
        raise
    except (ValueError, RecursionError, OSError):
        raise SessionError(
            "Check the import file, data origin, policy, project and JSONL content."
        ) from None
    spec = EnvironmentSpec.model_validate(
        package.model_dump(exclude={"content", "trace_export_id"})
    )
    try:
        manifest, files = EnvironmentStore.prepare_environment(spec, package.content)
    except ValueError as error:
        # The builder replaces per-record parser errors with a line number.
        raise SessionError(str(error)) from None
    requests = sum(
        1 + len(json.loads(row)["calls"]) for row in files["test.tasks.jsonl"].splitlines()
    )
    return raw, {
        "data_origin": manifest["evidence_kind"],
        "groups": manifest["group_counts"],
        "tasks": manifest["counts"],
        "metric": manifest["metric"],
        "test_request_limit_needed": requests,
        "default_request_limit_sufficient": requests <= 100,
        "checks": manifest["checks"],
    }


def read_prompts(paths):
    """Validate every input file before quoting a session or dispatching any work."""
    prompts = []
    for index, path in enumerate(paths, 1):
        before = len(prompts)
        with path.open(encoding="utf-8") as source:
            for line, row in enumerate(source, 1):
                if not row.strip():
                    continue
                try:
                    text = json.loads(row)
                    if not isinstance(text, str) or not text.strip() or len(text) > 128000:
                        raise ValueError
                    text.encode("utf-8")
                except ValueError:
                    raise SessionError(
                        f"Invalid prompt on line {line} of file {index}. No prompts sent."
                    ) from None
                prompts.append(text)
        if len(prompts) == before:
            raise SessionError(f"No prompts in file {index}. No prompts sent.")
    return prompts


def execute(client, args):
    if args.action == "import-workflow":
        raw, summary = check_workflow(args.file)
        catalog = checked(client.get(RUNS + "/catalog"))
        if not catalog.get("available") or type(catalog.get("synthetic_only")) is not bool:
            raise SessionError("Managed compute is unavailable. No upload attempted.")
        if catalog.get("synthetic_only") and summary["data_origin"] != "synthetic":
            raise SessionError("Synthetic-only workspace. No company records were uploaded.")
        data = json.loads(raw)
        if data["policy"]["tenant"] != checked(client.get("/v1/data/workspace")).get("tenant"):
            raise SessionError("Tenant mismatch. No upload attempted.")
        if data["policy"]["project"] != catalog.get("project"):
            raise SessionError("The project differs from this workspace. No upload attempted.")
        source = checked(
            client.post(
                "/v1/environments/imports",
                content=raw,
                headers={"Content-Type": "application/json"},
            )
        )
        return {**summary, "environment": source["id"], "training_started": False}

    if args.action == "prewarm":
        if not 1 <= args.in_minutes <= 1440:
            raise SessionError("Choose a first request time between 1 and 1440 minutes from now.")
        ready_at = int(time.time()) + args.in_minutes * 60
        session, action, hold = acquire(
            client,
            args.run,
            1,
            1,
            args.start_within_usd,
            args.requests,
            args.seconds,
            args.idle_seconds,
            ready_at=ready_at,
            l4_only=args.l4_only,
        )
        return {
            "session_id": session,
            "action": action,
            "additional_compute_hold_usd": str(hold),
            "ready_at": ready_at,
        }
    if args.action == "benchmark":
        return benchmark(client, args)
    if args.action == "batch":
        prompts = read_prompts(args.prompts)
        requests, idle = args.requests, args.idle_seconds
        # For a queued job, let the request cap end a new lease after the last
        # receipt unless the operator explicitly asks for additional slots.
        if args.min_start_prompts is not None and requests is None:
            requests = len(prompts)
        if args.start_within_usd is not None and (requests is None or idle is None):
            catalog = checked(client.get(RUNS + "/catalog"))
            settings = catalog.get("session_defaults")
            if settings:
                if requests is None:
                    remaining = (catalog.get("inference_allowance") or {}).get(
                        "remaining_requests", 0
                    )
                    requests = max(len(prompts), min(settings["serving_requests"], remaining))
                if idle is None and settings["idle_seconds"] < args.seconds:
                    idle = settings["idle_seconds"]
        return warm_batch(
            client,
            args.run,
            prompts,
            args.parallel,
            args.max_tokens,
            args.wait_seconds,
            args.separate,
            start_within_usd=args.start_within_usd,
            requests=requests,
            seconds=args.seconds,
            idle_seconds=0 if idle is None else idle,
            min_start_prompts=args.min_start_prompts,
            group_by_length=args.group_by_length,
        )
    if args.action == "catalog":
        return checked(client.get(RUNS + "/catalog"))
    if args.action == "preview":
        options = {
            "name": args.name,
            "dataset": args.dataset,
            "method": args.method,
            "lora_rank": args.rank,
            "batch_size": args.batch_size,
            "gradient_accumulation_steps": args.gradient_accumulation_steps,
        }
        # Leave omissions for the operator to resolve. Submit the exact reviewed response.
        for key, value in (
            ("max_steps", args.steps),
            ("metric", args.metric),
            ("serving_requests", args.requests),
        ):
            if value is not None:
                options[key] = value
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
        pin = plan["preview"].get("profile_sha256")
        if not isinstance(pin, str) or not re.fullmatch(r"[0-9a-f]{64}", pin):
            raise ValueError(
                "This plan has no compute profile. Review a fresh quote before starting."
            )
        return checked(client.post(RUNS, json=body, headers={"X-Faraday-Profile-SHA256": pin}))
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
    batch.add_argument("prompts", type=Path, nargs="+", help="JSONL files in delivery order")
    batch.add_argument(
        "--min-start-prompts",
        type=int,
        help="Minimum queued prompts for a new GPU. Reuse a warm GPU even for smaller files.",
    )
    batch.add_argument(
        "--parallel",
        type=int,
        choices=range(1, 9),
        default=4,
        help="Max prompts per group (default 4, up to 8 packed or 4 separate)",
    )
    batch.add_argument(
        "--separate", action="store_true", help="Use individual chat calls instead of one GPU batch"
    )
    batch.add_argument(
        "--group-by-length",
        action="store_true",
        help="Group independent prompts to reduce GPU padding. Return replies in input order.",
    )
    batch.add_argument("--max-tokens", type=int, default=96)
    batch.add_argument(
        "--start-within-usd",
        help="Allow one GPU start under a combined compute and request hold in USD",
    )
    batch.add_argument(
        "--requests",
        type=int,
        help="Slots including later batches. Uses workspace defaults or just this file.",
    )
    batch.add_argument(
        "--seconds", type=int, default=900, help="New GPU lifetime including startup"
    )
    batch.add_argument(
        "--idle-seconds",
        type=int,
        help="Idle limit for a new GPU. Omit or set 0 to use the workspace limit.",
    )
    batch.add_argument(
        "--wait-seconds",
        type=int,
        default=None,
        help="Wait up to 3600 seconds (default 600 with a start cap, otherwise 0)",
    )
    warm = actions.add_parser("prewarm", help="Schedule one capped session before a batch")
    warm.add_argument("run", type=UUID, help="Original training run ID")
    warm.add_argument(
        "--in-minutes", type=int, required=True, help="Minutes until the first request"
    )
    warm.add_argument(
        "--start-within-usd", required=True, help="Combined compute and request hold cap"
    )
    warm.add_argument("--requests", type=int, default=32)
    warm.add_argument("--seconds", type=int, default=900)
    warm.add_argument("--idle-seconds", type=int, default=300)
    warm.add_argument(
        "--l4-only", action="store_true", help="Restrict selection to approved L4 GPUs"
    )
    bench = actions.add_parser("benchmark", help="Check two batch sizes on one ready model")
    bench.add_argument("run", type=UUID, help="Original training run ID")
    bench.add_argument("cases", type=Path, help="Evaluation JSONL with id, input and expected")
    bench.add_argument("--max-hold-usd", required=True, help="Combined request hold cap in USD")
    bench.add_argument("--baseline", type=int, default=4)
    bench.add_argument("--candidate", type=int, default=8)
    bench.add_argument("--max-tokens", type=int, default=96)
    bench.add_argument("--metric", choices=["exact_match", "json_match"], default="json_match")
    bench.add_argument(
        "--sustained-passes",
        type=int,
        help="Time N passes after warmup. Require 60 s and 20 batches at each width.",
    )
    bench.add_argument("--reference", type=Path, help="Also check against a previous candidate")
    preview = actions.add_parser("preview", help="Check a dataset and save a new plan for review")
    preview.add_argument("plan", type=Path)
    preview.add_argument(
        "dataset", help="Dataset ID or reviewed environment ID for workflow training"
    )
    preview.add_argument("--name", default="lora-run")
    preview.add_argument(
        "--method", choices=["sft", "dpo", "reward", "grpo", "sft_env", "grpo_env"], required=True
    )
    preview.add_argument("--model")
    preview.add_argument("--feedback-origin", choices=["human", "synthetic"])
    preview.add_argument("--feedback-ref", help="Review record reference for reward training")
    preview.add_argument("--reward-model", help="Reward name from catalog for GRPO")
    preview.add_argument("--rank", type=int, default=16)
    preview.add_argument("--steps", type=int)
    preview.add_argument("--batch-size", type=int, default=1)
    preview.add_argument("--gradient-accumulation-steps", type=int, default=2)
    preview.add_argument("--requests", type=int, help="Maximum serving requests")
    preview.add_argument("--metric", choices=["exact_match", "json_match"])
    for action, help_text in (
        ("submit", "Start billable work using the reviewed plan"),
        ("status", "Read the run and evaluation"),
        ("metrics", "Read training metrics"),
        ("stop", "Request shutdown"),
    ):
        actions.add_parser(action, help=help_text).add_argument("plan", type=Path)
    for action, help_text in (
        ("check-workflow", "Validate an import locally. No connection, upload or training."),
        (
            "import-workflow",
            "Upload a checked workflow to the configured workspace without training.",
        ),
    ):
        actions.add_parser(action, help=help_text).add_argument("file", type=Path)
    args = parser.parse_args()
    if args.action == "check-workflow":
        try:
            print(json.dumps(check_workflow(args.file)[1], indent=2))
        except SessionError as exc:
            raise SystemExit(str(exc)) from None
        return
    if args.action == "batch" and args.wait_seconds is None:
        args.wait_seconds = 600 if args.start_within_usd is not None else 0
    try:
        with connection() as client:
            result = execute(client, args)
            print(json.dumps(result, indent=2))
            if args.action == "benchmark" and (
                not result.get("no_new_errors")
                or not result["candidate"]["correct"]
                or result.get("sustained") is False
            ):
                raise SystemExit(1)
            if args.action == "batch" and any("error" in x for x in result["items"]):
                raise SystemExit(1)
    except SessionError as exc:
        raise SystemExit(str(exc)) from None
    except httpx.HTTPStatusError as exc:
        raise SystemExit(
            f"Workspace returned HTTP {exc.response.status_code}. Check Studio."
        ) from None
    except httpx.RequestError:
        if args.action == "import-workflow":
            raise SystemExit("Upload interrupted. Check Environments for the package.") from None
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
