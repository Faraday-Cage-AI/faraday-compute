import asyncio
import hashlib
import io
import json
import zipfile

import pytest
from test_workspace_mcp import operator, refused, stdio, tool

from faraday_compute.efficiency.ledger import Evidence, Prices, estimate, installed
from faraday_compute.efficiency.structured import (
    LABELS,
    encode,
    examples,
    refit_cases,
    render,
    stream,
    varied,
)
from faraday_compute.efficiency.traffic_cli import matches

ROUTE = "/v1/operator/inference-study/replay"
VIEW = "/v1/operator/inference-study/economics"


def test_historical_schedule_and_bursts():
    offsets, cases = stream("original", 32, 120, 60871)
    data = [(t, c.tenant, c.kind, c.prompt, c.answer) for t, c in zip(offsets, cases, strict=True)]
    assert len(data) == 3840
    assert hashlib.sha256(json.dumps(data).encode()).hexdigest() == (
        "fbc072c6721670334710e7bfdd498f7f65e1d9ec88dd3f37035564ee2dc628b4"
    )
    times, rush = stream("rush", 384, 6, 13)
    assert len(times) == 2304 and len(rush) == 2304 and all(0 <= t < 6 for t in times)
    assert times == sorted(times) and len({x.tenant for x in rush}) == 48
    assert any(2 <= t < 3 for t in stream("varied", 384, 6, 13)[0])
    assert not any(2 <= t < 3 for t in times)
    with pytest.raises(ValueError):
        stream("original", 32, 120, 1)
    with pytest.raises(ValueError):
        stream("orders", 3, 23, 5)


def test_synthetic_encoding_and_prediction_contract():
    rows = varied(2600, 1003)
    assert {x.kind for x in rows} == set(LABELS) | {"lookup"}
    for case in rows:
        rec = encode(case.kind, case.prompt)
        assert all(len(x) == 4 and x.isalpha() for x in rec.features)
        assert matches(case, render(case.kind, rec, [y for _, y in examples(case)]))
        if rec.rows:
            assert render(case.kind, rec, [0] * len(rec.rows)) == ""
            for feat, (sku, _) in zip(rec.features, rec.rows, strict=True):
                assert sku not in feat
    with pytest.raises(ValueError):
        encode("not-a-task", "{}")
    with pytest.raises(ValueError):
        render("release", encode("available", "Available = 3, Required = 3"), [])
    a = encode("available", "Available = 3, Required = 3")
    assert render("available", a, [1]) == "ship" and render("available", a, [0]) == "hold"


def sample(tenant):
    row = dict(
        model="qwen3-8b",
        traffic="orders-384",
        digest="a" * 64,
        requests=100,
        correct=90,
        unsafe=2,
        seconds=2,
        busy_s=0.5,
        startup_s=36,
        fit_s=90,
        p50_ms=20,
        p95_ms=35,
        input_tokens=9000,
        output_tokens=1000,
        correct_input=8200,
        correct_output=900,
        model_tokens=1000,
        padded_tokens=1600,
        tasks={"release": dict(requests=100, correct=90, unsafe=2)},
    )
    return dict(
        tenant=tenant,
        evidence_kind="synthetic-structured-v1",
        gpu="a100-80gb",
        gpu_hour=1.43,
        receipts="d" * 64,
        rows=[row, dict(row, model="qwen3-14b"), dict(row, traffic="varied-384", digest="c" * 64)],
        references=[
            dict(
                model="gpt-6-luna",
                requests=100,
                correct=99,
                unsafe=0,
                usd=0.004,
                digest="a" * 64,
                p50_ms=200,
                p95_ms=400,
            )
        ],
    )


def test_full_window_coverage_and_pricing(tmp_path):
    path = tmp_path / "report.json"
    doc = sample("demo")
    path.write_text(json.dumps(doc))
    assert installed(path, "other") is None and installed(None, "demo") is None
    source = installed(path, "demo")
    result = estimate(source, Prices())
    row = result["rows"][0]
    assert row["rps"] == 50 and row["accuracy"] == 0.9 and len(result["references"]) == 1
    assert row["cost_usd"] == pytest.approx(1.68 * 2 * 1.01 / 3600)
    assert row["revenue_usd"] == pytest.approx((8200 * 0.1 + 900 * 0.5) * 0.5 / 1e6)
    assert row["max_cost_per_million"] == pytest.approx(0.3 * row["revenue_usd"] * 1e6 / 9100)
    assert row["required_rps"] == pytest.approx(50 * row["cost_usd"] / (0.3 * row["revenue_usd"]))
    assert not row["meets_cost_target"]
    alternative = estimate(source, Prices(traffic="varied-384", correct_only=False))
    assert not alternative["references"]
    assert alternative["rows"][0]["revenue_usd"] > row["revenue_usd"]
    for key, value in [
        ("correct", 101),
        ("busy_s", 3),
        ("digest", "b" * 64),
        ("correct_input", 9001),
        ("p50_ms", 50),
        ("model_tokens", 999999),
        ("traffic", "../bad"),
        ("text", "raw"),
    ]:
        invalid = sample("demo")
        invalid["rows"][0][key] = value
        with pytest.raises(ValueError):
            Evidence.model_validate(invalid)


def test_stdio_and_api_same_math(settings, tmp_path, monkeypatch):
    report = tmp_path / "report.json"
    monkeypatch.setenv("FARADAY_SERVING_REPLAY", str(report))

    async def test_operator():
        async with stdio(api, settings) as client:
            r = await tool(client, "compare_serving_replay", session_s=120)
            assert r.pop("workspace_id") == "home" and r.pop("compute_target") == "default"
            assert r == api.get(VIEW, params={"session_s": 120}).json()
            strict = await tool(
                client, "compare_serving_replay", min_task_accuracy=0.85, max_p95_ms=10
            )
            assert strict["lowest_qualifying_model"] is None
            assert strict["rows"][0]["limits_missed"] == ["margin", "false_positive", "latency"]
            assert r["available"] and len(r["rows"]) == 2
            for args in (
                {"traffic": "missing"},
                {"session_s": 0},
                {"correct_only": "false"},
                {"gpu_hour": 0},
                {"path": "/tmp/private"},
                {"max_p95_ms": 0},
                {"min_task_accuracy": 1.01},
            ):
                await refused(client, "compare_serving_replay", **args)
            report.write_text(json.dumps(sample("other")))
            assert (await tool(client, "compare_serving_replay"))["available"] is False

    with operator(settings) as api:
        assert api.get(VIEW, params={}).status_code == 409
        report.write_text(json.dumps(sample(settings.tenant)))
        assert api.get(VIEW, params={"gpu_hour": -1}).status_code == 409
        assert (
            api.get(VIEW, params={"correct_only": "false"}).json()["prices"]["correct_only"]
            is False
        )
        assert api.post(VIEW, json={}).status_code == 405
        asyncio.run(test_operator())
        report.write_text("x" * 525000)
        assert api.get(ROUTE).status_code == 409


def test_score_uses_file_for_historical_split():
    import runpy
    from pathlib import Path

    score = runpy.run_path(str(Path(__file__).parents[1] / "scripts" / "score_structured.py"))
    split = score["historical_split"]
    assert split("raw.json.gz", 64) == "frontier-64"
    assert split("stress.json.gz", 512) == "stress-512"
    with pytest.raises(ValueError):
        split("stress.json.gz", 64)
    with pytest.raises(ValueError):
        split("wrong.json.gz", 512)


def test_refit_examples_cover_each_grade_on_both_sides_of_equality():
    from collections import Counter

    gaps = Counter()
    lookups = set()
    for case in refit_cases(77889):
        if case.kind == "lookup":
            lookups.add(case.prompt)
            continue
        d = dict(part.split() for part in case.prompt.splitlines()[-1].split(" | "))
        gap = int(d["Stock"]) - int(d["Reserved"]) - int(d["Order"])
        gaps[(d["QA"], gap)] += 1
        assert case.answer == ("ship" if gap >= 0 and d["QA"] in {"A", "B"} else "hold")
    assert gaps == {(qa, gap): 50 for qa in "ABCD" for gap in range(-20, 20)}
    assert len(lookups) > 1000


def function_row(model, receipt):
    return dict(
        model=model,
        traffic="orders-384",
        digest="a" * 64,
        receipt=receipt * 64,
        archive="b" * 64,
        group="e" * 64,
        region="us-east-1",
        platform="lambda-arm64-128mb",
        method="ensemble",
        direct_correct=94,
        seconds=2,
        compile_s=210,
        calls=50,
        cold=2,
        init_ms=50,
        handler_p95_ms=4,
        throttles=1,
        failures=0,
        billed_ms=190,
        response_bytes=45_000,
        p50_ms=61,
        p95_ms=95,
        input_tokens=9000,
        output_tokens=1000,
        correct_input=8910,
        correct_output=990,
        requests=100,
        correct=99,
        unsafe=0,
        tasks={"release": dict(requests=100, correct=99, unsafe=0)},
    )


def test_compiled_costs_and_group_scope():
    data = sample("demo")
    a = function_row("qwen3-8b", "1")
    b = dict(function_row("qwen3-14b", "2"), seconds=3)
    data["functions"] = [a, b]
    doc = Evidence.model_validate(data)
    result = estimate(doc, Prices(other_hour=0.25, build_usd=0.02, session_s=120))
    rows = result["functions"]
    # Include cold starts once, 1 throttle, transfer, and the longer queue drain.
    usage = 51 * 0.20 / 1e6 + 190 / 1000 * 0.125 * 0.0000133334 + 45000 * 0.09 / 1e9
    rev = (8910 * 0.1 + 990 * 0.5) / 2e6
    assert sum(r["overhead_usd"] for r in rows) == pytest.approx(0.25 * 3 / 3600)
    assert rows[0]["variable_usd"] == pytest.approx(usage)
    assert rows[0]["margin"] == pytest.approx(1 - (usage + 0.25 * 3 / 7200 + 0.02 * 3 / 120) / rev)
    assert rows[0]["standalone_margin"] == pytest.approx(
        1 - (usage + 0.25 * 3 / 3600 + 0.02 * 3 / 120) / rev
    )
    assert rows[0]["max_other_hour"] == pytest.approx(
        (rev * 0.3 - usage - 0.02 * 3 / 120) * 7200 / 3
    )
    solo = Evidence.model_validate(dict(data, functions=[a, dict(b, group="f" * 64)]))
    single = estimate(solo, Prices())["functions"][0]
    assert single["standalone_margin"] == single["margin"] and single["checkpoints"] == 1
    assert single["overhead_usd"] == pytest.approx(0.25 * 2 / 3600)
    assert estimate(solo, Prices(gpu_hour=1000))["functions"][0] == single
    for invalid in [
        {"calls": 2},
        {"failures": 2},
        {"billed_ms": 12},
        {"digest": "e" * 64},
        {"model": "unregistered"},
        {"model": a["model"]},
        {"receipt": a["receipt"]},
        {"traffic": "mixed"},
        {"method": "direct"},
        {"p95_ms": 4000},
        {"cold": 0},
    ]:
        with pytest.raises(ValueError):
            Evidence.model_validate(dict(data, functions=[a, {**b, **invalid}]))


def test_lambda_billed_failure_retries_and_scaling():
    record = function_row("qwen3-8b", "9")
    data = sample("demo")

    def run(**opts):
        evidence = Evidence.model_validate(dict(data, functions=[{**record, **opts}]))
        return estimate(evidence, Prices())["functions"][0]

    failed = run(calls=100, failures=1)
    retry = run(calls=101, failures=0)
    assert retry["requests_usd"] - failed["requests_usd"] == pytest.approx(0.20 / 1e6)
    assert retry["revenue_usd"] == failed["revenue_usd"]
    fixed = retry["overhead_usd"]
    usage = retry["variable_usd"]
    budget = 0.3 * retry["revenue_usd"]
    k = retry["required_throughput_ratio"]
    assert fixed + k * usage == pytest.approx(k * budget)
    assert retry["required_rps"] == pytest.approx(k * retry["rps"])
    assert retry["cost_limit_usd"] == pytest.approx(budget)
    assert retry["max_overhead_per_million_calls"] == pytest.approx(
        (budget - usage) * 1e6 / (retry["calls"] + retry["throttles"])
    )
    assert retry["cost_to_budget_ratio"] == pytest.approx((fixed + usage) / budget)
    assert run(billed_ms=180_000)["required_throughput_ratio"] is None


def test_metered_overhead_counts_only_own_attempts_and_preserves_build_cost():
    first = function_row("qwen3-8b", "1")
    second = dict(function_row("qwen3-14b", "2"), seconds=3)
    doc = Evidence.model_validate(dict(sample("demo"), functions=[first, second]))
    row = estimate(doc, Prices(build_usd=0.001, session_s=100))["functions"][0]
    available = row["cost_limit_usd"] - row["variable_usd"] - 0.001 * 3 / 100
    assert row["max_overhead_per_million_calls"] == pytest.approx(available * 1e6 / 51)
    expensive = estimate(doc, Prices(build_usd=1, session_s=100))["functions"][0]
    assert expensive["max_overhead_per_million_calls"] is None
    assert expensive["required_rps"] > expensive["rps"]
    free = estimate(doc, Prices(other_hour=0))["functions"][0]
    assert free["required_rps"] == 0
    failed = dict(
        first,
        calls=0,
        cold=0,
        init_ms=0,
        throttles=0,
        billed_ms=0,
        response_bytes=0,
        handler_p95_ms=0,
        failures=100,
        correct=0,
        correct_input=0,
        correct_output=0,
        tasks={"release": dict(requests=100, correct=0, unsafe=0)},
    )
    doc = Evidence.model_validate(dict(sample("demo"), functions=[failed]))
    no_calls = estimate(doc, Prices())["functions"][0]
    assert no_calls["max_overhead_per_million_calls"] is None
    assert no_calls["required_rps"] is None


def test_lambda_replay_mcp_matches_http(settings, tmp_path, monkeypatch):
    doc = sample(settings.tenant)
    doc["functions"] = [function_row("qwen3-8b", "1"), function_row("qwen3-14b", "2")]
    report = tmp_path / "replay.json"
    report.write_text(json.dumps(doc))
    monkeypatch.setenv("FARADAY_SERVING_REPLAY", str(report))

    async def run():
        async with stdio(api, settings) as client:
            args = dict(other_hour=0.14, build_usd=0.001, session_s=300)
            result = await tool(client, "compare_serving_replay", **args)
            assert result.pop("workspace_id") == "home"
            assert result.pop("compute_target") == "default"
            assert result == api.get(VIEW, params=args).json()
            assert result["functions"][0]["checkpoints"] == 2
            await refused(client, "compare_serving_replay", build_usd=-1)

    with operator(settings) as api:
        asyncio.run(run())


def test_local_package_is_tenant_scoped_pinned_and_read_only(settings, tmp_path, monkeypatch):
    from faraday_compute.efficiency.compiled import compile_scores, domain, package

    scores = dict.fromkeys(domain(), [1, 0, -1])
    # Deliberately contrary scores. A hardcoded business rule must fail this test.
    scores.update(AAIJ=[0, 4, 0], LBAA=[0, 0, 4], LBAB=[0, 4, 0])
    raw = package(compile_scores(scores))
    digest = hashlib.sha256(raw).hexdigest()
    folder = tmp_path / "table"
    folder.mkdir()
    file = folder / (digest + ".zip")
    file.write_bytes(raw)
    report = tmp_path / "report.json"
    monkeypatch.setenv("FARADAY_COMPILED_PACKAGES", str(folder))
    monkeypatch.setenv("FARADAY_SERVING_REPLAY", str(report))
    doc = sample(settings.tenant)
    doc["functions"] = [dict(function_row("qwen3-8b", "b"), archive=digest)]
    report.write_text(json.dumps(doc))
    src = "/v1/operator/inference-study"
    args = {"archive": digest, "example": {"task": "available", "available": 200, "required": 2}}
    examples = [
        ({"task": "release", "stock": 100, "reserved": 2, "order": 4, "qa": "A"}, "hold"),
        (
            {
                "task": "quality",
                "certificate": "B",
                "measured_um": 14,
                "nominal_um": 10,
                "tolerance_um": 5,
            },
            "inspect",
        ),
        (
            {
                "task": "build",
                "failures": 0,
                "review": "approved",
                "minimum_bp": 9200,
                "coverage_bp": 9800,
            },
            "block",
        ),
        (
            {"task": "support", "state": "open", "now_min": 231, "created_min": 100, "sla_min": 90},
            "wait",
        ),
        (
            {
                "task": "freight",
                "lane": "cleared",
                "tare_kg": 3,
                "limit_kg": 300,
                "count": 8,
                "kg_each": 23,
            },
            "split",
        ),
        (
            {
                "task": "lookup",
                "first": "SKU-22000-0",
                "second": "SKU-22000-1",
                "stock": {"SKU-22000-0": 4, "SKU-22000-1": 61},
            },
            [{"sku": "SKU-22000-0", "units": 4}, {"sku": "SKU-22000-1", "units": 61}],
        ),
    ]

    reversed_keys = dict(examples[-1][0], first="SKU-22000-1", second="SKU-22000-0")
    examples.append((reversed_keys, list(reversed(examples[-1][1]))))
    examples.append((dict(args["example"], available=1), "ship"))

    batch = dict(archive=digest, examples=[x for x, y in examples] + [examples[0][0]])
    expected_batch = [y for x, y in examples] + [examples[0][1]]

    async def invoke():
        async with stdio(api, settings) as client:
            listed = await tool(client, "list_compiled_models")
            assert listed["models"][0]["archive"] == digest
            result = await tool(client, "predict_compiled_model", **args)
            assert result["prediction"] == "hold" and result["provider_requests"] == 0
            assert result["archive"] == digest and result["execution"] == "operator_cpu"
            await refused(client, "predict_compiled_model", **dict(args, archive="../escape"))
            answers = await tool(client, "predict_compiled_batch", **batch)
            assert answers["archive"] == digest and answers["predictions"] == expected_batch
            assert answers["provider_requests"] == 0 and answers["execution"] == "operator_cpu"
            await refused(client, "predict_compiled_batch", archive=digest, examples=[])

    with operator(settings) as api:
        assert api.get(src + "/heads").json()[0]["archive"] == digest
        route = src + "/predict-batch"
        assert api.post(route, json=batch).json()["predictions"] == expected_batch
        for n in (0, 32, 33):
            response = api.post(route, json=dict(archive=digest, examples=[args["example"]] * n))
            assert response.status_code == (200 if n == 32 else 422)
        for rec, expected in examples:
            r = api.post(src + "/predict", json=dict(args, example=rec))
            assert r.json()["prediction"] == expected and r.json()["provider_requests"] == 0
        for invalid in (
            {
                "task": "lookup",
                "first": "SKU-22000-0",
                "second": "SKU-22000-0",
                "stock": {"SKU-22000-0": 4, "SKU-22000-1": 61},
            },
            dict(args["example"], available=True),
            dict(args["example"], answer="ship"),
            dict(args["example"], available=-1),
            dict(args["example"], task="chat"),
        ):
            assert api.post(src + "/predict", json=dict(args, example=invalid)).status_code == 422
            bad = dict(batch, examples=[args["example"], invalid])
            assert api.post(route, json=bad).status_code == 422
        asyncio.run(invoke())
        candidate = dict(model="qwen3-8b", archive=digest, method="expanded")
        local = dict(doc, functions=[], candidates=[candidate])
        report.write_text(json.dumps(local))
        assert api.get(src + "/heads").json() == [dict(candidate, source="local_candidate")]
        result = api.post(route, json=batch).json()
        assert result["source"] == "local_candidate" and result["predictions"] == expected_batch
        assert not api.get(VIEW).json().get("functions")
        for bad in (
            dict(doc, candidates=[candidate]),
            dict(local, candidates=[candidate] * 2),
            dict(local, candidates=[dict(candidate, model="missing")]),
        ):
            report.write_text(json.dumps(bad))
            assert api.post(route, json=batch).status_code == 409
        # A digest that agrees with the replay still cannot authorize a
        # checkpoint built with a different numeric encoding.
        other = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(raw)) as old, zipfile.ZipFile(other, "w") as new:
            for name in old.namelist():
                body = old.read(name)
                if name == "runtime/codec.py":
                    body = body.replace(b"SYMBOLS = ", b"RETIRED= ")
                    assert body != old.read(name)
                new.writestr(name, body)
        sha = hashlib.sha256(other.getvalue()).hexdigest()
        (folder / (sha + ".zip")).write_bytes(other.getvalue())
        other_doc = dict(doc, functions=[dict(doc["functions"][0], archive=sha)])
        report.write_text(json.dumps(other_doc))
        assert api.post(src + "/predict", json=dict(args, archive=sha)).status_code == 409
        report.write_text(json.dumps(doc))
        file.write_bytes(b"bad")
        assert api.post(route, json=batch).status_code == 409
        assert api.post(src + "/predict", json=args).status_code == 409
        file.write_bytes(raw)
        assert api.post(route, json=batch).json()["predictions"] == expected_batch
        report.write_text(json.dumps(dict(doc, tenant="other")))
        assert api.post(route, json=batch).status_code == 409
        assert api.get(src + "/heads").json() == []
        assert api.post(src + "/predict", json=args).status_code == 409


def test_gpu_cost_split_counts_waiting_and_startup_once():
    result = estimate(Evidence.model_validate(sample("demo")), Prices())
    for row in result["rows"]:
        assert row["busy_usd"] == pytest.approx(0.5 * 1.68 / 3600)
        assert row["idle_usd"] == pytest.approx(1.5 * 1.68 / 3600)
        assert row["startup_usd"] == pytest.approx(0.02 * 1.68 / 3600)
        assert sum(row[k] for k in ("busy_usd", "idle_usd", "startup_usd")) == pytest.approx(
            row["cost_usd"]
        )
        assert row["busy_cost_ratio"] == pytest.approx(row["busy_usd"] / row["cost_limit_usd"])
        assert row["max_all_in_hourly"] == pytest.approx(row["cost_limit_usd"] * 3600 / 2.02)
        assert row["limits_missed"] == ["margin", "task_accuracy", "false_positive"]
    assert result["lowest_qualifying_model"] is None


def test_model_choice_requires_every_task_and_rejects_unsafe_or_slow_runs():
    doc = sample("demo")
    for row in doc["rows"]:
        row.update(
            unsafe=0,
            correct=99,
            tasks={
                "available": dict(requests=99, correct=99, unsafe=0),
                "release": dict(requests=1, correct=0, unsafe=0),
            },
        )
    a, b = doc["rows"][:2]
    a.update(seconds=1, p95_ms=25)
    b.update(
        correct=100,
        tasks={
            "available": dict(requests=99, correct=99, unsafe=0),
            "release": dict(requests=1, correct=1, unsafe=0),
        },
    )

    def price(**kw):
        return estimate(Evidence.model_validate(doc), Prices(gpu_hour=0.1, other_hour=0, **kw))

    assert price()["rows"][0]["limits_missed"] == ["task_accuracy"]
    assert price()["lowest_qualifying_model"] == b["model"]
    assert price(max_p95_ms=34)["lowest_qualifying_model"] is None
    assert price(max_p95_ms=35)["lowest_qualifying_model"] == b["model"]
    assert price(min_task_accuracy=0)["lowest_qualifying_model"] == a["model"]
    a["unsafe"] = a["tasks"]["release"]["unsafe"] = 1
    assert price(min_task_accuracy=0)["lowest_qualifying_model"] == b["model"]
    b.update(correct=0, correct_input=0, correct_output=0)
    for task in b["tasks"].values():
        task["correct"] = 0
    assert price(min_task_accuracy=0)["lowest_qualifying_model"] is None
    row = price()["rows"][1]
    assert row["busy_cost_ratio"] is None and row["max_all_in_hourly"] == 0
