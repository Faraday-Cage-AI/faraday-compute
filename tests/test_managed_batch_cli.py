"""Exercise the CLI at the HTTP boundary. No cloud resources are used."""

import json
import runpy
import sys
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest


@pytest.fixture
def job(tmp_path, monkeypatch, capsys):
    main = runpy.run_path("examples/managed_lora.py")["main"]
    run, sid = uuid4().hex, uuid4().hex
    state = SimpleNamespace(action="start", starts=[], prompts=[], seen=[], slots=[])
    serving = dict(
        session_id=sid,
        model="managed-" + sid,
        available=True,
        max_batch_size=4,
        max_concurrency=4,
        requests_remaining=5000,
        request_hold_usd="0.01",
    )

    def handle(req):
        state.seen.append(req.method)
        if req.url.path == "/v1/managed-runs/catalog":
            return httpx.Response(
                200,
                json={
                    "session_defaults": {"serving_requests": 100, "idle_seconds": 20},
                    "inference_allowance": {"remaining_requests": 5000},
                },
            )
        if req.url.path == f"/v1/managed-runs/{run}/serve":
            if req.method == "GET":
                assert req.url.params["prefer_warm"] == "true"
                n = int(req.url.params["serving_requests"])
                state.slots.append(n)
                return httpx.Response(
                    200,
                    json=dict(
                        action=state.action,
                        run_id=run,
                        serving=serving,
                        serving_requests=n,
                        serving_seconds=900,
                        idle_seconds=20,
                        max_output_tokens=96,
                        max_serving_usd="1.00",
                        inference_reserve_per_request_usd="0.01",
                        quote_sha256="a" * 64,
                    ),
                )
            body = json.loads(req.content)
            state.starts.append(body)
            serving["session_id"] = body["id"].replace("-", "")
            serving["model"] = "managed-" + serving["session_id"]
            return httpx.Response(202, json={"id": serving["session_id"], "serving_from": run})
        if req.url.path == f"/v1/trained-models/{run}":
            return httpx.Response(200, json={"access": {"allowed": True}, "serving": serving})
        assert req.url.path == "/v1/inference/batches"
        data = json.loads(req.content)
        assert data["model"] == serving["model"]
        items = data["items"]
        state.prompts.extend(row["prompt"] for row in items)
        return httpx.Response(
            200,
            json={
                "model": data["model"],
                "items": [{"id": row["id"], "model": data["model"]} for row in items],
            },
        )

    def execute(files, *options):
        paths = []
        for i, contents in enumerate(files):
            file = tmp_path / f"{i}.jsonl"
            file.write_text(contents)
            paths.append(str(file))
        monkeypatch.setattr(sys, "argv", ["managed_lora.py", "batch", run, *paths, *options])
        main()
        return json.loads(capsys.readouterr().out)

    monkeypatch.setitem(
        main.__globals__,
        "connection",
        lambda: httpx.Client(
            base_url="https://workspace.test", transport=httpx.MockTransport(handle)
        ),
    )
    state.execute = execute
    return state


LIMIT = ["--start-within-usd", "20", "--min-start-prompts", "1000"]


def test_combine_small_files_into_one_start_with_one_receipt_per_line(job):
    inputs = ['"a"\n' * 502, '\n"b"\n' * 498]
    report = job.execute(inputs, *LIMIT)
    assert job.slots == [1000]
    assert len(job.starts) == 1 and job.starts[0]["serving_requests"] == 1000
    assert job.starts[0]["idle_seconds"] == 20
    assert job.prompts == ["a"] * 502 + ["b"] * 498
    assert len({r["id"] for r in report["items"]}) == 1000
    assert report["unsent"] == 0


def test_unused_slots_and_blank_lines_never_count_as_real_work(job):
    with pytest.raises(SystemExit, match="Only 2 prompts ready"):
        job.execute(['"a"\n\n', '"b"'], *LIMIT, "--requests", "1100")
    assert job.slots == [1100] and "POST" not in job.seen


@pytest.mark.parametrize("action", ["reuse", "wait"])
def test_small_work_can_still_reuse_an_existing_session(job, action):
    job.action = action
    report = job.execute(['"a"', '"b"'], *LIMIT)
    assert job.prompts == ["a", "b"] and not job.starts
    assert report["session_action"] == action and report["new_compute_hold_usd"] == "0"


def test_combined_hold_is_checked_before_start(job):
    with pytest.raises(SystemExit, match="exceeds your cap"):
        job.execute(
            ['"a"\n' * 500, '"b"\n' * 500],
            "--start-within-usd",
            "10.99",
            "--min-start-prompts",
            "1000",
        )
    assert "POST" not in job.seen


def test_existing_single_file_default_remains_available(job):
    job.execute(['"a"\n"b"'], "--start-within-usd", "20")
    assert job.slots == [100] and job.starts[0]["serving_requests"] == 100


@pytest.mark.parametrize("bad", ['" "', "", "invalid", '{"text":"unfinished"}', '"\\ud800"'])
def test_invalid_later_file_cannot_start_a_session(job, bad):
    with pytest.raises(SystemExit, match="file 2"):
        job.execute(['"a"\n' * 1000, bad], *LIMIT)
    assert not job.seen
