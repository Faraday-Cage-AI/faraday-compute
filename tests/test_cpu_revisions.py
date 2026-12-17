"""Reviewed inputs can improve the training set without moving either holdout."""

import asyncio
import json

from test_cpu_trial import request, save
from test_dataset_checks import practice
from test_source_api import client_for
from test_workspace_mcp import operator, refused, stdio, tool

from faraday_compute.environment_data import EnvironmentStore
from faraday_compute.record_practice import RecordPractice, practice_examples
from faraday_compute.source_data import SourceStore, sha
from faraday_compute.synthetic_examples import SyntheticExamples, synthetic_examples


def stock_text():
    return [
        {
            "row": i,
            "group": sha(("faraday-upload-v1\0" + str(i)).encode()),
            "prompt": f"Order {i} has "
            + ("an active hold" if i % 2 else "no hold")
            + ". Reply hold or release.",
            "answer": "hold" if i % 2 else "release",
        }
        for i in range(1, 61)
    ]


def revise(base, **changes):
    return {
        "evidence_kind": base["evidence_kind"],
        "expected_dev_sha256": base["dev_sha256"],
        "mode": base["cpu_trial"],
        "approved_by": "reviewer",
        "approved_for_training": True,
        "rows": [
            {
                "prompt": "Order 802 is blocked pending review. Reply hold or release.",
                "answer": "hold",
            },
            {
                "prompt": "Order 803 was cleared to ship. Reply hold or release.",
                "answer": "release",
            },
        ],
        **changes,
    }


def route(base):
    return f"/v1/data/datasets/{base['dataset_id']}/cpu-revisions"


def test_retrain_save_reopen_repeat(settings, monkeypatch):
    read = EnvironmentStore.tasks

    def guard(self, identifier, split):
        assert split != "test"
        return read(self, identifier, split)

    monkeypatch.setattr(EnvironmentStore, "tasks", guard)
    store = SourceStore(settings.data_dir / settings.tenant / "sources")
    with client_for(settings) as api:
        base = save(api, stock_text())
        original = store.load("datasets", base["dataset_id"])
        trial_url, trial_body = request(base)
        previous = api.post(trial_url, json={**trial_body, "include_examples": True}).json()
        assert previous["labels"] == ["hold", "release"]
        version = base
        for generation in (2, 3):
            body = revise(version, include_examples=True)
            if generation == 3:
                body["rows"] = [{"prompt": "Order 804 needs authorization.", "answer": "hold"}]
            path = route(version)
            preview = api.post(path + "/preview", json=body)
            assert preview.status_code == 200, preview.text
            report = preview.json()
            assert report["saved"] is False and report["version"] == generation
            assert not store._folder("datasets", report["preview_id"]).exists()
            change = report["comparison"]
            assert change["baseline"]["correct"] == previous["candidate"]["correct"]
            assert change["previous_dataset"] == version["dataset_id"]
            assert change["dev_sha256"] == base["dev_sha256"]
            assert change["train"] == previous["train"] + len(body["rows"])
            assert [c["baseline"] for c in change["examples"]] == [
                c["candidate"] for c in previous["examples"]
            ]
            payload = {**body, "preview_id": report["preview_id"], "approve_storage": True}
            response = api.post(path, json=payload)
            assert response.status_code == 201, response.text
            data = response.json()
            key = data["dataset"]["id"]
            assert data["saved"] and key == report["preview_id"]
            assert api.post(path, json=payload).json()["dataset"]["id"] == key
            current = store.load("datasets", key)
            for split in ("dev", "test"):
                assert (
                    current["files"][split + ".eval.jsonl"]
                    == original["files"][split + ".eval.jsonl"]
                )
            assert current["policy"] == original["policy"]
            assert current["sources"] == original["sources"]
            assert current["training_review"]["source_dataset"] == version["dataset_id"]
            assert current["counts"]["train"] == change["train"]
            assert current["group_counts"]["train"] == change["train"]
            rows = [
                json.loads(line)
                for line in (store._folder("datasets", key) / "lineage.jsonl")
                .read_bytes()
                .splitlines()
            ]
            assert all(r["split"] == "train" for r in rows if r.get("review_parent"))
            version = api.post(f"/v1/data/datasets/{key}/eval-check").json()
            assert version["previous_dataset"] == change["previous_dataset"]
            url, trial = request(version)
            reopened = api.post(url, json={**trial, "include_examples": True}).json()
            assert reopened["examples"] == change["examples"]
            assert reopened["dev_sha256"] == base["dev_sha256"]
            previous = reopened
        assert store.load("datasets", base["dataset_id"]) == original
        assert len(api.get("/v1/environments").json()["items"]) == 1
        assert api.get("/v1/inference/requests").json() == []


def test_approval_privacy_and_collisions(settings):
    store = SourceStore(settings.data_dir / settings.tenant / "sources")
    with client_for(settings) as api:
        base = save(api, stock_text())
        path = route(base)
        body = revise(base)
        first = body["rows"][0]
        folder = store._folder("datasets", base["dataset_id"])
        snapshot = api.get("/v1/data/workspace").json()["artifacts"]
        for split in ("dev", "test"):
            secret = json.loads((folder / f"{split}.eval.jsonl").read_bytes().splitlines()[0])[
                "input"
            ]
            for prompt in [
                secret,
                secret.swapcase().replace(" ", "  "),
                secret.split(" has ")[0] + " has changed words.",
            ]:
                response = api.post(
                    path + "/preview", json=revise(base, rows=[dict(first, prompt=prompt)])
                )
                assert response.status_code == 409 and "Order " not in response.text
        for invalid in [
            {"rows": []},
            {"approved_for_training": False},
            {"approved_for_training": 1},
            {"approved_by": ""},
            {"approved_by": " "},
            {"rows": [dict(first, prompt="  ")]},
            {"rows": [dict(first, prompt="test@example.org")]},
            {"rows": [dict(first, answer="test@example.org")]},
            {"rows": [dict(first, rejected="private")]},
            {"rows": [dict(first, group="raw")]},
            {"approve_storage": True},
        ]:
            assert api.post(path + "/preview", json={**body, **invalid}).status_code == 422
        for bad in [
            {"rows": [first, first]},
            {"rows": [dict(first, answer="unseen label")]},
            {"rows": [dict(first, group=stock_text()[3]["group"])]},
            {"expected_dev_sha256": "0" * 64},
            {"mode": "records"},
            {"evidence_kind": "customer", "rows": [dict(first, group="b" * 64)]},
        ]:
            assert api.post(path + "/preview", json={**body, **bad}).status_code == 409
        preview = api.post(path + "/preview", json=body).json()
        assert "examples" not in preview["comparison"] and "labels" not in preview["comparison"]
        assert "Order 802" not in json.dumps(preview)
        payload = {**body, "preview_id": preview["preview_id"], "approve_storage": True}
        for bad in [{"approved_by": "different"}, {"rows": [first]}, {"preview_id": "b" * 64}]:
            assert api.post(path, json={**payload, **bad}).status_code == 409
        for approve in (False, 1, "yes"):
            assert api.post(path, json={**payload, "approve_storage": approve}).status_code == 422
        assert api.post(path, json=body).status_code == 422
        assert api.get("/v1/data/workspace").json()["artifacts"] == snapshot
        assert (
            api.post(
                path + "/preview", json=body, headers={"Authorization": "Bearer invalid"}
            ).status_code
            == 401
        )


def test_records_and_quantities_support_independent_cases(settings):
    with client_for(settings) as api:
        numeric = synthetic_examples(
            SyntheticExamples(
                task="compare", left="Available", right="Requested", yes="ship", no="hold"
            )
        )["rows"]
        report = save(api, numeric)
        path = route(report) + "/preview"
        correction = {"prompt": '{"Available":"805","Requested":"812"}', "answer": "hold"}
        body = revise(report, rows=[correction])
        response = api.post(path, json=body)
        assert response.status_code == 200, response.text
        assert response.json()["comparison"]["method"] == "numeric_comparison"
        for added in [
            [dict(correction, answer="ship")],
            [correction, dict(correction, prompt="Requested=812, Available=805")],
        ]:
            assert api.post(path, json={**body, "rows": added}).status_code == 409
        rows = practice_examples(RecordPractice(task="repair", seed=999))["rows"]
        report = save(api, rows, name="repairs")
        path = route(report) + "/preview"
        row = practice_examples(RecordPractice(task="repair", seed=555))["rows"][0]
        body = revise(report, rows=[{"prompt": row["prompt"], "answer": row["answer"]}])
        response = api.post(path, json=body)
        assert response.status_code == 200, response.text
        assert response.json()["comparison"]["method"] == "field_reader"
        body["rows"][0]["answer"] = "wrong"
        assert api.post(path, json=body).status_code == 409


def test_mcp_review_session_is_required_and_scores_are_private(settings):
    async def exercise():
        async with stdio(api, settings, workspace) as client:
            args = {**revise(base), "dataset_id": base["dataset_id"]}
            await refused(client, "preview_cpu_revision", **args, include_examples=True)
            args.update(
                checks=[{"prompt": "Order 999 ready to leave now", "answer": "release"}],
                approved_for_evaluation=True,
            )
            preview = await tool(client, "preview_cpu_revision", **args)
            assert preview["validation"]["count"] == 1 and "outcomes" not in preview["validation"]
            assert "Order 999" not in json.dumps(preview)
            assert not preview["saved"] and preview["workspace_id"] == workspace
            assert (
                "Order 802" not in json.dumps(preview) and "examples" not in preview["comparison"]
            )
            approval = {
                "review_id": preview["review_id"],
                "preview_id": preview["preview_id"],
                "approve_storage": True,
            }
            await refused(client, "save_cpu_revision", **{**approval, "approve_storage": False})
            await refused(client, "save_cpu_revision", **{**approval, "preview_id": "a" * 64})
            result = await tool(client, "save_cpu_revision", **approval)
            assert result["saved"] and result["preview_id"] == preview["preview_id"]
            await refused(client, "save_cpu_revision", **approval)
            report = await tool(client, "check_dataset", dataset_id=preview["preview_id"])
            assert report["previous_dataset"] == args["dataset_id"]
            score = await tool(
                client,
                "train_cpu_trial",
                dataset_id=report["dataset_id"],
                mode=report["cpu_trial"],
                expected_dev_sha256=report["dev_sha256"],
                approved=True,
            )
            assert score["previous_dataset"] == args["dataset_id"]
            assert score["candidate"]["correct"] == preview["comparison"]["candidate"]["correct"]
            assert not api.get("/v1/data/workspace").json()["artifacts"]

    with operator(settings) as api:
        workspace = api.post("/v1/workspaces", json={"name": "Studio revisions"}).json()["id"]
        base = api.post(
            f"/w/{workspace}/v1/data/eval-suites",
            json={
                **practice(),
                "rows": stock_text(),
                "project": "workspace",
                "approve_retained_copy": True,
            },
        ).json()["evaluation"]
        asyncio.run(exercise())


def test_customer_revisions_require_alias_and_recheck_before_writing(settings):
    with client_for(settings) as api:
        api.app.state.synthetic_only = False
        base = save(api, stock_text(), evidence_kind="customer")
        path = route(base)
        body = revise(base)
        assert api.post(path + "/preview", json=body).status_code == 422
        for idx, row in enumerate(body["rows"]):
            row["group"] = sha(("faraday-upload-v1\0" + str(802 + idx)).encode())
        preview = api.post(path + "/preview", json=body)
        assert preview.status_code == 200, preview.text
        payload = {**body, "preview_id": preview.json()["preview_id"], "approve_storage": True}
        api.app.state.synthetic_only = True
        assert api.post(path, json=payload).status_code == 409
        api.app.state.synthetic_only = False
        assert api.post(path, json=payload).status_code == 201


def test_checks_are_never_used_for_training_storage_or_dataset_identity(settings):
    with client_for(settings) as api:
        base = save(api, stock_text())
        path = route(base)
        preview = path + "/preview"
        body = revise(base, include_examples=True)
        expected = api.post(preview, json=body).json()
        rejected = api.post(preview, json={**body, "approved_by": "  "})
        assert rejected.status_code == 422 and "Order 802" not in rejected.text
        assert api.post(preview, content=b"x" * (2 * 1024 * 1024 + 1)).status_code == 413
        fresh = {"prompt": "Order 928 was released by credit review.", "answer": "release"}
        alternate = {**fresh, "answer": "hold"}
        assert api.post(preview, json={**body, "checks": [fresh]}).status_code == 422
        args = {**body, "approved_for_evaluation": True}
        for rows in (
            [body["rows"][0]],
            [stock_text()[5]],
            [fresh, alternate],
            [dict(fresh, group=stock_text()[3]["group"])],
        ):
            without_number = [{k: v for k, v in row.items() if k != "row"} for row in rows]
            assert api.post(preview, json={**args, "checks": without_number}).status_code == 409
        results = []
        for row in (fresh, alternate):
            response = api.post(preview, json={**args, "checks": [row]})
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["preview_id"] == expected["preview_id"]
            assert result["comparison"]["examples"] == expected["comparison"]["examples"]
            validation = result["validation"]
            assert validation["count"] == 1 and validation["after"] == int(
                validation["outcomes"][0]["candidate_correct"]
            )
            assert (
                validation["before"] + validation["fixed"] - validation["regressed"]
                == validation["after"]
            )
            results.append(validation)
        assert results[0]["after"] != results[1]["after"]
        payload = {**body, "approve_storage": True, "preview_id": expected["preview_id"]}
        assert api.post(path, json={**payload, "checks": [fresh]}).status_code == 422
        assert api.post(path, json=payload).status_code == 201
        store = SourceStore(settings.data_dir / settings.tenant / "sources")
        assert not any(
            b"928 was released" in f.read_bytes()
            for f in store._folder("datasets", expected["preview_id"]).iterdir()
        )
