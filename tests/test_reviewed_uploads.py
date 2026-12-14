"""Exercise Studio's actual authenticated upload route and the AWS admission boundary."""

from hashlib import sha256
from uuid import uuid4

import pytest
from test_managed_sagemaker import aws_managed  # noqa: F401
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


def test_reviewed_dataset_quotes_without_launch(settings, aws_managed):  # noqa: F811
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


def test_fail_closed_without_persisting_rejected_rows(settings, aws_managed):  # noqa: F811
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


def test_mixed_profile_rejects_non_sft_company_examples(aws_managed, monkeypatch):  # noqa: F811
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
