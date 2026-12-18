"""No provider account or model downloads required."""

import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest


@pytest.fixture
def qualification(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from deploy.qualification import gpu, verify

    return gpu, verify


def test_independent_orders(qualification):
    gpu, _ = qualification
    splits = gpu.split()
    assert splits == gpu.split()
    assert list(map(len, splits)) == [256, 48, 96, 8]
    ids = set()
    for rows in splits:
        assert sum(row["answer"] == "ship" for row in rows) == len(rows) // 2
        for row in rows:
            fields = dict(x.split() for x in row["prompt"].splitlines()[-1].split(" | "))
            available = int(fields["Stock"]) - int(fields["Reserved"])
            ship = fields["QA"] in "AB" and available >= int(fields["Order"])
            assert row["answer"] == ("ship" if ship else "hold")
            assert row["id"] not in ids
            ids.add(row["id"])


def archive(files):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as tar:
        for name, raw in files.items():
            item = tarfile.TarInfo(name)
            item.size = len(raw)
            tar.addfile(item, io.BytesIO(raw))
    return output.getvalue()


@pytest.fixture
def files(qualification):
    gpu, verify = qualification
    train, dev, test, _ = gpu.split()
    rows = [
        dict(id=q["id"], answer="hold", ms=i + 1, input_tokens=55, output_tokens=2)
        for i, q in enumerate(test)
    ]
    measured = dict(gpu.score(test, rows), seconds=5, concurrency=1)
    sample = b"fixture"
    config = json.dumps(dict(verify.ADAPTER, target_modules=["q_proj", "v_proj"])).encode()
    report = dict(
        protocol="raw",
        config_sha256=hashlib.sha256(config).hexdigest(),
        gpu="NVIDIA fixture",
        cuda="test",
        model=gpu.MODEL,
        revision=gpu.REVISION,
        worker_sha256=gpu.sha(Path(gpu.__file__)),
        base_sha=gpu.BASE_SHA,
        seed=gpu.SEEDS["raw"],
        rank=gpu.RANK,
        train_rows=len(train),
        dev_rows=len(dev),
        test_rows=len(test),
        training_sha=gpu.digest(train),
        test_sha=gpu.digest(test),
        steps=128,
        trainable=1,
        load_s=1,
        train_and_validate_s=2,
        save_and_reload_s=1,
        worker_s=15,
        base=measured,
        lora=measured,
        adapter_sha256=hashlib.sha256(sample).hexdigest(),
        history=[dict(epoch=i + 1, correct=20 + i, false_ship=2, loss=1) for i in range(4)],
        epoch=4,
    )
    return {
        verify.CONFIG: config,
        verify.WEIGHTS: sample,
        "result.json": json.dumps(report).encode(),
        "base.json": json.dumps(rows).encode(),
        "lora.json": json.dumps(rows).encode(),
    }


def test_recompute_results_and_check_input_identity(files, qualification):
    _, verify = qualification
    result = verify.verify(archive(files))
    assert result["lora"]["correct"] == 48
    assert result["base"]["p50_ms"] == 48
    assert result["base"]["p95_ms"] == 92
    for key, value in [
        ("worker_s", 10),
        ("epoch", 1),
        ("base_sha", "wrong"),
        ("steps", 0),
        ("save_and_reload_s", 0),
    ]:
        changed = json.dumps({**result, key: value}).encode()
        with pytest.raises(ValueError):
            verify.verify(archive({**files, "result.json": changed}))


def test_rejects_corrupt_predictions(files, qualification):
    _, verify = qualification
    for key, value in [
        ("ms", float("nan")),
        ("id", "wrong"),
        ("output_tokens", 0),
        ("answer", "ship"),
    ]:
        rows = json.loads(files["lora.json"])
        rows[0][key] = value
        with pytest.raises(ValueError):
            verify.verify(archive({**files, "lora.json": json.dumps(rows).encode()}))


def test_rejects_unknown_files_and_changed_weights(files, qualification):
    _, verify = qualification
    for name in ("../result.json", "adapter/model.pkl", verify.WEIGHTS):
        with pytest.raises(ValueError):
            verify.verify(archive({**files, name: b"other"}))


def test_declared_adapter_and_input_files(qualification, files, tmp_path, monkeypatch):
    gpu, verify = qualification
    config = json.loads(files[verify.CONFIG])
    config["lora_alpha"] = 32
    files[verify.CONFIG] = json.dumps(config).encode()
    result = json.loads(files["result.json"])
    result["config_sha256"] = hashlib.sha256(files[verify.CONFIG]).hexdigest()
    files["result.json"] = json.dumps(result).encode()
    with pytest.raises(ValueError, match="adapter"):
        verify.verify(archive(files))
    monkeypatch.setattr(gpu, "BASE_SHA", gpu.digest({}))
    assert gpu.base_identity(tmp_path) == gpu.BASE_SHA
    (tmp_path / "chat_template.jinja").write_text("different")
    with pytest.raises(ValueError, match="model contents"):
        gpu.base_identity(tmp_path)


def test_balance_is_independent_of_release_label(qualification):
    gpu, _ = qualification
    raw = {q["id"] for group in gpu.split() for q in group}
    for group in gpu.split("balance"):
        for row in group:
            assert row["id"] not in raw
            fields = dict(x.split() for x in row["prompt"].splitlines()[-1].split(" | "))
            assert int(fields["Balance"]) == (
                int(fields["Stock"]) - int(fields["Reserved"]) - int(fields["Order"])
            )
            release = fields["QA"] != "C" and int(fields["Balance"]) >= 0
            assert row["answer"] == ("ship" if release else "hold")
