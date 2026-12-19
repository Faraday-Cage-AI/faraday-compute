"""Verify local cleanup and recommendations on synthetic exports through MCP."""

import asyncio
import json

import pytest
from test_workspace_mcp import operator, refused, stdio, tool

from faraday_compute.mcp.intake import Paste, project
from faraday_compute.mcp.operator import Problem
from faraday_compute.source_data import sha


def prepare(data, **options):
    content = data if isinstance(data, str) else json.dumps(data)
    return project(Paste(content=content, evidence_kind="synthetic", clean=True, **options))


def test_clean_export_through_mcp(settings):
    header = "\ufeffCase ID;Question;Approved Answer;Notes\r\n"
    table = header + "".join(f"raw-{i}; Task {i} ; ok ;hidden-canary\r\n" for i in range(11))
    table += "raw-1;TASK 1;ok;x\nmissing;blank;N/A;x\nA;Conflict;ok;x\nB;conflict;no;x\n"
    options = {"clean": True, "evidence_kind": "synthetic"}

    async def exercise(api):
        async with stdio(api, settings) as client:

            async def inspect(content):
                return await tool(
                    client, "inspect_data", content=content, evidence_kind="synthetic"
                )

            stats = await inspect(table.replace("Notes", "api_token"))
            assert stats["records"] == 15 and stats["usable"] == 11 and stats["method"] == "sft"
            assert stats["omitted_columns"] == 1 and stats["model_requests"] == 0
            assert {"name": "Approved Answer", "present": 14, "distinct": 2} in stats["columns"]
            assert not any(s in str(stats) for s in ("canary", "raw-", "Task 1", "api_token"))
            unknown = await inspect(table.replace("Question", "Unrecognized"))
            assert (
                unknown["needs_review"] and "method" not in unknown and "canary" not in str(unknown)
            )
            first = await tool(client, "preview_paste", content=table, **options)
            last = await tool(
                client, "review_data", preview_id=first["preview_id"], offset=first["next_offset"]
            )
            assert first["groups"] == first["count"] == 11
            assert first["recommendation"]["method"] == last["recommendation"]["method"] == "sft"
            assert last["rows"][0]["prompt"] == "Task 10"
            assert first["excluded_records"] == {
                "incomplete": [13],
                "duplicate": [12],
                "conflicting": [14, 15],
            }
            assert not any(s in str([first, last]) for s in ("canary", "raw-", "Conflict"))
            assert first["model_requests"] == 0
            pairs = [
                dict(thread_id=i, chosen=conversation(i, "yes"), rejected=conversation(i, "no"))
                for i in range(4)
            ]
            paired_stats = await inspect(json.dumps(pairs))
            assert paired_stats["method"] == "dpo" and "Billing" not in str(paired_stats)
            dpo = await tool(client, "preview_paste", content=json.dumps(pairs), **options)
            assert dpo["recommendation"]["method"] == "dpo" and dpo["pairs"]
            assert dpo["model_requests"] == 0
            for unsafe in ["user@example.org", "Bearer test-canary", "password=canary"]:
                await refused(
                    client, "preview_paste", content=table.replace("Task 1 ", unsafe), **options
                )
            # Invalid rows and ambiguous aliases must fail without returning any input.
            await refused(client, "preview_paste", content=table + "incomplete;canary", **options)
            await refused(
                client, "preview_paste", content=table.replace("Notes", "Case_ID"), **options
            )
            assert not (await tool(client, "workspace"))["items"]

    with operator(settings) as api:
        asyncio.run(exercise(api))


def conversation(i, answer):
    return [
        {"role": "system", "content": "Classify"},
        {"role": "user", "content": f"Request {i}"},
        {"role": "assistant", "content": "Which queue?"},
        {"role": "user", "content": "Billing"},
        {"role": "assistant", "content": answer},
    ]


def test_conversations_and_preference_pairs_preserve_context():
    messages = [dict(thread_id=i, messages=conversation(i, "accept")) for i in range(4)]
    answers, _, _ = prepare(messages)
    assert answers[0].answer == "accept"
    assert "accept" not in answers[0].prompt and "Which queue?" in answers[0].prompt
    pairs = [
        dict(thread_id=i, chosen=row["messages"], rejected=conversation(i, "deny"))
        for i, row in enumerate(messages)
    ]
    rows, _, _ = prepare("\n".join(map(json.dumps, pairs)), format="ndjson")
    assert [r.prompt for r in rows] == [r.prompt for r in answers]
    assert all(r.rejected == "deny" for r in rows)
    pairs[0]["rejected"][1]["content"] = "Different question"
    with pytest.raises(Problem):
        prepare(pairs)
    for bad in [
        {"role": "assistant", "content": "accept", "tool_calls": []},
        {"role": "assistant", "content": [{"type": "image_url", "image_url": "private"}]},
        {"role": "user", "content": "Unanswered"},
    ]:
        messages[0]["messages"][-1] = bad
        with pytest.raises(Problem):
            prepare(messages)


def test_sparse_preferences_and_explicit_selection():
    data = [
        dict(id=i, prompt=f"Task {i}", chosen="ok", rejected="no" if i < 3 else "")
        for i in range(8)
    ]
    rows, _, info = prepare(data)
    assert len(rows) == info["usable_answers"] == 8 and info["usable_pairs"] == 3
    assert all(r.rejected is None for r in rows)
    pairs, _, _ = prepare(data, rejected_column="rejected")
    assert len(pairs) == 3 and pairs[0].rejected == "no"
    data[3]["rejected"] = "no"
    assert len(prepare(data)[0]) == 4  # Half the rows, enough distinct groups.
    assert len(prepare(data, rejected_column=None)[0]) == 8
    for row in data[:4]:
        row["id"] %= 2
    assert len(prepare(data)[0]) == 8  # Two groups cannot form three splits.


def test_preference_conflicts_before_pair_selection():
    data = [dict(id=i, prompt=f"Task {i}", chosen="ok", rejected="no") for i in range(8)]
    data.extend(
        [
            dict(id=1, prompt="TASK 1", chosen="other"),
            dict(id=2, prompt="Task 2", chosen="other", rejected="other"),
            dict(id=3, prompt="Task 3", chosen="ok", rejected="different"),
        ]
    )
    rows, excluded, _ = prepare(data)
    assert [r.row for r in rows] == [1, 5, 6, 7, 8]
    assert excluded["conflicting"] == [2, 3, 4, 9, 10, 11]


def test_mixed_answer_columns_require_explicit_review():
    pairs = [dict(id=i, prompt=f"Ask {i}", chosen="yes", rejected="no") for i in range(4)]
    labels = [dict(id=i, prompt=f"Task {i}", answer="yes") for i in range(4)]
    with pytest.raises(Problem):
        prepare(pairs + labels)
    rows, excluded, _ = prepare(pairs + labels, answer_column="answer", rejected_column=None)
    assert len(rows) == 4 and excluded["incomplete"] == [1, 2, 3, 4]


@pytest.mark.parametrize("leak", ["id", "answer", "rejected"])
def test_unused_identifiers_and_targets_stay_out_of_extra_inputs(leak):
    data = [
        dict(id=i, group=i, prompt=f"Task {i}", chosen="yes", rejected="no", answer="draft")
        for i in range(4)
    ]
    with pytest.raises(Problem):
        prepare(data, rejected_column=None, extra_columns=[leak])


def test_json_pair_equality_survives_key_reordering():
    data = [
        dict(id=i, prompt=f"Task {i}", chosen='{"x":1,"y":2}', rejected='{"x":3}') for i in range(4)
    ]
    data[3]["rejected"] = '{ "y": 2, "x": 1 }'
    rows, excluded, _ = prepare(data)
    assert len(rows) == 3 and excluded["identical"] == [4]


def test_structured_input_preserves_text_and_rejects_label_leaks():
    data = """[
      {"id":9007199254740993,"transcript":"First","amount":2.300,"decision":true,"copy":true},
      {"id":9007199254740994,"transcript":"Second","amount":8,"decision":false,"copy":false},
      {"id":9007199254740995,"transcript":"Third","amount":3,"decision":true,"copy":true}
    ]"""
    rows, _, _ = prepare(data, extra_columns=["amount"])
    assert rows[0].group == sha(b"faraday-upload-v1\0" + b"9007199254740993")
    assert json.loads(rows[0].prompt) == {"transcript": "First", "amount": "2.300"}
    assert [r.answer for r in rows] == ["true", "false", "true"]
    with pytest.raises(Problem):
        prepare(data, extra_columns=["copy"])
    with pytest.raises(Problem):
        prepare(data.replace('"amount":2.300', '"amount":9,"amount":2.300'))


@pytest.mark.parametrize("source", ["Caption", "OCR Text", "Document Text"])
def test_independent_examples_require_explicit_grouping_choice(source):
    data = f"{source}\tLabel\na\t001\nb\t002\nc\t003\n"
    with pytest.raises(Problem):
        prepare(data)
    rows, _, _ = prepare(data, independent_questions=True)
    assert [r.answer for r in rows] == ["001", "002", "003"]
    assert len({r.group for r in rows}) == 3


def test_quoted_headers_do_not_change_the_separator():
    rows, excluded, _ = prepare(
        'id;"Question, text";answer\r\n1;"red; green";a\r\n2;blue;b\r\n3;white;c',
        prompt_column="Question, text",
    )
    assert len(rows) == 3 and rows[0].prompt == "red; green"
    assert not any(excluded.values())


def test_oversized_fields_do_not_discard_usable_answers_or_bypass_strict_mode():
    data = [dict(id=i, prompt=f"Task {i}", answer="ok", rejected="no") for i in range(6)]
    data[0]["rejected"] = "x" * 1001
    rows, reasons, info = prepare(data)
    assert len(rows) == info["usable_pairs"] == 5 and info["usable_answers"] == 6
    assert reasons["too_long"] == [1]
    with pytest.raises(Problem):
        project(
            Paste(content=json.dumps(data), evidence_kind="synthetic", rejected_column="rejected")
        )
    # With only two usable pairs, retain all six reviewed answers for supervised training.
    for row in data[1:4]:
        row["rejected"] = ""
    data.extend(
        [
            dict(id=6, prompt="x" * 4001, answer="ok"),
            dict(id=7, prompt="Task 7", answer="x" * 1001),
            dict(id="g" * 1001, prompt="Task 8", answer="ok"),
        ]
    )
    rows, reasons, info = prepare(data)
    assert len(rows) == 6 and all(r.rejected is None for r in rows)
    assert reasons["too_long"] == [7, 8, 9] and info["usable_pairs"] == 2
    with pytest.raises(Problem):
        prepare(data, rejected_column="rejected")
