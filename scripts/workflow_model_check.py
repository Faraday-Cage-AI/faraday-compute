"""Bounded, offline pretrained-model check on synthetic development tasks.

This checks local Transformers generation and the shared workflow protocol, not HTTP
serving, GPU training, enterprise quality or VPC connectivity. No model downloads.
"""

import argparse
import gc
import hashlib
import json
import os
import time
from pathlib import Path

from faraday_compute.config import Settings
from faraday_compute.environment_demo import example
from faraday_compute.environment_runtime import NativeReplaySession, act_tool, protocol_metadata
from faraday_compute.environment_service import EnvironmentService
from faraday_compute.workflow_training import training_messages


def check(checkpoint, tasks, device, max_tokens):
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer
    from trl.chat_template_utils import (
        add_response_schema,
        get_training_chat_template,
        is_chat_template_prefix_preserving,
    )

    tokenizer = AutoTokenizer.from_pretrained(
        checkpoint, local_files_only=True, trust_remote_code=False
    )
    if not is_chat_template_prefix_preserving(tokenizer):
        tokenizer.chat_template = get_training_chat_template(tokenizer)
    tokenizer = add_response_schema(tokenizer)
    model = AutoModelForCausalLM.from_pretrained(
        checkpoint,
        local_files_only=True,
        trust_remote_code=False,
        use_safetensors=True,
        dtype=torch.float32,
        attn_implementation="eager",
    ).to(device)
    model.eval()
    outcomes = []
    for task in tasks:
        session = NativeReplaySession(task)
        started = time.monotonic()
        input_tokens = output_tokens = calls = 0
        for index in range(len(task["calls"]) + 1):
            prompt = tokenizer.apply_chat_template(
                training_messages(session.messages),
                tools=[act_tool()],
                tokenize=False,
                add_generation_prompt=True,
            )
            inputs = tokenizer(prompt, return_tensors="pt", add_special_tokens=False).to(device)
            length = inputs["input_ids"].shape[1]
            if length + max_tokens > 4096:
                session.status = "context_limit"
                break
            with torch.inference_mode():
                generated = model.generate(
                    **inputs,
                    do_sample=False,
                    max_new_tokens=max_tokens,
                    pad_token_id=tokenizer.eos_token_id,
                )
            ids = generated[0, length:]
            calls += 1
            input_tokens += length
            output_tokens += len(ids)
            try:
                parsed = tokenizer.parse_response(
                    tokenizer.decode(ids, skip_special_tokens=False), prefix=prompt
                )
                for i, call in enumerate(parsed.get("tool_calls", [])):
                    call["id"] = f"call_{index}_{i}"
                    call["function"]["arguments"] = json.dumps(call["function"]["arguments"])
                session.step(parsed)
            except (ValueError, TypeError, KeyError, RecursionError):
                session.status = "invalid_tool_call"
            if session.status != "running":
                break
        outcomes.append(
            {
                "task_id": task["id"],
                "status": session.status,
                "generations": calls,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "seconds": round(time.monotonic() - started, 3),
            }
        )
    files = {}
    for path in sorted(checkpoint.iterdir()):
        if path.is_file() and path.suffix in (".safetensors", ".json", ".jinja"):
            with path.open("rb") as handle:
                files[path.name] = hashlib.file_digest(handle, "sha256").hexdigest()
    report = {
        "files": files,
        "chat_template_sha256": hashlib.sha256(tokenizer.get_chat_template().encode()).hexdigest(),
        "passed": sum(row["status"] == "passed" for row in outcomes),
        "cases": len(outcomes),
        "outcomes": outcomes,
    }
    del model, tokenizer
    gc.collect()
    if device == "mps":
        torch.mps.empty_cache()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--output", type=Path, required=True, help="New local output directory")
    parser.add_argument("--cases", type=int, choices=range(1, 11), default=3)
    parser.add_argument("--max-tokens", type=int, choices=range(32, 513), default=256)
    parser.add_argument("--device", choices=["cpu", "mps"], default="cpu")
    args = parser.parse_args()
    for path in (args.baseline, args.candidate):
        if path is not None and not path.is_dir():
            parser.error("Each checkpoint must be an existing local directory")
    args.output.mkdir(parents=True, exist_ok=False)
    os.environ.update(
        HF_HUB_OFFLINE="1",
        HF_DATASETS_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        TRL_DISABLE_TELEMETRY="1",
        TOKENIZERS_PARALLELISM="false",
    )
    import torch
    import transformers
    import trl

    torch.set_num_threads(4)
    torch.set_num_interop_threads(1)
    service = EnvironmentService(
        Settings(data_dir=args.output / "state", tenant="demo", apply_enabled=False)
    )
    manifest = service.create(*example("demo"))
    tasks = service.artifacts.tasks(manifest["id"], "dev")[: args.cases]
    report = {
        "evidence_kind": "synthetic_tasks_pretrained_weights",
        "scope": "Local generation only. Not enterprise, serving or VPC qualification.",
        "environment_id": manifest["id"],
        "split": "dev",
        "protocol_contract": protocol_metadata(),
        "generation": {"do_sample": False, "max_new_tokens": args.max_tokens},
        "runtime": {
            "device": args.device,
            "dtype": "float32",
            "torch": torch.__version__,
            "transformers": transformers.__version__,
            "trl": trl.__version__,
        },
        "models": {},
    }
    for name, checkpoint in (("baseline", args.baseline), ("candidate", args.candidate)):
        if checkpoint is not None:
            report["models"][name] = check(checkpoint, tasks, args.device, args.max_tokens)
            (args.output / "report.json").write_text(json.dumps(report, indent=2) + "\n")
            print(json.dumps({"model": name, **report["models"][name]}), flush=True)


if __name__ == "__main__":
    main()
