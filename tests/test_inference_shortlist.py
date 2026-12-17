import asyncio
from uuid import uuid4

import pytest
from test_inference_study import study as study
from test_workspace_mcp import operator, refused, stdio, tool

from faraday_compute.efficiency import runs, shortlist
from faraday_compute.efficiency.study import load_study


def entry(**changes):
    values = dict(
        model="test",
        bits=8,
        mode="adaptive",
        width=4,
        device="GPU",
        repeat=1,
        count=2,
        correct=2,
        p95_ms=25,
        hourly_usd=3.6,
        warm_usd=0.003,
        prompts="private",
        paths="canary",
    )
    return {**values, **changes}


def install(fixture, rows, **changes):
    folder, settings = fixture
    _, stamp = load_study(folder, settings.tenant)
    path, info = runs.new_run(folder, str(uuid4()), stamp, "local")
    info.update(model="test", state="completed", rows=rows)
    info.update(changes)
    runs.save(path / "summary.json", info)
    return info["id"]


def test_rank_by_cost_with_constraints_matches_stdio(study):
    _, settings = study
    exact = install(study, [entry()])
    cheaper = install(study, [entry(correct=1, p95_ms=8, warm_usd=0.001)])
    extractor = install(
        study,
        [
            entry(
                mode="operands",
                correct=1,
                p95_ms=2,
                warm_usd=None,
                hourly_usd=None,
                field_kernel="glossary",
                document_layers=10,
                total_layers=36,
            )
        ],
    )
    install(study, [entry(p95_ms=0.1)], state="partial")
    install(study, [entry()], expected=3)
    install(study, [entry()], study="d" * 64)

    async def exercise():
        async with stdio(api, settings) as client:
            plan = await tool(client, "next_step", goal="performance")
            assert plan["calls"][0]["tool"] == "compare_inference_runs"
            report = await tool(client, "compare_inference_runs")
            assert [row["run_id"] for row in report["choices"]] == [exact, extractor]
            assert report["choices"][1]["field_kernel"] == "glossary"
            assert report["choices"][1]["document_layers"] == 10
            assert report["unpriced"] == 1
            assert report["configurations"] == 3
            assert "private" not in str(report) and "canary" not in str(report)
            for key, value in api.get("/v1/operator/inference-study/shortlist").json().items():
                assert report[key] == value
            priced = await tool(client, "compare_inference_runs", rank_by="cost", maximum_p95_ms=20)
            assert [row["run_id"] for row in priced["choices"]] == [cheaper]
            assert priced["choices"][0]["warm_usd_per_1000_correct"] == 1
            none = await tool(
                client,
                "compare_inference_runs",
                rank_by="cost",
                minimum_accuracy_pct=60,
                maximum_p95_ms=20,
            )
            assert not none["choices"] and none["matching"] == 0
            await refused(client, "compare_inference_runs", minimum_accuracy_pct=101)
            await refused(client, "compare_inference_runs", maximum_p95_ms=0)
            await refused(client, "compare_inference_runs", rank_by="canary")

    with operator(settings) as api:
        asyncio.run(exercise())


def test_mixed_repeats_and_missing_cost(study):
    install(study, [entry(), entry(correct=1, repeat=2, p95_ms=31, warm_usd=0.001)])
    install(study, [entry(), entry(repeat=2, warm_usd=None, p95_ms=32)])
    install(study, [entry(correct=0)])
    info = runs.overview(study[0], study[1].tenant)
    result = shortlist.compare(info, shortlist.Criteria(rank_by="cost"))
    assert result.unpriced == 2
    assert len(result.choices) == 1
    row = result.choices[0]
    assert row.warm_usd_per_1000_correct == pytest.approx(4 / 3)
    assert row.accuracy_pct == 75 and row.p95_ms == 31 and row.attempts == 4
    assert (
        shortlist.compare(info, shortlist.Criteria()).choices[0].warm_usd_per_1000_correct is None
    )


@pytest.mark.parametrize("rows", [[entry(), entry()], [entry(count=1)], [entry(correct=3)]])
def test_inconsistent_results_are_rejected(study, rows):
    install(study, rows)
    with operator(study[1]) as api:
        assert api.get("/v1/operator/inference-study/shortlist").status_code == 409


@pytest.mark.parametrize("rank", ["accuracy", "cost", "latency"])
def test_equal_measurements_keep_the_same_run_after_restore(study, rank):
    a = install(study, [entry()])
    b = install(study, [entry()])
    report = runs.overview(study[0], study[1].tenant)
    criteria = shortlist.Criteria(rank_by=rank)
    before = shortlist.compare(report, criteria)
    report["runs"].reverse()
    after = shortlist.compare(report, criteria)
    assert before == after
    assert str(after.choices[0].run_id) == min(a, b)
