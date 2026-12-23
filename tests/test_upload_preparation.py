"""Exercise the projection and approved upload over real stdio and a disposable operator."""

import asyncio
import json
from pathlib import Path

import pytest
from test_managed_sagemaker import aws_managed as aws_managed
from test_workspace_mcp import REVIEW, operator, stdio, tool

from faraday_compute.mcp.intake import Paste, project
from faraday_compute.mcp.operator import Problem
from faraday_compute.training_variants import focus_candidates

SAMPLE = Path(__file__).parents[1] / "examples/datasets/stock-cleanup.csv"
ORDERS = """Case ID,Request,Stock,Reserved,QA,Reviewed Answer,Notes
s1,Order 300,315,25,A,hold,do-not-send
s2,Order 300,315,15,A,ship,do-not-send
s3,Order 300,315,15,C,hold,do-not-send
s4,Order 150,160,5,B,ship,do-not-send
s5,Order 124,167,90,B,hold,do-not-send
s6,Order 280,310,30,B,ship,do-not-send"""


def clean(content=ORDERS, **fields):
    return project(Paste(content=content, evidence_kind="synthetic", clean=True, **fields))


def test_restore_context_without_notes_or_target_copies():
    rows, excluded, mapping = clean()
    assert len(rows) == 6 and not any(excluded.values())
    assert mapping["automatic_fields"] == ["Stock", "Reserved", "QA"]
    assert json.loads(rows[2].prompt) == {
        "Request": "Order 300",
        "Stock": "315",
        "Reserved": "15",
        "QA": "C",
    }
    assert clean(extra_columns=[])[1]["conflicting"] == [1, 2, 3]
    assert "do-not-send" not in str(rows)
    data = "id,item_qty,Stock,QA,answer\n01,4,8,A,A\n02,5,5,A,A\n03,6,3,B,B"
    extracted, _, plan = clean(data)
    assert plan["columns"]["prompt"] == "item_qty"
    assert plan["withheld_copies"] == ["QA"]
    assert json.loads(extracted[0].prompt) == {"item_qty": "4", "Stock": "8"}


def test_incomplete_labels_cannot_hide_an_inferred_copy():
    data = "id,item_qty,Stock,amount,answer\n01,4,8,10,4\n02,5,5,12,5\n03,6,3,9,6\n04,2,3,3,"
    rows, excluded, plan = clean(data)
    assert plan["columns"]["prompt"] == "amount"
    assert plan["withheld_copies"] == ["item_qty"]
    assert excluded["incomplete"] == [4]
    assert all("item_qty" not in r.prompt for r in rows)


def test_sft_profiles_drop_unusable_rejected_cells_before_mapping():
    data = [
        {"id": str(i), "prompt": f"request {i}", "answer": "ok", "rejected": rejected}
        for i, rejected in enumerate([None, {"hidden": "canary"}, ["canary"], ""])
    ]
    args = Paste(content=json.dumps(data), evidence_kind="customer", clean=True)
    rows, excluded, info = project(args, supervised=True)
    assert len(rows) == 4 and not any(excluded.values())
    assert info["preferences_omitted"] == "workspace_sft_only" and "canary" not in str(rows)
    with pytest.raises(Problem, match="supervised"):
        project(args.model_copy(update={"rejected_column": "rejected"}), supervised=True)


def test_private_multi_target_handoff_selects_original_destination(monkeypatch):
    from faraday_compute.mcp import compute, data, guide
    from faraday_compute.mcp.operator import Operator

    async def exercise():
        op = Operator("http://127.0.0.1", "c" * 48, "home", "0.00", private_studio=True)
        op.target = "isolated"
        op.targets = {"default": object(), op.target: op}
        result = {
            "dataset": {"id": "a" * 64, "evidence_kind": "customer"},
            "evaluation": {
                "dataset_id": "a" * 64,
                "evidence_kind": "customer",
                "model_requests": 0,
                "split": "dev",
                "dev_sha256": "b" * 64,
            },
        }

        async def private_dataset(client, goal, dataset):
            assert client is op and goal == "train" and dataset == result["dataset"]["id"]
            return "Private", "Check", "training", [("workspace", {})]

        async with op.http:
            monkeypatch.setattr(guide, "private_dataset", private_dataset)
            await data.prepare_saved(op, result, None)
            args = result["next_step"].copy()
            chosen = compute.select(op, args)
            plan = await guide.next_step(chosen, guide.Guide(**args))
            assert plan["calls"][0]["arguments"]["compute_target"] == "isolated"

    asyncio.run(exercise())


def test_join_never_falls_back_to_row_order_or_sends_ids():
    facts = "Case ID,context,answer\n" + "".join(
        f"s{i},Lead time {i} days,canary\n" for i in range(6, 0, -1)
    )
    rows, _, info = clean(context_content=facts)
    assert info["matched_records"] == 6
    assert json.loads(rows[1].prompt)["context"] == "Lead time 2 days"
    assert "canary" not in str(rows) and "s1" not in rows[0].prompt
    for bad in (
        facts + "s1,duplicate,\n",
        facts.replace("s1", "S1"),
        facts.replace("s1", " s1"),
        facts.replace("Lead time", "person@example.org"),
        facts.replace("s6", "s06"),
    ):
        with pytest.raises(Problem):
            clean(context_content=bad)


def test_rare_labels_must_have_independent_support():
    train = [{"completion": "hold"}] * 2 + [{"completion": "ship"}] * 9
    groups = [{"group": i} for i in range(len(train))]
    choices = {"rare": ({"answer": "hold"}, {}), "common": ({"answer": "ship"}, {})}

    def select():
        return focus_candidates(choices, "format-v1", {"hold": 2, "ship": 9}, train, groups)

    assert list(select()[0]) == ["rare"]
    groups[1] = groups[0]
    assert select() == ({}, "none")


def test_clean_enrich_propose_and_recheck_frozen_evals(settings):
    async def exercise():
        async with stdio(api, settings) as mcp:
            fields = {"content": SAMPLE.read_text(), "evidence_kind": "synthetic"}
            stats = await tool(mcp, "inspect_data", **fields)
            assert stats["usable"] == 72 and "omit this" not in str(stats)
            preview = await tool(mcp, "preview_paste", clean=True, **fields)
            assert preview["quality"]["retained_percent"] == 94
            assert preview["excluded_records"] == {
                "duplicate": [73],
                "incomplete": [74],
                "conflicting": [75, 76],
            }
            assert preview["recommendation"]["method"] == "sft"
            assert "Model Reply" not in str(preview["rows"])
            saved = await tool(
                mcp,
                "save_data",
                **REVIEW,
                preview_id=preview["preview_id"],
                expected_preview_sha256=preview["preview_sha256"],
                prepare_training=True,
            )
            assert saved["preparation"] == "grader_checked"
            assert saved["next_step"]["dataset_id"] == saved["dataset"]["id"]
            changes = saved["gap_preview"]
            assert changes["focus"] == "decision_boundary"
            assert 1 <= len(changes["variants"]) <= 10
            for v in changes["variants"]:
                assert v["answer"] != v["original_answer"]
                r = json.loads(v["prompt"])
                assert v["answer"] == (
                    "ship" if int(r["Available"]) >= int(r["Requested"]) else "hold"
                )
            child = await tool(
                mcp,
                "save_training_variants",
                preview_id=changes["preview_id"],
                selected=[changes["variants"][0]["id"]],
                approved_for_training=True,
                approved_by="reviewer",
                prepare_training=True,
            )
            assert child["evaluation"]["dev_sha256"] == saved["evaluation"]["dev_sha256"]
            assert child["holdout_sha256"] == changes["holdout_sha256"]
            assert child["next_step"]["dataset_id"] == child["dataset"]["id"]
            assert child["dataset"]["counts"]["train"] == saved["dataset"]["counts"]["train"] + 1
            assert not (await tool(mcp, "list_runs", kind="training"))["items"]

    with operator(settings) as api:
        asyncio.run(exercise())


@pytest.mark.parametrize("augment", [False, True])
def test_customer_scoped_csv_to_managed_quote(
    settings, aws_managed, tmp_path, monkeypatch, augment
):
    from test_mcp_guide import follow
    from test_reviewed_uploads import configure
    from test_workspace_mcp import approval, managed_operator_settings, refused

    runs, _, cloud, _ = aws_managed
    configure(runs, company=True)
    settings = managed_operator_settings(settings, aws_managed, tmp_path, monkeypatch)

    async def exercise():
        async with stdio(api, settings, max_hold="5.00") as mcp:
            fields = {"content": SAMPLE.read_text(), "evidence_kind": "customer"}
            profile = await tool(mcp, "training_catalog")
            project = profile["project"]
            pairs = "id,prompt,chosen,rejected\n" + "".join(
                f"{i},request {i},accepted,wrong\n" for i in range(10)
            )
            supervised = await tool(
                mcp,
                "preview_paste",
                content=pairs,
                clean=True,
                evidence_kind="customer",
                use_workspace_policy=True,
            )
            assert supervised["mapping"]["preferences_omitted"] == "workspace_sft_only"
            assert not supervised["pairs"] and "wrong" not in str(supervised["rows"])
            await tool(mcp, "inspect_data", **fields)
            preview = await tool(mcp, "preview_paste", **fields, clean=True)
            save = dict(REVIEW, project=project, approve_retained_copy=False)
            result = await tool(
                mcp,
                "save_data",
                **save,
                preview_id=preview["preview_id"],
                prepare_training=True,
                expected_preview_sha256=preview["preview_sha256"],
                include_customer_examples=augment,
            )
            if augment:
                gap = result["gap_preview"]
                original = result
                result = await tool(
                    mcp,
                    "save_training_variants",
                    preview_id=gap["preview_id"],
                    selected=[v["id"] for v in gap["variants"]],
                    approved_for_training=True,
                    approved_by="reviewer",
                    prepare_training=True,
                )
                assert result["dataset"]["id"] != original["dataset"]["id"]
                assert result["evaluation"]["dev_sha256"] == original["evaluation"]["dev_sha256"]
                assert result["holdout_sha256"] == gap["holdout_sha256"]
            else:
                assert result["preparation"] == "grader_checked_review_gaps_in_studio"
                assert "gap_preview" not in result
            assert result["next_step"]["compute_target"] == result["compute_target"]
            assert result["next_step"]["expected_dev_sha256"] == result["evaluation"]["dev_sha256"]
            plan = await tool(mcp, "next_step", **result["next_step"])
            quote = (await follow(mcp, plan))["quote_training"]
            assert quote["request"]["recipe"]["method"] == "sft"
            assert quote["reserved"] is False and quote["inspect_only"]
            assert not (await tool(mcp, "list_runs", kind="training"))["items"]
            if augment:
                # Inert controller, disposable database. No actual worker or provider requests.
                request = next(
                    c["arguments"] for c in plan["calls"] if c["tool"] == "quote_training"
                )
                quote = await tool(mcp, "quote_training", **{**request, "inspect_only": False})
                await refused(mcp, "start_training", **approval(quote, approved=False))
                run = await tool(mcp, "start_training", **approval(quote))
                await refused(mcp, "start_training", **approval(quote))
                tracked = await tool(mcp, "training_status", run_id=run["id"])
                records = api.get("/v1/managed-runs").json()["items"]
                assert len(records) == 1 and records[0]["id"] == run["id"] == tracked["id"]
                assert tracked["phase"] == "queued"
                stopped = await tool(
                    mcp,
                    "stop_training",
                    run_id=run["id"],
                    approved=True,
                    confirm_workspace="home",
                )
                assert stopped["id"] == run["id"] and stopped["stop_requested"]

    with operator(settings) as api:
        asyncio.run(exercise())
    assert not cloud.calls


def test_quarantine_never_reveals_flagged_values_and_incomplete_context():
    export = ORDERS.replace("s6,Order 280,310,30", "s6,person@example.org,310,")
    with pytest.raises(Problem):
        clean(export)
    rows, excluded, fields = clean(export, quarantine_sensitive=True)
    assert "person@example" not in str(rows)
    assert fields["review_fields"] == ["Reserved"]
    assert excluded["private_or_unsupported"] == [6]
