"""Optional development checks on the current model, with no extra optimizer steps."""

import os
import tempfile
import time
from pathlib import Path

from cryptography.fernet import Fernet

from .development_samples import OUTPUT, Answer, Report, Round
from .source_data import encode
from .text_training import prompt_tokens


def _publish(output, cipher, report):
    # Never append a partial answer or put readable generations into an archive.
    body = cipher.encrypt(encode(report.model_dump(mode="json")))
    if len(body) > 2 * 1024**2:
        raise ValueError("Development sample record exceeded its limit")
    fd, temporary = tempfile.mkstemp(dir=output, prefix=".sample-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, output / OUTPUT)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _tokens(tokenizer, data, config):
    result = []
    for prompt in data.prompts:
        if config.get("order_balance"):
            from .local_lora.orders import require_order

            prompt = require_order(prompt).format_v1()
        result.append(prompt_tokens(tokenizer, prompt, config.get("enable_thinking")))
    return result


def _answer(model, tokenizer, ids, limit, allowed):
    """Greedy decoding, one bounded prompt at a time. Check the lease between tokens."""
    import torch

    tokens = torch.tensor([ids], device=model.device, dtype=torch.long)
    generated = []
    for _ in range(limit):
        if not allowed():
            return None
        logits = model(input_ids=tokens, use_cache=False).logits
        token = logits[:, -1].argmax(dim=-1)
        del logits
        generated.append(token.item())
        if generated[-1] == tokenizer.eos_token_id:
            break
        tokens = torch.cat((tokens, token[:, None]), dim=1)
    return Answer(
        text=tokenizer.decode(generated, skip_special_tokens=True),
        tokens=len(generated),
        at_limit=generated[-1] != tokenizer.eos_token_id,
    )


def sample_callback(tokenizer, data, config, binding):
    from transformers import TrainerCallback

    class Sample(TrainerCallback):
        def __init__(self):
            self.output = Path(config["output_path"])
            self.cipher = Fernet(data.key)
            self.report = Report(
                contract_sha256=binding.contract_sha256, rounds=[], state="running"
            )
            self.stop_at = time.monotonic() + max(0, data.expires_at - time.time())

        def allowed(self):
            return (
                time.time() < data.expires_at
                and time.monotonic() < self.stop_at
                and not (self.output.parent / "training.stop").exists()
            )

        def write(self, state):
            self.report.state = state
            _publish(self.output, self.cipher, self.report)

        def sample(self, model, step):
            if not self.allowed():
                self.write("expired")
                return
            import torch

            limit = data.plan.max_new_tokens
            inputs = _tokens(tokenizer, data, config)
            if any(not ids or len(ids) + limit > config["max_length"] for ids in inputs):
                self.write("context_limit")
                return
            modes = [(module, module.training) for module in model.modules()]
            try:
                with (
                    torch.random.fork_rng(
                        devices=[model.device] if model.device.type == "cuda" else []
                    ),
                    torch.no_grad(),
                ):
                    model.eval()
                    answers = []
                    for ids in inputs:
                        value = _answer(model, tokenizer, ids, limit, self.allowed)
                        if value is None or not self.allowed():
                            self.write("expired")
                            return
                        answers.append(value)
            finally:
                for module, training in modes:
                    module.training = training
            self.report.rounds.append(Round(step=step, answers=answers))
            self.write("complete" if step == data.plan.steps[-1] else "running")

        def on_step_end(self, args, state, control, model=None, **kwargs):
            step = state.global_step
            if (
                self.report.state != "running"
                or step not in data.plan.steps
                or control.should_training_stop
                or state.is_world_process_zero is False
            ):
                return
            if step != data.plan.steps[len(self.report.rounds)] or args.world_size != 1:
                self.report.state = "interrupted"
                return
            try:
                self.sample(model, step)
            except (OSError, ValueError, RuntimeError, TypeError, OverflowError):
                # A failed check is optional. Never retry it, log the prompt or relaunch the worker.
                self.report.state = "interrupted"

    return Sample()
