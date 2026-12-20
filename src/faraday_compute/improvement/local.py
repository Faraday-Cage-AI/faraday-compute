"""Fit plain LoRA, preference and recorded-workflow policies with the existing trainer."""

import gc
import shutil
import time
from pathlib import Path
from uuid import uuid4

from ..compute_policy import require_local_compute
from ..model_snapshot import inspect_model
from ..reward_artifact import verify_reward
from ..training import train
from ..training_artifact import binding_for, verify
from ..training_metrics import FILENAME, MetricsSnapshot
from ..workflow_training import NoRewardSignalError
from .scoring import score


def contrast(path, binding):
    metrics = MetricsSnapshot.model_validate_json((path / FILENAME).read_bytes())
    if metrics.binding != binding or not metrics.optimizer_finished:
        raise ValueError("Incomplete policy metrics")
    # One group per optimizer step. A batch-wide standard deviation alone could
    # just reflect different prompts. Require within-group contrast and gradients.
    count = sum(
        p.values.get("frac_reward_zero_std", 1) < 1
        and p.values.get("grad_norm", 0) > 0
        and p.values.get("reward_std", 0) > 0
        for p in metrics.points
    )
    if not count:
        raise NoRewardSignalError("No measured reward contrast with a gradient")
    return count


def release():
    import torch

    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


class Local:
    def __init__(self, inputs, directory, check):
        from .inputs import profile_digest

        if (
            inputs.profile.required_cases
            and not inputs.plan.aws
            and profile_digest(inputs.profile) != inputs.plan.profile_sha256
        ):
            raise ValueError("Required cases changed after review")
        if len(inputs.profile.required_cases or []) != (inputs.plan.required_count or 0):
            raise ValueError("Required cases changed after review")
        self.inputs = inputs
        self.directory = directory
        self.check = check
        self.receipts = {}
        self.last_seconds = 0

    def path(self, number):
        return self.directory / f"trial-{number}"

    def discard(self, number):
        if self.path(number).exists():
            shutil.rmtree(self.path(number))

    def fit(self, number, knobs):
        require_local_compute()
        from transformers import set_seed

        self.check()
        release()
        set_seed(42)
        p, plan = self.inputs.profile, self.inputs.plan
        config = dict(
            tenant=p.tenant,
            method=p.method,
            base_model_path=p.base_model_path,
            base_model_sha256=p.base_model_sha256,
            dataset_path=str(self.inputs.training),
            dataset_sha256=self.inputs.training_sha256,
            max_steps=plan.steps_per_trial,
            max_length=p.max_length,
            max_completion_length=p.max_completion_length,
            num_generations=p.num_generations,
            batch_size=p.batch_size,
            gradient_accumulation_steps=plan.num_generations or 1,
            **knobs.model_dump(),
        )
        if p.method.endswith("_env"):
            config["workflow_protocol"] = "harbor-json-v1"
        if p.method == "sft":
            config["enable_thinking"] = False
            if plan.order_balance:
                config["order_balance"] = plan.order_balance
        if p.method == "reward":
            config.update(feedback_origin=p.feedback_origin, feedback_ref=p.feedback_ref)
        if p.method == "grpo":
            reward = verify_reward(Path(p.reward_model_path), p.reward_model_sha256)
            if reward["dataset_sha256"] != self.inputs.preference_sha256:
                raise ValueError("Use a reward model fitted on this source's training pairs")
            if plan.evidence_kind == "synthetic" and reward["feedback_origin"] == "human":
                raise ValueError("Synthetic data cannot qualify human feedback")
            config.update(
                reward_model_path=p.reward_model_path, reward_model_sha256=p.reward_model_sha256
            )
        binding = binding_for(uuid4().hex, config)
        start = time.perf_counter()
        try:
            report = train(
                dict(
                    **config,
                    artifact_binding=binding.model_dump(),
                    output_path=str(self.path(number)),
                )
            )
        finally:
            self.last_seconds = time.perf_counter() - start
        if report["steps"] != plan.steps_per_trial:
            raise ValueError("Incomplete fit")
        if plan.order_balance and report.get("order_grades") != plan.order_grades:
            raise ValueError("Order training coverage changed after review")
        info = dict(training_seconds=self.last_seconds, learning_kind=report.get("learning_kind"))
        if p.method == "grpo_env":
            updates = report["workflow_counts"]["policy_updates"]
            if not updates:
                raise NoRewardSignalError("No policy update")
            info["policy_updates"] = updates
        elif p.method == "grpo":
            info["contrast_intervals"] = contrast(self.path(number), binding)
        self.receipts[number] = binding, report["artifact_sha256"]
        return info

    def verify(self, number):
        binding, digest = self.receipts[number]
        verify(self.path(number), binding, digest)
        return digest

    def measure(self, number, *, confirmation):
        self.check()
        release()
        p = self.inputs.profile
        if number == 0:
            path = Path(p.base_model_path)
            inspect_model(path, p.base_model_sha256)
        else:
            self.verify(number)
            path = self.path(number) / "merged"
        cases = self.inputs.confirmation if confirmation else self.inputs.search
        required_count = 0
        if number and confirmation and p.required_cases:
            required_count = len(p.required_cases)
            cases = [
                *cases,
                *(item.model_dump(exclude={"evidence_kind"}) for item in p.required_cases),
            ]
        if self.inputs.plan.order_balance:
            from ..local_lora.orders import format_order

            cases = [
                {
                    **row,
                    "input": format_order(
                        row["input"], trained_grades=self.inputs.plan.order_grades
                    ),
                }
                for row in cases
            ]
        return score(
            path,
            p,
            self.inputs.plan.metric,
            cases,
            required_count=required_count,
            explain=self.inputs.plan.evidence_kind == "synthetic",
        )
