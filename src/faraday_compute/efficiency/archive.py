"""Install a trusted SageMaker replay in Studio. Run locally with operator access."""

import argparse
import hashlib
import json
import math
from pathlib import Path
from uuid import UUID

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
        raw = entry["result"]
        profile = Variant(bits=entry["bits"], mode=raw["mode"], width=raw["width"])
        key = profile.bits, profile.mode, profile.width, entry["repeat"]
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
    run_id = UUID(hex=hashlib.sha256((stamp + digest(replay)).encode()).hexdigest()[:32])
    job, info = new_run(folder, run_id, stamp, "aws")
    info.update(
        model=model,
        rows=rows,
        state="partial" if trace["errors"] else "completed",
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
