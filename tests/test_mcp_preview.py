"""Exercise the shipped stdio entry points, including handoff between processes."""

import asyncio
import json
import sys
from collections import Counter

import pytest
from mcp import Client, StdioServerParameters
from test_workspace_mcp import REVIEW, operator, refused, stdio, tool

from faraday_compute.local_lora.orders import require_order
from faraday_compute.record_practice import RecordPractice, practice_examples
from faraday_compute.reviewed_uploads import Example, partition_rows
from faraday_compute.source_data import SourceStore


def offline(**env):
    return Client(
        StdioServerParameters(
            command=sys.executable,
            args=["-m", "faraday_compute.mcp.preview"],
            env={
                "FARADAY_CLOUD_ONLY": "1",
                "FARADAY_URL": "https://unused.invalid",
                "FARADAY_API_TOKEN_FILE": "/unreadable",
                "FARADAY_DATABASE_URL": "invalid",
                "FARADAY_MCP_TARGETS_FILE": "/unreadable",
                **env,
            },
        )
    )


async def collect(client, page):
    rows = list(page["rows"])
    digest = page["preview_sha256"]
    while page["next_offset"] is not None:
        page = await tool(
            client,
            "review_data",
            preview_id=page["preview_id"],
            offset=page["next_offset"],
            limit=20,
        )
        assert page["preview_sha256"] == digest
        rows.extend(page["rows"])
    return rows


def test_no_studio_no_database_and_no_writes():
    async def exercise():
        async with offline() as c:
            tools = (await c.list_tools()).tools
            assert {t.name for t in tools} == {
                "inspect_data",
                "preview_paste",
                "preview_record_practice",
                "preview_synthetic",
                "review_data",
            }
            for t in tools:
                assert t.annotations.read_only_hint and not t.annotations.open_world_hint
            for name in ("save_data", "preview_media", "start_training", "workspace", "list_runs"):
                await refused(c, name, content="canary")
            await refused(c, "preview_synthetic", task="order_release", compute_target="aws")
            await refused(c, "preview_record_practice", task="repair", seed=0, pairs=True)
            paste = dict(
                content="Case ID,Question,Approved Answer,Notes\n"
                + "".join(f"row-{i},Task {i},ok,hidden-canary\n" for i in range(24))
                + "row-1,TASK 1,ok,x\na,conflict,yes,x\nb,Conflict,no,x\nc,missing,,x\n",
                evidence_kind="synthetic",
            )
            inspection = await tool(c, "inspect_data", **paste)
            assert inspection["usable"] == 24
            assert inspection["excluded"] == {"incomplete": 1, "duplicate": 1, "conflicting": 2}
            preview = await tool(c, "preview_paste", clean=True, **paste)
            assert "canary" not in json.dumps([inspection, preview])
            assert preview["count"] == 24 and preview["scope"] == "local_preview"
            assert "studio_preview" not in preview and "workspace_id" not in preview
            assert "labels" not in preview["split_preview"]
            assert sum(preview["split_preview"]["counts"].values()) == 24
            assert len(await collect(c, preview)) == 24
        async with offline() as other:
            await refused(other, "review_data", preview_id=preview["preview_id"])

    asyncio.run(exercise())


def test_local_media_is_explicit(tmp_path):
    root = tmp_path.resolve()
    (root / "media.csv").write_text(
        "file,group,answer\n" + "".join(f"row{i}.txt,batch{i},yes\n" for i in range(6))
    )
    for i in range(6):
        (root / f"row{i}.txt").write_text(f"Approved synthetic text {i}")

    async def exercise():
        async with offline(
            FARADAY_MCP_MEDIA_DIR=str(root), FARADAY_MCP_MEDIA_KIND="synthetic"
        ) as c:
            assert "preview_media" in {t.name for t in (await c.list_tools()).tools}
            await refused(c, "preview_media", approve_local_extraction=False)
            await refused(
                c, "preview_media", approve_local_extraction=True, profile_sha256="a" * 64
            )
            result = await tool(c, "preview_media", approve_local_extraction=True)
            assert result["count"] == 6 and result["model_requests"] == 0

    asyncio.run(exercise())


@pytest.mark.parametrize("pairs", [True, False])
def test_rebuild_missing_order_cases_and_pin_all_pages(settings, pairs):
    async def exercise(api):
        async with offline() as local:
            simple = await tool(
                local,
                "preview_synthetic",
                task="order_release",
                count=96,
                pairs=pairs,
                seed=2612208,
            )
            split = simple["split_preview"]
            assert all(c["blocked_short"] == 0 for c in split["order_cases"].values())
            assert "test_missing_order_case" in split["warnings"]
            suggestion = split["suggestion"]
            p = await tool(local, suggestion["tool"], **suggestion["arguments"])
            assert p["recommendation"]["method"] == ("dpo" if pairs else "sft")
            assert p["split_preview"]["warnings"] == []
            assert p["split_preview"]["counts"] == {"train": 288, "dev": 96, "test": 96}
            rows = await collect(local, p)
            assert len(rows) == len({r["prompt"] for r in rows}) == 480
            spec = partition_rows("actual-save", [Example(**row) for row in rows])
            groups = Counter()
            for row in rows:
                order = require_order(row["prompt"])
                approved = order.qa in {"A", "B"}
                enough = order.stock >= order.reserved + order.order
                ship = approved and enough
                assert row["answer"] == ("ship" if ship else "hold")
                assert row.get("rejected") == (("hold" if ship else "ship") if pairs else None)
                groups[row["group"], approved, enough] += 1
            assert set(groups.values()) == {1}
            assert len({r["group"] for r in rows}) == 120
            assert (
                Counter(SourceStore._split(r["group"], spec) for r in rows)
                == p["split_preview"]["counts"]
            )
            for part, n in (("train", 72), ("dev", 24), ("test", 24)):
                assert set(p["split_preview"]["order_cases"][part].values()) == {n}

        # The connected process must regenerate the rows, never import a local preview ID.
        async with stdio(api, settings) as connected:
            await refused(connected, "review_data", preview_id=p["preview_id"])
            replay = p["studio_preview"]
            current = await tool(connected, replay["tool"], **replay["arguments"])
            assert p["preview_sha256"] == current["preview_sha256"]
            assert (await collect(connected, current)) == rows
            save = dict(**REVIEW, preview_id=current["preview_id"])
            await refused(
                connected, "save_data", **save, expected_preview_sha256=simple["preview_sha256"]
            )
            saved = await tool(
                connected, "save_data", **save, expected_preview_sha256=p["preview_sha256"]
            )
            assert saved["dataset"]["counts"] == p["split_preview"]["counts"]
            assert saved["dataset"]["group_counts"] == p["split_preview"]["group_counts"]
            assert saved["dataset"]["evidence_kind"] == "synthetic"
            await refused(connected, "save_data", **save)

    with operator(settings) as api:
        asyncio.run(exercise(api))


def test_order_preferences_stay_grouped_and_pageable():
    params = dict(task="order_release", seed=121, pairs=True, varied_wording=True)
    full = practice_examples(RecordPractice(**params, count=96))
    plain = practice_examples(RecordPractice(**{**params, "pairs": False}, count=96))
    assert full["rows"] == (
        practice_examples(RecordPractice(**params, count=48))["rows"]
        + practice_examples(RecordPractice(**params, count=48, offset=48))["rows"]
    )
    for row, base in zip(full["rows"], plain["rows"], strict=True):
        assert row == {**base, "rejected": "ship" if base["answer"] == "hold" else "hold"}
