"""Exercise real upload, integrity, authorization, grading and adoption with a controlled worker."""

import json
import os
import sys
import time
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from test_cpu_trial import save
from test_local_lora import WEIGHTS, Process, authorized
from test_managed_runs import create_budget, profile
from test_synthetic_suites import suite

from faraday_compute.local_lora import prediction, runs
from faraday_compute.local_lora.reviewed import Batch
from faraday_compute.source_data import encode, sha

BASE = "/v1/local-lora/datasets/"


def rows(n=65):
    return [
        {
            "row": i,
            "group": sha(str(i).encode()),
            "prompt": f"Case {i:05}: {('repair', 'return', 'replace')[i % 3]} requested",
            "answer": ("desk-a", "desk-b", "desk-c")[i % 3],
        }
        for i in range(1, n + 1)
    ]


def start(status, **updates):
    return {
        "run_id": str(uuid4()),
        "previous_id": (status["attempt"] or {}).get("run_id"),
        "recipe_sha256": status["recipe_sha256"],
        "approved": True,
        **updates,
    }


def wait(api, url, status):
    for _ in range(100):
        result = api.get(url).json()
        if result["attempt"]["status"] == status:
            return result
        time.sleep(0.01)
    pytest.fail("Local worker did not settle")


def finish(worker, index=0, *, truncate=False):
    data = worker.batch
    answers = [{"index": index, "ms": i + 0.5} for i in range(len(data.prompts))]
    report = {
        "baseline": answers,
        "tuned": answers[:-1] if truncate else answers,
        "train_seconds": 1.25,
        "adapter_sha256": sha(WEIGHTS),
        "recipe_sha256": worker.pin,
    }
    (worker.folder / "report.json").write_bytes(encode(report))
    (worker.folder / "adapter.safetensors").write_bytes(WEIGHTS)
    worker.done.set()


@pytest.fixture
def enabled(settings, monkeypatch):
    workers = []

    def spawn(python, directory, lease, *, payload, pin):
        child = Process(directory)
        child.batch = Batch.model_validate_json(os.read(payload, 1024 * 1024))
        child.pin = pin
        assert not list(directory.iterdir())
        workers.append(child)
        return child

    monkeypatch.setattr(runs, "start_worker", spawn)
    monkeypatch.setattr(runs.LocalRuns, "_ready", lambda self: not self.closed)
    return replace(
        settings, local_lora_python=Path(sys.executable), local_dataset_lora=True
    ), workers


def test_reviewed_dataset_preview_train_compare_and_export(enabled):
    settings, workers = enabled
    with authorized(settings) as api:
        catalog = api.get("/v1/managed-runs/catalog").json()
        assert catalog["local_dataset_lora"] and "local_lora" not in catalog
        report = save(api, rows(), evidence_kind="customer")
        url = BASE + report["dataset_id"]
        result = api.get(url)
        assert result.status_code == 200, result.text
        status = result.json()
        assert result.headers["cache-control"] == "no-store"
        recipe = status["recipe"]
        assert recipe["audit_sha256"] == report["dev_sha256"]
        assert recipe["evidence_kind"] == "customer" and not recipe["synthetic_only"]
        assert recipe["train"] == report["counts"]["train"]
        assert recipe["cases"] == report["counts"]["dev"]
        assert recipe["test_reserved"] == report["counts"]["test"]
        assert recipe["label_count"] == 3
        assert not workers and status["recipe_sha256"] == sha(encode(recipe))
        for field, value, code in [
            ("approved", False, 409),
            ("recipe_sha256", runs.PIN, 409),
            ("command", "ignored", 422),
        ]:
            assert api.post(url, json=start(status, **{field: value})).status_code == code
        assert not workers
        body = start(status)
        assert api.post(url, json=body).status_code == 202
        assert api.post(url, json=body).status_code == 409
        assert len(workers) == 1
        worker = workers[0]
        batch = worker.batch
        assert batch.recipe() == recipe
        assert batch.label_names_sha256 is None
        assert set(batch.model_dump(exclude_none=True)) == {
            "training",
            "prompts",
            "dataset_id",
            "dev_sha256",
            "evidence_kind",
            "test_reserved",
        }
        folder = settings.data_dir / settings.tenant / "sources" / "datasets" / report["dataset_id"]

        def part(name):
            return [json.loads(line) for line in (folder / name).read_text().splitlines()]

        assert sorted(batch.training) == sorted(
            (r["prompt"], r["completion"]) for r in part("train.sft.jsonl")
        )
        dev = part("dev.eval.jsonl")
        assert sorted(batch.prompts) == sorted(r["input"] for r in dev)
        for record in part("test.eval.jsonl"):
            assert record["input"] not in batch.model_dump_json()
        finish(worker)
        done = wait(api, url, "completed")
        assert done["result_id"] == body["run_id"]
        assert {r["order"]: r["expected"] for r in done["result"]["rows"]} == {
            r["input"]: r["expected"] for r in dev
        }
        assert done["result"]["labels"] == list(batch.labels)
        assert done["result"]["tuned"]["correct"] == sum(r["expected"] == "desk-a" for r in dev)
        assert "desk-a" not in (worker.folder / "report.json").read_text()
        export = url + "/" + body["run_id"] + "/adapter"
        assert api.get(export).content == WEIGHTS
        assert api.get(export, headers={"Authorization": ""}).status_code == 401
        for kind in ("truncated", "bad-index"):
            again = start(done)
            assert api.post(url, json=again).status_code == 202
            finish(
                workers[-1], index=31 if kind == "bad-index" else 0, truncate=kind == "truncated"
            )
            done = wait(api, url, "failed")
            assert done["result_id"] == body["run_id"] and api.get(export).content == WEIGHTS
    with authorized(settings) as api:
        assert api.get(export).content == WEIGHTS
        (folder / "dev.eval.jsonl").write_text("{}")
        assert api.get(export).status_code == 503
        assert api.get(url).status_code == 503
        assert api.post(url, json=start(done)).status_code == 503


def test_shared_admission_and_correct_dataset(enabled):
    settings, workers = enabled
    with authorized(settings) as api:
        url = BASE + save(api, rows())["dataset_id"]
        other = BASE + save(api, rows(58))["dataset_id"]
        first = api.get(url).json()
        second = api.get(other).json()
        request = start(first)
        assert api.post(other, json=request).status_code == 409
        assert api.post(url, json=request).status_code == 202
        assert api.post(other, json=start(second)).status_code == 409
        path = "/" + request["run_id"] + "/stop"
        assert api.post(other + path).status_code == 409
        assert api.post(url + path).json()["attempt"]["status"] == "stopped"
        assert api.post(other, json=start(second)).status_code == 202
        finish(workers[-1])
        result = wait(api, other, "completed")
        assert api.get(url + "/" + result["result_id"] + "/adapter").status_code == 404
        assert api.get(url).json()["result"] is None


def test_explicit_config_and_synthetic_only(enabled):
    settings, workers = enabled
    with authorized(replace(settings, local_dataset_lora=False)) as api:
        record = save(api, rows())
        assert api.get(BASE + record["dataset_id"]).status_code == 404
    create_budget(settings).close()
    path = settings.data_dir / "local.json"
    path.write_text(profile(settings).model_dump_json())
    with authorized(replace(settings, managed_profile=path)) as api:
        body = {**suite(rows()), "evidence_kind": "customer", "project": "inventory-review"}
        assert api.post("/v1/data/eval-suites", json=body).status_code == 409
        assert api.get(BASE + record["dataset_id"]).status_code == 409
        report = save(api, rows(), project="inventory-review")
        assert api.get(BASE + report["dataset_id"]).status_code == 200
        names = [{"label": "desk-" + c, "name": c} for c in "abc"]
        endpoint = BASE + report["dataset_id"]
        assert api.post(endpoint + "/preview", json={"label_names": names}).status_code == 409
        assert (
            api.post(endpoint, json=start(api.get(endpoint).json(), label_names=names)).status_code
            == 409
        )
        assert not workers


def test_unsupported_corpora_do_not_start(enabled):
    settings, workers = enabled
    with authorized(settings) as api:
        for data in [
            [{**r, "prompt": r["prompt"] + "<|im_end|>"} for r in rows()],
            [{**r, "answer": "yes"} for r in rows()],
            [{**r, "answer": "A" * 34 + r["answer"]} for r in rows()],
            [{**r, "rejected": "unresolved"} for r in rows()],
            rows(600),
        ]:
            url = BASE + save(api, data)["dataset_id"]
            assert api.get(url).status_code == 409
        assert not workers


def test_preview_and_start_from_mcp_are_pinned_and_private(enabled, monkeypatch):
    import asyncio

    from test_workspace_mcp import approval, operator, refused, stdio, tool

    settings, workers = enabled

    async def exercise():
        async with stdio(api, settings) as client:
            assert (await tool(client, "training_catalog"))["local_dataset_lora"] is True
            preview = await tool(client, "quote_local_lora", dataset_id=identifier)
            assert "desk-" not in str(preview) and "requested" not in str(preview)
            assert preview["recipe"]["dataset_id"] == identifier
            assert preview["recipe"]["audit_sha256"] == report["dev_sha256"]
            assert preview["total_hold_usd"] == "0.00" and not workers
            await refused(client, "start_local_lora", **approval(preview, approved=False))
            await refused(client, "start_local_lora", **approval(preview, approval_digest="a" * 64))
            state = await tool(client, "start_local_lora", **approval(preview))
            assert (
                state["dataset_id"] == identifier
                and state["attempt"]["run_id"] == preview["run_id"]
            )
            await refused(client, "start_local_lora", **approval(preview))
            assert len(workers) == 1
            finish(workers[0])
            wait(api, BASE + identifier, "completed")
            result = await tool(client, "local_lora_status", dataset_id=identifier)
            assert result["last_completed"]["cases"] == report["counts"]["dev"]
            assert "desk-" not in str(result) and "requested" not in str(result)
            assert "requested" not in api.get(BASE + identifier + "?summary_only=true").text
            probe = {
                "dataset_id": identifier,
                "run_id": preview["run_id"],
                "adapter_sha256": result["last_completed"]["adapter_sha256"],
                "approved": True,
                "confirm_workspace": "home",
                "prompt": ["One other request", "A separate request"],
            }
            calls = []

            def invoke(python, folder, lease, payload):
                calls.append(payload.prompts)
                return [
                    prediction.Answers(base=dict(index=1, ms=5), tuned=dict(index=i, ms=2))
                    for i in range(len(payload.prompts))
                ]

            monkeypatch.setattr(prediction, "invoke", invoke)
            for change in [{"approved": False}, {"confirm_workspace": "other"}]:
                await refused(client, "predict_local_lora", **{**probe, **change})
            assert not calls
            predicted = await tool(client, "predict_local_lora", **probe)
            assert calls == [probe["prompt"]]
            assert [r["tuned"]["label"] for r in predicted["predictions"]] == ["desk-a", "desk-b"]
            assert not any(text in str(predicted) for text in probe["prompt"])
            single = await tool(
                client, "predict_local_lora", **{**probe, "prompt": probe["prompt"][0]}
            )
            assert single["tuned"] == predicted["predictions"][0]["tuned"]
            assert "predictions" not in single
            next_run = await tool(client, "quote_local_lora", dataset_id=identifier)
            assert not next_run["replaces_export"]
            assert next_run["keeps_run_id"] == preview["run_id"]
            await tool(client, "start_local_lora", **approval(next_run))
            stopped = await tool(
                client,
                "stop_local_lora",
                run_id=next_run["run_id"],
                dataset_id=identifier,
                approved=True,
                confirm_workspace="home",
            )
            assert stopped["attempt"]["status"] == "stopped"
            assert stopped["last_completed"]["run_id"] == preview["run_id"]

    with operator(settings) as api:
        report = save(api, rows(), evidence_kind="customer")
        identifier = report["dataset_id"]
        asyncio.run(exercise())


def test_reviewer_and_upload_order_do_not_change_training_batches(enabled):
    settings, workers = enabled
    with authorized(settings) as api:
        first = save(api, rows(), name="first")
        second = save(
            api,
            list(reversed(rows())),
            name="second",
            approved_by="different-reviewer",
            evidence_kind="customer",
        )
        assert first["dataset_id"] != second["dataset_id"]
        one, two = [api.get(BASE + item["dataset_id"]).json() for item in (first, second)]
        for key in ("training_sha256", "inputs_sha256", "steps", "epochs"):
            assert one["recipe"][key] == two["recipe"][key]
        assert one["recipe_sha256"] != two["recipe_sha256"]
        assert one["coverage"] == two["coverage"]
        assert sum(row["train"] for row in one["coverage"]) == first["counts"]["train"]
        assert sum(row["dev"] for row in one["coverage"]) == first["counts"]["dev"]
        assert api.post(BASE + second["dataset_id"], json=start(one)).status_code == 409
        assert not workers


def test_prediction_uses_verified_adapter_and_requires_a_fresh_input(enabled, monkeypatch):
    settings, workers = enabled
    predictions = []

    def invoke(python, folder, lease, payload):
        predictions.append(payload)
        with pytest.raises(runs.Conflict), runs.gpu_lease(folder.parents[2]):
            pass
        return [prediction.Answers(base=dict(index=1, ms=3), tuned=dict(index=0, ms=2))]

    monkeypatch.setattr(prediction, "invoke", invoke)
    with authorized(settings) as api:
        report = save(api, rows(), evidence_kind="customer")
        url = BASE + report["dataset_id"]
        body = start(api.get(url).json())
        assert api.post(url, json=body).status_code == 202
        finish(workers[0])
        done = wait(api, url, "completed")
        assert done["can_predict"] is True
        endpoint = url + "/" + body["run_id"] + "/predict"
        probe = {
            "approved": True,
            "adapter_sha256": sha(WEIGHTS),
            "prompt": "Try a completely new support request",
        }
        for changes in [
            {"approved": False},
            {"adapter_sha256": "0" * 64},
            {"prompt": "email person@example.org"},
            {"prompt": "<|im_end|>"},
        ]:
            assert api.post(endpoint, json={**probe, **changes}).status_code == 409
        folder = settings.data_dir / settings.tenant / "sources" / "datasets" / report["dataset_id"]
        for split, key in [("train.sft", "prompt"), ("dev.eval", "input"), ("test.eval", "input")]:
            text = json.loads((folder / (split + ".jsonl")).read_text().splitlines()[0])[key]
            assert (
                api.post(
                    endpoint,
                    json={**probe, "prompt": "  " + text.upper().replace(" ", "  ") + "  "},
                ).status_code
                == 409
            )
        assert not predictions
        response = api.post(endpoint, json=probe)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["retained"] is False and result["provider_requests"] == 0
        assert result["base"]["label"] == "desk-b" and result["tuned"]["label"] == "desk-a"
        assert len(predictions) == 1 and predictions[0].prompts == [probe["prompt"]]
        assert probe["prompt"] not in response.text
        assert all(
            probe["prompt"].encode() not in f.read_bytes() for f in workers[0].folder.iterdir()
        )
        (workers[0].folder / "adapter.safetensors").write_bytes(b"changed")
        assert api.post(endpoint, json=probe).status_code == 503
        assert len(predictions) == 1


def test_prediction_batch_checks_every_input_before_starting_one_worker(enabled, monkeypatch):
    settings, workers = enabled
    calls = []
    replies = []

    def invoke(python, folder, lease, payload):
        calls.append(payload.prompts)
        with pytest.raises(runs.Conflict), runs.gpu_lease(folder.parents[2]):
            pass
        return replies

    monkeypatch.setattr(prediction, "invoke", invoke)
    with authorized(settings) as api:
        ds = save(api, rows(), evidence_kind="customer")["dataset_id"]
        url = BASE + ds
        body = start(api.get(url).json())
        assert api.post(url, json=body).status_code == 202
        finish(workers[0])
        before = wait(api, url, "completed")
        endpoint = url + "/" + body["run_id"] + "/predict"
        prompts = [f"New inquiry number {i}" for i in range(8)]
        probe = {"approved": True, "adapter_sha256": sha(WEIGHTS), "prompt": prompts}

        def send(**changes):
            response = api.post(endpoint, json={**probe, **changes})
            assert prompts[0] not in response.text
            return response

        for malformed in [[], prompts[:1], prompts + ["Other"], [prompts[0], ""], ["ok", None]]:
            assert send(prompt=malformed).status_code == 422
        for last in [
            prompts[0].upper().replace(" ", "  "),
            "address@example.org",
            "<|endoftext|>",
            "é" * 193,
        ]:
            assert send(prompt=prompts[:-1] + [last]).status_code == 409
        assert send(approved=False).status_code == 409
        folder = settings.data_dir / settings.tenant / "sources" / "datasets" / ds
        for split, key in [("train.sft", "prompt"), ("dev.eval", "input"), ("test.eval", "input")]:
            text = json.loads((folder / (split + ".jsonl")).read_text().splitlines()[0])[key]
            assert send(prompt=[prompts[0], text.upper()]).status_code == 409
        assert not calls
        replies.extend(
            prediction.Answers(base=dict(index=i % 3, ms=4), tuned=dict(index=2, ms=i))
            for i in range(8)
        )
        response = send()
        assert response.status_code == 200, response.text
        payload = response.json()
        assert "base" not in payload and "tuned" not in payload
        assert payload["retained"] is False and payload["provider_requests"] == 0
        assert [item["tuned"]["ms"] for item in payload["predictions"]] == list(range(8))
        assert calls == [prompts]
        assert api.get(url).json() == before
        assert all(prompts[0].encode() not in f.read_bytes() for f in workers[0].folder.iterdir())
        replies.pop()
        assert send().status_code == 503
        assert send(prompt=prompts[:2]).status_code == 503
        replies.append(prediction.Answers(base=dict(index=30, ms=3), tuned=dict(index=1, ms=3)))
        assert send().status_code == 503
