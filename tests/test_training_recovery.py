"""No ML dependencies, reads or writes outside the temporary workspace."""

import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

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


@pytest.fixture
def archive(training):
    from faraday_compute.recovery_archive import RecoveryArchive

    binding, _, _, _, target = training
    return RecoveryArchive(target / "retained", target / "records", binding)


def test_retained_steps_survive_worker_cleanup_and_keep_exports_separate(training, archive):
    from faraday_compute.recovery_archive import RecoveryArchive

    binding, plan, folder, published, target = training
    storage, records = archive.roots
    assert archive.steps() == []
    assert not storage.exists() and not records.exists()
    (folder / "scaler.pt").write_bytes(b"scale")
    publish(plan, 2, binding, {"torch": "test"})
    saved = archive.retain(published[0])
    assert saved == archive.retain(published[0])
    assert saved.run_id == binding.run_id and saved.sha256 == published[0].sha256
    assert str(target) not in saved.model_dump_json()
    assert "fixture-" not in saved.model_dump_json()
    retained = archive.select(2).directory
    assert saved.bytes == sum(f.stat().st_size for f in retained.iterdir())
    assert not {"tokenizer.json", "training_args.bin"}.intersection(
        p.name for p in retained.iterdir()
    )
    assert (retained / "scaler.pt").read_bytes() == b"scale"
    assert not (retained / "scaler.pt").samefile(folder / "scaler.pt")
    assert all(not (p.stat().st_mode & 0o077) for p in (storage, records, retained))
    later = plan.directory / "checkpoint-4"
    shutil.copytree(folder, later, ignore=shutil.ignore_patterns("recovery.json"))
    (later / "trainer_state.json").write_text('{"global_step":4,"max_steps":10}')
    publish(replace(plan, publish=archive.retain), 4, binding, {"torch": "test"})
    shutil.rmtree(plan.directory)
    fresh = RecoveryArchive(storage, records, binding)
    assert [item.step for item in fresh.steps()] == [4, 2]
    assert fresh.steps()[1] == saved
    attempt = fresh.plan(target / "new", 2, resume_step=2)
    validate(attempt, binding, target / "export")
    restore(attempt.restore, target, binding, {"torch": "test"})
    assert (target / "optimizer.pt").read_bytes() == b"fixture-optimizer.pt"
    assert not (target / "recovery.json").exists()


@pytest.mark.parametrize("stage", ["state", "receipt"])
def test_partial_publication_hidden_and_retryable(training, archive, monkeypatch, stage):
    binding, plan, folder, published, _ = training
    publish(plan, 2, binding, {})
    original = Path.rename

    def interrupt(source, to):
        if to.name == ("step-2" if stage == "receipt" else published[0].sha256):
            raise OSError("interrupted")
        return original(source, to)

    with monkeypatch.context() as scope:
        scope.setattr(Path, "rename", interrupt)
        with pytest.raises(OSError, match="interrupted"):
            archive.retain(published[0])
    assert not list(archive.roots[0].rglob(".partial-*"))
    assert not archive.steps()
    with pytest.raises(FileNotFoundError):
        archive.select(2)
    saved = archive.retain(published[0])
    assert [saved] == archive.steps()
    assert archive.select(2).sha256 == saved.sha256


def test_concurrent_saves_publish_one_private_receipt(training, archive):
    binding, plan, folder, published, _ = training
    publish(plan, 2, binding, {})
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(archive.retain, [published[0]] * 4))
    assert all(saved == results[0] for saved in results)
    assert archive.steps() == [results[0]]
    (folder / "recovery.json").unlink()
    (folder / "optimizer.pt").write_bytes(b"other")
    publish(plan, 2, binding, {})
    with pytest.raises(ValueError, match="different checkpoint"):
        archive.retain(published[1])
    assert archive.select(2).sha256 == results[0].sha256


@pytest.mark.parametrize("change", ["run_id", "tenant", "dataset_sha256", "contract_sha256"])
def test_saved_step_cannot_cross_bindings(training, archive, change):
    from faraday_compute.recovery_archive import RecoveryArchive

    binding, plan, folder, published, target = training
    publish(plan, 2, binding, {})
    archive.retain(published[0])
    other = binding.model_copy(update={change: "c" * len(getattr(binding, change))})
    second = RecoveryArchive(*archive.roots, other)
    assert second.steps() == []
    with pytest.raises(FileNotFoundError):
        second.plan(target / "another", 2, resume_step=2)
    with pytest.raises(ValueError, match="different training run"):
        validate(archive.plan(target / "another", 2), other, target / "model")
    with pytest.raises(ValueError, match="training inputs changed"):
        second.retain(published[0])
    assert not second.steps()


@pytest.mark.parametrize("change", ["bytes", "marker", "receipt", "mode", "link", "size"])
def test_corruption_blocks_step_selection(training, archive, change):
    binding, plan, folder, published, target = training
    publish(plan, 2, binding, {})
    archive.retain(published[0])
    point = archive.select(2)
    receipt = next(archive.roots[1].rglob("step.json"))
    if change == "bytes":
        (point.directory / "optimizer.pt").write_bytes(b"changed")
    elif change == "marker":
        (point.directory / "recovery.json").write_text("{}")
    elif change == "mode":
        archive.roots[1].chmod(0o755)
    elif change == "link":
        receipt.symlink_to(receipt.rename(target / "moved"))
    else:
        data = json.loads(receipt.read_bytes())
        data.update({"bytes": 1} if change == "size" else {"run_id": "3" * 32})
        receipt.write_text(json.dumps(data))
    with pytest.raises((ValueError, OSError)):
        archive.plan(target / "new", 2, resume_step=2)


def test_archive_rejects_unsafe_inputs(training, archive):
    from faraday_compute.recovery_archive import RecoveryArchive

    binding, plan, folder, published, target = training
    a, b = archive.roots
    for left, right in [(a, a), (a, a / "receipts"), (b / "files", b)]:
        with pytest.raises(ValueError, match="separate"):
            RecoveryArchive(left, right, binding)
    with pytest.raises(ValueError, match="SFT"):
        RecoveryArchive(a, b, binding.model_copy(update={"method": "dpo"}))
    link = target / "alias"
    link.symlink_to(a)
    with pytest.raises(ValueError):
        RecoveryArchive(link, b, binding)
    for invalid in [True, 0, -1, 2.0, "2", 10]:
        with pytest.raises(ValueError, match="Invalid saved"):
            archive.select(invalid)
    for root in [a, b]:
        with pytest.raises(ValueError, match="outside"):
            validate(archive.plan(root / "attempt", 2), binding, target / "export")
        with pytest.raises(ValueError, match="outside"):
            validate(archive.plan(target / "new", 2), binding, root / "export")
    with pytest.raises(ValueError, match="Mount"):
        RecoveryArchive(a / "missing" / "steps", b, binding).plan(target / "next", 2)
    public = target / "public"
    public.mkdir()
    public.chmod(0o755)
    with pytest.raises(ValueError, match="private"):
        RecoveryArchive(public, b, binding).plan(target / "next", 2)
    publish(plan, 2, binding, {})
    with pytest.raises(ValueError, match="separate"):
        RecoveryArchive(folder / "retained", b, binding).retain(published[0])
    (folder / "optimizer.pt").write_bytes(b"changed")
    with pytest.raises(ValueError, match="training inputs changed"):
        archive.retain(published[0])
    assert not archive.steps()
