import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_inference_study import receipt
from test_inference_study import study as study
from test_mixed_calibration import install
from test_workspace_mcp import approval, operator, refused, stdio, tool

from faraday_compute.efficiency import runs
from faraday_compute.efficiency.classifier import Head, Restrict, cpu_control
from faraday_compute.efficiency.numeric import MixedCalibration
from faraday_compute.efficiency.study import Request, load_study


def test_reject_invalid_head_contract(study):
    folder, settings = study
    spec, stamp = load_study(folder, settings.tenant)
    req = dict(
        id=uuid4(),
        study=stamp,
        model="test",
        variants=[dict(bits=8, width=32, mode="grouped")],
        approved=True,
        repeats=1,
        calibrate=True,
        classifier_layers=1,
    )
    for override in (
        dict(calibrate=False),
        dict(distill=True),
        *[dict(classifier_layers=v) for v in (0, -1, "1", True, 1.5, 129)],
    ):
        with pytest.raises(ValueError):
            Request(**{**req, **override})
    with pytest.raises(ValueError, match="single-token"):
        runs.start(folder, settings.tenant, Request(**req))
    with pytest.raises(ValueError, match="paired"):
        Head.build(Request(**req), spec, None)
    info = Head(1, (2, 5)).dimensions(2)
    runs.check_head(Request(**req), info)
    for depth in ("all", None, 2):
        with pytest.raises(ValueError):
            runs.check_head(Request(**{**req, "classifier_layers": depth}), info)
    for bad in (
        {},
        dict(info, total_layers=0),
        dict(info, label_count=True),
        dict(info, classifier_layers=True),
    ):
        with pytest.raises(ValueError):
            runs.check_head(Request(**req), bad)
    with pytest.raises(ValueError):
        Head(3, (2, 5)).dimensions(2)


@pytest.mark.parametrize("backend", ["torch", "mlx"])
def test_classifier_uses_per_task_pairs_through_sorting(backend):
    xp = pytest.importorskip("torch" if backend == "torch" else "mlx.core")
    fit = MixedCalibration(
        {"a": SimpleNamespace(tokens=(1, 2)), "b": SimpleNamespace(tokens=(0, 3))}, ("b", "a", "a")
    )
    select = Restrict(fit, False).bind(["z", "y", "x"])
    scores = xp.ones((2, 4))
    scores[0, 0] = 100
    scores[0, 2] = 5
    scores[1, 1] = 100
    scores[1, 3] = 5
    assert select(None, scores, [2, 0]).argmax(-1).tolist() == [2, 3]
    scores[1, 0] = float("nan")
    with pytest.raises(ValueError, match="Non-finite"):
        select(None, scores, [2, 0])


def test_mcp_local_classifier_checks_cost_depth_and_staleness(study, monkeypatch):
    folder, settings = study
    cfg = install(folder)
    plan = folder / "study.json"

    def run(folder, tenant, job, bits, fd):
        rows = []
        for fitted in (False, True):
            entry = dict(receipt(), classifier_layers=1, total_layers=36, label_count=4)
            if not fitted:
                entry["cpu_control"] = {"seconds": 0.01, "predictions": ["hold", "no"]}
            if fitted:
                entry.update(calibrated=True, fit_s=0.5, fit_examples=32)
            entry["result"]["answers"] = [
                dict(tokens=1, batch=0, stop=False, output=x)
                for x in ["ship", "yes" if not fitted else "no"]
            ]
            rows.append(entry)
        (job / "receipts.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))

    monkeypatch.setattr(runs, "work", run)

    async def exercise():
        async with stdio(api, settings) as client:
            tool_name = "quote_local_classifier"
            start = "start_local_classifier"
            args = dict(
                model="test", variant=dict(bits=16, width=4, mode="prefix"), classifier_layers=1
            )
            await refused(client, tool_name, **dict(args, model="missing"))
            quote = await tool(client, tool_name, **args)
            assert quote["total_hold_usd"] == "1.800000"
            await refused(client, start, **approval(quote))
            runs.save(plan, dict(cfg, hourly_usd=0.08))
            changed = await tool(client, tool_name, **args)
            runs.save(plan, dict(cfg, hourly_usd=None))
            await refused(client, start, **approval(changed))
            fresh = await tool(client, tool_name, **args)
            assert not fresh["provider_allocation"] and fresh["total_hold_usd"] == "0.000000"
            await refused(client, start, **approval(fresh, approved=False))
            job = await tool(client, start, **approval(fresh))
            assert job["run_id"] == fresh["run_id"]
            await refused(client, start, **approval(fresh))
            for _ in range(100):
                summary = await tool(client, "inference_study", run_id=job["run_id"])
                if summary["run"]["state"] != "running":
                    break
                await asyncio.sleep(0.02)
            assert summary["run"]["state"] == "completed"
            assert summary["can_classify"] and summary["run"]["classifier_layers"] == 1
            assert [r["correct"] for r in summary["items"]] == [1, 2]
            assert all(r["label_count"] == 4 and r["total_layers"] == 36 for r in summary["items"])
            assert summary["cpu_control"] == dict(
                correct=1, count=2, worst_task_accuracy=0.0, false_ship=0, seconds=0.01
            )
            assert "predictions" not in str(summary)
            assert "Stock" not in str(summary)

    with operator(settings) as api:
        asyncio.run(exercise())


def test_control_predicts_with_training_leaf_votes_only():
    from faraday_compute.efficiency.numeric import Calibration

    fit = Calibration(("Units",), (1, 2), (1,), 5, None, None, "QA", ("A", "B"))
    rows = [
        dict(input="Units 4 | QA A", expected="hold"),
        dict(input="Units 6 | QA A", expected="ship"),
        dict(input="Units 3 | QA B", expected="hold"),
        dict(input="Units 7 | QA B", expected="hold"),
    ]
    test = [dict(input="QA A | Units 5"), dict(input="QA B | Units 90")]
    control = cpu_control(fit, rows, test)
    assert control["predictions"] == ["ship", "hold"]
    report = runs.control_report(control, ["hold", "hold"], ["ship", "hold"])
    assert report["false_ship"] == 1
    assert report["correct"] == 1
    for bad in (
        dict(seconds=float("nan")),
        dict(predictions=["no", "hold"]),
        dict(predictions=["ship"]),
    ):
        with pytest.raises(ValueError):
            runs.control_report(dict(control, **bad), ["hold", "hold"], ["ship", "hold"])
