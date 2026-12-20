"""Read the real journal, receipts and deployment state with the SageMaker test backend."""

from pathlib import Path

import pytest
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import evaluating
from test_reviewed_uploads import URL, configure, upload
from test_source_api import client_for

from faraday_compute.inference_models import InferenceError
from faraday_compute.managed_models import ManagedRunCreate, ManagedRunOptions
from faraday_compute.managed_serving import SavedServing
from faraday_compute.store import Conflict


def test_checkpoint_impact_and_withdrawal(settings, aws_managed, monkeypatch):
    runs, backend, cloud, template = aws_managed
    configure(runs, company=True)
    with client_for(settings) as c:
        c.app.state.managed_runs = runs
        saved = c.post(URL, json=upload()).raise_for_status().json()
        key = saved["dataset"]["id"]
        snapshot = saved["snapshot"]["id"]
        path = f"/v1/data/datasets/{key}"
        unrelated = upload()
        unrelated["rows"][0]["prompt"] = "Another task"
        different = c.post(URL, json=unrelated).raise_for_status().json()["dataset"]["id"]
        retained = (
            c.post(
                "/v1/environments/from-dataset",
                json={"dataset": key, "approve_retained_copy": True},
            )
            .raise_for_status()
            .json()["id"]
        )
        quote = runs.prepare(
            ManagedRunOptions(name="active", dataset=key, method="sft", model=template.model)
        )
        request = ManagedRunCreate.model_validate(quote["request"])
        run, _ = evaluating((runs, backend, cloud, request), monkeypatch)
        runs.controller.tick(run["id"])
        assert runs.get(run["id"])["phase"] == "serving"
        endpoint = "managed-" + run["id"]
        download = f"/v1/data/artifacts/datasets/{key}/files/train.sft.jsonl"
        c.get(download).raise_for_status()
        model_file = f"/v1/managed-runs/{run['id']}/files/merged/config.json"
        c.get(model_file).raise_for_status()
        before = c.get(path + "/impact").raise_for_status()
        assert "Review order" not in before.text and "Fixture only" not in before.text
        assert different not in before.text and "model.safetensors" not in before.text
        report = before.json()
        assert report["withdrawal"] is None and report["errors"] == []
        assert report["approved_by"] == "reviewer" and report["retention_until"] is None
        assert [e["id"] for e in report["environments"]] == [retained]
        (item,) = report["managed_runs"]
        assert item["submitted_by"] == "test"
        assert item["endpoint"] == endpoint and item["requires_review"] and item["endpoint_enabled"]
        assert (
            item["checkpoint_sha256"] == runs.journal.get(run["id"])["result"]["artifact"]["sha256"]
        )
        assert {a["filename"] for a in report["download_authorizations"]} == {
            "train.sft.jsonl",
            "merged/config.json",
        }
        iterdir = Path.iterdir

        def unavailable(directory):
            if directory.name == "environments":
                raise PermissionError("private storage detail")
            return iterdir(directory)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "iterdir", unavailable)
            partial = c.get(path + "/impact").raise_for_status().json()
        assert partial["errors"] == ["Some environments could not be checked."]
        assert partial["managed_runs"] == report["managed_runs"]
        assert partial["datasets"] == report["datasets"]
        assert not partial["environments"]
        action = {"snapshot_id": snapshot, "confirm_withdrawal_and_stop": True}
        c.post(path + "/withdraw", json=action).raise_for_status()
        after = c.get(path + "/impact").raise_for_status().json()
        assert after["withdrawal"]["dataset_id"] == key
        with runs.store.connection() as db, pytest.raises(InferenceError) as denied:
            runs.inference_guard(db, run["id"])
        assert denied.value.status == 403
        with pytest.raises(Conflict, match="unavailable"):
            SavedServing(runs).quote(run["id"], 120, 1, prefer_warm=True)
        assert c.get(download).status_code == 409
        assert c.get(model_file).status_code == 409
        with pytest.raises(Conflict, match="withdrawn"):
            runs.artifact_access(runs.journal.get(run["id"]))
        c.post(path + "/withdraw", json=action).raise_for_status()
        repeated = c.get(path + "/impact").raise_for_status().json()
        assert repeated["withdrawal"] == after["withdrawal"]
        assert repeated["download_authorizations"] == report["download_authorizations"]
        other = c.get(f"/v1/data/datasets/{different}/impact").raise_for_status().json()
        assert (
            other["withdrawal"] is None
            and not other["managed_runs"]
            and not other["download_authorizations"]
        )
        assert (
            c.get(f"/v1/data/artifacts/datasets/{different}/files/train.sft.jsonl").status_code
            == 200
        )


def test_impact_includes_variants_and_reports_unreadable_metadata(settings, aws_managed):
    runs, _, _, _ = aws_managed
    configure(runs, company=True)
    with client_for(settings) as c:
        c.app.state.managed_runs = runs
        saved = c.post(URL, json=upload()).raise_for_status().json()
        key = saved["dataset"]["id"]
        path = f"/v1/data/datasets/{key}"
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
        first = c.get(path + "/impact").raise_for_status().json()
        assert not first["errors"]
        assert {item["id"]: item["derived_from"] for item in first["datasets"]} == {
            key: None,
            child: key,
        }
        assert c.get(f"/v1/data/datasets/{child}/impact").status_code == 409
        folder = settings.data_dir / settings.tenant / "sources" / "datasets"
        (folder / child / "manifest.json").write_text("broken")
        report = c.get(path + "/impact").raise_for_status().json()
        assert report["errors"] == ["Some datasets could not be checked."]
        assert "broken" not in str(report)
        c.post(
            path + "/withdraw",
            json={"confirm_withdrawal_and_stop": True, "snapshot_id": saved["snapshot"]["id"]},
        ).raise_for_status()
        assert c.get(path + "/impact").json()["withdrawal"]


def test_impact_does_not_cross_workspaces(settings, aws_managed):
    runs, _, _, _ = aws_managed
    configure(runs, company=True)
    with client_for(settings) as client:
        client.app.state.managed_runs = runs
        key = client.post(URL, json=upload()).raise_for_status().json()["dataset"]["id"]
        url = f"/v1/data/datasets/{key}/impact"
        assert client.get(url, headers={"Authorization": "Bearer wrong"}).status_code == 401
        runs.journal.tenant = "different"
        assert client.get(url).status_code == 409
