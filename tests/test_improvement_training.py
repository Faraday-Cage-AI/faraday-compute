"""Real tiny-model integration. No provider, downloads, substituted logits or rewards."""

import json
import time

import pytest


def test_real_lora_search_and_rl_on_grouped_drafts(tmp_path, monkeypatch, offline_model_kernels):
    from faraday_compute.improvement.api import Improvements
    from faraday_compute.improvement.contracts import Request, Run
    from faraday_compute.improvement.demo import prepare
    from faraday_compute.improvement.final import FinalTests, TestApproval, evaluate
    from faraday_compute.improvement.inputs import resolve
    from faraday_compute.improvement.worker import work, write
    from faraday_compute.store import Conflict
    from faraday_compute.training_artifact import MANIFEST, TrainingBinding, verify

    pytest.importorskip("trl")
    root = tmp_path.resolve() / "local"
    drafts, items = prepare(root)
    monkeypatch.setenv("FARADAY_IMPROVEMENT_PROFILES", str(root / "profiles.json"))
    assert set(items) == {"sft", "dpo", "grpo", "reward", "sft_env", "grpo_env"}
    for method, draft in items.items():
        request = Request(
            draft_id=draft["id"],
            draft_digest=draft["digest"],
            trials=2,
            min_accuracy_pct=80,
            min_latency_reduction_pct=20 if method == "sft" else None,
        )
        inputs = resolve(drafts, request)
        workflow = method.endswith("_env")
        assert inputs.plan.steps_per_trial == (120 if workflow else 12 if method == "grpo" else 40)
        assert inputs.plan.start.lora_rank == (8 if workflow else 4)
        assert inputs.plan.start.learning_rate == (0.004 if workflow else 0.002)
        assert {row["id"] for row in inputs.search}.isdisjoint(
            row["id"] for row in inputs.confirmation
        )
        assert (
            inputs.plan.search_count + inputs.plan.confirmation_count
            == draft["source"]["counts"]["dev"]
        )
        service = Improvements(drafts)
        directory = service.root / inputs.plan.run_id
        directory.mkdir(parents=True)
        work(drafts, directory, Run(plan=inputs.plan))
        run = Run.model_validate_json((directory / "result.json").read_bytes())
        assert run.state in {"kept", "recommended"}
        assert run.history[0].decision == "baseline"
        assert run.history[0].number == int(method == "reward")
        assert 1 <= sum(t.settings is not None for t in run.history) <= request.trials
        for t in run.history:
            if t.score:
                assert t.score.total == inputs.plan.search_count and t.score.p95_ms > 0
        if method == "sft":
            assert run.plan.required_count == 2
            assert run.plan.min_latency_reduction_pct == 20
            assert len(run.history) == 3
            assert "priority" not in run.model_dump_json()
            if run.confirmation:
                assert run.confirmation.required.total == 2
                if run.confirmation.required.correct < 2:
                    assert run.state == "kept"
        else:
            assert "required_count" not in run.plan.model_dump()
        if method == "grpo_env":
            assert any((t.policy_updates or 0) > 0 for t in run.history)
        elif method == "grpo":
            assert any(
                (t.contrast_intervals or 0) > 0 and t.learning_kind == "synthetic_reward_rl"
                for t in run.history
            )
        if workflow:
            assert run.state == "recommended"
            score = run.confirmation.candidate
            assert 100 * score.correct >= request.min_accuracy_pct * score.total
        if run.state == "recommended":
            assert run.confirmation.decision == "improved" and not run.confirmation.regressions
            assert run.confirmation.candidate.correct > run.confirmation.baseline.correct
            path = directory / f"trial-{run.recommended_trial}"
            assert list(directory.glob("trial-*")) == [path]
            binding = TrainingBinding.model_validate(
                json.loads((path / MANIFEST).read_text())["binding"]
            )
            receipt = verify(path, binding, run.artifact_sha256)
            assert receipt["training"]["dataset_sha256"] == inputs.training_sha256
            assert receipt["state"] == "requires_evaluation"
            if method in ("sft", "grpo_env"):
                write(directory, run)
                tests = FinalTests(service)
                key = run.plan.run_id
                preview = tests.preview(key, True)
                body = TestApproval(approved_test_id=preview["test_id"])
                assert tests.status(key) is None
                assert tests.start(key, body, True, "tester").state == "running"
                deadline = time.monotonic() + run.plan.timeout_seconds + 10
                while (
                    final := tests.status(key)
                ).state == "running" and time.monotonic() < deadline:
                    time.sleep(0.1)
                assert final.state == "completed"
                assert final.plan.cases == draft["source"]["counts"]["test"]
                assert final.baseline.total == final.candidate.total == final.plan.cases
                assert final.candidate.correct > final.baseline.correct
                assert final.decision == "improved"
                assert "batch-" not in final.model_dump_json()
                assert tests.start(key, body, True, "tester") == final
                assert service.status(key) == run
                with pytest.raises(Conflict, match="already used"):
                    tests.preview(key, True)
                if method == "grpo_env":
                    from faraday_compute.improvement.predict import (
                        CheckpointApproval,
                        CheckpointPredictions,
                        PredictionRequest,
                    )

                    cases = PredictionRequest(
                        evidence_kind="synthetic",
                        examples=[
                            dict(
                                prompt=f"shipment-{n} lookup",
                                calls=[
                                    dict(
                                        name="stock",
                                        description="Read status",
                                        arguments={},
                                        result=level,
                                    )
                                ],
                            )
                            for n, level in enumerate(("low", "full"))
                        ],
                    )
                    predictions = CheckpointPredictions(service)
                    review = predictions.preview(key, cases, True, "tester")
                    request_body = CheckpointApproval(
                        **cases.model_dump(),
                        approved=True,
                        review_id=review["plan"].review_id,
                        approved_prediction_id=review["prediction_id"],
                    )
                    result = predictions.predict(key, request_body, True, "tester")
                    assert [p.output for p in result.predictions] == ["hold", "ship"]
                    assert all(p.replayed_calls == 1 for p in result.predictions)
                    assert tests.status(key) == final
                # Model bytes must still match the exact approved receipt.
                (path / "merged" / "config.json").write_text("{}")
                with pytest.raises(ValueError):
                    evaluate(service, final.plan)

        else:
            assert not list(directory.glob("trial-*")) and not run.artifact_sha256


def test_greedy_token_measurement_drops_eos_and_preserves_scores():
    from faraday_compute.improvement.scoring import GreedyConfidence

    torch = pytest.importorskip("torch")
    observer = GreedyConfidence()
    for values in ([8.0, 1.0, 0.0], [0.0, 0.0, -100.0], [0.0, 0.0, 0.0]):
        scores = torch.tensor([values])
        assert observer(None, scores) is scores and scores.tolist() == [values]
    assert observer.sample(2).model_dump() == {"index": 2, "probability": 0.5}
    assert observer.sample(3).index == 3
    assert observer.sample(0) is None
    assert all(value.numel() == 1 for value in observer.values)


def _recovery_worker(root, name, config, step):
    """Use a fresh process and record the samples actually reaching the optimizer."""
    import random
    from dataclasses import replace
    from unittest.mock import patch

    import torch
    from transformers import set_seed
    from trl import SFTTrainer

    from faraday_compute.recovery_archive import RecoveryArchive
    from faraday_compute.training import train
    from faraday_compute.training_artifact import TrainingBinding

    torch.set_num_threads(1)
    set_seed(42)
    output = root / name
    original = SFTTrainer.training_step

    def observe(self, model, inputs, *args, **kwargs):
        row = [self.state.global_step, inputs["input_ids"].tolist(), random.random()]
        with (root / (name + ".jsonl")).open("a") as log:
            print(json.dumps(row), file=log)
        return original(self, model, inputs, *args, **kwargs)

    binding = TrainingBinding.model_validate(config["artifact_binding"])
    archive = RecoveryArchive(root / "retained", root / "receipts", binding)
    plan = None
    if name not in {"control", "sampled"}:
        plan = archive.plan(root / (name + "-private"), 2, resume_step=step)
    if name == "interrupted":

        def interrupt(point):
            archive.retain(point)
            raise SystemExit(42)

        plan = replace(plan, publish=interrupt)
    with patch.object(SFTTrainer, "training_step", observe):
        result = train({**config, "output_path": str(output)}, recovery=plan)
    assert result["steps"] == config["max_steps"]


def test_lora_sft_recovers_mid_epoch_in_fresh_process(tmp_path, offline_model_kernels):
    import multiprocessing
    import shutil
    from uuid import uuid4

    pytest.importorskip("trl")
    import torch
    from safetensors.torch import load_file

    from faraday_compute.improvement.demo import tiny_model
    from faraday_compute.recovery_archive import RecoveryArchive
    from faraday_compute.source_data import jsonl, sha
    from faraday_compute.training_artifact import MANIFEST, binding_for, verify

    root = tmp_path.resolve()
    model = root / "base"
    data = root / "data.jsonl"
    rows = [
        {
            "prompt": " ".join("full" if d == "1" else "low" for d in f"{i:04b}") + " ",
            "completion": ("ship" if i % 2 else "hold") + " <eos>",
        }
        for i in range(12)
    ]
    data.write_bytes(jsonl(rows))
    config = dict(
        tenant="test",
        method="sft",
        base_model_path=str(model),
        base_model_sha256=tiny_model(model),
        dataset_path=str(data),
        dataset_sha256=sha(data.read_bytes()),
        max_steps=5,
        max_length=32,
        batch_size=1,
        gradient_accumulation_steps=2,
        learning_rate=0.0002,
        lora_rank=2,
        enable_thinking=False,
    )
    binding = binding_for(uuid4().hex, config)
    config["artifact_binding"] = binding.model_dump(mode="json")

    def run(name, step=None, spec=None):
        worker = multiprocessing.get_context("spawn").Process(
            target=_recovery_worker, args=(root, name, spec or config, step)
        )
        worker.start()
        worker.join(150)
        if worker.is_alive():
            worker.terminate()
            worker.join(15)
            pytest.fail("Training subprocess did not exit")
        assert worker.exitcode == (42 if name == "interrupted" else 0)
        return [json.loads(r) for r in (root / (name + ".jsonl")).read_text().splitlines()]

    control = run("control")
    from time import time

    from cryptography.fernet import Fernet

    from faraday_compute.development_samples import INPUT, OUTPUT, DevelopmentInput, Plan, Report

    dev = DevelopmentInput(
        run_id=uuid4().hex,
        key=Fernet.generate_key().decode(),
        expires_at=int(time()) + 240,
        prompts=["low full low full low", "low low full full low"],
        plan=Plan(
            every_steps=2,
            steps=[2, 4],
            prompts=2,
            max_new_tokens=4,
            max_output_tokens=16,
            delivery="during_training",
            dev_sha256="f" * 64,
        ),
    )
    (root / INPUT).write_bytes(dev.model_dump_json().encode())
    sampled = {
        **config,
        "sample_every_steps": 2,
        "development_sha256": sha((root / INPUT).read_bytes()),
    }
    del sampled["artifact_binding"]
    sampled["artifact_binding"] = binding_for(dev.run_id, sampled).model_dump(mode="json")
    assert run("sampled", spec=sampled) == control
    assert not list((root / "sampled").rglob("checkpoint-*"))
    report = Report.model_validate_json(
        Fernet(dev.key).decrypt((root / "sampled" / OUTPUT).read_bytes())
    )
    assert report.state == "complete" and [r.step for r in report.rounds] == [2, 4]
    assert all(len(r.answers) == 2 for r in report.rounds)
    initial = run("interrupted")
    assert [i[0] for i in initial] == [0, 0, 1, 1]
    assert not (root / "interrupted" / MANIFEST).exists()
    shutil.rmtree(root / "interrupted-private")
    archive = RecoveryArchive(root / "retained", root / "receipts", binding)
    assert [item.step for item in archive.steps()] == [2]
    remaining = run("resumed", 2)
    assert [item.step for item in archive.steps()] == [4, 2]
    assert [i[0] for i in remaining] == [2, 2, 3, 3, 4, 4]
    assert len({json.dumps(i[1]) for i in control}) == 10
    assert initial + remaining == control
    for folder in (root / "control", root / "resumed"):
        record = json.loads((folder / MANIFEST).read_text())
        verify(folder, binding, record["sha256"])
        assert not list(folder.rglob("*.pt")) and not list(folder.rglob("*.pth"))
        assert not list(folder.rglob("checkpoint-*"))
    for filename in ("adapter/adapter_model.safetensors", "merged/model.safetensors"):
        expected = load_file(root / "control" / filename)
        for name in ("resumed", "sampled"):
            actual = load_file(root / name / filename)
            assert actual.keys() == expected.keys()
            for key in expected:
                torch.testing.assert_close(actual[key], expected[key], rtol=0, atol=0)


def test_fresh_sft_loads_merged_weights_and_resets_optimizer(
    tmp_path, offline_model_kernels, monkeypatch
):
    from uuid import uuid4

    pytest.importorskip("trl")
    import torch
    from safetensors.torch import load_file
    from trl import SFTTrainer

    from faraday_compute.improvement.demo import tiny_model
    from faraday_compute.source_data import jsonl, sha
    from faraday_compute.training import train
    from faraday_compute.training_artifact import binding_for, verify

    root = tmp_path.resolve()
    data = root / "data.jsonl"
    data.write_bytes(
        jsonl(
            [
                {"prompt": prompt + " ", "completion": answer + " <eos>"}
                for prompt, answer in [
                    ("full full", "ship"),
                    ("full low", "hold"),
                    ("low low", "hold"),
                    ("low full", "ship"),
                ]
            ]
        )
    )

    def run(model, digest, target, steps):
        spec = dict(
            tenant="test",
            method="sft",
            base_model_path=str(model),
            base_model_sha256=digest,
            dataset_path=str(data),
            dataset_sha256=sha(data.read_bytes()),
            max_steps=steps,
            max_length=32,
            batch_size=1,
            gradient_accumulation_steps=1,
            learning_rate=0.001,
            lora_rank=2,
            enable_thinking=False,
        )
        binding = binding_for(uuid4().hex, spec)
        report = train(
            {
                **spec,
                "artifact_binding": binding.model_dump(mode="json"),
                "output_path": str(target),
            }
        )
        assert report["steps"] == steps
        verify(target, binding, report["artifact_sha256"])
        return report, binding

    base, first, second = root / "base", root / "first", root / "second"
    parent, binding = run(base, tiny_model(base), first, 3)
    weights = first / "merged"
    key = "transformer.h.0.attn.c_attn.weight"
    expected = load_file(weights / "model.safetensors")[key]
    assert not torch.equal(expected, load_file(base / "model.safetensors")[key])
    observed = []
    original = SFTTrainer.training_step

    def observe(trainer, model, *args, **kwargs):
        if not observed:
            assert not trainer.optimizer.state
            bank = trainer.accelerator.unwrap_model(model).get_base_model()
            actual = bank.transformer.h[0].attn.c_attn.weight
            torch.testing.assert_close(actual.detach().cpu(), expected, rtol=0, atol=0)
        observed.append(trainer.state.global_step)
        return original(trainer, model, *args, **kwargs)

    monkeypatch.setattr(SFTTrainer, "training_step", observe)
    child, new_binding = run(weights, parent["model_sha256"], second, 2)
    assert observed == [0, 1]
    assert binding.run_id != new_binding.run_id
    assert child["base_model_sha256"] == parent["model_sha256"]
    assert not torch.equal(expected, load_file(second / "merged/model.safetensors")[key])
    assert not list(second.rglob("*.pt")) and not list(second.rglob("checkpoint-*"))
    verify(first, binding, parent["artifact_sha256"])
