"""No ML dependencies, reads or writes outside the temporary workspace."""

import json
from dataclasses import replace

import pytest

from faraday_compute.training_artifact import binding_for
from faraday_compute.training_recovery import Recovery, publish, restore, validate


@pytest.fixture
def training(tmp_path):
    root = tmp_path.resolve()
    binding = binding_for(
        "1" * 32,
        dict(
            tenant="demo",
            method="sft",
            dataset_sha256="d" * 64,
            base_model_sha256="b" * 64,
            max_steps=10,
        ),
    )
    published = []
    plan = Recovery(root / "worker", 2, published.append)
    validate(plan, binding, root / "export")
    folder = plan.directory / "checkpoint-2"
    folder.mkdir(parents=True)
    for name in [
        "adapter_config.json",
        "adapter_model.safetensors",
        "optimizer.pt",
        "scheduler.pt",
        "rng_state.pth",
        "training_args.bin",
        "tokenizer.json",
    ]:
        (folder / name).write_bytes(b"fixture-" + name.encode())
    (folder / "trainer_state.json").write_text(json.dumps(dict(global_step=2, max_steps=10)))
    target = root / "private"
    target.mkdir()
    return binding, plan, folder, published, target


def test_private_restore_stages_only_training_state(training):
    binding, plan, folder, published, target = training
    (folder / "scaler.pt").write_bytes(b"scaler")
    publish(plan, 2, binding, {"torch": "test"})
    (point,) = published
    assert point.step == 2 and point.directory == folder
    restore(point, target, binding, {"torch": "test"})
    assert {p.name for p in target.iterdir()} == {
        "adapter_config.json",
        "adapter_model.safetensors",
        "optimizer.pt",
        "scheduler.pt",
        "rng_state.pth",
        "trainer_state.json",
        "scaler.pt",
    }
    for path in target.iterdir():
        assert path.read_bytes() == (folder / path.name).read_bytes()
        assert not path.samefile(folder / path.name)
    with pytest.raises(FileExistsError):
        publish(plan, 2, binding, {"torch": "test"})
    assert published == [point]


@pytest.mark.parametrize(
    "key",
    [
        "dataset_sha256",
        "base_model_sha256",
        "tenant",
        "run_id",
        "contract_sha256",
        "step",
        "runtime",
        "bytes",
        "scaler",
        "receipt",
        "link",
        "hardlink",
        "cursor",
    ],
)
def test_different_run_input_runtime_or_modified_state_cannot_resume(training, key):
    binding, plan, folder, published, target = training
    publish(plan, 2, binding, {})
    (point,) = published
    runtime = {}
    if key in ("dataset_sha256", "base_model_sha256", "tenant", "run_id", "contract_sha256"):
        binding = binding.model_copy(update={key: "a" * len(getattr(binding, key))})
    elif key == "step":
        point = replace(point, step=4)
    elif key == "runtime":
        runtime = {"torch": "different"}
    elif key == "bytes":
        (folder / "optimizer.pt").write_bytes(b"changed")
    elif key == "scaler":
        (folder / "scaler.pt").write_bytes(b"unexpected")
    elif key == "receipt":
        (folder / "recovery.json").write_bytes(b"other")
    elif key == "cursor":
        (folder / "trainer_state.json").write_text('{"global_step":4,"max_steps":10}')
    else:
        old = folder / "optimizer.pt"
        new = old.rename(folder / "aliased")
        if key == "link":
            old.symlink_to(new)
        else:
            old.hardlink_to(new)
    with pytest.raises(ValueError):
        restore(point, target, binding, runtime)


@pytest.mark.parametrize("reason", ["partial", "wrong_step", "final", "zero", "wrong_limit"])
def test_incomplete_or_invalid_state_is_never_published(training, reason):
    binding, plan, folder, published, target = training
    if reason == "partial":
        (folder / "rng_state.pth").unlink()
    elif reason == "wrong_limit":
        binding = binding.model_copy(update={"max_steps": 4})
    step = {"wrong_step": 3, "zero": 0, "final": 10}.get(reason, 2)
    folder = folder.rename(plan.directory / f"checkpoint-{step}")
    with pytest.raises((ValueError, FileNotFoundError)):
        publish(plan, step, binding, {})
    assert not published and not (folder / "recovery.json").exists()


def test_recovery_must_be_opted_in_bound_and_separate_from_inference(training):
    binding, plan, folder, published, target = training
    export = target / "export"
    valid = replace(plan, directory=target / "worker2")
    validate(valid, binding, export)
    for rejected in (None, binding.model_copy(update={"method": "dpo"})):
        with pytest.raises(ValueError):
            validate(valid, rejected, export)
    for directory in (plan.directory, export, export / "sub", valid.directory):
        with pytest.raises(ValueError):
            validate(
                replace(valid, directory=directory),
                binding,
                directory / "export" if directory == valid.directory else export,
            )
    for frequency in (True, 0, -1, 3.5, 10):
        with pytest.raises(ValueError):
            validate(replace(valid, every_steps=frequency), binding, export)
