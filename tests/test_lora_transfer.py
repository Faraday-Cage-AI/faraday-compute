"""Bounded PEFT compatibility and destination-side publication tests."""

import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from faraday_compute.cli import app
from faraday_compute.lora_import import import_adapter
from faraday_compute.lora_layout import FILES, check_layout
from faraday_compute.lora_transfer import Checkpoint
from faraday_compute.model_snapshot import inspect_model, regular_digest
from faraday_compute.source_data import encode

LAYER = "model.layers.0.self_attn.q_proj"
KEY = f"base_model.model.{LAYER}.lora_"


def tensors(path, arrays):
    data = bytearray()
    header = {"__metadata__": {"format": "pt"}}
    for name, (rows, cols) in arrays.items():
        start = len(data)
        data.extend(bytes(rows * cols * 4))
        header[name] = {"dtype": "F32", "data_offsets": [start, len(data)], "shape": [rows, cols]}
    raw = encode(header)
    raw += b" " * (-len(raw) % 8)
    path.write_bytes(len(raw).to_bytes(8, "little") + raw + data)


def layout(base, adapter, **options):
    base.mkdir(parents=True)
    adapter.mkdir(exist_ok=True)
    (base / "config.json").write_bytes(encode({"model_type": "qwen3"}))
    for name in ("tokenizer.json", "tokenizer_config.json"):
        (base / name).write_text("{}")
    tensors(base / "model.safetensors", {LAYER + ".weight": (8, 12)})
    config = dict(
        target_modules=["q_proj"], r=16, lora_alpha=32, peft_type="LORA", task_type="CAUSAL_LM"
    )
    (adapter / FILES[0]).write_bytes(encode(config | options))
    tensors(adapter / FILES[1], {KEY + "A.weight": (16, 12), KEY + "B.weight": (8, 16)})


def identity(base, adapter):
    files = {}
    for name in FILES:
        digest, size = regular_digest(adapter / name)
        files[name] = dict(sha256=digest, bytes=size)
    return Checkpoint(base_sha256=inspect_model(base)["sha256"], files=files)


@pytest.fixture
def sample(tmp_path):
    base, adapter, root = (tmp_path / f for f in ("base", "source", "destination"))
    layout(base, adapter)
    root.mkdir(mode=0o700)
    return adapter, base, root, identity(base, adapter).digest


def test_two_phase_import_and_replay(sample):
    import json

    source, base, root, digest = sample
    args = [
        "managed",
        "import-adapter",
        "--source",
        str(source),
        "--base",
        str(base),
        "--into",
        str(root),
        "--checkpoint-sha256",
        digest,
    ]
    runner = CliRunner()
    preview = runner.invoke(app, args)
    assert preview.exit_code == 0, preview.output
    result = json.loads(preview.output)
    assert result["state"] == "preview" and result["rank"] == 16 and result["layers"] == 1
    assert result["starts_compute"] is False and not list(root.iterdir())
    wrong = runner.invoke(app, args + ["--approve", "0" * 64])
    assert wrong.exit_code == 1 and not list(root.iterdir())
    approved = args + ["--approve", result["approval_digest"]]
    installed = runner.invoke(app, approved)
    assert installed.exit_code == 0, installed.output
    assert json.loads(installed.output)["state"] == "imported"
    dest = root / digest
    assert Path(result["destination"]) == dest
    assert {p.name for p in dest.iterdir()} == set(FILES)
    assert identity(base, dest).digest == digest
    assert json.loads(runner.invoke(app, approved).output)["state"] == "verified"
    (dest / FILES[0]).write_bytes(b"changed")
    assert runner.invoke(app, approved).exit_code == 1
    assert (dest / FILES[0]).read_bytes() == b"changed"


def test_import_is_bound_to_destination_base_and_both_files(sample, tmp_path):
    src, base, root, digest = sample
    token = import_adapter(*sample)["approval_digest"]
    other = tmp_path / "other"
    other.mkdir(mode=0o700)
    with pytest.raises(ValueError, match="preview|Preview"):
        import_adapter(src, base, other, digest, token)
    assert not list(other.iterdir())
    basefile = base / "tokenizer.json"
    basefile.write_bytes(b"[]")
    with pytest.raises(ValueError, match="differs"):
        import_adapter(*sample, token)
    basefile.write_bytes(b"{}")
    (src / FILES[1]).write_bytes(b"changed")
    with pytest.raises(ValueError, match="differs"):
        import_adapter(*sample, token)
    assert not list(root.iterdir())


@pytest.mark.parametrize("name", ["adapter_model.bin", "README.md", "optimizer.pt", "data.jsonl"])
def test_unreviewed_files_are_never_installed(sample, name):
    src, _, root, _ = sample
    (src / name).write_bytes(b"unrelated")
    with pytest.raises(ValueError, match="only"):
        import_adapter(*sample)
    assert not list(root.iterdir())


@pytest.mark.parametrize(
    "config",
    [
        dict(base_model_name_or_path="/private/path"),
        dict(task_type="SEQ_CLS"),
        dict(auto_mapping={"parent_library": "example"}),
        dict(megatron_core="other"),
        dict(target_modules=["k_proj"]),
        dict(target_modules=".*"),
        dict(use_dora=True),
        dict(r=4, lora_alpha=8),
        dict(fan_in_fan_out=True),
        dict(modules_to_save=["lm_head"]),
    ],
)
def test_incompatible_configs_fail_before_copy(tmp_path, config):
    base, adapter = tmp_path / "base", tmp_path / "adapter"
    layout(base, adapter, **config)
    with pytest.raises(ValueError, match="PEFT"):
        check_layout(base, adapter, identity(base, adapter))


@pytest.mark.parametrize(
    "bad",
    ["wrong_inner", "missing", "bad_input", "extra", "truncated", "offset", "header", "duplicate"],
)
def test_invalid_weights_even_when_digests_match(sample, bad):
    src, base, root, _ = sample
    a, b = KEY + "A.weight", KEY + "B.weight"
    file = src / FILES[1]
    if bad == "missing":
        tensors(file, {a: (16, 12)})
    elif bad == "wrong_inner":
        tensors(file, {a: (16, 12), b: (8, 17)})
    elif bad == "bad_input":
        tensors(file, {a: (16, 11), b: (8, 16)})
    elif bad == "extra":
        tensors(file, {a: (16, 12), b: (8, 16), "other": (1, 1)})
    elif bad == "truncated":
        file.write_bytes(file.read_bytes()[:-1])
    elif bad == "offset":
        file.write_bytes(file.read_bytes().replace(b"[0,", b"[1,"))
    elif bad == "header":
        file.write_bytes((2**63).to_bytes(8, "little"))
    else:
        data = file.read_bytes()
        file.write_bytes(data.replace(b"lora_B", b"lora_A"))
    with pytest.raises(ValueError, match="PEFT"):
        import_adapter(src, base, root, identity(base, src).digest)
    assert not list(root.iterdir())


def test_private_destination_only_and_no_linked_files(sample, tmp_path):
    src, base, root, digest = sample
    root.chmod(0o755)
    with pytest.raises(ValueError, match="private"):
        import_adapter(*sample)
    root.chmod(0o700)
    file = src / FILES[0]
    file.rename(tmp_path / "config")
    file.symlink_to(tmp_path / "config")
    with pytest.raises(ValueError, match="symbolic"):
        import_adapter(*sample)
    file.unlink()
    os.link(tmp_path / "config", file)
    with pytest.raises(ValueError, match="regular"):
        import_adapter(*sample)
    assert not list(root.iterdir())


def test_partial_copy_never_publishes(sample, monkeypatch):
    from faraday_compute import lora_import

    token = import_adapter(*sample)["approval_digest"]
    old = lora_import._pair

    def change(folder, base, expected):
        if folder != sample[0]:
            (folder / FILES[0]).write_bytes(b"changed")
        return old(folder, base, expected)

    monkeypatch.setattr(lora_import, "_pair", change)
    with pytest.raises(ValueError, match="differs"):
        import_adapter(*sample, token)
    assert not list(sample[2].iterdir())


def test_shards_must_match_the_index_and_cover_all_targeted_modules(sample):
    src, base, _, _ = sample
    first = base / "model-00001-of-00002.safetensors"
    second = base / "model-00002-of-00002.safetensors"
    (base / "model.safetensors").rename(first)
    tensors(second, {"k_proj.weight": (2, 4)})
    index = base / "model.safetensors.index.json"
    mapping = {LAYER + ".weight": first.name, "k_proj.weight": second.name}
    index.write_bytes(encode({"weight_map": mapping}))
    assert check_layout(base, src, identity(base, src)) == (16, 1)
    index.write_bytes(
        encode({"weight_map": {LAYER + ".weight": second.name, "k_proj.weight": first.name}})
    )
    with pytest.raises(ValueError, match="PEFT"):
        check_layout(base, src, identity(base, src))
    tensors(second, {"another.q_proj.weight": (8, 12)})
    index.write_bytes(
        encode(
            {"weight_map": {LAYER + ".weight": first.name, "another.q_proj.weight": second.name}}
        )
    )
    with pytest.raises(ValueError, match="PEFT"):
        check_layout(base, src, identity(base, src))


def test_conv1d_layout_uses_the_base_orientation(tmp_path):
    base, src = tmp_path / "base", tmp_path / "src"
    layout(base, src, fan_in_fan_out=True)
    (base / "config.json").write_bytes(encode({"model_type": "gpt2"}))
    tensors(base / "model.safetensors", {LAYER + ".weight": (12, 8)})
    assert check_layout(base, src, identity(base, src), rank=16) == (16, 1)
    with pytest.raises(ValueError, match="PEFT"):
        check_layout(base, src, identity(base, src), rank=4)


@pytest.mark.parametrize(
    "path",
    [
        "/opt/ml/input/data/model/",
        "/opt/ml/input/data/model/../model",
        "/opt/ml/input/data/model-copy",
        "vendor/model",
        "/private/worker/model",
        "/model",
        "",
    ],
)
def test_historical_import_does_not_interpret_other_base_references(tmp_path, path):
    base, src, dest = tmp_path / "base", tmp_path / "src", tmp_path / "into"
    layout(base, src, base_model_name_or_path=path)
    dest.mkdir(mode=0o700)
    with pytest.raises(ValueError, match="PEFT"):
        import_adapter(src, base, dest, identity(base, src).digest)
    assert not list(dest.iterdir())


def test_legacy_mount_is_opt_in_and_does_not_change_identity_or_layout_checks(tmp_path):
    base, src, dest = tmp_path / "base", tmp_path / "src", tmp_path / "into"
    layout(base, src, base_model_name_or_path="/opt/ml/input/data/model")
    pair = identity(base, src)
    with pytest.raises(ValueError, match="PEFT"):
        check_layout(base, src, pair)
    assert check_layout(base, src, pair, allow_sagemaker_mount=True) == (16, 1)
    with pytest.raises(ValueError, match="PEFT"):
        check_layout(base, src, pair, rank=8, allow_sagemaker_mount=True)
    dest.mkdir(mode=0o700)
    (base / "tokenizer.json").write_text('{"different":true}')
    with pytest.raises(ValueError, match="digest|checkpoint"):
        import_adapter(src, base, dest, pair.digest)
    tensors(base / "model.safetensors", {LAYER + ".weight": (8, 13)})
    with pytest.raises(ValueError, match="PEFT"):
        import_adapter(src, base, dest, identity(base, src).digest)
    assert not list(dest.iterdir())
