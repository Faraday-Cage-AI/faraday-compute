"""Targeted training cases are private, recipe-bound, and never a new split."""

import asyncio
import json
from dataclasses import replace

from test_cpu_trial import save
from test_local_label_names import PAIRS
from test_local_lora import WEIGHTS, authorized
from test_managed_runs import create_budget, profile
from test_reviewed_lora import BASE, finish, rows, start, wait
from test_reviewed_lora import enabled as enabled
from test_workspace_mcp import approval, operator, refused, stdio, tool

from faraday_compute.source_data import encode, sha

EXTRA = [
    {"prompt": "The spare arrived. Does the work come with a guarantee?", "label": "desk-c"},
    {"prompt": "The replacement is late. Who pays for my return?", "label": "desk-a"},
]


def preview(api, url, examples=EXTRA, names=PAIRS):
    r = api.post(url + "/preview", json={"label_names": names, "examples": examples})
    assert r.status_code == 200, r.text
    assert all(e["prompt"] not in r.text for e in examples)
    return r.json()


def test_bound_training_only_examples_preserve_splits_and_stay_out_of_history(enabled):
    settings, workers = enabled
    with authorized(settings) as api:
        url = BASE + save(api, rows(), evidence_kind="customer")["dataset_id"]
        raw = api.get(url).json()
        named = preview(api, url)
        assert raw == api.get(url).json()
        assert named["recipe"]["added_examples"]["examples_sha256"] == sha(
            encode([[EXTRA[0]["prompt"], "Returns"], [EXTRA[1]["prompt"], "Support"]])
        )
        for key in (
            "audit_sha256",
            "inputs_sha256",
            "cases",
            "test_reserved",
            "dataset_id",
            "label_count",
        ):
            assert raw["recipe"][key] == named["recipe"][key]
        assert named["recipe"]["train"] == raw["recipe"]["train"] + 2
        assert [
            c["train"] - b["train"] for b, c in zip(raw["coverage"], named["coverage"], strict=True)
        ] == [1, 0, 1]
        for examples in [None, EXTRA[::-1], [EXTRA[0], {**EXTRA[1], "label": "desk-b"}]]:
            assert (
                api.post(url, json=start(named, label_names=PAIRS, examples=examples)).status_code
                == 409
            )
        assert not workers
        body = start(named, label_names=PAIRS, examples=EXTRA)
        resp = api.post(url, json=body)
        assert resp.status_code == 202 and resp.json()["recipe"] == named["recipe"]
        batch = workers[0].batch
        assert batch.added == 2 and batch.recipe() == named["recipe"]
        assert batch.training[-2:] == [
            (EXTRA[0]["prompt"], "Returns"),
            (EXTRA[1]["prompt"], "Support"),
        ]
        assert not set(batch.prompts) & {r["prompt"] for r in EXTRA}
        assert "desk-" not in batch.model_dump_json()
        finish(workers[0])
        done = wait(api, url, "completed")
        assert done["recipe"] == named["recipe"] and done["coverage"] == named["coverage"]
        folder = workers[0].folder.parent
        for path in folder.rglob("*"):
            if path.is_file():
                assert all(row["prompt"].encode() not in path.read_bytes() for row in EXTRA)
    with authorized(settings) as api:
        assert api.get(url).json() == done
        route = url + "/" + body["run_id"]
        assert api.get(route + "/adapter").content == WEIGHTS
        query = {"adapter_sha256": sha(WEIGHTS), "approved": True}
        prompt = EXTRA[0]["prompt"].upper().replace(" ", "  ")
        for endpoint, args in [
            ("predict", {"prompt": prompt}),
            ("evaluate", {"cases": [{"prompt": prompt, "expected": "desk-b"}]}),
        ]:
            r = api.post(route + "/" + endpoint, json={**query, **args})
            assert r.status_code == 409 and "outside the saved dataset" in r.text
        summary = api.get(url + "?summary_only=true").text
        for key in (
            "desk-",
            "identities",
            "training example",
            "result_extra",
            "running_extra",
            "Returns",
        ):
            assert key not in summary
        path = folder / "history.json"
        history = json.loads(path.read_text())
        history["result_extra"]["identities"][0] = "7" * 64
        path.write_bytes(encode(history))
        assert api.get(url).status_code == 503
        assert api.get(route + "/adapter").status_code == 503


def test_rejects_existing_splits_duplicate_unsafe_and_unknown_training_rows(enabled):
    settings, workers = enabled
    with authorized(settings) as api:
        ds = save(api, rows())["dataset_id"]
        url = BASE + ds
        folder = settings.data_dir / settings.tenant / "sources" / "datasets" / ds
        prompts = []
        for name, field in [("train.sft", "prompt"), ("dev.eval", "input"), ("test.eval", "input")]:
            prompts.append(
                json.loads((folder / (name + ".jsonl")).read_text().splitlines()[0])[field].upper()
            )
        base = api.get(url).json()
        for item in [
            *prompts,
            EXTRA[0]["prompt"].swapcase(),
            "user@else.example",
            "<|end|>",
            "ê" * 200,
        ]:
            extra = [EXTRA[0], {"prompt": item, "label": "desk-a"}]
            for path, data in [(url + "/preview", {"label_names": None}), (url, start(base))]:
                r = api.post(path, json={**data, "examples": extra})
                assert r.status_code == 409 and item not in r.text
        assert (
            api.post(
                url + "/preview",
                json={"label_names": None, "examples": [dict(EXTRA[0], label="Returns")]},
            ).status_code
            == 409
        )
        for examples in [[], [EXTRA[0]] * 65]:
            assert (
                api.post(
                    url + "/preview", json={"label_names": None, "examples": examples}
                ).status_code
                == 422
            )
        assert not workers


def test_stopped_trial_preserves_previous_additions_and_plain_retrain_drops_them(enabled):
    settings, workers = enabled
    with authorized(settings) as api:
        url = BASE + save(api, rows())["dataset_id"]
        first = start(preview(api, url, names=None), examples=EXTRA)
        assert api.post(url, json=first).status_code == 202
        finish(workers[0])
        done = wait(api, url, "completed")
        assert api.post(url, json=start(done)).status_code == 409
        retry = start(preview(api, url, EXTRA[:1]), examples=EXTRA[:1], label_names=PAIRS)
        assert api.post(url, json=retry).status_code == 202
        stopped = api.post(url + "/" + retry["run_id"] + "/stop").json()
        assert stopped["recipe"] == done["recipe"] and stopped["result_id"] == first["run_id"]
        original = api.post(url + "/preview", json={"label_names": None}).json()
        assert "added_examples" not in original["recipe"]
        assert api.post(url, json=start(original)).status_code == 202
        finish(workers[-1], 1)
        current = wait(api, url, "completed")
        assert current["result"]["previous"]["recipe_sha256"] == done["recipe_sha256"]
        assert current["result"]["previous"]["tuned"] == done["result"]["tuned"]
        assert "added_examples" not in current["recipe"]


def test_managed_workspace_rejects_additional_inputs(enabled):
    settings, workers = enabled
    create_budget(settings).close()
    path = settings.data_dir / "local.json"
    path.write_text(profile(settings).model_dump_json())
    with authorized(replace(settings, managed_profile=path)) as api:
        url = BASE + save(api, rows(), project="inventory-review")["dataset_id"]
        plain = api.get(url).json()
        assert (
            api.post(url + "/preview", json={"label_names": None, "examples": EXTRA}).status_code
            == 409
        )
        assert api.post(url, json=start(plain, examples=EXTRA)).status_code == 409
        assert not workers


def test_mcp_summary_does_not_echo_inputs_and_preview_requires_new_approval(enabled):
    settings, workers = enabled

    async def exercise():
        async with stdio(api, settings) as client:
            await refused(client, "quote_local_lora", examples=EXTRA)
            quote = await tool(
                client, "quote_local_lora", dataset_id=ds, label_names=PAIRS, examples=EXTRA
            )
            assert quote["recipe"]["added_examples"]["count"] == 2
            assert "desk-" not in str(quote) and EXTRA[0]["prompt"] not in str(quote)
            await refused(client, "start_local_lora", **approval(quote, approval_digest="0" * 64))
            assert not workers
            await tool(client, "start_local_lora", **approval(quote))
            assert workers[0].batch.training[-1] == (EXTRA[1]["prompt"], "Support")
            finish(workers[0])
            wait(api, BASE + ds, "completed")
            status = await tool(client, "local_lora_status", dataset_id=ds)
            assert status["added_examples"] == quote["recipe"]["added_examples"]
            assert EXTRA[1]["prompt"] not in str(status)
            plain = await tool(client, "quote_local_lora", dataset_id=ds)
            assert "added_examples" not in plain["recipe"]
            assert plain["recipe"]["train"] == quote["recipe"]["train"] - 2

    with operator(settings) as api:
        ds = save(api, rows(), evidence_kind="customer")["dataset_id"]
        asyncio.run(exercise())
