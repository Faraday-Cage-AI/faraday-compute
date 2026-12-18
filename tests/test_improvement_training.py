"""Real tiny-model integration. No provider, downloads, substituted logits or rewards."""

import json

import pytest


def test_real_lora_search_and_rl_on_grouped_drafts(tmp_path, monkeypatch, offline_model_kernels):
    from faraday_compute.improvement.contracts import Request, Run
    from faraday_compute.improvement.demo import prepare
    from faraday_compute.improvement.inputs import resolve
    from faraday_compute.improvement.worker import work
    from faraday_compute.training_artifact import MANIFEST, TrainingBinding, verify

    pytest.importorskip("trl")
    root = tmp_path.resolve() / "local"
    drafts, items = prepare(root)
    monkeypatch.setenv("FARADAY_IMPROVEMENT_PROFILES", str(root / "profiles.json"))
    assert set(items) == {"sft", "dpo", "grpo", "reward", "sft_env", "grpo_env"}
    for method, draft in items.items():
        request = Request(
            draft_id=draft["id"], draft_digest=draft["digest"], trials=2, min_accuracy_pct=80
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
        directory = root / method
        directory.mkdir()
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
        else:
            assert not list(directory.glob("trial-*")) and not run.artifact_sha256
