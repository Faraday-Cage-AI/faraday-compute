"""Admission/recovery boundaries plus actual API → optimizer → eval → inference."""

import hashlib
import json
import shutil
import time
from dataclasses import replace
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from faraday_compute.api import create_app
from faraday_compute.inference import InferenceService
from faraday_compute.inference_budget import InferenceBudget
from faraday_compute.managed_controller import ManagedController
from faraday_compute.managed_models import ManagedProfile, ManagedRunCreate
from faraday_compute.managed_runs import ManagedRuns
from faraday_compute.source_demo import run_data_demo
from faraday_compute.store import Conflict


def profile(settings, **changes):
    return ManagedProfile.model_validate(
        {
            "name": "synthetic-cpu",
            "tenant": settings.tenant,
            "project": "inventory-review",
            "compute": {
                "backend": "local-qualification",
                "shared_root": str(settings.data_dir / "artifacts"),
                "gpu_count": 0,
                "full_hourly_usd": "0",
                "price_ref": "Synthetic CPU only",
            },
            "models": [
                {
                    "name": "tiny",
                    "sha256": "a" * 64,
                    "license_ref": "Generated fixture",
                    "methods": ["sft", "dpo", "reward", "grpo"],
                }
            ],
            "max_reserved_usd": "10",
            "approval_ref": "Synthetic qualification only",
            "inference_budget": "managed-inference",
            **changes,
        }
    )


def create_budget(settings, *, max_concurrency=4):
    inference = InferenceService(settings)
    inference.budgets.create(
        InferenceBudget(
            name="managed-inference",
            project="inventory-review",
            max_usd="10",
            reserve_per_request_usd="0.01",
            approval_ref="Synthetic qualification",
            max_concurrency=max_concurrency,
        )
    )
    return inference


def request_for(source, **changes):
    return ManagedRunCreate.model_validate(
        {
            "name": "learning-test",
            "source": {"kind": "datasets", "id": source},
            "model": "tiny",
            "max_training_usd": "1",
            "max_serving_usd": "1",
            **changes,
        }
    )


@pytest.fixture
def managed(settings):
    inference = create_budget(settings)
    runs = ManagedRuns(settings, profile(settings), inference)
    controller = ManagedController(runs)
    # Admission tests use the real journal, without dispatching an optimizer.
    controller.accepting = lambda: True
    source = run_data_demo(settings.data_dir / "example", runs.files.sources, settings.tenant)[
        "dataset"
    ]["id"]
    yield runs, request_for(source)
    inference.close()


def test_disabled_api_is_authenticated_and_does_not_start_a_run(settings):
    with TestClient(create_app(settings)) as client:
        assert client.get("/v1/managed-runs/catalog").status_code == 401
        assert client.post("/v1/managed-runs/prepare", json={}).status_code == 401
        client.headers["Authorization"] = "Bearer " + settings.token
        assert (
            client.post(
                "/v1/managed-runs/prepare",
                json={"name": "adapter", "method": "sft", "dataset": "a" * 64},
            ).status_code
            == 409
        )
        assert client.get("/v1/managed-runs/catalog").json()["available"] is False
        assert (
            client.post(
                "/v1/managed-runs", json=request_for("a" * 64).model_dump(mode="json")
            ).status_code
            == 409
        )
        assert client.get("/v1/managed-runs").json() == {"items": []}


def test_idempotent_admission_preserves_holds_and_rejects_changed_request(managed):
    runs, request = managed
    first = runs.submit(request, "tester")
    assert first["phase"] == "queued" and len(first["compute"]) == 2
    runs.controller.accepting = lambda: False
    assert runs.submit(request, "tester") == first
    with pytest.raises(Conflict, match="different choices"):
        runs.submit(request.model_copy(update={"name": "different"}), "tester")
    assert len(runs.events(first["id"])) == 1
    assert "shared_root" not in json.dumps(first) and "operations" not in json.dumps(first)


def test_stop_and_source_withdrawal_block_new_operations_and_charge_release(managed):
    runs, request = managed
    run = runs.submit(request, "tester")
    runs.stop(run["id"], "tester")
    with runs.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        with pytest.raises(Conflict, match="cannot begin"):
            runs.journal.intent(
                db, runs.journal.get(run["id"], db), "training/Job", {"name": "job"}
            )
    with pytest.raises(Conflict, match="cleanup"):
        runs.journal.reconcile(run["id"], "training", Decimal(0), "local zero spend", 0, "tester")
    runs.controller.tick(run["id"])
    assert runs.get(run["id"])["phase"] == "stopped"
    runs.journal.reconcile(run["id"], "training", Decimal(0), "local zero spend", 0, "tester")
    with pytest.raises(Conflict, match="revision"):
        runs.journal.reconcile(run["id"], "training", Decimal(0), "local zero spend", 0, "tester")


@pytest.mark.parametrize("stop_before_check", [True, False])
def test_stop_racing_authorization_preserves_the_observed_cause(
    managed, monkeypatch, stop_before_check
):
    runs, request = managed
    identifier = runs.submit(request, "tester")["id"]
    controller = runs.controller
    check = controller.check

    def interrupt(current):
        if stop_before_check:
            runs.stop(current, "tester")
            return check(current)
        # A source failure can also win the race. A later stop must not hide it.
        monkeypatch.setattr(runs, "source", lambda *_: {})
        try:
            return check(current)
        except Conflict:
            runs.stop(current, "tester")
            raise

    monkeypatch.setattr(controller, "check", interrupt)
    controller.tick(identifier)
    assert runs.get(identifier)["phase"] == "stopping"
    controller.tick(identifier)
    final = runs.journal.get(identifier)
    assert final["phase"] == ("stopped" if stop_before_check else "failed")
    assert final["result"]["reason"] == (
        "Stopped by request"
        if stop_before_check
        else "Run permissions changed or the source is no longer available"
    )
    assert final["result"]["cleanup_complete"]
    assert not any(e["action"] == "operation_intent" for e in runs.events(identifier))


def test_compute_budget_remains_reserved_after_unknown_outcome(managed):
    runs, request = managed
    request = request.model_copy(
        update={"max_training_usd": Decimal(6), "max_serving_usd": Decimal(4)}
    )
    run = runs.submit(request, "tester")
    runs.stop(run["id"], "tester")
    runs.controller.tick(run["id"])
    with pytest.raises(Conflict, match="insufficient"):
        runs.submit(request_for(request.source.id), "tester")
    assert sum(Decimal(h["held_usd"]) for h in runs.get(run["id"])["compute"]) == 10


@pytest.mark.parametrize("outcome", ["finished", "missing", "changed"])
def test_local_cleanup_rechecks_receipt_after_acquiring_worker_lock(managed, monkeypatch, outcome):
    import fcntl

    runs, request = managed
    run = runs.submit(request, "tester")
    folder = runs.files.folder(run["id"])
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "candidate.started").touch()
    receipt = {"deadline": 100}
    finished = {"role": "candidate", "deadline": 100, "phase": "failed", "reason": "stopped"}
    flock = fcntl.flock

    def finish_before_lock(fd, flags):
        # The initial status read saw no receipt. The supervisor publishes its
        # final receipt and releases its lock before the observer takes it.
        if outcome != "missing":
            (folder / "candidate.status.json").write_text(
                json.dumps(finished | ({"deadline": 200} if outcome == "changed" else {}))
            )
        return flock(fd, flags)

    monkeypatch.setattr(fcntl, "flock", finish_before_lock)
    if outcome == "changed":
        with pytest.raises(Conflict, match="receipt changed"):
            runs.controller.backend.observe(run["id"], "candidate", receipt)
    else:
        observed = runs.controller.backend.observe(run["id"], "candidate", receipt)
        assert observed == (finished if outcome == "finished" else {"phase": "unknown"})


def test_tampered_operation_receipt_fails_closed(managed):
    runs, request = managed
    run = runs.submit(request, "tester")
    with runs.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        current = runs.journal.get(run["id"], db)
        runs.journal.intent(db, current, "training/Job", {"name": "job"})
        runs.journal.receipt(db, run["id"], "training/Job", {"uid": "original"})
    with runs.store.connection() as db:
        row = db.execute("SELECT body FROM managed_operations").fetchone()
        body = json.loads(row["body"])
        body["receipt"]["uid"] = "different"
        db.execute("UPDATE managed_operations SET body=?", (json.dumps(body),))
    with runs.store.connection() as db, pytest.raises(Conflict, match="integrity"):
        runs.journal.operation(db, run["id"], "training/Job")


def test_modified_staged_config_cannot_begin_compute(managed):
    runs, request = managed
    public = runs.submit(request, "tester")
    run = runs.controller.save(public["id"], phase="staging")
    run = runs.controller.save(
        public["id"], phase="training", result={"training_input": {"config_sha256": "0" * 64}}
    )
    folder = runs.files.folder(run["id"]) / "control"
    folder.mkdir(parents=True)
    (folder / "training.json").write_text('{"max_steps":10000}')
    with pytest.raises(Conflict, match="configuration changed"):
        runs.controller.dispatch(run, "training", int(time.time()) + 60)
    with runs.store.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM managed_operations").fetchone()[0] == 0


def tiny_base(folder):
    pytest.importorskip("trl")
    from tokenizers import Tokenizer
    from tokenizers.models import WordLevel
    from tokenizers.pre_tokenizers import Whitespace
    from transformers import GPT2Config, GPT2LMHeadModel, PreTrainedTokenizerFast, set_seed

    from faraday_compute.model_snapshot import inspect_model

    set_seed(42)
    folder.mkdir(parents=True)
    words = ["<pad>", "<eos>", "<unk>", "record", "result", "good", "bad"]
    raw = Tokenizer(WordLevel({w: i for i, w in enumerate(words)}, unk_token="<unk>"))
    raw.pre_tokenizer = Whitespace()
    tokenizer = PreTrainedTokenizerFast(
        tokenizer_object=raw, pad_token="<pad>", eos_token="<eos>", unk_token="<unk>"
    )
    tokenizer.save_pretrained(folder)
    model = GPT2LMHeadModel(
        GPT2Config(
            vocab_size=len(words),
            n_positions=32,
            n_embd=32,
            n_layer=1,
            n_head=2,
            bos_token_id=1,
            eos_token_id=1,
            pad_token_id=0,
        )
    )
    model.save_pretrained(folder)
    return inspect_model(folder)["sha256"]


def wait_phase(client, identifier, expected, seconds=60, *, stopping=False):
    deadline = time.monotonic() + seconds
    last = None
    while time.monotonic() < deadline:
        response = client.get(f"/v1/managed-runs/{identifier}")
        assert response.status_code == 200, response.text
        last = response.json()
        if last["phase"] in expected:
            return last
        # A stop requested while the source check needs attention is reconciled
        # on the next controller tick. It still must finish before the deadline.
        pending_stop = stopping and last["stop_requested"] and last["phase"] == "attention"
        if not pending_stop and last["phase"] in {"attention", "failed", "evaluation_failed"}:
            # Retain the failure type in CI without exposing any request or provider data.
            result = client.app.state.managed_runs.journal.get(identifier)["result"]
            failure = result.get("operator_failure", {}).get("type", "unknown")
            pytest.fail(f"{last['phase']} while waiting for {expected} ({failure})")
        time.sleep(0.1)
    pytest.fail(f"Managed run did not reach {expected}: {last}")


@pytest.mark.parametrize("reject_quality", [False, True])
@pytest.mark.parametrize("from_draft", [False, True])
def test_actual_managed_api_training_eval_serving_restart_and_stop(
    settings, reject_quality, from_draft
):
    base = settings.data_dir / "tiny"
    digest = tiny_base(base)
    registered = profile(
        settings,
        models=[
            {
                "name": "tiny",
                "sha256": digest,
                "license_ref": "Generated synthetic fixture",
                "methods": ["sft"],
            }
        ],
    )
    target = registered.compute.shared_root / "models" / digest
    target.parent.mkdir(parents=True)
    shutil.copytree(base, target)
    profile_path = settings.data_dir / "managed-profile.json"
    profile_path.write_text(registered.model_dump_json())
    settings = replace(settings, managed_profile=profile_path)
    inference = create_budget(settings)
    inference.close()
    app = create_app(settings)
    app.state.managed_runs.controller.interval = 0.05
    identifier = None
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer " + settings.token
        imported = client.post(
            "/v1/data/imports",
            json={
                "name": "synthetic-records",
                "kind": "erp_jsonl",
                "content": "".join(
                    json.dumps(
                        {
                            "id": str(i),
                            "entity": str(i),
                            "input": f"record {i} result",
                            "expected": "bad"
                            if reject_quality
                            and int(
                                hashlib.sha256(("faraday-v1\0" + str(i)).encode()).hexdigest(), 16
                            )
                            / (1 << 256)
                            >= 0.8
                            else "good",
                        }
                    )
                    + "\n"
                    for i in range(60)
                ),
                "project": "inventory-review",
                "evidence_kind": "synthetic",
                "principals": ["tester"],
                "rights_ref": "Generated fixture",
                "approved_by": "tester",
                "approved_for_training_and_evaluation": True,
            },
        )
        assert imported.status_code == 201, imported.text
        dataset = client.post(
            "/v1/data/datasets",
            json={
                "name": "record-labels",
                "snapshot_ids": [imported.json()["id"]],
                "input_field": "input",
                "target_field": "expected",
                "group_field": "entity",
            },
        )
        assert dataset.status_code == 201, dataset.text
        body = request_for(
            dataset.json()["id"],
            max_training_usd="0",
            max_serving_usd="0",
            recipe={
                "method": "sft",
                "max_steps": 80,
                "max_length": 16,
                "lora_rank": 4,
                "learning_rate": 0.01,
                "batch_size": 4,
                "gradient_accumulation_steps": 1,
            },
            evaluation={"max_samples": 4, "max_tokens": 4, "min_score": 1},
            training_timeout_seconds=120,
            serving_seconds=120,
        ).model_dump(mode="json")
        launch_path = "/v1/managed-runs"
        if from_draft:
            response = client.post(
                "/v1/training-drafts",
                json={
                    "spec": {
                        "name": body["name"],
                        "source": body["source"],
                        "model_choice": body["model"],
                        "method": body["recipe"]["method"],
                        "max_steps": body["recipe"]["max_steps"],
                    }
                },
            )
            assert response.status_code == 201, response.text
            draft = response.json()
            launch_path += "/drafts/" + draft["id"]
            assert client.get(launch_path).json()["ready"]
            body = {k: v for k, v in body.items() if k not in {"name", "source", "model"}}
            body["recipe"] = {
                k: v for k, v in body["recipe"].items() if k not in {"method", "max_steps"}
            }
            body["expected_digest"] = draft["digest"]
        headers = {}
        if not reject_quality:
            body["recipe"]["sample_every_steps"] = 20
            quote = client.post(launch_path + "/prepare", json=body)
            assert quote.status_code == 200, quote.text
            workflow = quote.json()["workflow"]
            assert workflow["development_samples"]["steps"] == [20, 40, 60]
            headers["X-Faraday-Workflow-SHA256"] = workflow["version_sha256"]
        created = client.post(launch_path, json=body, headers=headers)
        assert created.status_code == 202, created.text
        identifier = created.json()["id"]
        try:
            run = wait_phase(
                client, identifier, {"evaluation_failed"} if reject_quality else {"serving"}
            )
            if from_draft:
                assert run["learning_draft"]["digest"] == draft["digest"]
                assert client.get(launch_path).json()["items"][0]["id"] == identifier
                assert client.post(launch_path, json=body).json()["id"] == identifier
            assert run["progress"]["training"]["steps"] == 80
            if not reject_quality:
                url = f"/v1/managed-runs/{identifier}/samples"
                observed = client.get(url + "?include_text=true")
                assert observed.status_code == 200, observed.text
                series = observed.json()
                assert series["state"] == "complete"
                assert [s["step"] for s in series["rounds"]] == [20, 40, 60]
                assert all(len(s["answers"]) == 3 for s in series["rounds"])
                assert "prompts" not in client.get(url).json()
                folder = app.state.managed_runs.files.sources._folder(
                    "datasets", dataset.json()["id"]
                )
                dev = [
                    json.loads(line)["input"]
                    for line in (folder / "dev.eval.jsonl").read_text().splitlines()
                ]
                assert series["prompts"] == dev[:3]
                assert (
                    client.get(
                        f"/v1/managed-runs/{identifier}/files/development.fernet"
                    ).status_code
                    == 404
                )
            metrics = client.get(f"/v1/managed-runs/{identifier}/metrics").json()
            assert metrics["state"] == "reported"
            assert metrics["snapshot"]["steps"] == 80
            assert metrics["snapshot"]["optimizer_finished"]
            assert len(metrics["snapshot"]["points"]) == 80
            assert run["progress"]["training_metrics"]["points"] == 80
            assert run["progress"]["training_metrics"]["steps"] == 80
            assert run["progress"]["evaluation"]["gate_passed"] is not reject_quality
            assert run["progress"]["evaluation"]["total"] == 4
            manifest = client.get(f"/v1/managed-runs/{identifier}/artifact")
            assert manifest.status_code == 200, manifest.text
            assert manifest.json()["sha256"] == run["progress"]["artifact"]["sha256"]
            exported = client.get(f"/v1/managed-runs/{identifier}/files/merged/model.safetensors")
            assert exported.status_code == 200, exported.text
            assert (
                hashlib.sha256(exported.content).hexdigest()
                == manifest.json()["model"]["files"]["model.safetensors"]["sha256"]
            )
            assert (
                client.get(f"/v1/managed-runs/{identifier}/files/training-report.json").status_code
                == 404
            )
            if reject_quality:
                assert "endpoint" not in run["progress"]
                assert run["progress"]["evaluation"]["score"] == 0
                assert app.state.managed_runs.journal.get(identifier)["result"]["cleanup_complete"]
                assert not app.state.managed_runs.inference.requests()
                return
            endpoint = run["progress"]["endpoint"]["model"]
            result = client.post(
                "/v1/chat/completions",
                json={
                    "model": endpoint,
                    "messages": [{"role": "user", "content": "record 70 result"}],
                    "max_tokens": 1,
                },
            )
            assert result.status_code == 200, result.text
            assert result.json()["choices"][0]["message"]["content"] == "good"
            target_profile = app.state.managed_runs.inference.endpoint(endpoint)
            named = client.post(
                "/v1/inference/aliases",
                json={
                    "name": "records",
                    "endpoint": endpoint,
                    "endpoint_digest": target_profile["digest"],
                    "budget_digest": target_profile["budget"]["digest"],
                    "reason": "Actual synthetic CPU model passed its held-out evaluation",
                },
            )
            assert named.status_code == 201, named.text
            streamed = client.post(
                "/v1/chat/completions",
                json={
                    "model": "records",
                    "messages": [{"role": "user", "content": "record 70 result"}],
                    "stream": True,
                },
            )
            assert streamed.status_code == 422
            # Re-open the durable controller while the real candidate process lives.
            controller = app.state.managed_runs.controller
            controller.close()
            resumed = ManagedController(app.state.managed_runs, interval=0.05)
            resumed.start()
            try:
                assert client.get(f"/v1/managed-runs/{identifier}").json()["phase"] == "serving"
                assert (
                    client.get(f"/v1/managed-runs/{identifier}/metrics").json()["snapshot"]
                    == metrics["snapshot"]
                )
                if from_draft:
                    assert client.get(launch_path).json()["items"][0]["id"] == identifier
                result = client.post(
                    "/v1/chat/completions",
                    json={
                        "model": "records",
                        "messages": [{"role": "user", "content": "record 71 result"}],
                        "max_tokens": 1,
                    },
                )
                assert result.status_code == 200, result.text
                assert result.json()["model"] == "records"
                assert result.json()["faraday"]["endpoint"] == endpoint
                assert result.json()["faraday"]["alias_revision"] == 1
                assert result.json()["choices"][0]["message"]["content"] == "good"
                before = len(app.state.managed_runs.inference.requests())
                # Removing the approved version blocks inference without admitting a new hold.
                source_folder = app.state.managed_runs.files.sources._folder(
                    "datasets", dataset.json()["id"]
                )
                unavailable = source_folder.with_name(source_folder.name + "-unavailable")
                source_folder.rename(unavailable)
                try:
                    for model in [endpoint, "records"]:
                        denied = client.post(
                            "/v1/chat/completions",
                            json={
                                "model": model,
                                "messages": [{"role": "user", "content": "record 70 result"}],
                                "max_tokens": 1,
                            },
                        )
                        assert denied.status_code == 403, denied.text
                    assert len(app.state.managed_runs.inference.requests()) == before
                finally:
                    unavailable.rename(source_folder)
                stopped = client.post(f"/v1/managed-runs/{identifier}/stop")
                assert stopped.status_code == 200
                assert (
                    client.post(
                        "/v1/chat/completions",
                        json={
                            "model": "records",
                            "messages": [{"role": "user", "content": "record 72 result"}],
                        },
                    ).status_code
                    == 403
                )
                # Revocation may win the race with the explicit stop. Preserve
                # that failure reason rather than requiring it to be relabelled.
                final = wait_phase(
                    client, identifier, {"stopped", "failed"}, seconds=15, stopping=True
                )
                raw = app.state.managed_runs.journal.get(identifier)
                if final["phase"] == "failed":
                    assert raw["result"]["reason"] == (
                        "Run permissions changed or the source is no longer available"
                    )
                assert raw["result"]["cleanup_complete"]
                assert not (target / "test.eval.jsonl").exists()
                worker_inputs = registered.compute.shared_root / "runs" / identifier / "inputs"
                assert {p.name for p in worker_inputs.iterdir()} == {
                    "train.jsonl",
                    "development.json",
                }
                sidecar = json.loads((worker_inputs / "development.json").read_bytes())
                assert sidecar["prompts"] == dev[:3]
                assert set(sidecar) == {"run_id", "plan", "prompts", "key", "expires_at"}
                denied = client.get(url + "?include_text=true")
                assert denied.status_code == 409
                assert sidecar["key"] not in denied.text
            finally:
                resumed.close()
        finally:
            if identifier:
                client.post(f"/v1/managed-runs/{identifier}/stop")
    # Ownership survives a full application restart without active compute.
    # These are real optimizer-produced weights, not the file-integrity fixture.
    with TestClient(create_app(replace(settings, managed_profile=None))) as reopened:
        reopened.headers["Authorization"] = "Bearer " + settings.token
        inventory = reopened.get("/v1/trained-models").json()
        model = next(item for item in inventory["items"] if item["id"] == identifier)
        name = reopened.get("/v1/inference/aliases/records").json()
        assert name["endpoint"] == endpoint and name["revision"] == 1 and name["blocker"]
        assert model["evaluation"]["gate_passed"]
        assert model["access"]["allowed"] and not model["serving"]["available"]
        retained = reopened.get(f"/v1/managed-runs/{identifier}/files/merged/model.safetensors")
        assert retained.status_code == 200, retained.text
        assert retained.content == exported.content
        assert reopened.get("/v1/managed-runs/catalog").json()["available"] is False

    if not from_draft:
        # Reuse the successful CPU run for an actual transfer, without training twice.
        from test_mcp_checkpoints import copy_trained_adapter

        adapter, checkpoint_sha256 = copy_trained_adapter(
            replace(settings, managed_profile=None), identifier, digest, manifest.json()["sha256"]
        )
        output = registered.compute.shared_root / "runs" / identifier / "output"
        from multiprocessing import get_context

        from faraday_compute.lora_import import import_adapter

        destination = settings.data_dir / "evaluation-worker"
        destination.mkdir(mode=0o700)
        review = import_adapter(adapter, base, destination, checkpoint_sha256)
        assert review["state"] == "preview" and not list(destination.iterdir())
        verified = import_adapter(
            adapter, base, destination, checkpoint_sha256, review["approval_digest"]
        )
        assert verified["state"] == "imported"
        assert {p.name for p in (destination / checkpoint_sha256).iterdir()} == {
            "adapter_config.json",
            "adapter_model.safetensors",
        }
        # A separate process must be able to load the copy from disk. The held-out
        # prompts stay in the test harness, never in the SFTP or import directories.
        cases = (
            app.state.managed_runs.files.sources._folder("datasets", dataset.json()["id"])
            / "test.eval.jsonl"
        )
        probes = [json.loads(row)["input"] for row in cases.read_text().splitlines()[:4]]
        assert len(probes) == 4
        worker = get_context("spawn").Process(
            target=check_portable_adapter,
            args=(destination / checkpoint_sha256, base, output, probes),
        )
        worker.start()
        try:
            worker.join(90)
            assert worker.exitcode == 0
        finally:
            if worker.is_alive():
                worker.kill()
                worker.join()


def check_portable_adapter(adapter, base, output, probes):
    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer

    config = json.loads((adapter / "adapter_config.json").read_text())
    assert config["base_model_name_or_path"] is None
    card = (output / "adapter" / "README.md").read_text()
    assert str(base.parent) not in card and "base_model:" not in card
    assert str(base.parent) not in json.dumps(config)

    options = dict(local_files_only=True, use_safetensors=True, use_kernels=False)
    fresh = AutoModelForCausalLM.from_pretrained(base, **options)
    merged = AutoModelForCausalLM.from_pretrained(output / "merged", **options)
    tokenizer = AutoTokenizer.from_pretrained(base, local_files_only=True)
    # Keep the original probes as well as the actual held-out requests.
    extras = ["record 70 result", "good record result", "bad record result", "record good bad"]
    tokens = tokenizer(probes + extras, return_tensors="pt")
    with torch.no_grad():
        initial = fresh.eval()(**tokens).logits
        restored = PeftModel.from_pretrained(fresh, adapter, local_files_only=True)
        actual = restored.eval()(**tokens).logits
        expected = merged.eval()(**tokens).logits
    assert not torch.allclose(initial, actual)
    torch.testing.assert_close(actual, expected, rtol=1e-4, atol=1e-4)
    assert torch.equal(actual[:, -1].argmax(-1), expected[:, -1].argmax(-1))


def test_local_profile_cannot_accept_cloud_placement(managed):
    runs, request = managed
    assert "instance_types" not in runs.catalog()["compute_rate"]
    pinned = request.model_copy(update={"instance_type": "ml.g5.xlarge"})
    with pytest.raises(Conflict, match="approved GPU"):
        runs.submit(pinned, "test")
    assert not runs.list()["items"]
