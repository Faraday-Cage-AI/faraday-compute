import asyncio
import json
import re
from collections import Counter

import pytest
from pydantic import ValidationError
from test_managed_sagemaker import aws_managed as aws_managed
from test_workspace_mcp import REVIEW, managed_operator_settings, operator, refused, stdio, tool

from faraday_compute.mcp.wording import SyntheticPreview, add_wording_test
from faraday_compute.reviewed_uploads import Example, partition_rows
from faraday_compute.source_data import SourceStore, sha
from faraday_compute.synthetic_examples import SyntheticExamples, synthetic_examples

STOCK = dict(
    task="compare",
    left="Stock",
    right="Demand",
    yes="yes",
    no="no",
    pairs=True,
    count=320,
    seed=2612197,
    edge_percent=50,
)
EXTRA = dict(count=120, style="stock_request")


@pytest.mark.parametrize(
    "change",
    [
        {"task": "difference"},
        {"input_format": "json"},
        {"yes": "ship"},
        {"left": "Cost"},
        {"offset": 1},
        {"count": 881},
        {"wording_test": {"count": True}},
        {"wording_test": {"count": 23}},
        {"wording_test": {"count": 25}},
        {"wording_test": {"count": 24, "prompt": "custom"}},
    ],
)
def test_reject_ambiguous_wording(change):
    with pytest.raises(ValidationError):
        SyntheticPreview.model_validate({**STOCK, "wording_test": EXTRA, **change})


def test_general_fields_preserve_sft_and_prevent_repeated_values():
    options = dict(
        task="compare", left="Budget", right="Cost", yes="approve", no="review", count=520, seed=68
    )
    spec = SyntheticPreview(**options, wording_test={"count": 480})
    data = synthetic_examples(SyntheticExamples(**options))
    rows = [Example(**r) for r in data["rows"]]
    original = rows[:]
    add_wording_test(spec, rows, data)
    assert rows[:520] == original and len(rows) == 1000
    assert all(row.rejected is None for row in rows)
    assert data["labels"] == {"approve": 500, "review": 500}
    assert data["edge_cases"] == 130 + 320
    assert data["wording_test"]["counts"]["train"] > 0
    pairs = set()
    for row in rows:
        a, b = map(int, re.findall(r"\d+", row.prompt))
        if row.prompt.startswith(("Cost is", "Given Cost")) or row.prompt.partition("\n")[
            2
        ].startswith("Cost"):
            a, b = b, a
        assert (a, b) not in pairs
        pairs.add((a, b))
        assert row.answer == ("approve" if a >= b else "review")
    split = partition_rows("different-name", rows)
    assert all(SourceStore._split(r.group, split) == "test" for r in rows[520:])


@pytest.mark.parametrize("seed", [0, 1, 2, 3, 4, 5, 6, 7, 8, 9])
def test_smallest_preview_keeps_each_original_assignment(seed):
    options = {**STOCK, "count": 3, "seed": seed}
    spec = SyntheticPreview(**options, wording_test={"count": 24})
    data = synthetic_examples(SyntheticExamples(**options))
    rows = [Example(**r) for r in data["rows"]]
    original = partition_rows("preview", rows)
    add_wording_test(spec, rows, data)
    saved = partition_rows("saved", rows)
    assert saved.split_seed == original.split_seed
    assert data["wording_test"]["counts"] == {"train": 1, "dev": 1, "test": 25}
    assert data["wording_test"]["shares_test_group"] == (
        rows[3].group in {r.group for r in rows[:3]}
    )
    assert all(SourceStore._split(row.group, saved) == "test" for row in rows[3:])


def test_mcp_preserves_training_files_and_reserves_unseen_questions(
    settings, tmp_path, monkeypatch, aws_managed
):
    runs, _, cloud, _ = aws_managed
    settings = managed_operator_settings(settings, aws_managed, tmp_path, monkeypatch)

    async def exercise():
        async with stdio(api, settings) as client:
            baseline = await tool(client, "workspace")
            await refused(client, "preview_synthetic", **STOCK, wording_test={"count": 23})
            original = await tool(client, "preview_synthetic", **STOCK)
            assert "wording_test" not in original
            preview = await tool(client, "preview_synthetic", **STOCK, wording_test=EXTRA)
            assert preview["rows"] == original["rows"]
            assert preview["model_requests"] == 0 and preview["count"] == 440
            assert preview["recommendation"]["method"] == "dpo"
            assert preview["wording_test"] == {
                "seed": 2612198,
                "count": 120,
                "shares_test_group": False,
                "first_test_row": 63,
                "last_test_row": 182,
                "counts": {"train": 201, "dev": 57, "test": 182},
            }
            page = await tool(client, "review_data", preview_id=preview["preview_id"], offset=320)
            assert page["wording_test"] == preview["wording_test"]
            assert page["rows"][0]["row"] == 321
            assert (await tool(client, "workspace"))["items"] == baseline["items"]
            files = []
            for source in (original, preview):
                saved = await tool(
                    client,
                    "save_data",
                    preview_id=source["preview_id"],
                    **{**REVIEW, "project": "inventory-review", "approve_retained_copy": False},
                )
                files.append(runs.files.sources._folder("datasets", saved["dataset"]["id"]))
            before, after = files
            for name in ("train.dpo.jsonl", "train.sft.jsonl", "train.rl.jsonl"):
                assert (before / name).read_bytes() == (after / name).read_bytes()

            def cases(path, name):
                return [
                    (x["input"], x["expected"])
                    for x in map(json.loads, (path / name).read_text().splitlines())
                ]

            test = cases(after, "test.eval.jsonl")
            assert cases(before, "test.eval.jsonl") == test[:62]
            assert cases(before, "dev.eval.jsonl") == cases(after, "dev.eval.jsonl")
            assert len(test) == 182
            assert page["rows"][0]["prompt"] == test[62][0]
            assert Counter((p.split()[0], a) for p, a in test[62:]) == {
                (word, label): 15
                for word in ("Stockroom", "A", "Available", "Is")
                for label in ("yes", "no")
            }
            assert (
                sha((after / "train.dpo.jsonl").read_bytes())
                == "c2bb9f9320f098981b16b301260fe21c8ba12978914730734fc6a8a337fdacd9"
            )
            assert not cloud.calls and not runs.list()["items"]

    with operator(settings) as api:
        asyncio.run(exercise())
