import json
import os
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient
from test_inference_credentials import headers, issue
from test_inference_credentials import setup as _scoped_inference
from test_inference_credentials import wire as wire
from test_managed_runs import managed as managed
from test_trace_credentials import specification
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.managed_runs import ManagedRuns
from faraday_compute.trace_credentials import TraceCredentials
from faraday_compute.training_artifact import TrainingBinding
from faraday_compute.training_metrics import (
    FILENAME,
    MAX_BYTES,
    MetricsSnapshot,
    MetricsWriter,
    collect_metrics,
    metrics_summary,
)

scoped_inference = _scoped_inference


def bound(identifier="1" * 32, steps=4):
    return TrainingBinding(
        run_id=identifier,
        tenant="demo",
        contract_sha256="a" * 64,
        method="sft",
        dataset_sha256="b" * 64,
        base_model_sha256="c" * 64,
        max_steps=steps,
    )


def writer(folder, binding=None):
    binding = binding or bound()
    return MetricsWriter(
        folder, {"method": binding.method, "max_steps": binding.max_steps}, binding
    )


def test_only_finite_allowlisted_scalars_enter_atomic_history(tmp_path):
    w = writer(tmp_path)
    w.record(0)
    w.record(
        1,
        {
            "loss": 0.0,
            "grad_norm": float("nan"),
            "reward": True,
            "learning_rate": 0.001,
            "prompt": "private input",
            "token": "secret",
        },
    )
    w.record(2, {"loss": -0.5}, finished=True)
    data = (tmp_path / FILENAME).read_bytes()
    record = collect_metrics(tmp_path, bound().model_dump(mode="json"))
    snapshot = record["snapshot"]
    assert snapshot["steps"] == 2 and snapshot["optimizer_finished"]
    assert [p["step"] for p in snapshot["points"]] == [1, 2]
    assert snapshot["points"][0]["values"] == {"loss": 0.0, "learning_rate": 0.001}
    assert snapshot["omitted_values"] == 2
    assert all(s not in data for s in [b"private input", b"secret", b"NaN"])
    assert os.stat(tmp_path / FILENAME).st_mode & 0o777 == 0o600
    assert not list(tmp_path.glob(".metrics-*"))
    assert metrics_summary(record)["latest"] == {"loss": -0.5}


def test_long_run_is_bounded_and_keeps_the_full_reported_history(tmp_path):
    binding = bound(steps=10000)
    w = writer(tmp_path, binding)
    w.record(0)
    for step in range(50, 10001, 50):
        w.record(step, {"loss": 1 / step})
    w.record(10000, finished=True)
    s = collect_metrics(tmp_path, binding.model_dump(mode="json"))["snapshot"]
    assert len(s["points"]) == 200 and s["logging_steps"] == 50
    assert s["points"][0]["step"] == 50 and s["points"][-1]["step"] == 10000
    assert (tmp_path / FILENAME).stat().st_size < MAX_BYTES


@pytest.mark.parametrize(
    "damage",
    [
        "binding",
        "old",
        "rewrite",
        "duplicate",
        "oversize",
        "symlink",
        "nonfinite",
        "extra",
        "missing",
    ],
)
def test_damaged_or_rewound_worker_evidence_preserves_saved_history(tmp_path, damage):
    w = writer(tmp_path)
    w.record(0)
    w.record(1, {"loss": 2})
    binding = bound().model_dump(mode="json")
    previous = collect_metrics(tmp_path, binding)
    good = (tmp_path / FILENAME).read_bytes()
    value = json.loads(good)
    if damage == "binding":
        value["binding"]["run_id"] = "2" * 32
    elif damage == "old":
        value["sequence"] -= 1
    elif damage == "rewrite":
        value["sequence"] += 1
        value["points"][0]["values"]["loss"] = 0.01
    elif damage == "nonfinite":
        value["points"][0]["values"]["loss"] = float("inf")
    elif damage == "extra":
        value["points"][0]["values"]["prompt"] = "never store"
    path = tmp_path / FILENAME
    path.write_text(json.dumps(value))
    if damage == "duplicate":
        path.write_text('{"schema_version":1,"schema_version":1}')
    elif damage == "oversize":
        path.write_bytes(b"x" * (MAX_BYTES + 1))
    elif damage in {"symlink", "missing"}:
        path.unlink()
        if damage == "symlink":
            (tmp_path / "other").write_bytes(good)
            path.symlink_to(tmp_path / "other")
    bad = collect_metrics(tmp_path, binding, previous)
    assert bad == {"state": "unavailable", "snapshot": previous["snapshot"]}
    path.unlink(missing_ok=True)
    path.write_bytes(good)
    assert collect_metrics(tmp_path, binding, bad) == previous


def test_missing_metrics_do_not_invent_progress_or_affect_optimizer(tmp_path, monkeypatch):
    assert collect_metrics(tmp_path, bound().model_dump(mode="json")) is None
    w = writer(tmp_path)
    monkeypatch.setattr(
        "faraday_compute.training_metrics.os.replace",
        lambda *_: (_ for _ in ()).throw(OSError("private path")),
    )
    w.record(1, {"loss": 3})
    assert w.disabled and not (tmp_path / FILENAME).exists()
    w.record(2, {"loss": 2})


def test_schema_rejects_unordered_or_out_of_contract_observations(tmp_path):
    w = writer(tmp_path)
    w.record(2, {"loss": 1})
    record = json.loads((tmp_path / FILENAME).read_text())
    for mutate in [
        lambda x: x.update(steps=5),
        lambda x: x.update(logging_steps=2),
        lambda x: x["points"].append(deepcopy(x["points"][0])),
        lambda x: x["points"][0].update(elapsed_seconds=x["elapsed_seconds"] + 1),
        lambda x: x["points"][0]["values"].update(loss=True),
    ]:
        broken = deepcopy(record)
        mutate(broken)
        with pytest.raises(ValueError):
            MetricsSnapshot.model_validate(broken)


def test_controller_api_cli_and_restart_read_the_same_saved_observations(managed, monkeypatch):
    runs, request = managed
    public = runs.submit(request, "tester")
    identifier = public["id"]
    binding = bound(identifier, request.recipe.max_steps)
    run = runs.controller.save(identifier, phase="staging")
    run = runs.controller.save(
        identifier,
        phase="training",
        result={"training_input": {"binding": binding.model_dump(mode="json")}},
    )
    folder = runs.files.folder(identifier) / "output"
    w = writer(folder, binding)
    w.record(0)
    w.record(1, {"loss": 2})
    saved = runs.controller.capture_metrics(run)
    assert saved["phase"] == "training" and saved["compute"] == run["compute"]
    assert runs.controller.capture_metrics(saved)["revision"] == saved["revision"]
    assert "points" not in runs.get(identifier)["progress"]["training_metrics"]["latest"]
    response = runs.metrics(identifier)
    assert response["snapshot"]["steps"] == 1 and not response["snapshot"]["optimizer_finished"]
    # Reads need neither a live controller nor an active placement profile.
    restarted = ManagedRuns(runs.settings)
    assert restarted.metrics(identifier) == response
    with TestClient(create_app(runs.settings)) as client:
        path = f"/v1/managed-runs/{identifier}/metrics"
        assert client.get(path).status_code == 401
        client.headers["Authorization"] = "Bearer " + runs.settings.token
        result = client.get(path)
        assert result.status_code == 200 and result.headers["Cache-Control"] == "no-store"
        assert result.json() == response
        assert client.get("/v1/managed-runs/" + "0" * 32 + "/metrics").status_code == 404
    monkeypatch.setattr("faraday_compute.managed_cli.Settings.from_env", lambda: runs.settings)
    result = CliRunner().invoke(app, ["managed", "metrics", identifier])
    assert result.exit_code == 0 and json.loads(result.stdout) == response
    with runs.store.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM managed_operations").fetchone()[0] == 0
    assert not runs.inference.requests()
    # Bad new files cannot erase the durable history or advance the job phase.
    (folder / FILENAME).write_bytes(b"broken")
    updated = runs.controller.capture_metrics(saved)
    assert updated["phase"] == "training"
    assert runs.metrics(identifier)["snapshot"] == response["snapshot"]
    assert runs.metrics(identifier)["state"] == "unavailable"


def test_capture_and_inference_credentials_cannot_read_training_history(scoped_inference, settings):
    _, client, _ = scoped_inference
    key = issue(scoped_inference)
    capture = TraceCredentials(settings).issue(specification(), "tester")
    path = "/v1/managed-runs/" + "0" * 32 + "/metrics"
    for credential in (key, capture):
        response = client.get(path, headers=headers(credential))
        assert response.status_code == 403
