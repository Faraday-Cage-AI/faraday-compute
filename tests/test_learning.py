import copy
import hashlib
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.data import read_dataset
from faraday_compute.learning import LearningService
from faraday_compute.learning_demo import demo_inputs, simulated_completion
from faraday_compute.learning_models import Activation, CapabilitySpec, Correction, Review
from faraday_compute.portability import compare
from faraday_compute.portable_runtime import matching_lessons, verify_bundle
from faraday_compute.store import Conflict


@pytest.fixture
def learning(settings):
    return LearningService(settings)


def approved(learning, correction=None):
    correction = correction or demo_inputs()[0]
    record = learning.record(correction)
    return learning.review(record["id"], Review(digest=record["digest"], reviewer="test-reviewer"))


def build(learning, records):
    return learning.build(
        CapabilitySpec(
            name="quoting", workflow="quote-review", correction_ids=[row["id"] for row in records]
        )
    )


@pytest.fixture
def capability(learning):
    return build(learning, [approved(learning)])


def test_review_is_digest_bound_and_single_use(learning):
    record = learning.record(demo_inputs()[0])
    with pytest.raises(Conflict, match="approved"):
        build(learning, [record])
    with pytest.raises(Conflict, match="digest"):
        learning.review(record["id"], Review(digest="0" * 64, reviewer="reviewer"))
    assert learning.correction(record["id"])["status"] == "pending"
    review = Review(digest=record["digest"], reviewer="reviewer")

    def attempt():
        try:
            learning.review(record["id"], review)
            return True
        except Conflict:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: attempt(), range(2))) == [False, True]
    assert [event["action"] for event in learning.events(record["id"])] == [
        "correction_recorded",
        "approved",
    ]


def test_rejected_corrections_cannot_be_built(learning):
    record = learning.record(demo_inputs()[0])
    learning.review(
        record["id"], Review(digest=record["digest"], reviewer="reviewer", decision="reject")
    )
    with pytest.raises(Conflict, match="approved"):
        build(learning, [record])


def test_overlapping_revisions_require_explicit_selection(learning):
    original = approved(learning)
    broad = demo_inputs()[0].model_copy(update={"scope": {"customer_class": "approval-required"}})
    replacement = approved(learning, broad)
    with pytest.raises(Conflict, match="overlapping"):
        build(learning, [original, replacement])
    disjoint = approved(learning, broad.model_copy(update={"scope": {"customer_class": "other"}}))
    assert len(build(learning, [original, disjoint])["content"]["lessons"]) == 2


def test_workflow_and_tenant_boundaries(settings, learning):
    foreign = approved(learning, demo_inputs()[0].model_copy(update={"workflow": "other-workflow"}))
    with pytest.raises(Conflict, match="workflow"):
        build(learning, [foreign])
    with pytest.raises(Conflict, match="another tenant"):
        LearningService(replace(settings, tenant="another-customer"))


def test_drafts_are_not_active_and_missing_scope_never_matches(learning, capability):
    with pytest.raises(KeyError):
        learning.context("quoting", "quote-review", demo_inputs()[0].scope)
    assert len(matching_lessons(capability, "quote-review", demo_inputs()[0].scope)) == 1
    assert matching_lessons(capability, "quote-review", {}) == []
    assert (
        matching_lessons(capability, "quote-review", {"customer_class": "approval-required"}) == []
    )
    assert (
        matching_lessons(
            capability,
            "quote-review",
            {"customer_class": "other", "application": "replacement-part"},
        )
        == []
    )
    with pytest.raises(ValueError, match="workflow"):
        matching_lessons(capability, "another-workflow", demo_inputs()[0].scope)


def test_bundle_integrity_and_versioning(learning, capability):
    modified = copy.deepcopy(capability)
    modified["content"]["lessons"][0]["lesson"] = "Changed without review"
    with pytest.raises(ValueError, match="digest"):
        verify_bundle(modified)
    second = build(
        learning, [learning.correction(capability["content"]["examples"][0]["correction_id"])]
    )
    assert second["content"]["version"] == 2
    assert second["digest"] != capability["digest"]
    assert learning.capability(capability["id"])["digest"] == capability["digest"]


def test_synthetic_and_foreign_evidence_cannot_activate(learning, capability):
    _, suite, spec = demo_inputs()
    report = learning.save_report(
        capability["id"], compare(capability, suite, spec, completer=simulated_completion)
    )
    assert report["gate_passed"] and not report["activation_eligible"]
    with pytest.raises(Conflict, match="HTTP evaluation"):
        learning.activate(
            capability["id"],
            Activation(digest=capability["digest"], report_id=report["id"], reviewer="reviewer"),
        )
    other = build(learning, [approved(learning)])
    with pytest.raises(Conflict, match="another capability"):
        learning.activate(
            other["id"],
            Activation(digest=other["digest"], report_id=report["id"], reviewer="reviewer"),
        )


def test_export_runs_without_faraday_and_preserves_training_formats(learning, capability, tmp_path):
    directory = tmp_path / "owned"
    learning.export(capability["id"], directory)
    assert "Apache License" in (directory / "LICENSE").read_text()
    with pytest.raises(FileExistsError):
        learning.export(capability["id"], directory)
    for line in (directory / "SHA256SUMS").read_text().splitlines():
        digest, filename = line.split("  ", 1)
        assert hashlib.sha256((directory / filename).read_bytes()).hexdigest() == digest
    assert (
        read_dataset(directory / "sft.jsonl", "sft")[0][0]["completion"]
        == '{"decision":"escalate"}'
    )
    assert len(read_dataset(directory / "dpo.jsonl", "dpo")[0]) == 1
    assert len(read_dataset(directory / "regressions.jsonl", "evaluation")[0]) == 1
    # -I -S excludes installed packages and PYTHONPATH, proving stdlib-only operation.
    completed = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            str(directory / "runtime.py"),
            "--workflow",
            "quote-review",
            "--scope",
            json.dumps(demo_inputs()[0].scope),
            "--input",
            "New request",
        ],
        capture_output=True,
        text=True,
        check=True,
        cwd=tmp_path,
    )
    assert "engineering approval" in json.loads(completed.stdout)["messages"][0]["content"]


def test_api_auth_review_and_schema_validation(settings, service):
    with TestClient(create_app(settings, service)) as client:
        path = "/v1/learning/corrections"
        assert client.get(path).status_code == 401
        client.headers["Authorization"] = f"Bearer {settings.token}"
        payload = demo_inputs()[0].model_dump()
        assert client.post(path, json={**payload, "scope": {}}).status_code == 422
        response = client.post(path, json=payload)
        assert response.status_code == 201
        record = response.json()
        review_path = f"{path}/{record['id']}/review"
        assert (
            client.post(review_path, json={"digest": "0" * 64, "reviewer": "me"}).status_code == 409
        )
        assert (
            client.post(
                review_path, json={"digest": record["digest"], "reviewer": "me"}
            ).status_code
            == 200
        )
        result = client.post(
            "/v1/learning/capabilities",
            json={"name": "quoting", "workflow": "quote-review", "correction_ids": [record["id"]]},
        )
        assert result.status_code == 201
        exported = client.get(f"/v1/learning/capabilities/{result.json()['id']}/bundle").json()
        assert verify_bundle(exported)["workflow"] == "quote-review"
        assert (
            client.post(
                "/v1/learning/context",
                json={"name": "quoting", "workflow": "quote-review", "scope": payload["scope"]},
            ).status_code
            == 404
        )


def test_cli_demo_is_explicitly_simulated_and_does_not_overwrite(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "unrelated-state"))
    runner = CliRunner()
    destination = tmp_path / "demo"
    result = runner.invoke(app, ["learn", "demo", str(destination)])
    assert result.exit_code == 0, result.output
    summary = json.loads(result.output)
    assert "synthetic" in summary["mode"]
    assert not summary["activation_eligible"]
    assert summary["capability_status"] == "draft"
    assert not (tmp_path / "unrelated-state").exists()
    assert runner.invoke(app, ["learn", "demo", str(destination)]).exit_code == 1
    monkeypatch.setenv("FARADAY_DATA_DIR", summary["data_dir"])
    monkeypatch.setenv("FARADAY_TENANT", summary["tenant"])
    monkeypatch.setenv("FARADAY_DATABASE_SCHEMA", summary["database_schema"])
    preview = runner.invoke(
        app,
        [
            "learn",
            "preview",
            summary["capability_id"],
            "--scope",
            json.dumps(demo_inputs()[0].scope),
        ],
    )
    assert preview.exit_code == 0, preview.output
    assert len(json.loads(preview.output)["lessons"]) == 1


@pytest.mark.parametrize("scope", [{}, {"customer": "*"}, {"customer": "  "}])
def test_correction_requires_explicit_scope(scope):
    with pytest.raises(ValueError):
        Correction.model_validate({**demo_inputs()[0].model_dump(), "scope": scope})


def test_restart_opens_learning_once_per_workspace_and_keeps_records_separate(
    settings, monkeypatch
):
    from faraday_compute.workspaces import WorkspaceDirectory

    space = WorkspaceDirectory(settings).create(None, "Review team")["id"]
    opened = []
    initialize = LearningService.__init__

    def track(self, settings):
        initialize(self, settings)
        opened.append(settings.tenant)

    monkeypatch.setattr(LearningService, "__init__", track)
    home = "/v1/learning/corrections"
    other = f"/w/{space}"
    with TestClient(create_app(settings)) as api:
        api.headers["Authorization"] = f"Bearer {settings.token}"
        response = api.post(other + home, json=demo_inputs()[0].model_dump())
        assert response.status_code == 201
        assert api.get(other + home).json()[0]["id"] == response.json()["id"]
        assert api.get(home).json() == []
        for prefix in ("", other):
            for path in ("/v1/learning/load-tests", "/v1/decisions/policies"):
                result = api.get(prefix + path)
                assert result.status_code == 200
                assert result.json() == []
    assert opened == [settings.tenant, space]
