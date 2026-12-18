"""Single-model offline run. One child per precision releases GPU memory at exit."""

import argparse
import json
import os
import signal
from pathlib import Path
from time import perf_counter

from ..compute_policy import require_local_compute
from ..model_snapshot import inspect_model
from . import distill, operands, phrases, record_cpu, records
from .classifier import Head, Restrict, cpu_control
from .measure import measure
from .study import Request, calibration_data, digest, load_study, questions


def cuda(base, adapter, bits, *, head=None):
    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM

    from .cuda import Cuda
    from .precision import quantize_decoder

    if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported():
        raise ValueError("CUDA and BF16 required")
    net = AutoModelForCausalLM.from_pretrained(
        base,
        local_files_only=True,
        trust_remote_code=False,
        use_safetensors=True,
        use_kernels=False,
        attn_implementation="sdpa",
        dtype=torch.bfloat16,
    )
    if net.config.model_type != "qwen3":
        raise ValueError("Expected Qwen3")
    net = PeftModel.from_pretrained(net, adapter, local_files_only=True, is_trainable=False)
    net = net.merge_and_unload()
    info = head.torch(net) if head else {}
    net = net.to("cuda").eval()
    if bits != 16:
        quantize_decoder(net, bits)
    torch.cuda.synchronize()
    return Cuda(net, head), dict(
        **info,
        device=torch.cuda.get_device_name(),
        framework="torch " + torch.__version__,
        compute="bfloat16",
        weight_bytes=sum(x.numel() * x.element_size() for x in net.state_dict().values()),
    )


def run(folder, tenant, request, bits, record):
    require_local_compute()
    from transformers import AutoTokenizer

    study, stamp = load_study(folder, tenant)
    if not request.approved or request.study != stamp:
        raise ValueError("Check the study")
    c = study.checkpoint(request.model)
    variants = [v for v in request.variants if v.bits == bits]
    if not variants:
        raise ValueError("Precision was not requested")
    held = questions(folder, study)
    prompts = [r["input"] for r in held]
    rows = calibration_data(folder, study) if request.calibrate else None
    transfer = distill.dataset(folder, study, rows) if request.distill else None
    documents = any(v.mode == "operands" for v in variants)
    if documents and (not study.operations_sha256 or request.calibrate):
        raise ValueError("Expected a separate operations study")
    annotations = records.training(folder, study, held) if documents else None
    glossary = (
        records.glossary(folder, study)
        if request.field_kernel in records.GLOSSARY_KERNELS
        else None
    )
    inspect_model(c.base, c.base_sha256)
    if (
        digest(c.adapter / "adapter_config.json") != c.config_sha256
        or digest(c.adapter / "adapter_model.safetensors") != c.weights_sha256
    ):
        raise ValueError("Adapter changed")
    if study.backend == "metal":
        from .metal import load
    else:
        load = cuda
    start = perf_counter()
    tok = AutoTokenizer.from_pretrained(c.base, local_files_only=True, trust_remote_code=False)
    head = (
        operands.EarlyReadout(request.document_layers, request.field_kernel)
        if request.document_layers is not None
        else Head.build(request, study, tok)
    )
    engine, meta = load(c.base, c.adapter, bits, **({"head": head} if head else {}))
    meta.update(load_s=perf_counter() - start, bits=bits)
    if not head:
        measure(engine, tok, ["Return the word ready."], 1, "decode", study.max_tokens)
    arms = [(None, {})]
    extra = {}
    if rows is not None:
        from .numeric import train

        start = perf_counter()
        if study.tasks:
            from .numeric import MixedCalibration

            fits = {}
            warm = []
            for task, spec in study.tasks.items():
                examples = [r for r in rows if r["task"] == task]
                fits[task] = train(engine, tok, spec, examples)
                warm.append(examples[0]["input"])
            fitted = MixedCalibration(fits, tuple(r["task"] for r in held))
            initial = MixedCalibration(fits, tuple(study.tasks))
        else:
            fitted = initial = train(engine, tok, study.numeric, rows)
            warm = [rows[0]["input"]]
        arms.append(
            (fitted, dict(calibrated=True, fit_s=perf_counter() - start, fit_examples=len(rows)))
        )
        if head:
            arms = [
                (Restrict(fitted, adjustment is not None), meta_fit)
                for adjustment, meta_fit in arms
            ]
            initial = Restrict(initial, True)
            if bits == request.variants[0].bits:
                extra["cpu_control"] = cpu_control(fitted, rows, held)
        # Trigger first-use correction kernels on a fit example outside the timed passes.
        measure(engine, tok, warm, 1, "decode", study.max_tokens, calibration=initial)
    if annotations:
        first = next(v for v in request.variants if v.mode == "operands")
        start = perf_counter()
        reader = operands.train(engine, tok, annotations, study.backend)
        fitted_doc = dict(fit_s=perf_counter() - start, fit_examples=len(annotations))
        if bits == first.bits:
            opts = (
                dict(vocabulary=reader.vocabulary, associations=reader.associations)
                if isinstance(reader, phrases.Reader)
                else {}
            )
            if request.field_kernel in ("dictionary", *records.GLOSSARY_KERNELS):
                start = perf_counter()
                opts["dictionary"] = phrases.compile_dictionary(
                    engine, tok, reader, study.backend, terms=glossary
                )
                compile_s = perf_counter() - start
            extra["reader"] = record_cpu.control(Path.cwd(), annotations, prompts, **opts)
            if request.field_kernel in ("dictionary", *records.GLOSSARY_KERNELS):
                extra["reader"]["fit_s"] += compile_s
    for repeat in range(request.repeats):
        for v in variants if repeat % 2 == 0 else variants[::-1]:
            if v.mode == "operands":
                result = operands.measure(engine, tok, prompts, v.width, reader, study.backend)
                record(dict(**meta, **fitted_doc, **extra, repeat=repeat + 1, result=result))
                extra.clear()
                continue
            for adjustment, fit in arms if repeat % 2 == 0 else arms[::-1]:
                result = measure(
                    engine, tok, prompts, v.width, v.mode, study.max_tokens, calibration=adjustment
                )
                record(dict(**meta, **fit, **extra, repeat=repeat + 1, result=result))
                extra.clear()

    if transfer is not None:
        output = measure(
            engine, tok, transfer, 32, "adaptive", study.max_tokens, calibration=fitted
        )
        receipt = distill.save(Path.cwd(), bits, study, transfer, output, prompts)
        Path(f"transfer-{bits}.json").write_text(json.dumps(receipt, allow_nan=False))


def main():
    # Enforce a deadline even if the supervising operator is killed.
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.alarm(1800)
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("tenant")
    parser.add_argument("bits", type=int, choices=[4, 8, 16])
    args = parser.parse_args()
    os.environ.update(
        HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1", TOKENIZERS_PARALLELISM="false"
    )
    job = Path.cwd()
    request = Request.model_validate_json((job / "request.json").read_bytes())

    def record(row):
        with (job / "receipts.jsonl").open("a") as stream:
            stream.write(json.dumps(row, allow_nan=False) + "\n")

    run(args.folder, args.tenant, request, args.bits, record)


if __name__ == "__main__":
    main()
