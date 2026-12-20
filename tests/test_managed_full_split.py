"""Check full text evaluation through the same no-spend quotes used by MCP."""

import asyncio
import json
from decimal import Decimal
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from test_managed_sagemaker import aws_managed as aws_managed
from test_reviewed_uploads import upload

from faraday_compute.managed_models import ManagedRunOptions
from faraday_compute.mcp.operator import Problem
from faraday_compute.mcp.training import Training, quote_training
from faraday_compute.reviewed_uploads import ReviewedUpload, save_reviewed
from faraday_compute.store import Conflict


def text_data(settings, runs, size):
    body = upload()
    body.update(
        evidence_kind="synthetic",
        rows=[
            {
                "row": i + 1,
                "group": sha256(str(i).encode()).hexdigest(),
                "prompt": f"Check stock for order {i}",
                "answer": "yes" if i % 2 else "no",
                "rejected": "no" if i % 2 else "yes",
            }
            for i in range(size)
        ],
    )
    _, data = save_reviewed(
        ReviewedUpload.model_validate(body), settings, runs.profile, runs.files.sources
    )
    return data["id"]


@pytest.mark.parametrize("method,size", [("dpo", 1000), ("auto", 60), ("sft", 800)])
def test_quote_complete_test_split(settings, aws_managed, method, size):
    runs, _, cloud, _ = aws_managed
    dataset = text_data(settings, runs, size)
    options = dict(name="coverage", dataset=dataset, method=method, serving_requests=0)
    default = runs.prepare(ManagedRunOptions(**options))
    assert default["request"]["evaluation"]["max_samples"] == 100
    count = default["counts"]["test"]
    assert (count > 100) == (size > 60)
    shortened = False

    async def response(route, body=None, **kwargs):
        if route == "managed-runs/catalog":
            return runs.catalog()
        assert route == "managed-runs/prepare" and body["full_test_split"]
        plan = runs.prepare(ManagedRunOptions.model_validate(body))
        if shortened:
            plan["request"]["evaluation"]["max_samples"] = 100
        return {**plan, "profile_sha256": runs.profile_sha256()}

    op = SimpleNamespace(
        workspace="home",
        target="default",
        tenant="demo",
        request=response,
        remember=Mock(),
        max_hold=10,
    )
    args = Training(**options, full_test_split=True)
    quote = asyncio.run(quote_training(op, args))
    assert quote["request"]["evaluation"]["max_samples"] == count
    assert quote["workflow"]["stages"]["training"] == default["workflow"]["stages"]["training"]
    assert quote["workflow"]["stages"]["evaluation"] != default["workflow"]["stages"]["evaluation"]
    assert quote["save_after_evaluation"] and not quote["reserved"]
    assert quote["compute_hold_usd"] == default["compute_hold_usd"]
    bounded = Training(**options, full_test_split=True, stage_limit_seconds=720)
    capped = asyncio.run(quote_training(op, bounded))
    req = capped["request"]
    assert req["training_timeout_seconds"] == req["serving_seconds"] == 720
    assert req["evaluation"] == quote["request"]["evaluation"]
    assert req["recipe"] == quote["request"]["recipe"]
    # The only discount is 180 seconds per stage at the profile's ceiling rate.
    assert Decimal(quote["compute_hold_usd"]) - Decimal(capped["compute_hold_usd"]) == Decimal(
        "0.1515"
    )
    assert Decimal(req["max_serving_usd"]) == Decimal("1.060500")
    op.remember.reset_mock()
    original = response

    async def ignored_limit(route, body=None, **kwargs):
        plan = await original(route, body, **kwargs)
        if body:
            plan["request"]["serving_seconds"] = 900
        return plan

    op.request = ignored_limit
    with pytest.raises(Problem, match="stage limits"):
        asyncio.run(quote_training(op, bounded))
    op.remember.assert_not_called()
    op.request = original
    shortened = True
    op.remember.reset_mock()
    with pytest.raises(Problem, match="full test coverage"):
        asyncio.run(quote_training(op, args))
    op.remember.assert_not_called()
    assert not cloud.calls and not runs.list()["items"]


@pytest.mark.parametrize(
    "change",
    [
        {"serving_requests": 1},
        {"stage_limit_seconds": 59},
        {"stage_limit_seconds": 901},
        {"stage_limit_seconds": True},
        {"method": "reward"},
        {"start_from": uuid4()},
    ],
)
def test_reject_invalid_stage_limits(change):
    defaults = dict(
        name="bounded", dataset="c" * 64, method="sft", stage_limit_seconds=720, serving_requests=0
    )
    with pytest.raises(ValueError):
        ManagedRunOptions.model_validate({**defaults, **change})


def test_combined_limit_still_applies(settings, aws_managed):
    runs, _, cloud, _ = aws_managed
    options = ManagedRunOptions(
        name="coverage",
        dataset=text_data(settings, runs, 1000),
        method="dpo",
        full_test_split=True,
        serving_requests=9900,
    )
    with pytest.raises(Conflict, match="Reduce serving requests"):
        runs.prepare(options)
    assert not cloud.calls


@pytest.mark.parametrize("size,reason", [(1001, "1,000"), (1, "does not match")])
def test_refuse_oversized_or_inconsistent_split(aws_managed, monkeypatch, tmp_path, size, reason):
    runs, _, cloud, request = aws_managed
    path = tmp_path / "test.eval.jsonl"
    path.write_text(
        "\n".join(
            json.dumps({"id": f"test-{i}", "input": f"order {i}", "expected": "valid"})
            for i in range(size)
        )
    )
    digest = sha256(path.read_bytes()).hexdigest()
    monkeypatch.setattr(runs.files, "held_out", lambda _: (path, digest))
    with pytest.raises(Conflict, match=reason):
        runs.prepare(
            ManagedRunOptions(
                name="coverage",
                dataset=request.source.id,
                method="sft",
                full_test_split=True,
            )
        )
    assert not cloud.calls


@pytest.mark.parametrize(
    "extra",
    [
        {"method": "sft", "start_from": uuid4()},
        {"method": "sft_env"},
        {"method": "grpo_env"},
        {"method": "reward"},
    ],
)
def test_full_split_rejects_incompatible_modes(extra):
    with pytest.raises(ValueError, match="Full test evaluation"):
        Training(**extra, name="coverage", dataset="a" * 64, full_test_split=True)
