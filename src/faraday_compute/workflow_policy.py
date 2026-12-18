"""LoRA on recorded JSON actions, with on-policy, group-relative trajectory rewards.

The isolated GPU uses the portable replay rules shared with Harbor. Only the operator
has the test split and runs the independent Harbor job against the served policy.
"""

import math
import random
from types import SimpleNamespace

from .compute_policy import require_local_compute
from .environment_runtime import ReplaySession, canonical, parse_action
from .training_metrics import MAX_POINTS, MetricsWriter
from .workflow_training import NoRewardSignalError, WorkflowRewardSignal


def demonstrations(tasks):
    for task in tasks:
        session = ReplaySession(task)
        actions = [{"tool": c["name"], "arguments": c["arguments"]} for c in task["calls"]]
        for action in [*actions, {"final": task["expected"]}]:
            yield list(session.messages), canonical(action)
            session.step(action)
        if session.status != "passed":
            raise ValueError("Invalid reviewed workflow")


def prompt_ids(tokenizer, messages):
    return tokenizer.apply_chat_template(
        messages,
        tokenize=True,
        return_dict=False,
        add_generation_prompt=True,
        enable_thinking=False,
    )


def supervised_examples(tasks, tokenizer, config):
    for messages, answer in demonstrations(tasks):
        prompt = prompt_ids(tokenizer, messages)
        target = tokenizer.encode(answer, add_special_tokens=False) + [tokenizer.eos_token_id]
        if (
            len(prompt) + config["max_completion_length"] > config["max_length"]
            or len(target) > config["max_completion_length"]
        ):
            raise ValueError("Reviewed workflow exceeds the per-action token budget")
        yield prompt, target


def log_probs(model, prompt, targets, temperature):
    import torch

    # Each row includes the sampled stop token. Never train on the prompt or tool outputs.
    ids = torch.tensor([prompt + targets], device=model.device)
    logits = model(input_ids=ids[:, :-1], use_cache=False).logits[0, -len(targets) :].float()
    return (
        (logits / temperature).log_softmax(-1).gather(1, ids[0, -len(targets) :, None]).squeeze(1)
    )


def sample_group(model, tokenizer, task, config, temperature):
    import torch

    count = config["num_generations"]
    sessions = [ReplaySession(task) for _ in range(count)]
    paths = [[] for _ in sessions]
    for _ in range(1 + len(task["calls"])):
        live = [i for i, s in enumerate(sessions) if s.status == "running"]
        if not live:
            break
        # A recorded task has exactly one valid prefix at each decision point.
        prompts = [prompt_ids(tokenizer, sessions[i].messages) for i in live]
        prompt = prompts[0]
        if (
            any(p != prompt for p in prompts)
            or len(prompt) + config["max_completion_length"] > config["max_length"]
        ):
            raise ValueError("Unexpected recorded path or context length")
        ids = torch.tensor(prompts, device=model.device)
        with torch.no_grad():
            answers = model.generate(
                input_ids=ids,
                attention_mask=torch.ones_like(ids),
                do_sample=True,
                temperature=temperature,
                top_k=0,
                top_p=1.0,
                repetition_penalty=1.0,
                max_new_tokens=config["max_completion_length"],
                use_cache=True,
                pad_token_id=tokenizer.pad_token_id,
                eos_token_id=tokenizer.eos_token_id,
            )[:, len(prompt) :].tolist()
        for i, tokens in zip(live, answers, strict=True):
            complete = tokenizer.eos_token_id in tokens
            if complete:
                tokens = tokens[: tokens.index(tokenizer.eos_token_id) + 1]
            paths[i].append((prompt, tokens))
            try:
                if not complete:
                    raise ValueError("Truncated action")
                sessions[i].step(parse_action(tokenizer.decode(tokens, skip_special_tokens=True)))
            except (ValueError, TypeError, RecursionError):
                sessions[i].status = "invalid_action"
    return paths, [s.reward for s in sessions]


def policy_gradient(model, paths, rewards, temperature, beta, scale):
    """One fresh on-policy update. Ratio starts at one, with a frozen-base KL penalty."""
    import torch

    scores = torch.tensor(rewards, dtype=torch.float32, device=model.device)
    advantage = (scores - scores.mean()) / (scores.std(unbiased=False) + 1e-4)
    total = 0.0
    for path, weight in zip(paths, advantage, strict=True):
        n = sum(len(tokens) for _, tokens in path)
        for prompt, tokens in path:
            with torch.no_grad(), model.disable_adapter():
                ref = log_probs(model, prompt, tokens, temperature)
            logp = log_probs(model, prompt, tokens, temperature)
            diff = ref - logp
            kl = diff.exp() - diff - 1
            ratio = (logp - logp.detach()).exp()
            loss = (beta * kl - weight * ratio).sum() / (n * len(paths) * scale)
            loss.backward()
            total += loss.item()
    return total


def optimize(model, tokenizer, adapter, tasks, config, binding, output):
    require_local_compute()
    import torch
    from peft import get_peft_model

    rng = random.Random(42)
    torch.manual_seed(42)
    steps = config["max_steps"]
    rl = config["method"] == "grpo_env"
    warm = min(steps - 1, max(1, steps // 2)) if rl else steps
    width = config["batch_size"] * config["gradient_accumulation_steps"]
    count = config["num_generations"]
    examples = list(supervised_examples(tasks, tokenizer, config))
    if not examples or warm < 1 or (rl and width % count):
        raise ValueError("Workflow RL needs demonstrations and complete generation groups")
    model = get_peft_model(model, adapter).to("cuda" if torch.cuda.is_available() else "cpu")
    model.eval()  # Disable dropout for sampling and re-scoring. Gradients remain enabled.
    params = [p for p in model.parameters() if p.requires_grad]
    rate = config["learning_rate"]
    optimizer = torch.optim.AdamW(params, lr=rate)
    writer = MetricsWriter(output, config, binding)
    signal = WorkflowRewardSignal(count)
    temperature = 1.45
    losses = []
    updates = 0
    for step in range(1, steps + 1):
        if step == warm + 1:
            # Do not carry imitation momentum into the first policy gradient.
            rate = min(rate, 1e-5)
            optimizer = torch.optim.AdamW(params, lr=rate)
        optimizer.zero_grad(set_to_none=True)
        loss = 0.0
        logs = {"learning_rate": rate}
        if step <= warm:
            for _ in range(width):
                prompt, tokens = rng.choice(examples)
                objective = -log_probs(model, prompt, tokens, 1.0).mean() / width
                objective.backward()
                loss += objective.item()
        else:
            groups = width // count
            all_rewards = []
            for _ in range(groups):
                task = rng.choice(tasks)
                paths, rewards = sample_group(model, tokenizer, task, config, temperature)
                signal.observe(rewards, [task["id"]] * count)
                all_rewards.extend(rewards)
                if len(set(rewards)) > 1:
                    loss += policy_gradient(
                        model, paths, rewards, temperature, config["kl_beta"], groups
                    )
            logs["reward"] = sum(all_rewards) / len(all_rewards)
            # Increase exploration after saturated groups, narrow it after total failure.
            # The sampling and gradient passes always use the same temperature.
            if logs["reward"] == 1:
                temperature = min(2.5, temperature + 0.15)
            elif logs["reward"] == 0:
                temperature = max(0.7, temperature - 0.15)
        norm = torch.nn.utils.clip_grad_norm_(params, 1.0, error_if_nonfinite=True).item()
        if not math.isfinite(loss):
            raise ValueError("Nonfinite workflow loss")
        if norm > 0:
            optimizer.step()
            updates += int(step > warm)
        losses.append(loss)
        if step % math.ceil(steps / MAX_POINTS) == 0 or step == steps:
            writer.record(step, dict(logs, loss=loss, grad_norm=norm), finished=step == steps)
    if rl and (not signal.groups_with_contrast or not updates):
        raise NoRewardSignalError("No contrasting workflow rewards. Withholding the adapter.")
    stats = dict(supervised_steps=warm, policy_updates=updates, **signal.report())
    return model, SimpleNamespace(global_step=steps, training_loss=sum(losses) / steps), stats
