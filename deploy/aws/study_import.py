"""Import reviewed aggregate AWS receipts. No prompts, paths, answers or account IDs exported."""

from collections import defaultdict


def extract(serving, training, serving_date, training_date):
    result = []
    groups = defaultdict(list)
    duration = defaultdict(float)
    for group, width in (("models", 8), ("repeat8", 8), ("repeat15", 15)):
        for size, job in serving[group].items():
            if not (
                size == job["model"]
                and job["status"] == "Completed"
                and job["network_isolation"] is True
                and all(
                    job[arm]["requests"] == job["cases"] * job["passes"]
                    for arm in ("fixed", "continuous")
                )
            ):
                raise ValueError("Unverified inference receipt")
            duration[job["name"]] += job["test_s"]
            groups[(size, width)].append(job)
    for (size, width), jobs in sorted(groups.items()):
        if len({(j["instance"], j["usd_hour"], j["cases"], j["passes"]) for j in jobs}) != 1:
            raise ValueError("Incompatible repeat")
        samples = jobs[0]["fixed"]["requests"]
        overhead = max(j["bill_s"] - duration[j["name"]] for j in jobs)
        key = f"mixed-qwen3-{size}-c{width}"
        arms = []
        for arm in ("fixed", "continuous"):
            observations = [j[arm] for j in jobs]
            arms.append(
                dict(
                    id=key + "-" + arm,
                    workload_id=key,
                    model=size,
                    concurrency=width,
                    provider="aws",
                    region="us-east-1",
                    sku=jobs[0]["instance"],
                    measured_on=serving_date,
                    isolated=True,
                    qualified=True,
                    hourly_usd=jobs[0]["usd_hour"],
                    billing_increment_s=1,
                    minimum_s=60,
                    other_usd=0,
                    transfer_usd=0,
                    overhead_s=round(overhead, 6),
                    failures=sum(v["errors"] for v in observations),
                    batching=arm,
                    seconds=max(v["seconds"] for v in observations),
                    p95_ms=max(v["p95_ms"] for v in observations),
                    correct=min(v["correct"] for v in observations),
                    unsafe=max(v["unsafe"] for v in observations),
                )
            )
        # Use the conservative end of each observed range and keep the fixed baseline.
        baseline = arms[0]
        result.append(
            dict(
                id=key,
                label=f"Qwen3 {size.upper()} · {width} concurrent",
                operation="inference",
                model=size,
                concurrency=width,
                samples=samples,
                regions=["us-east-1"],
                max_p95_ms=baseline["p95_ms"],
                min_correct=baseline["correct"],
                max_unsafe=baseline["unsafe"],
                options=arms,
            )
        )
    for job in training["jobs"]:
        run = job["studio"]
        plan = run["plan"]
        aws = job["aws"]
        if not (
            training["model"] == "Qwen/Qwen3-4B"
            and training["region"] == "us-east-1"
            and aws["state"] == "Completed"
            and aws["isolated"] is True
            and aws["billed"] == run["billable_seconds"]
            and plan["method"] == "sft"
            and plan["evidence_kind"] == "synthetic"
            and training["instance"] == plan["aws"]["instance_type"]
        ):
            raise ValueError("Unverified training receipt")
        key = plan["run_id"]
        from math import ceil

        result.append(
            dict(
                id=key,
                label="Qwen3 4B SFT · " + job["name"],
                operation="train",
                samples=plan["search_count"],
                min_correct=ceil(plan["search_count"] * plan["min_accuracy_pct"] / 100),
                deadline_s=plan["aws"]["runtime_seconds"],
                regions=[training["region"]],
                options=[
                    dict(
                        id="train-" + key[:12],
                        workload_id=key,
                        provider="aws",
                        sku=training["instance"],
                        measured_on=training_date,
                        region=training["region"],
                        isolated=True,
                        qualified=True,
                        hourly_usd=float(training["price_usd_per_hour"]),
                        billing_increment_s=1,
                        minimum_s=60,
                        other_usd=0,
                        transfer_usd=0,
                        overhead_s=0,
                        failures=0,
                        seconds=aws["billed"],
                        best_correct=max(t["score"]["correct"] for t in run["history"]),
                    )
                ],
            )
        )
    return result
