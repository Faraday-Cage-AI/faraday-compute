"""Offline inference only. Stage this module as train.py in a SageMaker job.

The code channel contains efficiency/{__init__,cuda,measure,plan,precision}.py.
The data channel contains the merged adapter's inputs and unlabeled prompts.
No device is kept warm at the end. No labels are read by this worker.
"""

import gc
import hashlib
import json
import os
import signal
from pathlib import Path
from time import perf_counter

from faraday_compute.model_snapshot import inspect_model


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    if any(
        os.getenv(k)
        for k in (
            "AWS_ACCESS_KEY_ID",
            "AWS_SECRET_ACCESS_KEY",
            "AWS_SESSION_TOKEN",
            "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
            "AWS_CONTAINER_CREDENTIALS_FULL_URI",
        )
    ):
        raise ValueError("Use an isolated job without credentials")
    signal.alarm(825)
    import torch
    from efficiency.cuda import Cuda
    from efficiency.measure import measure
    from efficiency.precision import quantize_decoder
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer

    channels = Path("/opt/ml/input/data")
    base = channels / "model"
    data = channels / "data"
    out = Path("/opt/ml/model")
    out.mkdir(exist_ok=True, parents=True)
    settings = json.loads((data / "settings.json").read_text())
    for name in ("adapter_config.json", "adapter_model.safetensors", "prompts.jsonl", "warm.jsonl"):
        if sha(data / name) != settings["digests"][name]:
            raise ValueError("Changed input")
    inspect_model(base, settings["base_sha256"])
    cases = [json.loads(x) for x in (data / "prompts.jsonl").read_text().splitlines()]
    if (
        not 1 <= len(cases) <= 1024
        or len(set(x["id"] for x in cases)) != len(cases)
        or any(set(x) != {"input", "id"} for x in cases)
    ):
        raise ValueError("Expected unlabeled prompts with unique IDs")
    prompts = [x["input"] for x in cases]
    warm = json.loads((data / "warm.jsonl").read_text())["input"]
    if warm in prompts or not torch.cuda.is_bf16_supported():
        raise ValueError("Review warm-up and GPU support")
    tok = AutoTokenizer.from_pretrained(base, local_files_only=True, trust_remote_code=False)
    mixed = settings.get("mixed_decode", False)
    if type(mixed) is not bool:
        raise ValueError("Expected a boolean mixed_decode setting")
    stamp = sha(data / "settings.json")
    meta = dict(
        settings=stamp,
        hardware=torch.cuda.get_device_name(),
        framework="torch " + str(torch.__version__),
        compute="bfloat16",
        base=settings["base_sha256"],
        adapter=settings["digests"]["adapter_model.safetensors"],
    )
    passes = []
    errors = []

    def save(complete=False):
        temp = out / "progress.tmp"
        temp.write_text(
            json.dumps(
                dict(**meta, passes=passes, errors=errors, complete=complete), allow_nan=False
            )
        )
        temp.replace(out / "replay.json")

    def run(bits):
        torch.cuda.reset_peak_memory_stats()
        start = perf_counter()
        model = AutoModelForCausalLM.from_pretrained(
            base,
            local_files_only=True,
            trust_remote_code=False,
            use_safetensors=True,
            use_kernels=False,
            attn_implementation="sdpa",
            dtype=torch.bfloat16,
        )
        if model.config.model_type != "qwen3":
            raise ValueError("Expected Qwen3")
        adapter = PeftModel.from_pretrained(model, data, local_files_only=True, is_trainable=False)
        net = adapter.merge_and_unload().to("cuda").eval()
        if bits != 16:
            quantize_decoder(net, bits)
        torch.cuda.synchronize()
        load_s = perf_counter() - start
        weight_bytes = sum(x.numel() * x.element_size() for x in net.state_dict().values())
        engine = Cuda(net)
        maximum = settings["max_tokens"]
        if type(maximum) is not int or not 1 <= maximum <= 128:
            raise ValueError("Invalid output limit")
        measure(engine, tok, [warm], 1, "decode", maximum)
        profiles = [(16, "decode"), (32, "decode"), (32, "sorted"), (16, "prefix"), (32, "prefix")]
        if mixed:
            profiles.extend([(32, "compact"), (32, "adaptive")])
        if bits == 16:
            profiles.insert(0, (16, "off"))
            # Wider batches for offline throughput. Keep the live admission cap unchanged.
            profiles.extend(
                (size, mode) for size in (64, 128) for mode in ("decode", "sorted", "prefix")
            )
        # Reverse the order to expose drift from GPU warmup.
        for repeat, order in enumerate((profiles, profiles[::-1]), 1):
            for width, mode in order:
                result = measure(engine, tok, prompts, width, mode, maximum)
                passes.append(
                    dict(
                        bits=bits,
                        repeat=repeat,
                        load_s=load_s,
                        weight_bytes=weight_bytes,
                        peak_bytes=torch.cuda.max_memory_allocated(),
                        result=result,
                    )
                )
                save()
                print(
                    json.dumps(
                        dict(
                            bits=bits,
                            mode=mode,
                            width=width,
                            repeat=repeat,
                            seconds=result["seconds"],
                        )
                    ),
                    flush=True,
                )
        if bits == 16:
            result = measure(engine, tok, prompts, 1, "decode", maximum)
            passes.append(
                dict(
                    bits=bits,
                    repeat=1,
                    load_s=load_s,
                    weight_bytes=weight_bytes,
                    peak_bytes=torch.cuda.max_memory_allocated(),
                    result=result,
                )
            )
            save()

    for bits in (16, 8, 4):
        try:
            run(bits)
        except (RuntimeError, AttributeError, ValueError) as exc:
            if bits == 16:
                raise
            # Keep successful measurements. Never substitute a different kernel or score.
            errors.append({"bits": bits, "type": type(exc).__name__})
            print("Unsupported precision", bits, type(exc).__name__, str(exc)[:160], flush=True)
            save()
        gc.collect()
        torch.cuda.empty_cache()
    save(complete=True)


if __name__ == "__main__":
    main()
