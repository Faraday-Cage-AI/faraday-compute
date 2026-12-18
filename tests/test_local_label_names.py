"""Train with an optional vocabulary, grade and return the original codes."""

import asyncio
import json

from test_cpu_trial import save
from test_local_lora import WEIGHTS, authorized
from test_reviewed_lora import BASE, finish, rows, start, wait
from test_reviewed_lora import enabled as enabled
from test_workspace_mcp import approval, operator, refused, stdio, tool

from faraday_compute.local_lora import prediction
from faraday_compute.source_data import encode, sha

PAIRS = [
    {"label": "desk-a", "name": "Support"},
    {"label": "desk-b", "name": "Accounting"},
    {"label": "desk-c", "name": "Returns"},
]


def test_names_change_only_training_outputs_and_bind_approval(enabled):
    settings, workers = enabled
    with authorized(settings) as api:
        url = BASE + save(api, rows(), evidence_kind="customer")["dataset_id"]
        raw = api.get(url).json()
        named = api.post(url + "/preview", json={"label_names": PAIRS[::-1]}).json()
        assert api.get(url).json() == raw
        assert "label_names_sha256" not in raw["recipe"]
        assert named["recipe"]["label_names_sha256"] == sha(encode(PAIRS))
        assert named["label_names"] == PAIRS
        assert named["coverage"] == raw["coverage"] and named["sample"] == raw["sample"]
        for field in ("steps", "train", "cases", "test_reserved", "inputs_sha256", "audit_sha256"):
            assert named["recipe"][field] == raw["recipe"][field]
        assert named["recipe"]["training_sha256"] != raw["recipe"]["training_sha256"]
        changed = [{**PAIRS[0], "name": "Repairs"}, *PAIRS[1:]]
        for preview, names in ((raw, PAIRS), (named, None), (named, changed)):
            assert api.post(url, json=start(preview, label_names=names)).status_code == 409
        assert not workers
        body = start(named, label_names=PAIRS)
        assert api.post(url, json=body).status_code == 202
        worker = workers[0]
        assert worker.batch.labels == ("Accounting", "Returns", "Support")
        assert "desk-" not in worker.batch.model_dump_json()
        finish(worker)
        done = wait(api, url, "completed")
        assert done["result"]["labels"] == ["desk-a", "desk-b", "desk-c"]
        assert all(row["tuned"] == "desk-b" for row in done["result"]["rows"])
        assert done["result"]["tuned"]["correct"] == raw["coverage"][1]["dev"]
        assert done["label_names"] == PAIRS
        assert api.get(url + "/" + body["run_id"] + "/adapter").content == WEIGHTS
        summary = api.get(url + "?summary_only=true").text
        assert (
            "desk-" not in summary and "Support" not in summary and "running_names" not in summary
        )


def test_invalid_maps_cannot_enter_a_trial(enabled):
    settings, workers = enabled
    with authorized(settings) as api:
        url = BASE + save(api, rows())["dataset_id"]
        state = api.get(url).json()
        for invalid in (
            PAIRS[1:],
            [PAIRS[0], *PAIRS[:2]],
            [*PAIRS, {"label": "dev-only", "name": "Extra"}],
            *[
                [{**PAIRS[0], "name": value}, *PAIRS[1:]]
                for value in ("aCCOUNTING", "<|im_end|>", "🚢" * 9, "a@b.example", "two\nwords")
            ],
        ):
            for endpoint, body in [(url + "/preview", {}), (url, start(state))]:
                res = api.post(endpoint, json={**body, "label_names": invalid})
                assert res.status_code == 409, res.text
                assert "desk-" not in res.text and "a@b.example" not in res.text
        assert not workers


def test_restart_replacement_and_tamper_check(enabled, monkeypatch):
    settings, workers = enabled
    with authorized(settings) as api:
        url = BASE + save(api, rows())["dataset_id"]
        named = api.post(url + "/preview", json={"label_names": PAIRS}).json()
        body = start(named, label_names=PAIRS)
        assert api.post(url, json=body).status_code == 202
        finish(workers[0])
        wait(api, url, "completed")

    def invoke(python, folder, lease, payload):
        assert payload.labels == ("Accounting", "Returns", "Support")
        return [prediction.Answers(base=dict(index=2, ms=5), tuned=dict(index=0, ms=3))]

    monkeypatch.setattr(prediction, "invoke", invoke)
    with authorized(settings) as api:
        original = api.get(url).json()
        assert original["label_names"] == PAIRS
        for cancel in (True, False):
            preview = api.post(url + "/preview", json={"label_names": None}).json()
            replacement = start(preview)
            assert api.post(url, json=replacement).status_code == 202
            if cancel:
                assert api.post(url + "/" + replacement["run_id"] + "/stop").status_code == 200
            else:
                finish(workers[-1], truncate=True)
                wait(api, url, "failed")
            after = api.get(url).json()
            assert after["label_names"] == PAIRS and after["result_id"] == body["run_id"]
            assert original["recipe_sha256"] == after["recipe_sha256"]
            assert original["result"] == after["result"]
        probe = {"approved": True, "adapter_sha256": sha(WEIGHTS), "prompt": "A new support case"}
        endpoint = url + "/" + body["run_id"] + "/predict"
        result = api.post(endpoint, json=probe).json()
        assert result["tuned"]["label"] == "desk-b" and result["base"]["label"] == "desk-a"
        path = workers[0].folder.parent / "history.json"
        assert "desk-" not in path.read_text()
        history = json.loads(path.read_text())
        history["result_names"].reverse()
        path.write_bytes(encode(history))
        assert api.get(url).status_code == 503
        assert api.post(endpoint, json=probe).status_code == 503


def test_mcp_approves_bound_names_without_echoing_them(enabled):
    settings, workers = enabled

    async def exercise():
        async with stdio(api, settings) as client:
            await refused(client, "quote_local_lora", label_names=PAIRS)
            preview = await tool(
                client, "quote_local_lora", dataset_id=identifier, label_names=PAIRS
            )
            assert "Support" not in str(preview) and "desk-" not in str(preview)
            assert preview["recipe"]["label_names_sha256"] == sha(encode(PAIRS))
            assert not workers
            await tool(client, "start_local_lora", **approval(preview))
            assert workers[0].batch.labels == ("Accounting", "Returns", "Support")
            finish(workers[0])
            wait(api, BASE + identifier, "completed")
            status = await tool(client, "local_lora_status", dataset_id=identifier)
            assert status["label_names_sha256"] == sha(encode(PAIRS))
            assert "Accounting" not in str(status) and "desk-" not in str(status)
            original = await tool(client, "quote_local_lora", dataset_id=identifier)
            assert "label_names_sha256" not in original["recipe"]
            assert not original["replaces_export"]
            assert original["keeps_run_id"] == preview["run_id"]
            assert original["compare_to"] == status["review"]["sha256"]
            await tool(client, "start_local_lora", **approval(original))
            finish(workers[1])
            current = wait(api, BASE + identifier, "completed")
            result = current["result"]
            # The first index is Accounting (desk-b) for the old model, desk-a for the new.
            assert all(r["previous"] == "desk-b" and r["tuned"] == "desk-a" for r in result["rows"])
            comparison = result["previous"]
            assert comparison["named"] is True and comparison["run_id"] == preview["run_id"]
            assert comparison["fixed"] == result["tuned"]["correct"]
            assert comparison["regressions"] == comparison["tuned"]["correct"]
            assert comparison["tuned"] == status["last_completed"]["tuned"]
            after = await tool(client, "local_lora_status", dataset_id=identifier)
            assert after["last_completed"]["previous"] == comparison
            assert "desk-" not in str(after) and "choices" not in str(after)
            assert workers[0].folder.exists()
            assert after["active_model"]["run_id"] == preview["run_id"]
            assert "Support" not in str(after)
            replacement = await tool(client, "quote_local_lora", dataset_id=identifier)
            assert replacement["replaces_export"]
            assert replacement["replace_id"] == original["run_id"]
            selection = dict(
                dataset_id=identifier,
                run_id=original["run_id"],
                approved=True,
                review_sha256=after["review"]["sha256"],
                regressions=after["switch_regressions"],
                confirm_workspace="home",
            )
            for change in (
                {"approved": False},
                {"confirm_workspace": "other"},
                {"regressions": 0},
                {"review_sha256": "f" * 64},
            ):
                await refused(client, "select_local_lora", **{**selection, **change})
            switched = await tool(client, "select_local_lora", **selection)
            assert switched["active_model"]["run_id"] == original["run_id"]
            assert switched["switch_regressions"] == after["switch_fixes"]
            assert "desk-" not in str(switched) and "Accounting" not in str(switched)
            await refused(client, "select_local_lora", **selection)
            await refused(client, "start_local_lora", **approval(replacement))
            assert len(workers) == 2
            back = await tool(
                client,
                "select_local_lora",
                **{
                    **selection,
                    "run_id": preview["run_id"],
                    "review_sha256": switched["review"]["sha256"],
                    "regressions": switched["switch_regressions"],
                },
            )
            assert back["active_model"] == after["active_model"]

    with operator(settings) as api:
        identifier = save(api, rows(), evidence_kind="customer")["dataset_id"]
        asyncio.run(exercise())


def test_only_previous_success_is_compared_on_restart(enabled):
    settings, workers = enabled
    with authorized(settings) as api:
        url = BASE + save(api, rows())["dataset_id"]
        run = api.get(url).json()
        for index in [0, 1, 2]:
            assert api.post(url, json=start(run)).status_code == 202
            finish(workers[-1], index=index)
            run = wait(api, url, "completed")
        assert run["result"]["previous"]["run_id"].replace("-", "") == workers[1].folder.name
        assert all(r["previous"] == "desk-b" for r in run["result"]["rows"])
        assert api.post(url, json=start(run)).status_code == 202
        finish(workers[-1], truncate=True)
        failed = wait(api, url, "failed")
        assert failed["result"] == run["result"]
    with authorized(settings) as api:
        assert api.get(url).json()["result"] == run["result"]
        path = workers[2].folder.parent / "history.json"
        state = json.loads(path.read_text())
        state["previous"]["dev_sha256"] = "0" * 64
        path.write_bytes(encode(state))
        assert api.get(url).status_code == 503
