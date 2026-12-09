"""Public examples must survive the same authentication and parsers as applications."""

import json
from copy import deepcopy
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from test_trace_outcomes import credential

from faraday_compute.api import create_app
from faraday_compute.trace_models import TraceCapture
from faraday_compute.traces import TraceService

ROUTES = {
    "/v1/traces": ("TraceCapture", 65536),
    "/v1/trace-outcomes": ("TraceOutcome", 16384),
    "/v1/data/imports": ("UploadSource", 2097152),
    "/v1/environments/imports": ("EnvironmentImport", 2097152),
}


def examples(document, path):
    return document["paths"][path]["post"]["requestBody"]["content"]["application/json"]["examples"]


def test_openapi_describes_manual_requests_and_resolves_every_reference(settings):
    app = create_app(settings)
    document = app.openapi()
    assert app.openapi() is document
    app.openapi_schema = None
    assert app.openapi() == document

    def check(node):
        if isinstance(node, dict):
            if "$ref" in node:
                target = document
                for key in node["$ref"].removeprefix("#/").split("/"):
                    target = target[key]
                assert isinstance(target, dict)
            for value in node.values():
                check(value)
        elif isinstance(node, list):
            for value in node:
                check(value)

    check(document)
    for path, (model, limit) in ROUTES.items():
        operation = document["paths"][path]["post"]
        body = operation["requestBody"]
        assert body["required"]
        assert body["content"]["application/json"]["schema"] == {
            "$ref": f"#/components/schemas/{model}"
        }
        assert operation["x-faraday-max-body-bytes"] == limit
        assert {"401", "403", "413", "422"} <= operation["responses"].keys()
        assert operation["security"] == [{"HTTPBearer": []}]
        schema = document["components"]["schemas"][model]
        assert schema["additionalProperties"] is False and schema["required"]
    assert (
        document["components"]["schemas"]["TraceOutcome"]["properties"]["observed_at"]["format"]
        == "date-time"
    )


def test_every_public_example_imports_and_records_without_model_calls(settings):
    with TestClient(create_app(settings)) as client:
        document = client.get("/openapi.json").json()
        assert settings.token not in json.dumps(document)
        for path in ROUTES:
            assert client.post(path, content="invalid JSON").status_code == 401
        client.headers["Authorization"] = f"Bearer {settings.token}"
        for name, sample in examples(document, "/v1/traces").items():
            response = client.post("/v1/traces", json=sample["value"])
            assert response.status_code == 201, response.text
            assert response.json()["status"] == ("metadata_only" if name == "timing" else "pending")
        for path in ("/v1/trace-outcomes", "/v1/data/imports", "/v1/environments/imports"):
            for sample in examples(document, path).values():
                response = client.post(path, json=sample["value"])
                assert response.status_code == 201, response.text
                if path == "/v1/environments/imports":
                    record = response.json()
                    assert record["counts"] == {"train": 1, "dev": 1, "test": 1}
                    verified = client.post(f"/v1/environments/{record['id']}/verify")
                    assert verified.status_code == 200, verified.text
                    assert verified.json()["passed"]
        assert client.get("/v1/inference/requests").json() == []
        assert client.get("/v1/plans").json() == []


def test_example_scoped_auth_and_exact_retry_identity(settings):
    service = TraceService(settings)
    with TestClient(create_app(settings)) as client:
        document = client.get("/openapi.json").json()
        trace = examples(document, "/v1/traces")["workflow"]["value"]
        outcome = examples(document, "/v1/trace-outcomes")["shipment"]["value"]
        key = credential(service, TraceCapture.model_validate(trace))
        client.headers["Authorization"] = "Bearer " + key["token"]
        assert client.post("/v1/trace-outcomes", json=outcome).status_code == 404
        captured = client.post("/v1/traces", json=trace)
        assert captured.status_code == 201, captured.text
        assert set(captured.json()) == {"id", "trace_id", "status", "digest"}
        assert client.post("/v1/traces", json=trace).json() == captured.json()
        first = client.post("/v1/trace-outcomes", json=outcome)
        assert first.status_code == 201, first.text
        assert client.post("/v1/trace-outcomes", json=outcome).json() == first.json()
        assert (
            client.post("/v1/trace-outcomes", json={**outcome, "value": "success"}).status_code
            == 409
        )
        for path in ("/v1/data/imports", "/v1/environments/imports"):
            assert client.post(path, content="invalid JSON").status_code == 403
        assert client.get("/v1/traces").status_code == 403
        parent = service.get(captured.json()["id"])
        assert len(parent["outcomes"]["items"]) == 1 and parent["status"] == "pending"
        assert parent["review"] is None


@pytest.mark.parametrize("path", ROUTES)
def test_documented_ingestion_limits_and_strict_json(settings, path):
    with TestClient(
        create_app(settings), headers={"Authorization": f"Bearer {settings.token}"}
    ) as c:
        document = c.get("/openapi.json").json()
        payload = deepcopy(next(iter(examples(document, path).values()))["value"])
        bad_bodies = [
            '{"evidence_kind":"customer",' + json.dumps(payload)[1:],
            json.dumps({**payload, "unexpected_secret": "do-not-echo"}),
            '{"private":"do-not-echo","value":NaN}',
            '{"private":"do-not-echo","content":' + "[" * 2000 + "0" + "]" * 2000 + "}",
        ]
        for raw in bad_bodies:
            response = c.post(path, content=raw, headers={"Content-Type": "application/json"})
            assert response.status_code == 422, response.text
            assert "do-not-echo" not in response.text
        response = c.post(path, content=b" " * (ROUTES[path][1] + 1))
        assert response.status_code == 413, response.text
        assert response.headers["cache-control"] == "no-store"


def test_public_schema_never_includes_workspace_identity_or_captured_data(settings):
    settings = replace(settings, tenant="private-canary-workspace")
    with TestClient(create_app(settings)) as client:
        document = client.get("/openapi.json")
        assert document.status_code == 200
        assert settings.tenant not in document.text and settings.token not in document.text
        payload = examples(document.json(), "/v1/traces")["workflow"]["value"]
        payload["consent"]["policy"]["tenant"] = settings.tenant
        payload["content"]["input"] = "private-canary-record"
        saved = client.post(
            "/v1/traces", json=payload, headers={"Authorization": f"Bearer {settings.token}"}
        )
        assert saved.status_code == 201, saved.text
        public = client.get("/openapi.json").text
        assert settings.tenant not in public and "private-canary-record" not in public
