"""Install a trusted SageMaker replay in Studio. Run locally with operator access."""

import argparse
import hashlib
import json
import math
from pathlib import Path
from uuid import UUID

from .plan import extra_modes
from .runs import new_run, report, save
from .study import Variant, digest, labels, load_study


def archive(folder, tenant, model, settings, replay, hourly_usd, billable_seconds):
    """The caller verifies the job, device rate, artifact origin and input settings."""
    if (
        not math.isfinite(hourly_usd)
        or not 0 < hourly_usd <= 10000
        or type(billable_seconds) is not int
        or billable_seconds < 1
    ):
        raise ValueError("Check the job price and duration")
    study, stamp = load_study(folder, tenant)
    if study.single_token:
        raise ValueError("Single-token scoring requires a paired local study")
    selected = study.checkpoint(model)
    expected = labels(folder, study)
    params = json.loads(settings.read_bytes())
    trace = json.loads(replay.read_bytes())
    hashes = params["digests"]
    if (
        trace["settings"] != digest(settings)
        or trace["base"] != selected.base_sha256
        or params["base_sha256"] != selected.base_sha256
        or hashes["prompts.jsonl"] != study.prompts_sha256
        or hashes["adapter_config.json"] != selected.config_sha256
        or hashes["adapter_model.safetensors"] != selected.weights_sha256
        or trace["adapter"] != selected.weights_sha256
        or params["max_tokens"] != study.max_tokens
        or trace["compute"] != "bfloat16"
        or not 1 <= len(trace["passes"]) <= 180
    ):
        raise ValueError("The receipt must match this model and workload")
    rows = []
    seen = set()
    for entry in trace["passes"]:
        if any(
            k in entry
            for k in (
                "calibrated",
                "fit_s",
                "fit_examples",
                "document_layers",
                "compact_fields",
                "classifier_layers",
                "total_layers",
                "label_count",
            )
        ):
            raise ValueError("SageMaker sweeps do not fit local calibration data")
        raw = entry["result"]
        profile = Variant(bits=entry["bits"], mode=raw["mode"], width=raw["width"])
        if profile.mode == "operands":
            raise ValueError("SageMaker sweeps do not fit local operations")
        key = profile.bits, profile.width, profile.mode, entry["repeat"]
        if key in seen or not 1 <= entry["repeat"] <= 5:
            raise ValueError("Invalid repetition")
        seen.add(key)
        rows.append(
            report(
                model,
                dict(**entry, device=trace["hardware"], compute=trace["compute"]),
                expected,
                hourly_usd,
            )
        )
    # Older workers wrote 33 passes. The wider sweep adds 12. An intermediate
    # save lacks either complete coverage or the final marker from newer workers.
    normal = {(16, 1, "decode", 1)}
    wide = set()
    for i in (1, 2):
        normal.add((16, 16, "off", i))
        for b in (16, 8, 4):
            for w, mode in (
                (16, "decode"),
                (32, "decode"),
                (32, "sorted"),
                (16, "prefix"),
                (32, "prefix"),
            ):
                normal.add((b, w, mode, i))
        wide.update((16, w, m, i) for w in (64, 128) for m in ("decode", "sorted", "prefix"))
    modes = extra_modes(params)
    if modes:
        extra = {
            (bits, 32, mode, repeat) for bits in (4, 8, 16) for mode in modes for repeat in (1, 2)
        }
        complete = seen == normal | wide | extra and trace.get("complete") is True
    else:
        complete = (seen == normal | wide and trace.get("complete", True) is True) or (
            "complete" not in trace and seen == normal
        )
    run_id = UUID(hex=hashlib.sha256((stamp + digest(replay)).encode()).hexdigest()[:32])
    job, info = new_run(folder, run_id, stamp, "aws")
    info.update(
        model=model,
        rows=rows,
        state="completed" if complete and not trace["errors"] else "partial",
        failed_bits=[int(e["bits"]) for e in trace["errors"]],
        billable_seconds=billable_seconds,
        job_usd=billable_seconds * hourly_usd / 3600,
    )
    save(job / "summary.json", info)
    return run_id


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("tenant")
    parser.add_argument("model")
    parser.add_argument("settings", type=Path)
    parser.add_argument("replay", type=Path)
    parser.add_argument("hourly_usd", type=float)
    parser.add_argument("billable_seconds", type=int)
    print(archive(**vars(parser.parse_args())))


if __name__ == "__main__":
    main()
