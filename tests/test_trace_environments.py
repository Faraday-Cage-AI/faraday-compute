import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from fastapi.testclient import TestClient
from test_traces import capture, review, selection, withdraw
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.environment_data import EnvironmentStore, training_rows
from faraday_compute.environment_demo import example
from faraday_compute.store import Conflict
from faraday_compute.trace_environments import TraceEnvironments
from faraday_compute.trace_models import TraceEnvironmentBuild
from faraday_compute.traces import TraceService


@pytest.fixture
def inbox(settings):
    traces = TraceService(settings)
    _, content = example(settings.tenant)
    records = []
    for task in map(json.loads, content.splitlines()):
        record = traces.record(
            capture(
                content={
                    "input": task["input"],
                    "output": "unreviewed-original-canary",
                    "calls": task["calls"],
                }
            )
        )
        records.append(
            traces.review(
                record["id"],
                review(
                    record,
                    group=task["group"],
                    expected=task["expected"],
                    review_ref=task["review_ref"],
                ),
                actor="reviewer@example.test",
            )
        )
    artifacts = EnvironmentStore(settings.data_dir / settings.tenant / "sources")
    return traces, TraceEnvironments(traces, artifacts), records, selection(*records)


def build_request(spec, plan, **changes):
    return TraceEnvironmentBuild.model_validate(
        {
            **spec.model_dump(),
            "approved_plan": plan["digest"],
            "acknowledge_copy": True,
            **changes,
        }
    )


def test_new_feedback_preview_keeps_old_partitions_and_rechecks_withdrawal(inbox):
    traces, service, records, spec = inbox
    original = service.build(build_request(spec, service.preview(spec)))
    identifier = original["id"]
    assert service.updates(identifier)["plan"] is None

    def add(prompt):
        row = traces.record(capture(content={"input": prompt, "output": "unreviewed"}))
        return traces.review(row["id"], review(row, group="next-group", expected="corrected"))

    add(records[0]["body"]["content"]["input"])
    add("duplicate input")
    add("DUPLICATE  input")
    new = add("a new eligible request")
    suggestion = service.updates(identifier)
    assert suggestion["duplicates"] == 3 and suggestion["added"] == 1
    assert suggestion["plan"]["task_count"] == len(records) + 1
    assert "a new eligible request" not in json.dumps(suggestion)
    assert "corrected" not in json.dumps(suggestion)
    updated_spec = type(spec).model_validate(suggestion["plan"]["selection"])
    request = build_request(updated_spec, suggestion["plan"])
    newer = service.build(request)
    assert newer["id"] != identifier

    def task_ids(env, split):
        return {t["id"] for t in service.artifacts.tasks(env, split)}

    for split in ("train", "dev", "test"):
        assert task_ids(identifier, split) <= task_ids(newer["id"], split)
    assert service.updates(newer["id"])["added"] == 0
    traces.revoke(new["id"], withdraw(new))
    with pytest.raises(Conflict):
        service.updates(newer["id"])
    with pytest.raises(Conflict):
        service.build(request)


def test_preview_then_build_preserves_review_provenance_and_training_boundaries(inbox):
    traces, service, records, spec = inbox
    before = sum(len(record["events"]) for record in records)
    plan = service.preview(spec)
    assert plan["ready"] and plan["counts"] == {"train": 32, "dev": 10, "test": 18}
    assert plan["model_requests"] == 0 and plan["policy"] == records[0]["body"]["consent"]["policy"]
    assert "unreviewed-original-canary" not in json.dumps(plan)
    assert records[0]["body"]["content"]["input"] not in json.dumps(plan)
    assert not service.artifacts.directory.exists()
    assert sum(len(traces.get(record["id"])["events"]) for record in records) == before
    reversed_spec = spec.model_copy(update={"trace_ids": list(reversed(spec.trace_ids))})
    assert service.preview(reversed_spec) == plan
    manifest = service.build(build_request(spec, plan), "operator@example.test")
    assert manifest["id"] == plan["environment_id"]
    assert manifest["trace_source"]["export_id"] == plan["export_id"]
    assert manifest["trace_source"]["snapshot_digest"] == plan["snapshot_digest"]
    reviews = {row["trace_id"]: row for row in manifest["trace_source"]["reviews"]}
    assert reviews[records[0]["id"]]["review_digest"] == records[0]["review"]["review_digest"]
    assert reviews[records[0]["id"]]["reviewed_by"] == "reviewer@example.test"
    assert service.artifacts.verify_replay(manifest["id"])["checked"] == 60
    folder = service.artifacts._folder("environments", manifest["id"])
    rows = training_rows(
        [json.loads(line) for line in (folder / "train.grpo.jsonl").read_text().splitlines()]
    )
    assert len(rows) == 32
    groups = {
        split: {task["group"] for task in service.artifacts.tasks(manifest["id"], split)}
        for split in ("train", "dev", "test")
    }
    assert not groups["train"] & (groups["dev"] | groups["test"])
    assert not groups["dev"] & groups["test"]
    assert "unreviewed-original-canary" not in (folder / "train.sft.jsonl").read_text()
    # Repeated requests reuse both the immutable package and audit receipts.
    assert service.build(build_request(spec, plan))["id"] == manifest["id"]
    record = traces.get(records[0]["id"])
    assert [e["action"] for e in record["events"]].count("exported") == 1
    built = [e for e in record["events"] if e["action"] == "environment_built"]
    assert len(built) == 1 and built[0]["actor"] == "operator@example.test"


def test_insufficient_groups_get_actionable_preview_without_package_or_export(inbox):
    traces, service, records, _ = inbox
    spec = selection(records[0])
    plan = service.preview(spec)
    assert not plan["ready"] and len(plan["blockers"]) == 2
    assert sum(plan["counts"].values()) == 1
    with pytest.raises(Conflict, match="independent groups"):
        service.build(build_request(spec, plan))
    assert not service.artifacts.directory.exists()
    assert not traces.get(records[0]["id"])["export_ids"]


@pytest.mark.parametrize(
    "change", ["withdrawn", "expired", "corrupt-review", "different-selection", "different-name"]
)
def test_stale_preview_cannot_publish_a_changed_or_ineligible_selection(inbox, change):
    traces, service, records, spec = inbox
    plan = service.preview(spec)
    if change == "withdrawn":
        traces.revoke(records[0]["id"], withdraw(records[0]))
    elif change == "expired":
        with traces.store.connection() as db:
            db.execute("UPDATE traces SET expires_at='2000-01-01' WHERE id=?", (records[0]["id"],))
    elif change == "corrupt-review":
        with traces.store.connection() as db:
            db.execute(
                "UPDATE traces SET review=? WHERE id=?",
                ('{"review_digest":"bad"}', records[0]["id"]),
            )
    elif change == "different-selection":
        spec = selection(*records[1:])
    else:
        spec = spec.model_copy(update={"name": "another-name"})
    with pytest.raises(Conflict):
        service.build(build_request(spec, plan))
    assert not service.artifacts.directory.exists()


@pytest.mark.parametrize(
    "change", ["workflow", "policy", "metric", "duplicate-input", "evaluation-only"]
)
def test_preview_rejects_mixed_or_unapproved_data_boundaries(inbox, change):
    traces, service, records, _ = inbox
    body = capture().model_dump()
    body["content"]["input"] = "Another unique input"
    if change == "workflow":
        body["workflow"] = "other-workflow"
    elif change == "policy":
        body["consent"]["policy"]["rights_ref"] = "Another approval"
    elif change == "evaluation-only":
        body["consent"]["policy"]["allowed_uses"] = ["evaluation"]
    elif change == "duplicate-input":
        body["content"]["input"] = records[0]["body"]["content"]["input"].upper()
    other = traces.record(type(capture()).model_validate(body))
    other = traces.review(
        other["id"],
        review(
            other,
            expected='"reviewed"' if change == "metric" else "reviewed",
            metric="json_match" if change == "metric" else "exact_match",
        ),
    )
    with pytest.raises(ValueError):
        service.preview(selection(*records, other))
    assert not service.artifacts.directory.exists()


def test_revocation_between_export_receipt_and_publication_stops_new_copy(inbox, monkeypatch):
    traces, service, records, spec = inbox
    plan = service.preview(spec)
    original = traces._register_export

    def expire_before_publication(db, *args):
        result = original(db, *args)
        db.execute("UPDATE traces SET expires_at='2000-01-01' WHERE id=?", (records[0]["id"],))
        return result

    monkeypatch.setattr(traces, "_register_export", expire_before_publication)
    with pytest.raises(Conflict, match="unexpired"):
        service.build(build_request(spec, plan))
    assert not service.artifacts.directory.exists()
    assert traces.get(records[0]["id"])["export_ids"] == [plan["export_id"]]


def test_publish_serializes_with_revocation_and_retains_separate_copy(inbox, monkeypatch):
    traces, service, records, spec = inbox
    plan = service.preview(spec)
    entered, release, revoking = Event(), Event(), Event()
    write = service.artifacts._write

    def held(*args):
        entered.set()
        assert release.wait(3)
        return write(*args)

    def revoke():
        revoking.set()
        return traces.revoke(records[0]["id"], withdraw(records[0]))

    monkeypatch.setattr(service.artifacts, "_write", held)
    with ThreadPoolExecutor(max_workers=2) as pool:
        building = pool.submit(service.build, build_request(spec, plan))
        assert entered.wait(2)
        revoked = pool.submit(revoke)
        assert revoking.wait(1)
        try:
            assert not revoked.done()
        finally:
            release.set()
        manifest = building.result()
        assert revoked.result()["status"] == "revoked"
    assert (
        service.artifacts.load("environments", manifest["id"])["trace_source"]["retention"]
        == "separate-copy"
    )
    with pytest.raises(Conflict):
        service.build(build_request(spec, plan))


def test_audit_failure_after_publish_keeps_source_receipt_and_retry_repairs_audit(inbox, settings):
    traces, service, records, spec = inbox
    plan = service.preview(spec)
    with traces.store.connection() as db:
        db.execute("""CREATE TRIGGER fail_build_audit BEFORE INSERT ON trace_events
            WHEN NEW.action='environment_built'
            BEGIN SELECT RAISE(ABORT,'private-failure-canary'); END""")
    with TestClient(create_app(settings)) as client:
        client.headers["Authorization"] = f"Bearer {settings.token}"
        response = client.post(
            "/v1/traces/environments", json=build_request(spec, plan).model_dump(mode="json")
        )
        assert response.status_code == 503 and "private-failure-canary" not in response.text
    manifest = service.artifacts.load("environments", plan["environment_id"])
    assert manifest["trace_source"]["export_id"] in traces.get(records[0]["id"])["export_ids"]
    with traces.store.connection() as db:
        db.execute("DROP TRIGGER fail_build_audit")
    service.build(build_request(spec, plan))
    assert (
        len(
            [
                e
                for e in traces.get(records[0]["id"])["events"]
                if e["action"] == "environment_built"
            ]
        )
        == 1
    )


def test_api_auth_copy_ack_and_cli_use_the_same_preview_and_build(
    inbox, settings, monkeypatch, tmp_path
):
    traces, service, _, spec = inbox
    plan = service.preview(spec)
    with TestClient(create_app(settings)) as client:
        assert (
            client.post(
                "/v1/traces/environment-plan", json=spec.model_dump(mode="json")
            ).status_code
            == 401
        )
        client.headers["Authorization"] = f"Bearer {settings.token}"
        preview = client.post("/v1/traces/environment-plan", json=spec.model_dump(mode="json"))
        assert preview.status_code == 200 and preview.headers["cache-control"] == "no-store"
        assert preview.json() == plan
        body = build_request(spec, plan).model_dump(mode="json")
        for bad in [False, 1, "true", None]:
            assert (
                client.post(
                    "/v1/traces/environments", json={**body, "acknowledge_copy": bad}
                ).status_code
                == 422
            )
        response = client.post("/v1/traces/environments", json=body)
        assert response.status_code == 201 and response.json()["id"] == plan["environment_id"]
    monkeypatch.setenv("FARADAY_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("FARADAY_TENANT", settings.tenant)
    file = tmp_path / "selection.json"
    file.write_text(spec.model_dump_json())
    runner = CliRunner()
    result = runner.invoke(app, ["trace", "environment-plan", str(file)])
    assert result.exit_code == 0 and json.loads(result.stdout)["digest"] == plan["digest"]
    args = ["trace", "environment-build", str(file), "--approved-plan", plan["digest"]]
    assert runner.invoke(app, args).exit_code == 1
    result = runner.invoke(app, [*args, "--acknowledge-copy"])
    assert result.exit_code == 0 and json.loads(result.stdout)["id"] == plan["environment_id"]
