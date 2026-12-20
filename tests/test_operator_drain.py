"""Draining must stop admission without killing or refunding accepted work."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient
from test_inference import config, request
from test_inference import wire as wire
from test_inference_credentials import headers, issue
from test_inference_credentials import setup as setup

from faraday_compute.api import create_app
from faraday_compute.inference import InferenceService
from faraday_compute.operator_drain import REQUEST_GRACE_SECONDS, TERMINATION_GRACE_SECONDS


def test_drain_is_authenticated_idempotent_and_process_local(settings):
    with TestClient(create_app(settings)) as client:
        assert client.post("/v1/operator/drain").status_code == 401
        assert client.get("/livez").status_code == 401
        client.headers["Authorization"] = "Bearer " + settings.token
        assert client.get("/healthz").status_code == 200
        for _ in range(2):
            response = client.post("/v1/operator/drain")
            assert response.status_code == 200 and response.json() == {"status": "draining"}
        assert client.get("/healthz").status_code == 503
        assert client.get("/livez").json() == {"status": "ok"}
        assert client.get("/v1/session").status_code == 200
        denied = client.post("/v1/environments/example", json={})
        assert denied.status_code == 503
        assert denied.headers["X-Faraday-Request-Accepted"] == "false"
        assert client.get("/v1/environments").json()["items"] == []
        assert (
            client.post("/v1/operator/drain", headers={"Authorization": "Bearer wrong"}).status_code
            == 401
        )
    with TestClient(
        create_app(settings), headers={"Authorization": "Bearer " + settings.token}
    ) as restarted:
        assert restarted.get("/healthz").status_code == 200
        assert restarted.post("/v1/environments/example", json={}).status_code == 201


def test_existing_inference_finishes_but_new_work_gets_no_record_or_hold(settings, wire):
    service = InferenceService(settings)
    service.register(config(wire))
    wire["release"].clear()
    try:
        with TestClient(
            create_app(settings), headers={"Authorization": "Bearer " + settings.token}
        ) as client:
            with ThreadPoolExecutor(max_workers=1) as executor:
                active = executor.submit(
                    client.post, "/v1/chat/completions", json=request().model_dump(mode="json")
                )
                assert wire["entered"].wait(3)
                before = service.budgets.get("fixture-budget")
                assert len(service.requests()) == 1
                assert client.post("/v1/operator/drain").status_code == 200
                denied = client.post("/v1/chat/completions", json=request().model_dump(mode="json"))
                assert denied.status_code == 503
                assert len(service.requests()) == 1
                assert service.budgets.get("fixture-budget") == before
                wire["release"].set()
                response = active.result(timeout=5)
                assert response.status_code == 200
                identifier = response.json()["id"]
                assert service.request(identifier)["status"] == "completed"
                assert service.budgets.get("fixture-budget")["held_usd"] == before["held_usd"]
                assert len(wire["requests"]) == 1
    finally:
        wire["release"].set()
        service.close()


def test_application_credentials_cannot_drain_or_read_host_health(setup):
    _, client, _ = setup
    credential = issue(setup)
    for method, path in [("POST", "/v1/operator/drain"), ("GET", "/livez")]:
        assert client.request(method, path, headers=headers(credential)).status_code == 403
    assert client.get("/healthz").status_code == 200


def test_shutdown_budgets_allow_requests_then_controller_cleanup():
    template = json.loads(Path("deploy/porter/helm-overrides.json").read_text())[
        "faraday-compute-web"
    ]
    assert template["strategy"] == "Recreate"
    assert template["terminationGracePeriodSeconds"] == TERMINATION_GRACE_SECONDS
    assert REQUEST_GRACE_SECONDS >= 120 + 65
    assert TERMINATION_GRACE_SECONDS > REQUEST_GRACE_SECONDS + 130 + 5 + 5 + 4


def test_porter_egress_allows_only_dns_and_postgres():
    template = json.loads(Path("deploy/porter/helm-overrides.json").read_text())[
        "faraday-compute-web"
    ]
    isolation = template["networkPolicy"]["isolation"]
    assert isolation["enabled"] and isolation["ingress"] == []
    ports = [
        (port["protocol"], port["port"]) for rule in isolation["egress"] for port in rule["ports"]
    ]
    assert sorted(ports) == [("TCP", 53), ("TCP", 5432), ("UDP", 53)]
    database = isolation["egress"][1]["to"][0]["ipBlock"]
    assert "169.254.169.254/32" in database["except"]
