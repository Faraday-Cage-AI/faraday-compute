"""Build a tiny offline example in a new local workspace. No model downloads."""

import argparse
from pathlib import Path

from ..compute_policy import require_local_compute
from ..config import Settings
from ..environment_data import EnvironmentStore
from ..environment_demo import example
from ..environment_runtime import canonical
from ..model_snapshot import inspect_model
from ..source_data import encode, jsonl
from ..source_models import DatasetSpec, SourceSpec
from ..training import train
from ..training_draft_models import TrainingDraftCreate
from ..training_drafts import TrainingDrafts
from .contracts import Profile


def tiny_model(folder):
    """Teach a small GPT-2 the output syntax with no association between input and answer."""
    require_local_compute()
    import torch
    from tokenizers import Tokenizer
    from tokenizers.models import WordLevel
    from tokenizers.pre_tokenizers import WhitespaceSplit
    from transformers import GPT2Config, GPT2LMHeadModel, PreTrainedTokenizerFast

    torch.manual_seed(17)
    torch.set_num_threads(1)
    labels = ["hold", "ship"]
    finals = [canonical({"final": value}) for value in labels]
    tool = canonical({"tool": "stock", "arguments": {}})
    words = [
        "<pad>",
        "<eos>",
        "<unk>",
        "lookup",
        "low",
        "full",
        *labels,
        tool,
        *finals,
        '"low"',
        '"full"',
    ]
    raw = Tokenizer(WordLevel({w: i for i, w in enumerate(words)}, unk_token="<unk>"))
    raw.pre_tokenizer = WhitespaceSplit()
    tok = PreTrainedTokenizerFast(
        tokenizer_object=raw, pad_token="<pad>", eos_token="<eos>", unk_token="<unk>"
    )
    tok.chat_template = "{% for m in messages %}{{ m['content'] }} {% endfor %}"
    tok.save_pretrained(folder)
    model = GPT2LMHeadModel(
        GPT2Config(
            vocab_size=len(words),
            n_positions=128,
            n_embd=32,
            n_layer=1,
            n_head=2,
            bos_token_id=1,
            eos_token_id=1,
            pad_token_id=0,
            resid_pdrop=0.0,
            embd_pdrop=0.0,
            attn_pdrop=0.0,
        )
    )
    samples = [("lookup", tool)] * 4
    for state in ("low", "full"):
        for i in range(2):
            samples.extend([(state, labels[i]), (canonical(state), finals[i])])
    # Avoid teaching the toy model to emit EOS solely by absolute position.
    with torch.no_grad():
        model.transformer.wpe.weight.zero_()
    model.transformer.wpe.weight.requires_grad_(False)
    ids = torch.tensor([[2, words.index(a), words.index(b), 1] for a, b in samples])
    optimizer = torch.optim.AdamW(model.parameters(), lr=0.01)
    for _ in range(20):
        optimizer.zero_grad()
        model(input_ids=ids, labels=ids.masked_fill(torch.arange(4) < 2, -100)).loss.backward()
        optimizer.step()
    model.save_pretrained(folder)
    return inspect_model(folder)["sha256"]


def sources(root, store):
    spec, _ = example("demo")
    rows, tasks = [], []
    for index in range(96):
        for state, expected, rejected in (("low", "hold", "ship"), ("full", "ship", "hold")):
            group = f"batch-{index}"
            key = f"{group}-{state}"
            rows.append(
                dict(
                    id=key,
                    group=group,
                    prompt=f"{group} {state} ",
                    chosen=expected,
                    rejected=rejected,
                )
            )
            tasks.append(
                dict(
                    id=key,
                    group=group,
                    input=f"record-{len(tasks)} lookup",
                    expected=expected,
                    metric="exact_match",
                    approved=True,
                    review_ref="synthetic-fixture",
                    calls=[
                        dict(name="stock", arguments={}, result=state, description="Read status")
                    ],
                )
            )
    path = root / "synthetic.jsonl"
    path.write_bytes(jsonl(rows))
    snapshot = store.snapshot(
        SourceSpec(
            name="stock",
            kind="erp_jsonl",
            path=str(path),
            evidence_kind="synthetic",
            policy=spec.policy,
        )
    )
    data = store.build(
        DatasetSpec(
            name="stock",
            snapshot_ids=[snapshot["id"]],
            input_field="prompt",
            target_field="chosen",
            rejected_field="rejected",
            group_field="group",
        )
    )
    return data, store.build_environment(spec, jsonl(tasks).decode())


def prepare(root):
    root = root.resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    base = root / "tiny"
    digest = tiny_model(base)
    drafts = TrainingDrafts(Settings(data_dir=root))
    data, env = sources(root, EnvironmentStore(drafts.artifacts.directory))
    # Seed learned-reward GRPO with a real scalar head fitted only to training pairs.
    reward_path = root / "synthetic-reward"
    report = train(
        dict(
            method="reward",
            base_model_path=str(base),
            base_model_sha256=digest,
            dataset_path=str(drafts.artifacts._folder("datasets", data["id"]) / "train.dpo.jsonl"),
            dataset_sha256=data["files"]["train.dpo.jsonl"],
            output_path=str(reward_path),
            max_steps=12,
            max_length=128,
            lora_rank=4,
            learning_rate=0.002,
            batch_size=1,
            gradient_accumulation_steps=1,
            feedback_origin="synthetic",
            feedback_ref="synthetic-stock",
        )
    )
    items, profiles = {}, []
    for method in ("sft", "sft_env", "dpo", "reward", "grpo", "grpo_env"):
        workflow = method.endswith("_env")
        kind, package = ("environments", env) if workflow else ("datasets", data)
        # The replay drafts must learn both the tool call and the decision after its result.
        steps = 120 if workflow else (12 if method == "grpo" else 40)
        draft = drafts.create(
            TrainingDraftCreate(
                spec=dict(
                    name=f"stock-{method.replace('_', '-')}",
                    method=method,
                    max_steps=steps,
                    source=dict(kind=kind, id=package["id"]),
                    model_choice="tiny-stock",
                )
            )
        )
        items[method] = draft
        profile = Profile(
            tenant="demo",
            project="workflow-example",
            method=method,
            source_id=package["id"],
            model_choice="tiny-stock",
            base_model_path=str(base),
            base_model_sha256=digest,
            step_limit=120 if workflow else 40,
            batch_size=8 if method in {"sft", "dpo", "reward"} else 1,
            max_length=128,
            max_completion_length=4,
            max_rank=8,
            start=(
                dict(learning_rate=0.004, lora_rank=8)
                if workflow
                else dict(learning_rate=0.002, lora_rank=4)
            ),
            timeout_seconds=180,
            required_cases=[
                dict(input="priority low ", expected="hold", evidence_kind="synthetic"),
                dict(input="priority full ", expected="ship", evidence_kind="synthetic"),
            ]
            if method == "sft"
            else None,
            **(
                dict(
                    reward_model_path=str(reward_path / "merged"),
                    reward_model_sha256=report["reward_model_sha256"],
                )
                if method == "grpo"
                else {}
            ),
            **(
                dict(feedback_origin="synthetic", feedback_ref="synthetic-stock")
                if method == "reward"
                else {}
            ),
        )
        profiles.append(profile.model_dump())
    (root / "profiles.json").write_bytes(encode(profiles))
    return drafts, items


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("new_directory", type=Path)
    args = parser.parse_args()
    prepare(args.new_directory)
    print("Created six synthetic training drafts and profiles.json")
