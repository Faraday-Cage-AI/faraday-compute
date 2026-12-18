"""Isolated SageMaker entrypoint for a reviewed synthetic SFT improvement job."""

import hashlib
import json
import os
import shutil
import signal
import sys
import tempfile
from pathlib import Path


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def export_adapter(trial, destination, binding, digest):
    from faraday_compute.training_artifact import MANIFEST, verify_adapter

    shutil.copytree(trial / "adapter", destination / "adapter")
    shutil.copyfile(trial / MANIFEST, destination / MANIFEST)
    verify_adapter(destination, binding, digest)


def execute(folder, destination, scratch):
    from faraday_compute.improvement.contracts import Plan, Profile, Run
    from faraday_compute.improvement.inputs import Inputs
    from faraday_compute.improvement.local import Local
    from faraday_compute.improvement.search import optimize
    from faraday_compute.improvement.worker import prune
    from faraday_compute.source_data import encode

    data = json.loads((folder / "inputs.json").read_bytes())
    profile = Profile.model_validate(data["profile"])
    plan = Plan.model_validate(data["plan"])
    training = folder / "train.sft.jsonl"
    if (
        not plan.aws
        or plan.method != "sft"
        or plan.evidence_kind != "synthetic"
        or profile.source_id != plan.source_id
        or profile.base_model_sha256 != plan.base_model_sha256
        or len(data["search"]) != plan.search_count
        or len(data["confirmation"]) != plan.confirmation_count
    ):
        raise ValueError("Invalid AWS preset")
    inputs = Inputs(
        plan, profile, training, data["training_sha256"], None, data["search"], data["confirmation"]
    )

    def check():
        if digest(training) != inputs.training_sha256:
            raise ValueError("Training data changed")

    check()
    runner = Local(inputs, scratch, check)
    run = optimize(Run(plan=plan), runner, lambda _: None)
    prune(scratch, run.recommended_trial)
    if run.recommended_trial:
        trial = scratch / f"trial-{run.recommended_trial}"
        binding, _ = runner.receipts[run.recommended_trial]
        export_adapter(trial, destination, binding, run.artifact_sha256)
    (destination / "result.json").write_bytes(encode(run.model_dump(mode="json")))


def main():
    os.umask(0o077)
    folder = Path("/opt/ml/input/data/data")
    manifest = json.loads((folder / "index.json").read_bytes())
    if digest(folder / "index.json") != sys.argv[1]:
        raise ValueError("Input index changed")
    for name in ("code.zip", "inputs.json", "train.sft.jsonl"):
        if digest(folder / name) != manifest["files"][name]:
            raise ValueError("Input changed")
    signal.alarm(manifest["timeout_seconds"])
    if any(
        os.getenv(k)
        for k in (
            "AWS_ACCESS_KEY_ID",
            "AWS_SECRET_ACCESS_KEY",
            "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
            "AWS_CONTAINER_CREDENTIALS_FULL_URI",
        )
    ):
        raise ValueError("Expected an isolated container")
    import torch

    if torch.cuda.device_count() != 1 or not torch.cuda.is_bf16_supported():
        raise RuntimeError("Expected one compatible GPU")
    print("Training on", torch.cuda.get_device_name(0), flush=True)
    # The archive is built from the operator's reviewed Python package only.
    import zipfile

    out = Path("/opt/ml/model")
    out.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory() as temp:
        scratch = Path(temp).resolve()
        with zipfile.ZipFile(folder / "code.zip") as archive:
            for name in archive.namelist():
                if (
                    not name.startswith("faraday_compute/")
                    or ".." in Path(name).parts
                    or not name.endswith(".py")
                ):
                    raise ValueError("Invalid package member")
            archive.extractall(scratch)
        sys.path.insert(0, str(scratch))
        execute(folder, out, scratch)


if __name__ == "__main__":
    main()
