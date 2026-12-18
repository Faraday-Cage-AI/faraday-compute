import copy
import io
import json
import zipfile
from dataclasses import replace

import pytest
from db_faults import add_fault
from fastapi.testclient import TestClient
from test_environments import benchmark as benchmark
from test_trace_credentials import specification
from test_trace_environments import build_request
from test_trace_environments import inbox as inbox
from test_traces import withdraw
from test_training_drafts import choice, planning
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.db import DatabaseUnavailable
from faraday_compute.environment_demo import example
from faraday_compute.environment_models import EnvironmentBenchmark, EnvironmentSpec
from faraday_compute.environment_runs import ComparisonRuns
from faraday_compute.environment_service import EnvironmentService
from faraday_compute.source_eligibility import SourceBlocked, SourceEligibility
from faraday_compute.source_impact import trace_impact
from faraday_compute.training_draft_models import TrainingDraftCreate, TrainingDraftUpdate
from faraday_compute.training_drafts import TrainingDrafts
from faraday_compute.training_inputs import TrainingInputs


@pytest.fixture
def environment(inbox, settings):
    _, builder, _, selection = inbox
    manifest = builder.build(build_request(selection, builder.preview(selection)))
    return EnvironmentService(settings), manifest, None, None


@pytest.fixture
def pipeline(environment, service, training):
    env, manifest, _, _ = environment
    drafts = TrainingDrafts(service.settings, service)
    spec = choice({"environments": manifest})
    draft = drafts.create(TrainingDraftCreate(spec=spec))
    plan = drafts.plan(draft["id"], planning(draft, training))
    return env, manifest, drafts, draft, plan


def revoke(inbox):
    traces, _, records, _ = inbox
    return traces.revoke(records[0]["id"], withdraw(records[0]))


def test_queued_comparison_rechecks_withdrawal_and_running_stops_before_next_call(
    benchmark, inbox, monkeypatch
):
    from threading import Event

    from test_environment_runs import finished, submit

    service, manifest, calls, _ = benchmark
    entered, release = Event(), Event()
    complete = service.inference.complete

    def paused(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return complete(*args, **kwargs)

    monkeypatch.setattr(service.inference, "complete", paused)
    worker = ComparisonRuns(service)
    worker.start()
    try:
        first = submit(worker, manifest)
        assert entered.wait(3)
        second = submit(worker, manifest)
        revoke(inbox)
        release.set()
        first = finished(service, first["id"])
        second = finished(service, second["id"])
        assert first["execution"]["reason"] == "source_permission_blocked"
        assert first["execution"]["issues"][0]["code"] == "source_permission_changed"
        assert len(calls) == 1 and first["request_accounting"]["completed"] == 1
        assert second["status"] == "blocked" and not second["request_ids"]
        assert second["execution"]["issues"][0]["code"] == "source_permission_changed"
    finally:
        release.set()
        worker.close()


def test_withdrawal_blocks_existing_copies_drafts_packages_and_job_authorization(
    pipeline, inbox, service, driver, training
):
    env, manifest, drafts, draft, plan = pipeline
    assert env.detail(manifest["id"])["source_eligibility"]["state"] == "eligible"
    package = TrainingInputs(service).package(plan["id"])
    service.approve(plan["id"], plan["digest"])
    revoke(inbox)
    assert env.artifacts.load("environments", manifest["id"]) == manifest
    assert zipfile.ZipFile(io.BytesIO(package)).read("training.jsonl")
    assert "withdrawn" in drafts.get(draft["id"])["missing"][0]
    blocked = env.detail(manifest["id"])["source_eligibility"]
    assert not blocked["usable"] and any(t["state"] == "withdrawn" for t in blocked["traces"])
    operations = [
        lambda: env.verify(manifest["id"]),
        lambda: env.plan(manifest["id"], EnvironmentBenchmark(models=["missing"])),
        lambda: drafts.create(TrainingDraftCreate(spec=choice({"environments": manifest}))),
        lambda: drafts.update(
            draft["id"],
            TrainingDraftUpdate(
                expected_digest=draft["digest"],
                spec=choice({"environments": manifest}, name="revised"),
            ),
        ),
        lambda: TrainingInputs(service).package(plan["id"]),
        lambda: service.approve(plan["id"], plan["digest"]),
        lambda: service.apply(plan["id"]),
    ]
    for operation in operations:
        with pytest.raises(SourceBlocked):
            operation()
    assert driver.applies == 0 and service.get(plan["id"])["status"] == "approved"


@pytest.mark.parametrize("change", ["expiry", "receipt", "review", "owner", "missing"])
def test_current_source_gate_fails_closed_without_cleanup_worker(environment, inbox, change):
    env, manifest, _, _ = environment
    traces, _, records, _ = inbox
    with traces.store.connection() as db:
        if change == "expiry":
            db.execute("UPDATE traces SET expires_at='2000-01-01' WHERE id=?", (records[0]["id"],))
        elif change == "receipt":
            db.execute("DELETE FROM trace_exports")
        elif change == "review":
            db.execute("UPDATE traces SET review='{}' WHERE id=?", (records[0]["id"],))
        elif change == "owner":
            db.execute("UPDATE trace_owner SET tenant='other'")
        else:
            db.execute("DELETE FROM traces WHERE id=?", (records[0]["id"],))
    assert not env.eligibility.inspect(manifest)["usable"]
    with pytest.raises(SourceBlocked):
        env.verify(manifest["id"])


def test_unknown_source_link_and_independent_import_are_distinct(environment, settings):
    env, manifest, _, _ = environment
    altered = copy.deepcopy(manifest)
    altered.pop("trace_source")
    assert not env.eligibility.inspect(altered)["usable"]
    altered = copy.deepcopy(manifest)
    altered["trace_source"]["reviews"][0]["review_digest"] = "a" * 64
    assert not env.eligibility.inspect(altered)["usable"]
    spec, content = example(settings.tenant)
    independent = env.create(spec, content)
    assert env.detail(independent["id"])["source_eligibility"]["state"] == "independent"
    assert env.verify(independent["id"])["passed"]


def test_export_import_reconnects_original_receipt_and_cli(inbox, settings, tmp_path, monkeypatch):
    traces, builder, records, selection = inbox
    receipt = traces.export(selection)
    archive = zipfile.ZipFile(io.BytesIO(traces.download(receipt["id"])))
    spec = EnvironmentSpec.model_validate_json(archive.read("environment.json"))
    content = archive.read("tasks.jsonl").decode()
    env = EnvironmentService(settings)
    with pytest.raises(ValueError, match="export ID"):
        env.create(spec, content)
    manifest = env.create(spec, content, receipt["id"])
    assert manifest["id"] == builder.preview(selection)["environment_id"]
    assert env.eligibility.require(manifest)["state"] == "eligible"
    with pytest.raises(ValueError):
        env.create(
            spec, content.replace(records[0]["review"]["expected"], "changed"), receipt["id"]
        )
    (tmp_path / "environment.json").write_text(spec.model_dump_json())
    (tmp_path / "tasks.jsonl").write_text(content)
    monkeypatch.setenv("FARADAY_DATA_DIR", str(settings.data_dir))
    result = CliRunner().invoke(
        app,
        [
            "env",
            "build",
            str(tmp_path / "environment.json"),
            str(tmp_path / "tasks.jsonl"),
            "--trace-export",
            receipt["id"],
        ],
    )
    assert result.exit_code == 0, result.output
    assert manifest["id"] in result.output
    revoke(inbox)
    with pytest.raises(ValueError):
        env.create(spec, content, receipt["id"])


def test_withdrawal_during_preflight_prevents_cluster_apply(
    pipeline, inbox, service, driver, monkeypatch
):
    *_, plan = pipeline
    service.approve(plan["id"], plan["digest"])
    monkeypatch.setattr(driver, "preflight", lambda _: revoke(inbox))
    with pytest.raises(SourceBlocked):
        service.apply(plan["id"])
    assert driver.applies == 0 and service.get(plan["id"])["status"] == "approved"


def test_authorized_job_is_not_claimed_cancelled_or_replayed(
    pipeline, inbox, service, driver, monkeypatch
):
    *_, plan = pipeline
    service.approve(plan["id"], plan["digest"])
    apply = driver.apply

    def during_apply(p):
        revoke(inbox)
        apply(p)

    monkeypatch.setattr(driver, "apply", during_apply)
    assert service.apply(plan["id"])["status"] == "submitted"
    assert service.apply(plan["id"])["status"] == "submitted" and driver.applies == 1
    impact = trace_impact(service.eligibility, inbox[2][0]["id"])
    assert impact["job_plans"][0]["requires_run_review"]


def test_benchmark_withdrawal_stops_next_dispatch(benchmark, inbox, monkeypatch):
    env, manifest, calls, _ = benchmark
    complete = env.inference.complete

    def during_call(*args):
        response = complete(*args)
        revoke(inbox)
        return response

    monkeypatch.setattr(env.inference, "complete", during_call)
    report = env.run(
        manifest["id"],
        EnvironmentBenchmark(
            protocol="json_actions", models=["baseline", "candidate"], max_cases=2
        ),
    )
    assert len(calls) == report["responses_received"] == len(report["request_ids"]) == 1
    assert report["status"] == "stopped"
    assert report["cases"][0]["status"] == "source_permission_blocked"


def test_evaluation_and_provenance_free_training_cannot_reuse_managed_path(
    pipeline, inbox, service, training, evaluation, driver
):
    _, manifest, _, _, original = pipeline
    direct = service.create(type(training).model_validate(original["spec"]))
    ev = service.create(
        evaluation.model_copy(
            update={
                "dataset_path": f"/datasets/{manifest['id']}/test.eval.jsonl",
                "dataset_sha256": manifest["files"]["test.eval.jsonl"],
            }
        )
    )
    for p in [direct, ev]:
        service.approve(p["id"], p["digest"])
    revoke(inbox)
    for p in [direct, ev]:
        with pytest.raises(SourceBlocked):
            service.apply(p["id"])
    assert driver.applies == 0


def test_authenticated_impact_and_downloads_reflect_withdrawal(pipeline, inbox, settings, service):
    env, manifest, _, draft, plan = pipeline
    trace_id = inbox[2][0]["id"]
    # Build audit may be absent after a crash. Inventory must still find the package.
    with service.store.connection() as db:
        db.execute("DELETE FROM trace_events WHERE action='environment_built'")
    with TestClient(create_app(settings)) as client:
        assert client.get(f"/v1/traces/{trace_id}/impact").status_code == 401
        credential = inbox[0].credentials.issue(specification(), "test-operator")
        assert (
            client.get(
                f"/v1/traces/{trace_id}/impact",
                headers={"Authorization": f"Bearer {credential['token']}"},
            ).status_code
            == 403
        )
        client.headers["Authorization"] = f"Bearer {settings.token}"
        path = f"/v1/data/artifacts/environments/{manifest['id']}/files/train.sft.jsonl"
        assert client.get(path).status_code == 200
        assert any(
            e["action"] == "artifact_download_authorized" for e in inbox[0].get(trace_id)["events"]
        )
        revoke(inbox)
        assert client.get(path).status_code == 409
        assert client.get(f"/v1/plans/{plan['id']}/manifests").status_code == 409
        assert (
            client.get(f"/v1/plans/{plan['id']}/manifests?foundation_only=true").status_code == 200
        )
        assert not client.get(f"/v1/plans/{plan['id']}").json()["source_eligibility"]["usable"]
        impact = client.get(f"/v1/traces/{trace_id}/impact").json()
        assert not impact["source_usable"] and not impact["truncated"] and not impact["errors"]
        assert [e["id"] for e in impact["environments"]] == [manifest["id"]]
        assert [d["id"] for d in impact["learning_drafts"]] == [draft["id"]]
        assert impact["job_plans"][0]["id"] == plan["id"]
        assert manifest["trace_source"]["export_id"] in impact["export_ids"]
        assert "unreviewed-original-canary" not in json.dumps(impact)
    assert trace_impact(env.eligibility, trace_id, limit=0)["truncated"]
    wrong = SourceEligibility(replace(settings, tenant="other"), service.store)
    with pytest.raises(KeyError):
        trace_impact(wrong, trace_id)


def test_download_audit_failure_does_not_release_source_data(environment, settings, inbox):
    _, manifest, _, _ = environment
    with inbox[0].store.connection() as db:
        add_fault(
            db,
            "fail_download",
            "trace_events",
            "private-audit-canary",
            "artifact_download_authorized",
        )
    with TestClient(create_app(settings)) as client:
        response = client.get(
            f"/v1/data/artifacts/environments/{manifest['id']}/files/train.sft.jsonl",
            headers={"Authorization": f"Bearer {settings.token}"},
        )
        assert response.status_code == 503
        assert "private-audit-canary" not in response.text
    assert not any(
        e["action"] == "artifact_download_authorized"
        for e in inbox[0].get(inbox[2][0]["id"])["events"]
    )


def test_source_storage_failure_stops_benchmark_before_any_call(benchmark, monkeypatch):
    env, manifest, calls, _ = benchmark

    def unavailable(*_):
        raise DatabaseUnavailable("private-storage-canary")

    monkeypatch.setattr(env.eligibility, "_inspect", unavailable)
    assert env.detail(manifest["id"])["source_eligibility"]["state"] == "unavailable"
    with pytest.raises(SourceBlocked, match="cannot be checked"):
        env.run(manifest["id"], EnvironmentBenchmark(models=["baseline"]))
    assert not calls and not env.reports()


def test_impact_reports_unreadable_packages_and_receipts(environment, inbox):
    env, manifest, _, _ = environment
    (env.artifacts.directory / "environments" / "invalid-copy").mkdir()
    with inbox[0].store.connection() as db:
        db.execute("UPDATE trace_exports SET trace_ids='{}'")
    result = trace_impact(env.eligibility, inbox[2][0]["id"])
    assert len(result["errors"]) == 2
    assert result["environments"][0]["id"] == manifest["id"]
    assert not result["environments"][0]["source_eligibility"]["usable"]


def test_missing_managed_package_cannot_turn_an_approved_direct_job_into_unlinked_data(
    pipeline, inbox, service, training, driver
):
    env, manifest, _, _, original = pipeline
    direct = service.create(type(training).model_validate(original["spec"]))
    service.approve(direct["id"], direct["digest"])
    revoke(inbox)
    folder = env.artifacts._folder("environments", manifest["id"])
    folder.rename(folder.with_name("offline-copy"))
    with pytest.raises(SourceBlocked, match="unavailable"):
        service.apply(direct["id"])
    with pytest.raises(SourceBlocked, match="unavailable"):
        service.approve(direct["id"], direct["digest"])
    assert driver.applies == 0 and service.get(direct["id"])["status"] == "approved"

    impact = trace_impact(env.eligibility, inbox[2][0]["id"])
    assert impact["errors"] and not impact["environments"]
    assert direct["id"] in {p["id"] for p in impact["job_plans"]}
