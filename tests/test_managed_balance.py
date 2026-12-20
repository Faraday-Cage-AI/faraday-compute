"""Managed stock balance uses the same reviewed input contract through serving."""

import json

import pytest
from test_managed_orders import orders
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import staged

from faraday_compute.local_lora.orders import HEADER
from faraday_compute.managed_models import ManagedRecipe, ManagedRunCreate, ManagedRunOptions
from faraday_compute.mcp.training import Training
from faraday_compute.store import Conflict
from faraday_compute.training_artifact import binding_for


def test_balance_is_explicit_and_bound_to_the_aws_checkpoint(settings, aws_managed):
    runs, backend, cloud, request = orders(settings, aws_managed)
    opts = dict(name="orders", dataset=request.source.id, model="tiny", method="sft")
    assert "order_balance" not in runs.prepare(ManagedRunOptions(**opts))["request"]["recipe"]
    assert "order_balance" not in Training(**opts).model_dump()
    selected = ManagedRunOptions(**opts, order_balance=True)
    backend.aws.enable_thinking = True
    with pytest.raises(Conflict, match="thinking disabled"):
        runs.prepare(selected)
    assert not cloud.calls
    backend.aws.enable_thinking = False
    quote = runs.prepare(selected)
    assert not quote["reserved"] and not cloud.calls
    expanded = ManagedRunCreate.model_validate(quote["request"])
    assert expanded.recipe.order_balance == "v1"
    assert expanded.evaluation.metric == "exact_match"
    assert quote["raw_order_review"]["min_score"] == 0.90
    run = staged((runs, backend, cloud, expanded))
    folder = runs.files.folder(run["id"])
    config = json.loads((folder / "control/training.json").read_text())
    assert config["enable_thinking"] is False
    assert config["order_balance"] == config["artifact_binding"]["order_balance"] == "v1"
    spec = {k: v for k, v in config.items() if k not in {"artifact_binding", "output_path"}}
    assert binding_for(run["id"], spec).model_dump() == config["artifact_binding"]
    del spec["order_balance"]
    assert binding_for(run["id"], spec).model_dump() != config["artifact_binding"]
    assert {p.name for p in (folder / "inputs").glob("*.jsonl")} == {"train.jsonl"}


def test_balance_rejects_other_tasks_before_reserving(aws_managed):
    runs, backend, cloud, request = aws_managed
    backend.aws.enable_thinking = False
    request.recipe.order_balance = "v1"
    for action in (runs.prepare, lambda item: runs.submit(item, "test")):
        with pytest.raises(Conflict, match="release worksheets"):
            action(request)
    assert not cloud.calls and not runs.list()["items"]
    with pytest.raises(ValueError):
        ManagedRecipe(method="dpo", order_balance="v1")
    with pytest.raises(ValueError):
        Training(name="orders", dataset=request.source.id, method="sft", order_balance="yes")


@pytest.mark.parametrize(
    "issue,message",
    [("duplicate", "distinct orders"), ("grade", "QA grade"), ("label", "printed rule")],
)
def test_equivalent_order_leaks_and_missing_grade_coverage_block_admission(
    settings, aws_managed, monkeypatch, issue, message
):
    from faraday_compute import managed_balance

    runs, backend, cloud, request = orders(settings, aws_managed)
    backend.aws.enable_thinking = False
    request.recipe.order_balance = "v1"
    path, digest = runs.files.held_out(
        {"source": runs.source(request), "request": request.model_dump()}
    )
    case = managed_balance.load_cases(path, digest, 1000, "exact_match")[0]
    prompt = HEADER + " | ".join(reversed(case["input"].removeprefix(HEADER).split(" | ")))
    answer = case["expected"]
    if issue == "grade":
        prompt = HEADER + "Order 2 | Reserved 2 | Stock 4 | QA B"
        answer = "ship"
    elif issue == "label":
        answer = "hold" if answer == "ship" else "ship"
    monkeypatch.setattr(
        managed_balance,
        "read_dataset",
        lambda *_: ([dict(prompt=prompt, completion=answer)], digest),
    )
    with pytest.raises(Conflict, match=message):
        runs.prepare(request)
    assert not cloud.calls
