import asyncio
import os
from uuid import uuid4

from test_inference_offers import JOB
from test_inference_offers import plan as plan
from test_inference_study import study as study
from test_workspace_mcp import approval, operator, refused, stdio, tool

from faraday_compute.efficiency.runs import new_run, save


def test_studio_run_history_over_stdio(plan):
    folder, settings, _, package = plan
    key = str(uuid4())
    path, info = new_run(folder, key, package["study"], "aws")
    info.update(
        model="test",
        state="completed",
        billable_seconds=65,
        job_usd=0.04,
        rows=[
            dict(bits=b, mode="prefix", correct=1, count=2, p95_ms=43, prompts="canary")
            for b in [16, 8]
        ],
        receipts="canary",
    )
    save(path / "summary.json", info)

    async def exercise():
        async with stdio(api, settings) as client:
            index = await tool(client, "inference_study")
            assert index["available"] and index["items"][0]["passes"] == 2
            assert index["items"][0]["job_usd"] == 0.04
            assert "s3://" not in str(index) and "canary" not in str(index)
            assert "plan" not in index["offers"][0]
            # The selected result can scroll out of the default Studio history.
            os.utime(path / "summary.json", (1, 1))
            for _ in range(48):
                newer, entry = new_run(folder, uuid4(), package["study"], "local")
                save(newer / "summary.json", dict(entry, state="completed", model="test"))
            recent = await tool(client, "inference_study", limit=50)
            assert len(recent["items"]) == 48
            assert key not in {row["id"] for row in recent["items"]}
            result = await tool(client, "inference_study", run_id=key, limit=1)
            assert result["next_offset"] == 1 and result["items"][0]["bits"] == 16
            assert "canary" not in str(result)
            last = await tool(client, "inference_study", run_id=key, offset=1)
            assert last["next_offset"] is None and last["items"][0]["p95_ms"] == 43
            save(path / "summary.json", dict(info, study="d" * 64))
            await refused(client, "inference_study", run_id=key)
            save(path / "summary.json", dict(info, id=str(uuid4())))
            await refused(client, "inference_study", run_id=key)
            await refused(client, "inference_study", run_id=str(uuid4()))
            await refused(client, "quote_inference_study", job=JOB, instance="canary")
            quote = await tool(client, "quote_inference_study", job=JOB)
            assert quote["total_hold_usd"] == "1.000000"
            assert "s3://" not in str(quote) and "execution" not in str(quote)
            await refused(client, "start_inference_study", **approval(quote))

    with operator(settings) as api:
        asyncio.run(exercise())
    assert not (folder / "sagemaker" / JOB / "approval").exists()


def test_studio_mcp_prepared_approval_is_single_use(plan):
    _, settings, target, package = plan
    package["request"]["StoppingCondition"]["MaxRuntimeInSeconds"] = 45
    package["reserved_cents"] = 5
    save(target / "launch.json", package)

    async def exercise():
        async with stdio(api, settings) as client:
            quote = await tool(client, "quote_inference_study", job=JOB)
            start = "start_inference_study"
            assert quote["total_hold_usd"] == "0.050000"
            await refused(client, start, **approval(quote, approved=False))
            await refused(client, start, **approval(quote, max_hold_usd="0.04"))
            await refused(client, start, **approval(quote, approval_digest="0" * 64))
            package["expires"] += 5
            save(target / "launch.json", package)
            await refused(client, start, **approval(quote))
            assert not (target / "approval").exists()
            fresh = await tool(client, "quote_inference_study", job=JOB)
            assert fresh["approval_digest"] != quote["approval_digest"]
            result = await tool(client, start, **approval(fresh))
            assert result["state"] == "queued" and result["job"] == JOB
            assert (target / "approval").read_text() == fresh["plan"]
            assert (await tool(client, "inference_study"))["offers"][0]["state"] == "queued"
            await refused(client, start, **approval(fresh))
            await refused(client, "quote_inference_study", job=JOB)

    with operator(settings) as api:
        asyncio.run(exercise())
