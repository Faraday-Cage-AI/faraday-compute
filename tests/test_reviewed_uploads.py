"""Exercise Studio's actual authenticated upload route and the AWS admission boundary."""

import json
from hashlib import sha256
from uuid import uuid4

import pytest
from test_managed_sagemaker import aws_managed as aws_managed
from test_source_api import client_for

from faraday_compute.managed_models import ManagedProfile, ManagedRunOptions
from faraday_compute.store import Conflict

URL = "/v1/data/reviewed-uploads"


def upload():
    return {
        "name": "orders",
        "project": "inventory-review",
        "evidence_kind": "customer",
        "approved_by": "reviewer",
        "principals": ["reviewer"],
        "rights_ref": "Fixture only",
        "approved_for_training_and_evaluation": True,
        "rows": [
            {
                "row": i + 2,
                "prompt": f" Review order {i}  ",
                "answer": "hold" if i % 2 else "release",
                "group": sha256(str(i // 2).encode()).hexdigest(),
            }
            for i in range(60)
        ],
    }


def configure(runs, *, company):
    profile = runs.profile.model_dump(mode="json")
    profile["compute"]["aws"].update(
        synthetic_only=not company,
        customer_sft_only=company,
    )
    runs.profile = ManagedProfile.model_validate(profile)


def test_upload_corrections_to_dpo_reward_and_direct_tasks(settings, aws_managed):
    runs, _, cloud, _ = aws_managed
    body = upload()
    for row in body["rows"]:
        row.update(rejected="wrong response")
    with client_for(settings) as client:
        client.app.state.managed_runs = runs
        configure(runs, company=True)
        assert client.post(URL, json=body).status_code == 409
        body["evidence_kind"] = "synthetic"
        for value in [None, " Hold ", "password=private", "a@b.example"]:
            bad = [dict(r) for r in body["rows"]]
            bad[1]["rejected"] = value
            assert client.post(URL, json={**body, "rows": bad}).status_code == 422
        result = client.post(URL, json=body)
        assert result.status_code == 201, result.text
        dataset = result.json()["dataset"]
        for method in ("dpo", "reward"):
            feedback = (
                dict(feedback_origin="synthetic", feedback_ref="reviewed pairs")
                if method == "reward"
                else {}
            )
            preview = runs.prepare(
                ManagedRunOptions(
                    name="corrections", dataset=dataset["id"], method=method, **feedback
                )
            )
            assert preview["training_file"] == "train.dpo.jsonl" and not preview["reserved"]
        url = "/v1/environments/from-dataset"
        request = {"dataset": dataset["id"], "approve_retained_copy": True}
        for value in (False, 1, "yes"):
            assert (
                client.post(url, json={**request, "approve_retained_copy": value}).status_code
                == 422
            )
        exported = client.post(url, json=request)
        assert exported.status_code == 201, exported.text
        env = exported.json()
        assert env["counts"] == dataset["counts"] and env["dataset_id"] == dataset["id"]
        assert client.post(url, json=request).json()["id"] == env["id"]
        root = settings.data_dir / settings.tenant / "sources"
        for split in ("train", "dev", "test"):
            original = "train.sft.jsonl" if split == "train" else f"{split}.eval.jsonl"
            source = (root / "datasets" / dataset["id"] / original).read_text()
            tasks = (root / "environments" / env["id"] / f"{split}.tasks.jsonl").read_text()
            assert "wrong response" not in tasks
            assert {json.loads(line)["input"] for line in tasks.splitlines()} == {
                json.loads(line)["prompt" if split == "train" else "input"]
                for line in source.splitlines()
            }
        assert not any(method.startswith("create_") for method, _ in cloud.calls)


def test_reviewed_dataset_quotes_without_launch(settings, aws_managed):
    runs, _, cloud, request = aws_managed
    configure(runs, company=True)
    with client_for(settings) as c:
        c.app.state.managed_runs = runs
        response = c.post(URL, json=upload())
        assert response.status_code == 201, response.text
        dataset = response.json()["dataset"]
        assert dataset["evidence_kind"] == "customer"
        assert dataset["kind"] == "datasets"
        assert dataset["project"] == "inventory-review"
        assert sum(dataset["group_counts"].values()) == 30
        assert sum(dataset["counts"].values()) == 60
        assert all(dataset["counts"][k] > 0 for k in ("train", "test", "dev"))
        assert c.post(URL, json=upload()).json()["dataset"]["id"] == dataset["id"]
        ident = uuid4()
        quote = runs.prepare(
            ManagedRunOptions(
                id=ident,
                name="orders",
                dataset=dataset["id"],
                method="sft",
                model=request.model,
                metric="exact_match",
                lora_rank=16,
            )
        )
        assert quote["data_origin"] == "customer" and quote["reserved"] is False
        assert quote["request"]["id"] == str(ident)
        assert not any(method.startswith("create_") for method, _ in cloud.calls)
        c.headers.clear()
        assert c.post(URL, json=upload()).status_code == 401


def test_fail_closed_without_persisting_rejected_rows(settings, aws_managed):
    runs, *_ = aws_managed
    with client_for(settings) as c:
        c.app.state.managed_runs = runs
        configure(runs, company=False)
        assert c.post(URL, json=upload()).status_code == 409
        assert c.post(URL, json={**upload(), "evidence_kind": "synthetic"}).status_code == 201
        configure(runs, company=True)
        before = c.get("/v1/data/workspace").json()
        for fields in (
            {"approved_for_training_and_evaluation": 1},
            {"approved_for_training_and_evaluation": False},
            {"unknown": "unapproved"},
            {"project": "different-project"},
            {"rights_ref": "password=invalid"},
        ):
            res = c.post(URL, json={**upload(), **fields})
            assert res.status_code in (409, 422), res.text
        for fields in (
            {"row": 3},
            {"prompt": "REVIEW  order 1"},
            {"answer": "person@example.invalid"},
            {"answer": "x\u2028y"},
            {"secret": "credentials"},
            {"group": "raw-id"},
            {"answer": "password=invalid"},
        ):
            payload = upload()
            payload["rows"][0].update(fields)
            res = c.post(URL, json=payload)
            assert res.status_code == 422, res.text
            assert "person@example" not in res.text and "password=" not in res.text
        payload = upload()
        payload["rows"] = payload["rows"][:4]
        assert c.post(URL, json=payload).status_code == 422
        assert c.post(URL, content=b" " * (2 * 1024 * 1024 + 1)).status_code == 413
        assert c.get("/v1/data/workspace").json() == before


def test_mixed_profile_rejects_non_sft_company_examples(aws_managed, monkeypatch):
    runs, _, _, request = aws_managed
    configure(runs, company=True)
    monkeypatch.setattr(
        runs.drafts,
        "_source",
        lambda *a, **k: {
            "policies": [{"project": "inventory-review"}],
            "evidence_kind": "customer",
        },
    )
    request.recipe.method = "dpo"
    with pytest.raises(Conflict, match="supervised"):
        runs.source(request)


@pytest.mark.parametrize(
    "pair,feedback,method,reason",
    [
        (False, None, "sft", "approved_answers"),
        (True, None, "dpo", "preference_pairs"),
        (True, "human", "reward", "reviewed_feedback"),
    ],
)
def test_automatic_lora_quote_uses_verified_dataset_and_provenance(
    settings, aws_managed, pair, feedback, method, reason
):
    runs, _, cloud, _ = aws_managed
    profile = runs.profile.model_dump(mode="json")
    profile["compute"]["aws"].update(
        synthetic_only=False, customer_sft_only=False, harbor_workflows=False
    )
    runs.profile = ManagedProfile.model_validate(profile)
    body = upload()
    if pair:
        for row in body["rows"]:
            row.update(rejected="wrong")
    with client_for(settings) as client:
        client.app.state.managed_runs = runs
        response = client.post(URL, json=body)
        assert response.status_code == 201, response.text
        dataset = response.json()["dataset"]
        args = dict(name="orders", dataset=dataset["id"], method="auto", id=uuid4())
        if feedback:
            args.update(feedback_origin=feedback, feedback_ref="reviewer-01")
        preview = runs.prepare(ManagedRunOptions(**args))
        assert preview["recommendation"] == {"method": method, "adapter": "lora", "reason": reason}
        assert not preview["reserved"] and preview["request"]["recipe"]["method"] == method
        assert preview["request"]["id"] == str(args["id"])
        assert preview["request"]["feedback_origin"] == feedback
        assert not any(method.startswith("create_") for method, _ in cloud.calls)
        if not pair:
            with pytest.raises(Conflict, match="approved and rejected"):
                runs.prepare(
                    ManagedRunOptions(**args, feedback_origin="human", feedback_ref="reviewer-01")
                )
        else:
            configure(runs, company=True)
            with pytest.raises(Conflict, match="supervised"):
                runs.prepare(ManagedRunOptions(**args))


def test_auto_does_not_infer_human_feedback_from_synthetic_pairs(settings, aws_managed):
    runs, _, _, _ = aws_managed
    configure(runs, company=True)
    body = {**upload(), "evidence_kind": "synthetic"}
    for row in body["rows"]:
        row.update(rejected="wrong")
    with client_for(settings) as client:
        client.app.state.managed_runs = runs
        identifier = client.post(URL, json=body).json()["dataset"]["id"]
        args = dict(name="orders", dataset=identifier, method="auto", feedback_origin="human")
        with pytest.raises(ValueError, match="review evidence"):
            ManagedRunOptions(**args)
        with pytest.raises(Conflict, match="Synthetic"):
            runs.prepare(ManagedRunOptions(**args, feedback_ref="reviewer-01"))


def test_withdrawing_reviewed_upload_blocks_stale_quotes_and_its_variants(settings, aws_managed):
    from faraday_compute.managed_models import ManagedRunCreate

    runs, _, cloud, request = aws_managed
    configure(runs, company=True)
    with client_for(settings) as c:
        c.app.state.managed_runs = runs
        saved = c.post(URL, json=upload()).raise_for_status().json()
        dataset, snapshot = (saved[k]["id"] for k in ("dataset", "snapshot"))
        path = f"/v1/data/datasets/{dataset}"
        variants = path + "/training-variants"
        opts = {"recipe": "format-v1"}
        preview = c.post(variants + "/preview", json=opts).raise_for_status().json()
        approval = {
            **opts,
            "selected": [preview["variants"][0]["id"]],
            "approved_by": "reviewer",
            "approved_for_training": True,
        }
        child = c.post(variants, json=approval).raise_for_status().json()["dataset"]["id"]
        quote = runs.prepare(
            ManagedRunOptions(
                name="orders",
                dataset=dataset,
                method="sft",
                model=request.model,
                metric="exact_match",
                lora_rank=16,
            )
        )
        assert not quote["reserved"]
        stale = ManagedRunCreate.model_validate(quote["request"])
        assert stale.source.id == dataset
        before = runs.list()
        retained = (
            c.post(
                "/v1/environments/from-dataset",
                json={"dataset": dataset, "approve_retained_copy": True},
            )
            .raise_for_status()
            .json()["id"]
        )
        action = path + "/withdraw"
        confirmation = {"confirm_withdrawal_and_stop": True, "snapshot_id": snapshot}
        for invalid in [False, 1, "true", None]:
            assert (
                c.post(
                    action, json={**confirmation, "confirm_withdrawal_and_stop": invalid}
                ).status_code
                == 422
            )
        assert c.post(action, json={**confirmation, "snapshot_id": "0" * 64}).status_code == 409
        assert c.post(f"/v1/data/datasets/{child}/withdraw", json=confirmation).status_code == 409
        assert c.get(f"/v1/data/artifacts/datasets/{dataset}").json()["source_eligibility"][
            "usable"
        ]
        for _ in range(2):
            result = c.post(action, json=confirmation).raise_for_status().json()
            assert not result["source_eligibility"]["usable"]
        with pytest.raises(Conflict, match="withdrawn"):
            runs.submit(stale, "operator")
        with pytest.raises(Conflict, match="withdrawn"):
            runs.prepare(
                ManagedRunOptions(name="orders", dataset=child, method="sft", model=request.model)
            )
        assert before == runs.list()
        assert c.post(path + "/eval-check").status_code == 409
        environment = c.get(f"/v1/environments/{retained}").raise_for_status().json()
        assert environment["source_eligibility"]["state"] == "blocked"
        assert c.post(variants, json=approval).status_code == 409
        assert c.post(URL, json=upload()).status_code == 409
        assert not any(method.startswith("create_") for method, _ in cloud.calls)

    # The denial survives reopening Studio and applies to the exact source, not the project.
    with client_for(settings) as c:
        c.app.state.managed_runs = runs
        for kind, id_ in (("snapshots", snapshot), ("datasets", dataset), ("datasets", child)):
            route = f"/v1/data/artifacts/{kind}/{id_}"
            assert c.get(route).json()["source_eligibility"]["state"] == "blocked"
            assert c.get(route + "/files/manifest.json").status_code == 409
        assert c.get(f"/v1/data/snapshots/{snapshot}/preview").status_code == 409
        other = upload()
        other["rows"][0]["prompt"] = "Check a different order"
        assert c.post(URL, json=other).status_code == 201


def test_withdrawal_explicitly_stops_a_managed_run_using_the_source(settings, aws_managed):
    from faraday_compute.managed_models import ManagedRunCreate

    runs, _, cloud, _ = aws_managed
    configure(runs, company=True)
    with client_for(settings) as client:
        client.app.state.managed_runs = runs
        saved = client.post(URL, json=upload()).raise_for_status().json()
        identifier = saved["dataset"]["id"]
        quote = runs.prepare(ManagedRunOptions(name="active", dataset=identifier, method="sft"))
        run = runs.submit(ManagedRunCreate.model_validate(quote["request"]), "operator")
        for _ in range(3):
            runs.controller.tick(run["id"])
        assert runs.get(run["id"])["phase"] == "training"
        action = f"/v1/data/datasets/{identifier}/withdraw"
        snapshot = saved["snapshot"]["id"]
        assert (
            client.post(action, json={"snapshot_id": snapshot, "confirm": True}).status_code == 422
        )
        assert runs.get(run["id"])["phase"] == "training"
        client.post(
            action, json={"snapshot_id": snapshot, "confirm_withdrawal_and_stop": True}
        ).raise_for_status()
        runs.controller.tick(run["id"])
        assert runs.get(run["id"])["phase"] == "stopping"
        runs.controller.tick(run["id"])
        calls = [name for name, _ in cloud.calls]
        assert calls.count("create_training_job") == calls.count("stop_training_job") == 1
