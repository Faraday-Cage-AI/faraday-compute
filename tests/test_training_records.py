import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.store import Conflict
from faraday_compute.training_records import BenchmarkReceipt, TrainingRecord, TrainingRecords


def receipt(**changes):
    return TrainingRecord.model_validate(
        dict(
            name="synthetic-pilot",
            provider="sagemaker",
            region="us-east-1",
            provider_job_name="synthetic-job",
            completed_at="2026-12-11T18:00:00Z",
            observed_at="2026-12-11T18:01:00Z",
            model="synthetic/model",
            model_revision="revision-1",
            method="sft",
            adapter="lora",
            evidence_kind="synthetic",
            data_permission_ref="Synthetic fixture only",
            task="Synthetic label classification",
            training_dataset_sha256="a" * 64,
            train_examples=35,
            dev_examples=13,
            test_examples=12,
            optimizer_steps=20,
            instance_type="ml.g5.4xlarge",
            accelerator="NVIDIA A10G",
            program_seconds=130.5,
            elapsed_seconds=1101.5,
            billable_seconds=393,
            training_compute_estimate_usd="0.221608",
            price_ref="Synthetic fixture rate",
            artifact_sha256="b" * 64,
            artifact_ref="s3://example-private-bucket/runs/job/output/model.tar.gz",
            evaluation=dict(
                dataset_sha256="c" * 64,
                metric="exact_match",
                total=12,
                baseline_passed=11,
                trained_passed=4,
            ),
            hosting_attempts=2,
            hosting_outcome="capacity_unavailable",
            source_receipt_sha256="d" * 64,
        )
        | changes
    )


def test_reopen_and_concurrent_retry_preserve_one_immutable_cloud_receipt(settings):
    service = TrainingRecords(settings)
    with ThreadPoolExecutor(max_workers=4) as pool:
        records = list(
            pool.map(lambda _: service.create(receipt(), "operator@example.test"), range(4))
        )
    assert records == [records[0]] * 4
    saved = records[0]
    assert TrainingRecords(settings).get(saved["id"]) == saved
    assert service.list()["items"] == [saved]
    assert saved["imported_by"] == "operator@example.test"
    assert not any(
        saved[k]
        for k in [
            "controller_managed",
            "serving_available",
            "release_eligible",
            "files_verified_now",
        ]
    )
    with pytest.raises(Conflict, match="different immutable record"):
        service.create(receipt(training_compute_estimate_usd="0.9"))
    assert service.get(saved["id"])["spec"]["training_compute_estimate_usd"] == "0.221608"


def test_tenants_cannot_read_or_overwrite_each_others_records(settings):
    first = TrainingRecords(settings)
    saved = first.create(receipt())
    second = TrainingRecords(replace(settings, tenant="another-company"))
    assert not second.list()["items"]
    with pytest.raises(KeyError):
        second.get(saved["id"])
    other = second.create(receipt())
    assert saved["id"] != other["id"]
    assert first.list()["items"] == [saved]


def test_tampering_is_visible_and_cannot_enable_serving(settings):
    service = TrainingRecords(settings)
    saved = service.create(receipt())
    with service.store.connection() as db:
        body = json.loads(db.execute("SELECT body FROM training_records").fetchone()["body"])
        body["spec"]["evaluation"]["trained_passed"] = 12
        db.execute("UPDATE training_records SET body=?", (json.dumps(body),))
    with pytest.raises(Conflict, match="integrity"):
        service.get(saved["id"])
    with pytest.raises(Conflict, match="integrity"):
        service.create(receipt())
    page = service.list()
    assert not page["items"] and len(page["errors"]) == 1
    assert "spec" not in page["errors"][0]


def test_cursor_pages_do_not_lose_records(settings):
    service = TrainingRecords(settings)
    saved = [service.create(receipt(provider_job_name=f"job-{i}")) for i in range(5)]
    first = service.list(limit=2)
    second = service.list(first["next_cursor"], 2)
    third = service.list(second["next_cursor"], 2)
    assert first["items"] + second["items"] + third["items"] == list(reversed(saved))
    assert third["next_cursor"] is None
    with pytest.raises(ValueError):
        service.list(limit=10000)


@pytest.mark.parametrize(
    "changes",
    [
        {"serving_available": True},
        {"release_eligible": True},
        {"observed_at": "2026-12-10T18:00:00Z"},
        {"completed_at": "2026-12-11T18:00:00"},
        {"program_seconds": 1200},
        {"program_seconds": float("nan")},
        {"training_compute_estimate_usd": "NaN"},
        {"optimizer_steps": True},
        {"artifact_ref": "https://example.test/model"},
        {"hosting_attempts": 0},
        {"test_examples": 11},
        {
            "evaluation": {
                "dataset_sha256": "a" * 64,
                "metric": "exact_match",
                "total": 12,
                "baseline_passed": 11,
                "trained_passed": 12,
                "errors": 1,
            }
        },
    ],
)
def test_import_rejects_contradictions_and_release_claims(changes):
    with pytest.raises(ValidationError):
        receipt(**changes)


def test_api_auth_and_import_never_create_managed_runs_or_endpoints(settings):
    with TestClient(create_app(settings)) as client:
        route = "/v1/training-records"
        body = receipt().model_dump(mode="json")
        assert client.get(route).status_code == 401
        assert client.post(route, json=body).status_code == 401
        client.headers["Authorization"] = f"Bearer {settings.token}"
        response = client.post(route, json=body)
        assert response.status_code == 201, response.text
        saved = response.json()
        assert client.post(route, json=body).json() == saved
        assert client.get(f"{route}/{saved['id']}").json() == saved
        assert client.get(route).json()["items"] == [saved]
        assert client.post(route, json=body | {"release_eligible": True}).status_code == 422
        assert client.post(route, json=body | {"optimizer_steps": 21}).status_code == 409
        assert client.get(f"{route}/{'f' * 32}").status_code == 404
        assert client.get(f"{route}?limit=101").status_code == 422
        assert client.get("/v1/managed-runs").json()["items"] == []
        assert client.get("/v1/inference/endpoints").json() == []
        assert client.get("/v1/plans").json() == []


def test_cli_import_is_durable_without_cloud_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "state"))
    file = tmp_path / "receipt.json"
    file.write_text(receipt().model_dump_json())
    runner = CliRunner()
    result = runner.invoke(app, ["train", "import-record", str(file)])
    assert result.exit_code == 0, result.output
    saved = json.loads(result.output)
    listed = runner.invoke(app, ["train", "records"])
    assert listed.exit_code == 0, listed.output
    assert json.loads(listed.output)["items"] == [saved]


def test_recorded_run_summaries_over_mcp(settings):
    import asyncio

    from test_workspace_mcp import operator, refused, stdio, tool

    saved = TrainingRecords(settings).create(receipt())

    TrainingRecords(settings).measure(
        saved["id"],
        observation(
            worker_http=True,
            earlier_placements=[
                dict(
                    outcome="capacity_unavailable",
                    elapsed_seconds=33,
                    compute_upper_bound_usd="0.03",
                ),
                dict(
                    outcome="worker_startup_failed",
                    elapsed_seconds=310,
                    compute_upper_bound_usd="0.50",
                ),
            ],
        ),
    )

    async def exercise():
        async with stdio(api, settings) as client:
            page = await tool(client, "list_runs", kind="recorded")
            assert not page["truncated"] and page["invalid_records"] == 0
            (item,) = page["items"]
            assert item["id"] == saved["id"]
            assert item["evaluation"]["baseline_passed"] == 11
            assert item["evaluation"]["trained_passed"] == 4
            (linked,) = item["measurements"]
            assert linked["worker_http"]
            assert [a["outcome"] for a in linked["earlier_placements"]] == [
                "capacity_unavailable",
                "worker_startup_failed",
            ]
            assert linked["benchmark"]["precision"] == "int4"
            assert "resource_name" not in linked and "source_receipt_sha256" not in linked
            assert item["hosting_outcome"] == "capacity_unavailable"
            assert item["training_compute_estimate_usd"] == "0.221608"
            assert not item["serving_available"] and not item["release_eligible"]
            assert "s3://" not in json.dumps(page) and "task" not in item
            assert not (await tool(client, "list_runs", kind="recorded", offset=1))["items"]
            await refused(client, "list_runs", kind="recorded", dataset_id="a" * 64)

    with operator(settings) as api:
        asyncio.run(exercise())


def test_recorded_measurements_match_holdout_and_leave_previous_receipts_intact(settings):
    spec = receipt()
    original = spec.evaluation.model_dump()
    assert "benchmarks" not in original
    row = dict(
        variant="trained",
        model=spec.model,
        precision="bf16",
        dataset_sha256=spec.evaluation.dataset_sha256,
        total=12,
        passed=4,
        scope="worker",
        instance_type="ml.g7e.2xlarge",
        gpu_count=1,
        batch_size=4,
        elapsed_seconds=12,
        p50_task_ms=3000,
        p95_task_ms=3800,
        input_tokens=1100,
        output_tokens=121,
        active_compute_estimate_usd="0.014",
    )
    rows = [row, dict(row, variant="packed", precision="int4", passed=5)]

    def with_rows(items):
        return receipt(evaluation={**original, "benchmarks": items})

    saved = TrainingRecords(settings).create(with_rows(rows))
    assert saved["spec"]["evaluation"]["benchmarks"] == rows
    assert not saved["serving_available"]
    for invalid in (
        dict(model="another"),
        dict(total=7),
        dict(passed=5),
        dict(p95_task_ms=2000),
        dict(dataset_sha256="f" * 64),
        dict(variant="packed"),
        dict(variant="reference", passed=13),
    ):
        with pytest.raises(ValidationError):
            with_rows([{**row, **invalid}])
    with pytest.raises(ValidationError, match="Duplicate"):
        with_rows([row, row])


def observation(**changes):
    return BenchmarkReceipt.model_validate(
        dict(
            resource_name="worker-packed",
            source_receipt_sha256="e" * 64,
            parent_artifact_sha256="b" * 64,
            candidate_sha256="b" * 64,
            observed_at="2026-12-11T19:00:00Z",
            compute_seconds=50,
            compute_estimate_usd="0.05",
            cost_basis="billable",
            benchmark=dict(
                variant="packed",
                model="synthetic/model",
                precision="int4",
                dataset_sha256="c" * 64,
                total=12,
                passed=7,
                scope="worker",
                instance_type="ml.g5.8xlarge",
                gpu_count=1,
                batch_size=4,
                elapsed_seconds=20,
                p50_task_ms=4300,
                p95_task_ms=5300,
                input_tokens=1100,
                output_tokens=131,
                active_compute_estimate_usd="0.02",
            ),
        )
        | changes
    )


def test_follow_up_is_separate_repeatable_tenant_scoped_and_detects_corruption(settings):
    service = TrainingRecords(settings)
    original = service.create(receipt())
    key = original["id"]
    event = observation()
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda _: service.measure(key, event), range(3)))
    assert results == [event.model_dump(mode="json")] * 3
    expected = original | dict(measurements=results[:1])
    assert service.get(key) == service.list()["items"][0] == service.create(receipt()) == expected
    with pytest.raises(KeyError):
        TrainingRecords(replace(settings, tenant="other")).measure(key, event)
    for change in [
        dict(compute_seconds=52),
        dict(parent_artifact_sha256="8" * 64),
        dict(candidate_sha256="7" * 64),
        dict(observed_at="2025-07-10T15:33:04Z"),
    ]:
        with pytest.raises(Conflict):
            service.measure(key, observation(**change))
    for change in [
        dict(model="different"),
        dict(total=20),
        dict(passed=13),
        dict(dataset_sha256="f" * 64),
    ]:
        with pytest.raises(Conflict):
            service.measure(key, observation(benchmark=event.benchmark.model_dump() | change))
    with service.store.connection() as db:
        db.execute("UPDATE recorded_measurements SET digest=?", ("f" * 64,))
    assert service.get(key) == original | dict(measurement_error=True)
    with pytest.raises(Conflict, match="integrity"):
        service.measure(key, event)


def test_hosted_reference_api_requires_auth_and_window_without_enabling_serving(settings):
    parent = TrainingRecords(settings).create(receipt())
    url = f"/v1/training-records/{parent['id']}"
    row = observation().benchmark.model_dump() | dict(
        scope="endpoint",
        variant="reference",
        model="synthetic/other",
        precision="bf16",
        gpu_count=4,
    )
    params = dict(
        benchmark=row,
        cost_basis="provision_to_removal",
        startup_seconds=20,
        candidate_sha256="f" * 64,
    )
    for change in [
        dict(worker_http=True),
        dict(startup_seconds=None),
        dict(cost_basis="billable"),
        dict(compute_seconds=21),
        dict(compute_estimate_usd="0.01"),
    ]:
        with pytest.raises(ValidationError):
            observation(**(params | change))
    payload = observation(**params).model_dump(mode="json")
    with TestClient(create_app(settings)) as client:
        route = url + "/measurements"
        assert client.post(route, json=payload).status_code == 401
        client.headers["Authorization"] = f"Bearer {settings.token}"
        assert client.post(route, json=payload).status_code == 201
        assert client.post(route, json=payload | {"compute_seconds": 120}).status_code == 409
        assert client.get(url).json() == parent | dict(measurements=[payload])
        assert client.get("/v1/inference/endpoints").json() == []
