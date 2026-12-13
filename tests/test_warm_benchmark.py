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
