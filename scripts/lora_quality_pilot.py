"""Bounded synthetic LoRA qualification with development before fresh test access.

Per Datta, Compute build chat, 12 December 2026 UTC: investigate the 4B/8B
regression and use a fresh held-out set. This script does not provision resources
or claim that a synthetic score demonstrates enterprise performance.
"""

import argparse
import gc
import hashlib
import json
import os
import random
import signal
import time
from collections import Counter
from pathlib import Path

LABELS = ("READY", "WAIT_FOR_PARTS", "SAFETY_HOLD")
INSTRUCTION = (
    "Decide whether this maintenance work order can start. Apply these rules in order: "
    "if safety clearance is not APPROVED, answer SAFETY_HOLD. Otherwise, if parts on hand "
    "are less than parts required, answer WAIT_FOR_PARTS. Otherwise answer READY. "
    "Return only the label, without explanation. "
)


def encoded(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def prepare(destination):
    destination.mkdir(parents=True, exist_ok=False, mode=0o700)
    rng = random.Random("faraday-maintenance-quality-v2-20261212")
    seen, files, counts = set(), {}, {}
    for split, per_label in (("train", 64), ("dev", 16), ("test", 32)):
        rows = []
        for label in LABELS:
            for _ in range(per_label):
                while True:
                    # The previous pilot used requirements below 21. New tuples
                    # exclude its cases as well as duplicates across these splits.
                    required = rng.randint(31, 150)
                    state = (
                        rng.choice(("PENDING", "DENIED")) if label == "SAFETY_HOLD" else "APPROVED"
                    )
                    stock = (
                        rng.randint(0, required - 1)
                        if label == "WAIT_FOR_PARTS"
                        else rng.randint(required, required + 90)
                        if label == "READY"
                        else rng.randint(0, 240)
                    )
                    features = state, required, stock
                    if features not in seen:
                        seen.add(features)
                        break
                identifier = f"quality-v2-{split}-{rng.getrandbits(64):016x}"
                prompt = INSTRUCTION + (
                    f"Work order {identifier}; safety clearance={state}; "
                    f"parts required={required}; parts on hand={stock}."
                )
                rows.append(
                    {"prompt": prompt, "completion": label}
                    if split == "train"
                    else {"id": identifier, "input": prompt, "expected": label}
                )
        rng.shuffle(rows)
        name = "train.sft.jsonl" if split == "train" else split + ".eval.jsonl"
        path = destination / name
        path.write_bytes(b"".join(encoded(row) for row in rows))
        files[name] = digest(path)
        counts[split] = dict(Counter(row.get("completion", row.get("expected")) for row in rows))
    protocol = {
        "schema_version": 1,
        "task": "synthetic maintenance work-order triage",
        "evidence_kind": "synthetic",
        "customer_data_used": False,
        "files": files,
        "counts": counts,
        "feature_tuples_disjoint": True,
        "prior_pilot_requirements_excluded": True,
        "recipe": {
            "method": "sft",
            "max_steps": 48,
            "max_length": 256,
            "lora_rank": 8,
            "learning_rate": 0.00005,
            "batch_size": 1,
            "gradient_accumulation_steps": 4,
            "enable_thinking": False,
        },
        "evaluation": {
            "max_output_tokens": 16,
            "enable_thinking": False,
            "temperature": 0,
            "dev_min_score": 0.9,
            "test_min_score": 0.95,
            "metric": "exact label and completed generation; no output rewriting",
            "non_regression": "overall score and each label recall must meet the base model",
            "test_access": "evaluate only after the fixed candidate passes development",
        },
        "automatic_retries": 0,
        "boundary": "A separate quality experiment, not managed lifecycle qualification",
    }
    (destination / "protocol.json").write_bytes(encoded(protocol))
    return protocol


def gate(baseline, candidate, minimum):
    if not baseline or len(baseline) != len(candidate):
        raise ValueError("Compare the same nonempty cases")
    if any(
        (a["id"], a["expected"]) != (b["id"], b["expected"])
        for a, b in zip(baseline, candidate, strict=True)
    ):
        raise ValueError("Case identity and expected answers must match")
    if any(
        type(row["passed"]) is not bool or row["expected"] not in LABELS
        for row in baseline + candidate
    ):
        raise ValueError("Use explicit boolean results and supported labels")
    scores = {}
    for label in ("overall", *LABELS):
        pairs = [
            (a, b)
            for a, b in zip(baseline, candidate, strict=True)
            if label == "overall" or a["expected"] == label
        ]
        if not pairs:
            raise ValueError("Every label must be evaluated")
        scores[label] = {
            "total": len(pairs),
            "baseline_passed": sum(a["passed"] for a, _ in pairs),
            "trained_passed": sum(b["passed"] for _, b in pairs),
        }
    return {
        "passed": all(
            s["trained_passed"] >= s["baseline_passed"]
            and s["trained_passed"] / s["total"] >= minimum
            for s in scores.values()
        ),
        "minimum": minimum,
        "scores": scores,
    }


def qualify_test(baseline_dev, trained_dev, evaluate_test, dev_minimum, test_minimum):
    result = {
        "dev_gate": gate(baseline_dev, trained_dev, dev_minimum),
        "test_evaluated": False,
        "status": "dev_rejected",
    }
    if result["dev_gate"]["passed"]:
        result["baseline_test"] = evaluate_test("baseline")
        result["trained_test"] = evaluate_test("trained")
        result["test_evaluated"] = True
        result["test_gate"] = gate(result["baseline_test"], result["trained_test"], test_minimum)
        result["status"] = "quality_passed" if result["test_gate"]["passed"] else "test_rejected"
    return result


def run(base, expected_model_sha256, expected_protocol_sha256, data, output, run_id):
    from faraday_compute.isolated_worker import reject_aws_credentials
    from faraday_compute.worker_cache import prepare_worker_cache
    from faraday_compute.worker_egress import lock_egress

    reject_aws_credentials()
    if digest(data / "protocol.json") != expected_protocol_sha256:
        raise ValueError("Qualification protocol does not match the approved run")
    protocol = json.loads((data / "protocol.json").read_text())
    if any(digest(data / name) != sha for name, sha in protocol["files"].items()):
        raise ValueError("Frozen qualification data changed")
    output.mkdir(mode=0o700, exist_ok=False)
    if os.geteuid() == 0:
        os.chown(output, 10000, 10000)
        os.chmod(output.parent, 0o755)
    prepare_worker_cache()
    fence = lock_egress()
    signal.alarm(840)
    import torch
    from safetensors import safe_open
    from transformers import AutoModelForCausalLM, AutoTokenizer

    from faraday_compute.model_snapshot import inspect_model
    from faraday_compute.training import train
    from faraday_compute.training_artifact import binding_for, verify

    assert torch.cuda.is_available() and torch.cuda.device_count() == 1
    torch.set_num_threads(4)
    torch.manual_seed(42)
    inspect_model(base, expected_model_sha256)
    report = {
        "status": "running",
        "stage": "baseline_development",
        "protocol_sha256": digest(data / "protocol.json"),
        "protocol": protocol,
        "base_model_sha256": expected_model_sha256,
        "worker_socket_restriction": fence,
        "gpu": {
            "name": torch.cuda.get_device_name(0),
            "torch": torch.__version__,
            "cuda": torch.version.cuda,
        },
        "test_evaluated": False,
        "promoted": False,
    }

    def save():
        temporary = output / "qualification.pending"
        temporary.write_bytes(encoded(report))
        temporary.replace(output / "qualification.json")

    def evaluate(model_path, split):
        # This is the only access to test examples as evaluation inputs.
        rows = [
            json.loads(line) for line in (data / f"{split}.eval.jsonl").read_text().splitlines()
        ]
        tokenizer = AutoTokenizer.from_pretrained(
            model_path, local_files_only=True, trust_remote_code=False
        )
        model = (
            AutoModelForCausalLM.from_pretrained(
                model_path,
                local_files_only=True,
                trust_remote_code=False,
                use_kernels=False,
                use_safetensors=True,
                attn_implementation="eager",
                dtype=torch.bfloat16,
            )
            .to("cuda")
            .eval()
        )
        results = []
        for row in rows:
            inputs = tokenizer.apply_chat_template(
                [{"role": "user", "content": row["input"]}],
                add_generation_prompt=True,
                enable_thinking=False,
                tokenize=True,
                return_dict=True,
                return_tensors="pt",
            )
            inputs = {key: value.to("cuda") for key, value in inputs.items()}
            tokens = inputs["input_ids"].shape[1]
            if (
                tokens + protocol["evaluation"]["max_output_tokens"]
                > protocol["recipe"]["max_length"]
            ):
                raise ValueError("Evaluation cannot silently truncate a case")
            torch.cuda.synchronize()
            start = time.perf_counter()
            with torch.inference_mode():
                generated = model.generate(
                    **inputs,
                    do_sample=False,
                    max_new_tokens=protocol["evaluation"]["max_output_tokens"],
                    max_time=8,
                    pad_token_id=tokenizer.pad_token_id or tokenizer.eos_token_id,
                )[0, tokens:]
            torch.cuda.synchronize()
            text = tokenizer.decode(generated, skip_special_tokens=True).strip()
            eos = tokenizer.eos_token_id
            complete = generated[-1].item() in ([eos] if isinstance(eos, int) else eos)
            results.append(
                {
                    "id": row["id"],
                    "expected": row["expected"],
                    "output": text,
                    "passed": text == row["expected"] and complete,
                    "generation_seconds": time.perf_counter() - start,
                    "prompt_tokens": tokens,
                    "completion_tokens": len(generated),
                    "complete": complete,
                }
            )
        del model
        gc.collect()
        torch.cuda.empty_cache()
        return results

    start = time.monotonic()
    save()
    report["baseline_dev"] = evaluate(base, "dev")
    report["stage"] = "training"
    save()
    config = {
        **protocol["recipe"],
        "tenant": "faraday",
        "base_model_path": str(base),
        "base_model_sha256": expected_model_sha256,
        "dataset_path": str(data / "train.sft.jsonl"),
        "dataset_sha256": protocol["files"]["train.sft.jsonl"],
        "output_path": str(output / "run"),
    }
    binding = binding_for(run_id, {k: v for k, v in config.items() if k != "output_path"})
    config["artifact_binding"] = binding.model_dump(mode="json")
    report["training"] = train(config)
    verify(output / "run", binding, report["training"]["artifact_sha256"])
    with safe_open(
        str(output / "run/adapter/adapter_model.safetensors"), framework="pt", device="cpu"
    ) as weights:
        report["nonzero_lora_b_values"] = sum(
            int(torch.count_nonzero(weights.get_tensor(k))) for k in weights.keys() if "lora_B" in k
        )
    assert report["nonzero_lora_b_values"] > 0
    report["stage"] = "candidate_development"
    save()
    gc.collect()
    torch.cuda.empty_cache()
    report["trained_dev"] = evaluate(output / "run/merged", "dev")

    def evaluate_final(role):
        report["stage"] = role + "_final_test"
        report["test_started"] = True
        save()
        results = evaluate(base if role == "baseline" else output / "run/merged", "test")
        report[role + "_test"] = results
        save()
        return results

    report.update(
        qualify_test(
            report["baseline_dev"],
            report["trained_dev"],
            evaluate_final,
            protocol["evaluation"]["dev_min_score"],
            protocol["evaluation"]["test_min_score"],
        )
    )
    report["stage"] = "finished"
    report["runtime_seconds"] = time.monotonic() - start
    save()
    signal.alarm(0)
    print(
        json.dumps(
            {
                key: report[key]
                for key in ("status", "test_evaluated", "runtime_seconds", "nonzero_lora_b_values")
            }
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("prepare").add_argument("destination", type=Path)
    worker = sub.add_parser("run")
    for name in ("base", "data", "output"):
        worker.add_argument("--" + name, type=Path, required=True)
    worker.add_argument("--expected-model-sha256", required=True)
    worker.add_argument("--expected-protocol-sha256", required=True)
    worker.add_argument("--run-id", required=True)
    args = vars(parser.parse_args())
    command = args.pop("command")
    if command == "prepare":
        print(json.dumps(prepare(**args)))
    else:
        run(**args)
