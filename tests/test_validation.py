import pytest
from fastapi.testclient import TestClient

from faraday_compute.api import create_app
from faraday_compute.validation import validation_details


def selection():
    return {
        "source_target": "reference",
        "targets": [
            {"name": "reference", "provider": "together", "model": "first", "model_revision": "v1"},
            {
                "name": "candidate",
                "provider": "custom",
                "model": "second",
                "model_revision": "v2",
                "base_url": "http://127.0.0.1:9001/v1",
                "api_key_env": "LOCAL_KEY",
            },
        ],
    }


@pytest.mark.parametrize("problem", ["missing", "extra", "number", "url", "provider", "nested"])
def test_validation_never_echoes_submitted_values(settings, problem):
    canary = "sensitive-canary-never-in-response"
    request = selection()
    request["targets"][0]["model"] = canary
    if problem == "missing":
        del request["targets"][0]["model_revision"]
    elif problem == "extra":
        request[canary] = canary
    elif problem == "number":
        request["max_tokens"] = canary
    elif problem == "url":
        request["targets"][1]["base_url"] = f"https://{canary}:key@model.example/v1"
    elif problem == "provider":
        request["targets"][1]["provider"] = canary
    elif problem == "nested":
        request["targets"][1] = [canary]
    with TestClient(
        create_app(settings), headers={"Authorization": f"Bearer {settings.token}"}
    ) as client:
        response = client.post("/v1/providers/configuration", json=request)
        assert response.status_code == 422 and response.headers["cache-control"] == "no-store"
        assert canary not in response.text
        assert "input_value" not in response.text and "pydantic" not in response.text
        assert all(set(item) == {"loc", "msg", "type"} for item in response.json()["detail"])


def test_duplicate_names_point_to_editable_field_and_nested_errors_are_clean(settings):
    request = selection()
    request["targets"][1]["name"] = "reference"
    with TestClient(
        create_app(settings), headers={"Authorization": f"Bearer {settings.token}"}
    ) as client:
        duplicate = client.post("/v1/providers/configuration", json=request)
        assert duplicate.json()["detail"][0] == {
            "loc": ["targets", 1, "name"],
            "type": "duplicate_target",
            "msg": "Each model needs a unique report name.",
        }
        request["targets"][1] = {**request["targets"][0], "name": "candidate"}
        duplicate_endpoint = client.post("/v1/providers/configuration", json=request)
        assert duplicate_endpoint.status_code == 422
        assert "distinct model endpoints" in duplicate_endpoint.json()["detail"][0]["msg"]
        assert "input" not in duplicate_endpoint.json()["detail"][0]


def test_bad_json_and_authentication_boundaries(settings):
    with TestClient(create_app(settings)) as client:
        assert client.post("/v1/providers/configuration", json=selection()).status_code == 401
        client.headers["Authorization"] = f"Bearer {settings.token}"
        response = client.post(
            "/v1/providers/configuration",
            content='{"private-canary": broken',
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 422 and "private-canary" not in response.text
        assert response.json()["detail"][0]["msg"] == "Use valid JSON."
        assert client.get("/v1/plans/absent").status_code == 404


def test_unrecognized_validator_details_and_extra_field_names_are_redacted_and_bounded():
    canary = "private-canary"
    errors = [
        {
            "type": canary,
            "loc": ("body", "model", canary),
            "msg": canary,
            "ctx": {"error": ValueError(canary)},
            "input": canary,
            "url": canary,
        }
    ] * 30
    details = validation_details(errors, {"model"})
    assert len(details) == 20 and canary not in str(details)
    assert details[0]["loc"] == ["model", "field"]
