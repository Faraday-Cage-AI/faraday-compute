"""Replay a workspace's public session and batch responses. No cloud or GPU needed."""

import json
import runpy
import sys
from contextlib import nullcontext
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest


@pytest.fixture
def workspace(tmp_path):
    sid = uuid4().hex
    args = SimpleNamespace(
        action="benchmark",
        run=uuid4(),
        cases=tmp_path / "cases.jsonl",
        metric="json_match",
        max_tokens=96,
        baseline=4,
        candidate=8,
        reference=None,
        max_hold_usd="0.16",
    )
    args.cases.write_text(
        "".join(
            json.dumps(dict(id=f"case-{i}", input=f"private-{i}", expected='{"label":true}')) + "\n"
            for i in range(8)
        )
    )
    state = SimpleNamespace(
        args=args,
        calls=[],
        wrong=set(),
        fail=None,
        before_second={},
        seen=0,
        cli=runpy.run_path("examples/managed_lora.py"),
        serving=dict(
            session_id=sid,
            model="managed-" + sid,
            available=True,
            instance="ml.g6.xlarge",
            hourly_usd="1.25",
            request_hold_usd="0.01",
            requests_remaining=16,
            budget_requests_remaining=16,
            max_concurrency=8,
            max_batch_size=8,
            max_output_tokens=96,
        ),
    )

    def handle(req):
        if req.method == "GET":
            assert req.url.path == "/v1/trained-models/" + args.run.hex
            state.seen += 1
            if state.seen == 2:
                state.serving.update(state.before_second)
            return httpx.Response(200, json={"access": {"allowed": True}, "serving": state.serving})
        body = json.loads(req.content)
        assert req.url.path == "/v1/inference/batches"
        assert body["model"] == "managed-" + sid
        assert body["max_tokens"] == 96
        items = body["items"]
        state.calls.append(len(items))
        if state.fail == len(state.calls):
            raise httpx.ReadTimeout("uncertain", request=req)
        replies = []
        for item in items:
            assert set(item) == {"id", "prompt"}
            assert UUID(item["id"]).version == 4
            wrong = (len(items), item["prompt"]) in state.wrong
            answer = '{"label":false}' if wrong else '{"label": true}'
            choice = dict(
                message={"role": "assistant", "content": answer},
                finish_reason="length" if state.fail == "length" and len(items) == 8 else "stop",
            )
            replies.append(dict(id=item["id"], model=body["model"], choices=[choice]))
        return httpx.Response(200, json={"model": body["model"], "items": replies})

    with httpx.Client(
        base_url="https://workspace.test", transport=httpx.MockTransport(handle)
    ) as client:
        state.client = client
        state.run = lambda: state.cli["execute"](client, args)
        yield state


def test_compare_reuses_and_detects_a_new_miss_even_on_tie(workspace):
    w = workspace
    w.wrong = {(4, "private-2"), (8, "private-3")}
    result = w.run()
    assert w.calls == [4, 4, 8]
    assert result["complete"] and result["unsent"] == 0
    assert result["request_hold_limit_usd"] == "0.16"
    assert result["regressions"] == ["case-3"] and result["improvements"] == ["case-2"]
    assert not result["no_new_errors"] and result["lost_from_reference"] == []
    receipts = set()
    for name in ("baseline", "candidate"):
        p = result[name]
        assert p["width"] == (4 if name == "baseline" else 8)
        assert p["correct"] == 7
        assert p["active_usd_per_correct"] == pytest.approx(p["seconds"] * 1.25 / 3600 / 7)
        receipts.update(case["receipt"] for case in p["cases"].values())
    assert len(receipts) == 16
    assert "private-" not in json.dumps(result) and "label" not in json.dumps(result)


def test_reference_finds_a_regression_shared_by_both_widths(workspace, tmp_path):
    w = workspace
    w.serving.pop("hourly_usd")
    previous = w.run()
    assert previous["no_new_errors"] and previous["candidate"]["active_compute_usd"] is None
    w.args.reference = tmp_path / "previous.json"
    w.args.reference.write_text(json.dumps(previous))
    w.wrong = {(4, "private-1"), (8, "private-1")}
    result = w.run()
    assert not result["no_new_errors"] and result["regressions"] == []
    assert result["lost_from_reference"] == ["case-1"]
    w.args.cases.write_text(w.args.cases.read_text().replace("private-1", "changed"))
    with pytest.raises(ValueError, match="complete reference"):
        w.run()
    assert len(w.calls) == 6


@pytest.mark.parametrize(
    "field,value",
    [
        ("max_batch_size", 4),
        ("max_concurrency", 4),
        ("requests_remaining", 15),
        ("budget_requests_remaining", 15),
        ("max_output_tokens", 95),
        ("request_hold_usd", "0.02"),
        ("available", False),
    ],
)
def test_comparison_checks_both_passes_before_sending(workspace, field, value):
    workspace.serving[field] = value
    with pytest.raises(ValueError):
        workspace.run()
    assert not workspace.calls


@pytest.mark.parametrize(
    "change",
    [
        {"session_id": uuid4().hex},
        {"model": "managed-" + uuid4().hex},
        {"request_hold_usd": "0.02"},
        {"max_batch_size": 0},
        {"requests_remaining": 7},
    ],
)
def test_comparison_stops_at_session_or_allowance_change(workspace, change):
    workspace.before_second = change
    result = workspace.run()
    assert not result["complete"] and result["unsent"] == 8
    assert workspace.calls == [4, 4] and result["baseline"]["correct"] == 8


def test_timeout_preserves_receipts_without_retry(workspace):
    workspace.fail = 2
    result = workspace.run()
    assert not result["complete"] and workspace.calls == [4, 4]
    assert result["unsent"] == 8
    assert sum(x.get("uncertain", False) for x in result["baseline"]["cases"].values()) == 4


def test_cli_rejects_truncated_answers(workspace, monkeypatch, capsys):
    w = workspace
    w.fail = "length"
    main = w.cli["main"]
    monkeypatch.setitem(main.__globals__, "connection", lambda: nullcontext(w.client))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "managed_lora.py",
            "benchmark",
            str(w.args.run),
            str(w.args.cases),
            "--max-hold-usd",
            "0.16",
        ],
    )
    with pytest.raises(SystemExit) as e:
        main()
    assert e.value.code == 1
    report = json.loads(capsys.readouterr().out)
    assert report["complete"] and len(report["regressions"]) == 8
    assert report["candidate"]["correct"] == 0


def test_cli_preview_preserves_omissions_and_explicit_limits(workspace, monkeypatch, tmp_path):
    main = workspace.cli["main"]
    sent = []

    def handle(req):
        assert req.method == "POST" and req.url.path == "/v1/managed-runs/prepare"
        sent.append(json.loads(req.content))
        return httpx.Response(200, json={"reserved": False, "adapter": "lora"})

    monkeypatch.setitem(
        main.__globals__,
        "connection",
        lambda: httpx.Client(
            base_url="https://example.test", transport=httpx.MockTransport(handle)
        ),
    )
    explicit = ["--steps", "64", "--requests", "5", "--metric", "exact_match"]
    for index, options in enumerate([[], explicit]):
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "managed_lora.py",
                "preview",
                str(tmp_path / f"p{index}.json"),
                "dataset",
                "--method",
                "sft",
                *options,
            ],
        )
        main()
    assert not {"max_steps", "serving_requests", "metric", "model"}.intersection(sent[0])
    assert sent[1] == {**sent[0], "max_steps": 64, "serving_requests": 5, "metric": "exact_match"}


@pytest.mark.parametrize(
    ("extra", "catalog", "expected"),
    [
        ([], True, (17, 300)),
        (["--seconds", "120"], True, (17, 0)),
        (["--requests", "2"], True, (2, 300)),
        (["--requests", "2", "--idle-seconds", "0"], False, (2, 0)),
        ([], False, (1, 0)),
    ],
)
def test_capped_batch_honors_workspace_defaults_and_budget(
    workspace, monkeypatch, tmp_path, extra, catalog, expected
):
    main = workspace.cli["main"]
    prompts = tmp_path / "one.jsonl"
    prompts.write_text('"one"\n')
    paths = []

    def handle(req):
        assert req.method == "GET"
        paths.append(req.url.path)
        if req.url.path.endswith("/catalog"):
            settings = {
                "session_defaults": {"serving_requests": 32, "idle_seconds": 300},
                "inference_allowance": {"remaining_requests": 17},
            }
            return httpx.Response(200, json=settings if catalog else {})
        assert req.url.path == f"/v1/managed-runs/{workspace.args.run.hex}/serve"
        params = req.url.params
        assert params["prefer_warm"] == "true"
        assert (int(params["serving_requests"]), int(params["idle_seconds"])) == expected
        return httpx.Response(
            200,
            json=dict(
                run_id=workspace.args.run.hex,
                action="start",
                max_serving_usd="1.00",
                inference_reserve_per_request_usd="0.01",
            ),
        )

    monkeypatch.setitem(
        main.__globals__,
        "connection",
        lambda: httpx.Client(
            base_url="https://example.test", transport=httpx.MockTransport(handle)
        ),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "managed_lora.py",
            "batch",
            str(workspace.args.run),
            str(prompts),
            "--start-within-usd",
            "1.00",
            *extra,
        ],
    )
    with pytest.raises(SystemExit, match="exceeds your cap"):
        main()
    assert len(paths) == (1 if "--idle-seconds" in extra else 2)


def test_extra_width_only_opted_in_for_packed_calls(workspace):
    w = workspace
    batch = w.cli["warm_batch"]
    prompts = ["x"] * 8
    with pytest.raises(ValueError, match="at most four"):
        batch(w.client, w.args.run, prompts, 8, 96, separate=True)
    assert not w.calls
    assert batch(w.client, w.args.run, prompts, 8, 96)["parallel"] == 8
    w.serving["max_batch_size"] = 4
    assert batch(w.client, w.args.run, prompts, 8, 96)["parallel"] == 4
    assert w.calls == [8, 4, 4]


@pytest.mark.parametrize("change", ["partial", "duplicate", "empty", "invalid", "oversized"])
def test_invalid_sample_cannot_send_a_partial_comparison(workspace, change):
    w = workspace
    rows = w.args.cases.read_text().splitlines()
    w.args.cases.write_text(
        "\n".join(
            {
                "partial": rows[:-1],
                "duplicate": rows[:7] + rows[:1],
                "empty": [],
                "invalid": rows[:7] + ["{}"],
                "oversized": rows,
            }[change]
        )
    )
    if change == "oversized":
        w.args.candidate = 9
    with pytest.raises(ValueError):
        w.run()
    assert not w.calls and w.seen == 0


@pytest.fixture
def sustained(workspace, monkeypatch):
    w = workspace
    w.args.sustained_passes = 20
    w.args.max_hold_usd = "3.32"
    w.serving.update(requests_remaining=332, budget_requests_remaining=332)
    clock = SimpleNamespace(now=0, delay=3, gap=0, missing=None, miss=None)
    w.clock = clock
    run = w.cli["benchmark"].__globals__
    send = run["packed_group"]

    def timed(*args):
        replies = send(*args)
        n = len(w.calls)
        clock.now += 50 if n in (1, 42) else clock.delay
        for reply in replies:
            if "error" in reply:
                continue
            if n != clock.missing:
                reply["response"]["usage"] = dict(prompt_tokens=5, completion_tokens=2)
            if n == clock.miss:
                reply["response"]["choices"][0]["finish_reason"] = "length"
        return replies

    import faraday_compute.evaluator as evaluator

    score = evaluator.score_answer

    def timed_score(*args):
        clock.now += clock.gap
        return score(*args)

    monkeypatch.setattr(evaluator, "score_answer", timed_score)
    monkeypatch.setitem(run, "packed_group", timed)
    monkeypatch.setitem(
        run, "time", SimpleNamespace(perf_counter=lambda: clock.now, monotonic=lambda: clock.now)
    )
    return w


def test_sustained_full_window_includes_gaps_and_excludes_both_warmups(sustained):
    w = sustained
    w.clock.gap = 0.125
    r = w.run()
    assert r["sustained"] and r["complete"] and r["unsent"] == 0
    assert r["request_hold_limit_usd"] == "3.32"
    assert w.calls == [4] * 41 + [8] * 21
    keys = []
    for name, seconds in [("baseline", 140), ("candidate", 80)]:
        run = r[name]
        assert run["seconds"] == seconds
        assert run["batch_p50_ms"] == run["batch_p95_ms"] == 3000
        assert run["correct_per_pass"] == [8] * 20
        assert run["correct"] == run["requests"] == 160
        assert run["prompt_tokens"] == 800 and run["completion_tokens"] == 320
        assert run["output_tokens_per_second"] == 320 / seconds
        cost = 1.25 * seconds / 3600
        assert run["active_usd_per_1000_correct"] == pytest.approx(cost * 1000 / 160)
        assert run["active_usd_per_million_tokens"] == pytest.approx(cost * 1e6 / 1120)
        keys.extend(run["warmup_receipts"])
        keys.extend(x["receipt"] for c in run["cases"].values() for x in c["attempts"])
    assert len(set(keys)) == 332
    assert r["compute_time_saved_fraction_per_correct"] == pytest.approx(1 - 80 / 140)
    assert "private-" not in json.dumps(r) and "label" not in json.dumps(r)


def test_sustained_no_estimates_from_missing_usage_or_hold(sustained):
    w = sustained
    w.serving.pop("hourly_usd")
    w.clock.missing = 50
    r = w.run()
    assert r["sustained"] and r["hourly_usd"] is None
    assert r["baseline"]["completion_tokens"] == 320
    assert r["candidate"]["completion_tokens"] is None
    assert r["candidate"]["output_tokens_per_second"] is None
    assert r["baseline"]["active_usd_per_1000_requests"] is None
    assert r["baseline"]["active_usd_per_million_tokens"] is None


def test_sustained_one_late_regression_blocks_savings(sustained):
    sustained.clock.miss = 61
    r = sustained.run()
    assert r["sustained"] and r["candidate"]["correct"] == 152
    assert len(r["regressions"]) == 8 and not r["no_new_errors"]
    assert r["compute_time_saved_fraction_per_correct"] is None


@pytest.mark.parametrize("at,unsent", [(1, 328), (2, 324), (42, 160), (43, 152)])
def test_sustained_keeps_ambiguous_receipts_and_never_retries(sustained, at, unsent):
    w = sustained
    w.fail = at
    r = w.run()
    assert not r["complete"] and not r["sustained"]
    assert len(w.calls) == at and r["unsent"] == unsent
    partial = r["baseline" if at < 42 else "candidate"]
    assert "active_compute_usd" not in partial
    assert len(partial["warmup_receipts"]) == partial["width"]
    if at in (2, 43):
        assert all(c["attempts"][0]["uncertain"] for c in partial["cases"].values())


@pytest.mark.parametrize("passes,cap", [(0, "3.32"), (20, "3.31"), (9999, "2000")])
def test_sustained_budgets_every_warmup_and_pass_before_sending(sustained, passes, cap):
    sustained.args.sustained_passes = passes
    sustained.args.max_hold_usd = cap
    with pytest.raises(ValueError):
        sustained.run()
    assert sustained.calls == []


@pytest.mark.parametrize("change", [{"requests_remaining": 167}, {"hourly_usd": "1.27"}])
def test_sustained_rechecks_candidate_with_warmup(sustained, change):
    sustained.before_second = change
    r = sustained.run()
    assert not r["complete"] and r["unsent"] == 168
    assert sustained.calls == [4] * 41


def test_sustained_cli_rejects_burst_without_sending_more(sustained, monkeypatch, capsys):
    w = sustained
    w.clock.delay = 2
    main = w.cli["main"]
    monkeypatch.setitem(main.__globals__, "connection", lambda: nullcontext(w.client))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "managed_lora.py",
            "benchmark",
            str(w.args.run),
            str(w.args.cases),
            "--sustained-passes",
            "20",
            "--max-hold-usd",
            "3.32",
        ],
    )
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 1
    r = json.loads(capsys.readouterr().out)
    assert r["complete"] and r["baseline"]["sustained"] and not r["sustained"]
    assert r["compute_time_saved_fraction_per_correct"] is None
    assert sum(w.calls) == 332


def test_sustained_few_slow_batches_are_a_burst(sustained):
    sustained.args.sustained_passes = 2
    sustained.clock.delay = 35
    result = sustained.run()
    assert result["candidate"]["seconds"] == 70
    assert not result["sustained"] and result["complete"]
    assert result["compute_time_saved_fraction_per_correct"] is None


def test_sustained_zero_correct_and_missing_tokens_have_no_unit_price(sustained):
    sustained.wrong = {(8, f"private-{i}") for i in range(8)}
    sustained.clock.missing = 49
    result = sustained.run()
    assert result["sustained"] and result["candidate"]["correct"] == 0
    assert result["candidate"]["active_usd_per_1000_correct"] is None
    assert result["candidate"]["active_usd_per_million_tokens"] is None
    assert result["compute_time_saved_fraction_per_correct"] is None
