"""Exercise the operator workflows exposed by Studio without a live cluster or model."""

import hashlib
import io
import json
import zipfile
from dataclasses import replace

import pytest
import yaml
from fastapi.testclient import TestClient

from faraday_compute.api import create_app
from faraday_compute.learning import LearningService
from faraday_compute.learning_demo import demo_inputs, simulated_completion
from faraday_compute.portability import compare


def client_for(settings, service=None):
    return TestClient(
        create_app(settings, service), headers={"Authorization": f"Bearer {settings.token}"}
    )


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/v1/plans/missing/manifests"),
        ("get", "/v1/learning/reports"),
        ("get", "/v1/learning/capabilities/missing/export"),
        ("post", "/v1/learning/capabilities/missing/preview"),
    ],
)
def test_studio_additions_require_authentication(settings, method, path):
    with TestClient(create_app(settings)) as client:
        assert getattr(client, method)(path).status_code == 401


def test_manifest_download_respects_tenant_and_does_not_submit(settings, service, model, driver):
    with client_for(settings, service) as client:
        plan = client.post("/v1/plans", json=model.model_dump()).json()
        url = f"/v1/plans/{plan['id']}/manifests"
        response = client.get(url)
        assert response.status_code == 200
        assert "attachment" in response.headers["content-disposition"]
        assert response.headers["cache-control"] == "no-store"
        assert list(yaml.safe_load_all(response.text)) == plan["manifests"]
        foundation = list(yaml.safe_load_all(client.get(url + "?foundation_only=true").text))
        assert foundation and not {x["kind"] for x in foundation} & {"Deployment", "Service", "Job"}
        assert driver.applies == 0
        assert client.get(f"/v1/plans/{plan['id']}").json()["status"] == "draft"
        # Plans share a database, but a different tenant cannot download this manifest.
        foreign = service.create(model.model_copy(update={"name": "other"}))
        with service.store.connection() as db:
            foreign["spec"]["tenant"] = "other"
            db.execute("UPDATE plans SET body=? WHERE id=?", (json.dumps(foreign), foreign["id"]))
        assert client.get(f"/v1/plans/{foreign['id']}/manifests").status_code == 404


def test_review_preview_export_and_report_contracts(settings):
    correction, suite, spec = demo_inputs()
    with client_for(settings) as client:
        recorded = client.post("/v1/learning/corrections", json=correction.model_dump()).json()
        correction_url = f"/v1/learning/corrections/{recorded['id']}"
        assert (
            client.post(
                correction_url + "/review", json={"digest": "0" * 64, "reviewer": "reviewer"}
            ).status_code
            == 409
        )
        assert (
            client.post(
                correction_url + "/review",
                json={"digest": recorded["digest"], "reviewer": "reviewer"},
            ).status_code
            == 200
        )
        capability = client.post(
            "/v1/learning/capabilities",
            json={
                "name": "quoting",
                "workflow": correction.workflow,
                "correction_ids": [recorded["id"]],
            },
        ).json()
        base = f"/v1/learning/capabilities/{capability['id']}"
        request = {"name": "quoting", "workflow": correction.workflow, "scope": correction.scope}
        preview = client.post(base + "/preview", json=request)
        assert preview.status_code == 200 and len(preview.json()["lessons"]) == 1
        assert preview.json()["status"] == "draft"
        assert (
            client.post(base + "/preview", json={**request, "name": "another"}).status_code == 422
        )
        assert (
            client.post(base + "/preview", json={**request, "scope": {"site": "*"}}).status_code
            == 422
        )
        # A preview does not activate guidance.
        assert client.post("/v1/learning/context", json=request).status_code == 404

        export = client.get(base + "/export")
        assert export.status_code == 200 and export.headers["cache-control"] == "no-store"
        assert "attachment" in export.headers["content-disposition"]
        with zipfile.ZipFile(io.BytesIO(export.content)) as archive:
            assert set(archive.namelist()) == {
                "bundle.json",
                "runtime.py",
                "LICENSE",
                "sft.jsonl",
                "dpo.jsonl",
                "regressions.jsonl",
                "README.md",
                "SHA256SUMS",
            }
            assert json.loads(archive.read("bundle.json"))["digest"] == capability["digest"]
            for line in archive.read("SHA256SUMS").decode().splitlines():
                digest, filename = line.split("  ")
                assert hashlib.sha256(archive.read(filename)).hexdigest() == digest
        events = client.get(f"/v1/learning/events/{capability['id']}").json()
        assert events[-1]["action"] == "exported"

        service = LearningService(settings)
        report = service.save_report(
            capability["id"], compare(capability, suite, spec, completer=simulated_completion)
        )
        listing = client.get("/v1/learning/reports")
        assert listing.json() == [report]
        assert listing.headers["cache-control"] == "no-store"
        assert client.get(f"/v1/learning/reports/{report['id']}").json() == report
        assert report["gate_passed"] and not report["activation_eligible"]
        # Browser activation uses the existing evidence gate; fixture evidence never qualifies.
        assert (
            client.post(
                base + "/activate",
                json={
                    "digest": capability["digest"],
                    "report_id": report["id"],
                    "reviewer": "reviewer",
                },
            ).status_code
            == 409
        )
        assert client.get(base).json()["status"] == "draft"


def test_download_rejects_corrupt_bundle(settings):
    correction, _, _ = demo_inputs()
    with client_for(settings) as client:
        service = LearningService(settings)
        from faraday_compute.learning_models import CapabilitySpec, Review

        record = service.record(correction)
        service.review(record["id"], Review(digest=record["digest"], reviewer="reviewer"))
        capability = service.build(
            CapabilitySpec(
                name="quoting", workflow=correction.workflow, correction_ids=[record["id"]]
            )
        )
        with service.store.connection() as db:
            capability["content"]["lessons"][0]["lesson"] = "tampered"
            db.execute(
                "UPDATE capabilities SET body=? WHERE id=?",
                (json.dumps(capability), capability["id"]),
            )
        assert client.get(f"/v1/learning/capabilities/{capability['id']}/export").status_code == 422


def test_studio_bundles_brand_asset_without_external_dependencies(settings):
    with TestClient(create_app(replace(settings, context=""))) as client:
        page = client.get("/studio/")
        assert page.status_code == 200, page.text
        assert "/studio/faraday-logo.svg" in page.text
        assert 'src="https://' not in page.text and 'href="https://' not in page.text
        logo = client.get("/studio/faraday-logo.svg")
        assert logo.status_code == 200 and 'aria-label="Faraday"' in logo.text
        assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
