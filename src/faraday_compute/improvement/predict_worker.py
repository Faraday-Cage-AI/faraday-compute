"""Run an approved local checkpoint without exposing a model server or writing inputs."""

import contextlib
import os
import signal
import sys
import time
from pathlib import Path

from ..config import Settings
from ..environment_runtime import ReplaySession, parse_action
from ..local_lora.orders import format_order
from ..training_drafts import TrainingDrafts
from ..workflow_policy import prompt_ids
from .api import Improvements
from .final import verify_checkpoint
from .predict import MAX_SECONDS, Answer, CheckpointApproval, Predictions, plan_for, safe_text
from .scoring import decoder, text_ids


def predict_one(plan, item, tokenizer, generate):
    usage = {"input_tokens": 0, "output_tokens": 0}
    started = time.perf_counter()
    replayed = 0

    def finish(status, output=None):
        if output is not None and (len(output) > 16000 or not safe_text(output)):
            status, output = "invalid_output", None
        return Answer(
            status=status,
            output=output,
            replayed_calls=replayed,
            ms=round((time.perf_counter() - started) * 1000, 3),
            **usage,
        )

    checkpoint = plan.checkpoint
    if checkpoint.metric != "replay":
        prompt = format_order(item.prompt) if plan.order_balance else item.prompt
        output = generate(text_ids(tokenizer, checkpoint.method, prompt), usage=usage)
        if output is None:
            return finish("incomplete")
        if checkpoint.metric == "json_match":
            try:
                parse_action(output)
            except (ValueError, RecursionError):
                return finish("invalid_output")
        return finish("answered", output)

    # New inputs have no answer key. Feed results only after an exact recorded
    # action and intercept the final answer before ReplaySession would grade it.
    session = ReplaySession(
        {
            "input": item.prompt,
            "calls": [c.model_dump(mode="json") for c in item.calls],
        }
    )
    for _ in range(1 + len(item.calls)):
        raw = generate(prompt_ids(tokenizer, session.messages), usage=usage)
        if raw is None:
            return finish("incomplete")
        try:
            action = parse_action(raw)
            if not isinstance(action, dict):
                return finish("invalid_output")
            if set(action) == {"final"}:
                if not isinstance(action["final"], str):
                    return finish("invalid_output")
                if replayed != len(item.calls):
                    return finish("incomplete")
                return finish("answered", action["final"])
            session.step(action)
        except (TypeError, ValueError, RecursionError):
            return finish("invalid_output")
        if session.status != "running":
            return finish(
                "unrecorded_action" if session.status == "out_of_coverage" else "invalid_output"
            )
        replayed += 1
    return finish("incomplete")


def work(service, key, body):
    import torch

    def current():
        plan, inputs = plan_for(
            service, key, body, body.evidence_kind == "synthetic", body.review_id
        )
        if not body.approved or plan.digest() != body.approved_prediction_id:
            raise ValueError("The approved prediction changed")
        return plan, inputs, verify_checkpoint(service, plan.checkpoint, inputs)

    plan, inputs, merged = current()
    tokenizer, generate, _ = decoder(merged, inputs.profile, plan.checkpoint.metric)
    with torch.inference_mode():
        answers = [predict_one(plan, item, tokenizer, generate) for item in body.examples]
    current()
    return Predictions(
        prediction_id=plan.digest(),
        predictions=answers,
        retained=False,
        provider_requests=0,
        seconds=0,
    ).check(plan)


def main():
    os.umask(0o077)
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.alarm(MAX_SECONDS)
    data, tenant, key = sys.argv[1:]
    with contextlib.redirect_stdout(sys.stderr):
        service = Improvements(TrainingDrafts(Settings(data_dir=Path(data), tenant=tenant)))
        body = CheckpointApproval.model_validate_json(sys.stdin.buffer.read())
        result = work(service, key, body)
    sys.stdout.buffer.write(result.model_dump_json().encode())


if __name__ == "__main__":
    main()
