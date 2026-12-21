"""Development checks use existing compute and cannot qualify a model for release."""

import asyncio
import json
import sys
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from test_managed_sagemaker import aws_managed as _aws_managed
from test_workspace_mcp import managed_operator_settings, operator, stdio, tool

from faraday_compute import development_samples as samples
from faraday_compute.managed_models import ManagedRecipe, ManagedRunOptions
from faraday_compute.sample_worker import _publish
from faraday_compute.source_eligibility import SourceBlocked
from faraday_compute.store import Conflict
from faraday_compute.training import verify_training_inputs
from faraday_compute.training_artifact import TrainingBinding

aws_managed = _aws_managed


def sampled(worker):
    runs, _, _, request = worker
    config = request.model_dump(mode="json")
    config["recipe"]["sample_every_steps"] = 25
    request = type(request).model_validate(config)
    return request, runs.prepare(request)


def start(worker):
    runs, _, _, _ = worker
    request, quote = sampled(worker)
    version = quote["workflow"]["version_sha256"]
    identifier = runs.submit(request, "tester", reviewed_workflow=version)["id"]
    assert runs.submit(request, "tester", reviewed_workflow=version)["id"] == identifier
    for _ in range(2):
        runs.controller.tick(identifier)
    run = runs.journal.get(identifier)
    assert run["phase"] == "training"
    folder = runs.files.folder(identifier)
    return run, folder


def record(run, folder):
    data = samples.DevelopmentInput.model_validate_json(
        (folder / "inputs" / samples.INPUT).read_bytes()
    )
    report = samples.Report(
        contract_sha256=run["result"]["training_input"]["binding"]["contract_sha256"],
        state="running",
        rounds=[
            samples.Round(
                step=25,
                answers=[
                    samples.Answer(text=f"private answer {i}", tokens=3, at_limit=False)
                    for i in range(data.plan.prompts)
                ],
            )
        ],
    )
    _publish(folder / "output", Fernet(data.key), report)
    return data, report


@pytest.mark.parametrize("value", [0, -1, False, True, "4", 1, 100, 101, 2.5])
def test_reject_invalid_intervals(value):
    with pytest.raises(ValueError):
        ManagedRecipe(max_steps=100, sample_every_steps=value)


def test_sampling_requires_sft():
    with pytest.raises(ValueError, match="SFT"):
        ManagedRecipe(method="dpo", sample_every_steps=50)
    with pytest.raises(ValueError, match="SFT"):
        ManagedRunOptions(method="auto", name="sample", dataset="c" * 64, sample_every_steps=50)


def test_review_is_required_and_keeps_the_same_compute_hold(aws_managed):
    runs, _, cloud, base = aws_managed
    baseline = runs.prepare(base)
    request, quote = sampled(aws_managed)
    assert "development_samples" not in baseline["workflow"]
    assert "sample_every_steps" not in baseline["request"]["recipe"]
    assert quote["workflow"]["limits_usd"] == baseline["workflow"]["limits_usd"]
    plan = quote["workflow"]["development_samples"]
    assert plan["steps"] == [25, 50, 75] and plan["delivery"] == "after_training"
    assert plan["max_output_tokens"] == 3 * 3 * 24 and plan["separate_worker"] is False
    assert plan["intermediate"] is True
    for pin in [None, baseline["workflow"]["version_sha256"]]:
        with pytest.raises(Conflict, match="Review|review"):
            runs.submit(request, "tester", reviewed_workflow=pin)
    assert not cloud.calls and not runs.list()["items"]


def test_stage_only_development_prompts(aws_managed):
    runs, backend, cloud, _ = aws_managed
    run, folder = start(aws_managed)
    sidecar = folder / "inputs" / samples.INPUT
    dev = sidecar.read_bytes()
    data = json.loads(dev)
    root = runs.files.sources._folder("datasets", run["source"]["id"])
    rows = [json.loads(line) for line in (root / "dev.eval.jsonl").read_text().splitlines()]
    assert data["prompts"] == [r["input"] for r in rows[:3]]
    assert not any(r["expected"].encode() in dev for r in rows)
    assert all(q not in (folder / "inputs/train.jsonl").read_text() for q in data["prompts"])
    assert not any(
        json.loads(line)["input"] in data["prompts"]
        for line in (root / "test.eval.jsonl").read_text().splitlines()
    )
    assert set(p.name for p in (folder / "inputs").iterdir()) == {"train.jsonl", samples.INPUT}
    assert data["key"] not in json.dumps(run)
    assert runs.files.stage(run) == run["result"]["training_input"]
    uploads = backend.storage.inputs(run)["files"]
    assert [p["key"].split("/")[-1] for p in uploads if "/data/" in p["key"]] == [
        "train.jsonl",
        samples.INPUT,
    ]
    assert not cloud.calls
    config = json.loads((folder / "control/training.json").read_text())
    binding = TrainingBinding.model_validate(config["artifact_binding"])
    local = {**config, "dataset_path": str(folder / "inputs/train.jsonl")}
    assert samples.worker_input(local, binding).plan.steps == [25, 50, 75]
    with pytest.raises(ValueError, match="authorized"):
        verify_training_inputs({**config, "sample_every_steps": 30})
    sidecar.chmod(0o600)
    sidecar.write_bytes(dev + b" ")
    with pytest.raises(ValueError, match="does not match"):
        samples.worker_input(local, binding)
    with pytest.raises(Conflict, match="changed"):
        backend.storage.inputs(run)


def test_private_answers_are_bound_to_the_step_and_source(aws_managed, monkeypatch):
    runs, _, cloud, _ = aws_managed
    run, folder = start(aws_managed)
    identifier = run["id"]
    assert samples.results(runs, identifier)["state"] == "pending"
    data, report = record(run, folder)
    assert b"private answer" not in (folder / "output" / samples.OUTPUT).read_bytes()
    summary = samples.results(runs, identifier)
    assert "private answer" not in json.dumps(summary) and "prompts" not in summary
    private = samples.results(runs, identifier, include_text=True)
    assert private["prompts"] == data.prompts
    assert private["rounds"][0]["answers"][0]["text"] == "private answer 0"
    report.rounds[0].step = 50
    _publish(folder / "output", Fernet(data.key), report)
    with pytest.raises(Conflict):
        samples.results(runs, identifier)
    report.rounds[0].step = 25
    report.contract_sha256 = "0" * 64
    _publish(folder / "output", Fernet(data.key), report)
    with pytest.raises(Conflict):
        samples.results(runs, identifier)
    record(run, folder)

    def withdraw(*a, **kw):
        raise SourceBlocked("Withdrawn")

    monkeypatch.setattr(runs.drafts.eligibility, "require", withdraw)
    with pytest.raises(SourceBlocked):
        samples.results(runs, identifier, include_text=True)
    assert not cloud.calls and runs.journal.get(identifier) == run


def test_opaque_results_reject_changes_and_cancellation(aws_managed):
    runs, _, _, _ = aws_managed
    run, folder = start(aws_managed)
    record(run, folder)
    (folder / "output" / samples.OUTPUT).write_bytes(b"partial")
    with pytest.raises(Conflict, match="verify"):
        samples.results(runs, run["id"])
    record(run, folder)
    runs.stop(run["id"], "tester")
    with pytest.raises(Conflict, match="accessible"):
        samples.results(runs, run["id"])


def test_api_and_stdio_match_and_keep_text_out_of_mcp(settings, aws_managed, tmp_path, monkeypatch):
    runs, _, cloud, request = aws_managed
    setup = managed_operator_settings(runs.settings, aws_managed, tmp_path, monkeypatch)

    async def review():
        async with stdio(api, setup, max_hold="10") as client:
            plan = await tool(
                client,
                "quote_training",
                dataset=request.source.id,
                name="preview",
                method="sft",
                max_steps=100,
                sample_every_steps=25,
            )
            assert plan["workflow"]["development_samples"]["steps"] == [25, 50, 75]
            assert not runs.list()["items"]
            run, folder = start(aws_managed)
            record(run, folder)
            path = f"/v1/managed-runs/{run['id']}/samples"
            response = api.get(path + "?include_text=true")
            assert response.status_code == 200 and "private answer" in response.text
            assert "private answer" not in api.get(path).text
            history = await tool(client, "training_metrics", run_id=run["id"], include_samples=True)
            assert history["development_samples"]["rounds"] == api.get(path).json()["rounds"]
            assert "private answer" not in json.dumps(history)

    with operator(setup) as api:
        asyncio.run(review())
    assert not cloud.calls


@pytest.mark.parametrize("halt", ["deadline", "marker", "cancel", "storage"])
def test_worker_does_not_generate_after_stop_or_retry_a_failed_write(
    aws_managed, monkeypatch, halt
):
    from faraday_compute import sample_worker

    run, folder = start(aws_managed)
    data = samples.DevelopmentInput.model_validate_json(
        (folder / "inputs" / samples.INPUT).read_bytes()
    )
    binding = TrainingBinding.model_validate(run["result"]["training_input"]["binding"])
    if halt in {"deadline", "storage"}:
        data.expires_at = 1
    elif halt == "marker":
        (folder / "training.stop").touch()
    writes = []
    if halt == "storage":

        def lost(*args):
            writes.append(True)
            raise OSError("unavailable")

        monkeypatch.setattr(sample_worker, "_publish", lost)
    monkeypatch.setitem(sys.modules, "transformers", SimpleNamespace(TrainerCallback=object))
    callback = sample_worker.sample_callback(
        object(), data, dict(output_path=str(folder / "output"), max_length=128), binding
    )
    for step in data.plan.steps:
        callback.on_step_end(
            SimpleNamespace(world_size=1),
            SimpleNamespace(global_step=step, is_world_process_zero=True),
            SimpleNamespace(should_training_stop=halt == "cancel"),
        )
    assert not callback.report.rounds
    assert len(writes) == int(halt == "storage")
    if halt in {"storage", "cancel"}:
        assert not (folder / "output" / samples.OUTPUT).exists()
        assert callback.report.state == ("interrupted" if halt == "storage" else "running")
    else:
        assert samples.results(aws_managed[0], run["id"])["state"] == "expired"


def test_read_rechecks_permission_while_results_are_opened(aws_managed, monkeypatch):
    runs, _, _, _ = aws_managed
    run, folder = start(aws_managed)
    record(run, folder)
    require = runs.drafts.eligibility.require
    checks = []

    def expire(*a, **kw):
        checks.append(True)
        if len(checks) == 2:
            raise SourceBlocked("Consent withdrawn")
        return require(*a, **kw)

    monkeypatch.setattr(runs.drafts.eligibility, "require", expire)
    with pytest.raises(SourceBlocked):
        samples.results(runs, run["id"], include_text=True)
    assert len(checks) == 2


def test_company_members_must_be_admin_to_open_sample_text(aws_managed):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from faraday_compute.managed_api import managed_router

    runs, _, cloud, _ = aws_managed
    run, folder = start(aws_managed)
    record(run, folder)
    app = FastAPI()
    app.include_router(managed_router(runs))

    @app.middleware("http")
    async def session(request, call_next):
        request.state.principal = {"method": "cloudflare_access"}
        request.state.workspace_role = role
        return await call_next(request)

    path = f"/v1/managed-runs/{run['id']}/samples"
    with TestClient(app) as client:
        for role in ["admin", "operator", "viewer", None]:
            response = client.get(path)
            assert response.status_code == 200 and "private answer" not in response.text
            response = client.get(path + "?include_text=true")
            assert response.status_code == (200 if role == "admin" else 403)
            assert ("private answer" in response.text) == (role == "admin")
    assert not cloud.calls


def test_check_stops_on_model_end_of_turn_even_if_tokenizer_differs(monkeypatch):
    from faraday_compute.sample_worker import _answer

    class Logits:
        def __getitem__(self, key):
            return self

        def argmax(self, dim):
            return SimpleNamespace(item=lambda: 7)

    class OneToken:
        device = "cpu"
        generation_config = SimpleNamespace(eos_token_id=[3, 7])
        calls = 0

        def __call__(self, **kwargs):
            self.calls += 1
            return SimpleNamespace(logits=Logits())

    model = OneToken()
    tokenizer = SimpleNamespace(eos_token_id=3, decode=lambda ids, **kw: str(ids))
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(tensor=lambda *a, **kw: [], long=int))
    answer = _answer(model, tokenizer, [1], 4, lambda: True)
    assert model.calls == 1 and answer.tokens == 1 and not answer.at_limit
    assert answer.text == "[7]"


def test_generation_failure_reports_interruption_with_prior_answers(aws_managed, monkeypatch):
    from faraday_compute import sample_worker

    run, folder = start(aws_managed)
    data, report = record(run, folder)
    binding = TrainingBinding.model_validate(run["result"]["training_input"]["binding"])
    monkeypatch.setitem(sys.modules, "transformers", SimpleNamespace(TrainerCallback=object))
    callback = sample_worker.sample_callback(
        object(), data, dict(output_path=str(folder / "output")), binding
    )
    callback.report = report
    attempts = []

    def fail(model, step):
        attempts.append(step)
        raise RuntimeError("private generation error")

    monkeypatch.setattr(callback, "sample", fail)
    for step in [50, 75]:
        callback.on_step_end(
            SimpleNamespace(world_size=1),
            SimpleNamespace(global_step=step, is_world_process_zero=True),
            SimpleNamespace(should_training_stop=False),
        )
    response = samples.results(aws_managed[0], run["id"])
    assert attempts == [50]
    assert response["state"] == "interrupted"
    assert [r["step"] for r in response["rounds"]] == [25]
    assert "private" not in json.dumps(response)
