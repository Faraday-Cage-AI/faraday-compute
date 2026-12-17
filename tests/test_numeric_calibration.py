import json
from time import monotonic, sleep
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_inference_study import URL, receipt
from test_inference_study import study as study

from faraday_compute.api import create_app
from faraday_compute.efficiency import runs
from faraday_compute.efficiency.numeric import features, record_key
from faraday_compute.efficiency.study import NumericSpec, calibration_data, digest, load_study


@pytest.mark.parametrize(
    "record",
    [
        "A 2 | A 4",
        "A 2 | B 5 | bad",
        '{"A":2,"A":3}',
        '{"A":true}',
        '{"A":5.0}',
        "A 99999999999999999999",
        "C 3",
        "A 7.8",
        "A 1 \\n appended",
    ],
)
def test_numeric_schema_is_explicit(record):
    with pytest.raises(ValueError):
        features(record, ["A"])


def test_quantities_are_in_the_requested_order():
    assert record_key("A -0 | B 3") == record_key('{"B":3,"A":0}')
    assert features("q\nA -1 | B 0 | Status wait", ["B", "A"]) == [0, -1]
    assert features('q\n{"y":40,"x":-2}', ["x", "y"]) == [-2, 40]
    with pytest.raises(ValueError):
        NumericSpec(fields=["A", "A"], labels=["low", "high"], sha256="a" * 64)


def install(folder):
    prompts = folder / "prompts.jsonl"
    prompts.write_text('{"id":"x","input":"A 5 | B 1"}\n{"id":"y","input":"A 5 | B 22"}\n')
    train = folder / "calibration.jsonl"
    rows = [
        dict(id=f"fit{i}", input=f"A {i} | B 8", expected="ship" if i >= 8 else "hold")
        for i in range(16)
    ]
    config = json.loads((folder / "study.json").read_text())
    config["prompts_sha256"] = digest(prompts)

    def write():
        train.write_text("".join(json.dumps(x) + "\n" for x in rows))
        config["numeric"] = dict(sha256=digest(train), fields=["A", "B"], labels=["hold", "ship"])
        runs.save(folder / "study.json", config)

    write()
    return rows, write


def test_no_reordered_or_relabelled_holdout_in_training(study):
    folder, settings = study
    rows, write = install(folder)
    config, _ = load_study(folder, settings.tenant)
    assert calibration_data(folder, config) == rows
    rows[0]["input"] = 'other instruction\n{"B":1, "A":5}'
    write()
    with pytest.raises(ValueError, match="changed"):
        calibration_data(folder, config)
    config, _ = load_study(folder, settings.tenant)
    with pytest.raises(ValueError, match="overlapping"):
        calibration_data(folder, config)
    rows[0].update(id="y", input="A 8 | B 0")
    write()
    with pytest.raises(ValueError, match="overlapping"):
        calibration_data(folder, load_study(folder, settings.tenant)[0])


def test_operator_requires_explicit_calibration_and_paired_measurements(study, monkeypatch):
    folder, settings = study
    complete = False

    def worker(folder, tenant, job, bits, fd):
        raw = receipt()
        records = [raw]
        if complete:
            tuned = receipt()
            tuned.update(calibrated=True, fit_s=5, fit_examples=16)
            tuned["result"]["answers"][1]["output"] = "hold"
            records.append(tuned)
        (job / "receipts.jsonl").write_text("".join(json.dumps(x) + "\n" for x in records))

    monkeypatch.setattr(runs, "work", worker)
    with TestClient(create_app(settings)) as api:
        api.headers["Authorization"] = "Bearer " + settings.token
        snapshot = api.get(URL).json()
        assert not snapshot["can_calibrate"]
        payload = dict(
            id=str(uuid4()),
            study=snapshot["study"],
            model="test",
            repeats=1,
            approved=True,
            calibrate=True,
            variants=[dict(width=4, bits=16, mode="prefix")],
        )
        assert api.post(URL, json=payload).status_code == 409
        install(folder)
        snapshot = api.get(URL).json()
        assert snapshot["can_calibrate"] and "fit0" not in json.dumps(snapshot)
        assert api.post(URL, json=payload).status_code == 409
        for complete in (False, True):
            data = {**payload, "study": snapshot["study"], "id": str(uuid4())}
            assert api.post(URL, json=data).status_code == 202
            deadline = monotonic() + 5
            while monotonic() < deadline:
                run = api.get(URL, params={"run_id": data["id"]}).json()["runs"][0]
                if run["state"] != "running":
                    break
                sleep(0.02)
            assert run["expected"] == 2
            assert run["state"] == ("completed" if complete else "partial")
        baseline, tuned = run["rows"]
        assert baseline["false_ship"] == 1
        assert tuned["false_ship"] == 0 and tuned["fit_usd"] == pytest.approx(0.005)
        assert tuned["calibrated"] and tuned["fit_examples"] == 16
        assert tuned["warm_usd"] == baseline["warm_usd"]


def test_category_coverage_precedes_worker_and_never_uses_test_labels(study):
    from faraday_compute.efficiency import distill

    folder, settings = study
    install(folder)
    manifest = folder / "study.json"
    cfg = json.loads(manifest.read_bytes())
    cfg["numeric"]["category"] = "Grade"
    cfg["numeric"]["learn_cutoffs"] = True

    def write(name, records):
        path = folder / (name + ".jsonl")
        path.write_text("".join(json.dumps(r) + "\n" for r in records))
        return digest(path)

    def load():
        runs.save(manifest, cfg)
        return load_study(folder, settings.tenant)[0]

    rows = [
        dict(id=f"fit{i}", input=f"A {i} | B 8 | Grade {v}", expected="ship" if i >= 8 else "hold")
        for i, v in enumerate(["ok", "skip"] * 8)
    ]
    cfg["numeric"]["sha256"] = write("calibration", rows)
    held = [
        dict(id="x", input="A 3 | B 7 | Grade ok"),
        dict(id="y", input="A 7 | B 3 | Grade skip"),
    ]
    cfg["prompts_sha256"] = write("prompts", held)
    assert calibration_data(folder, load()) == rows
    with TestClient(create_app(settings)) as api:
        api.headers["Authorization"] = "Bearer " + settings.token
        info = api.get(URL).json()
        assert info["category_calibration"] is True
        assert info["learn_cutoffs"] is True
        assert "Grade" not in json.dumps(info)
    extras = [dict(id=f"t{i}", input=f"A {i} | B 77 | Grade new") for i in range(16)]
    cfg["transfer"] = dict(sha256=write("transfer", extras))
    with pytest.raises(ValueError, match="transfer columns"):
        load()
    cfg["transfer"]["categories"] = ["Grade"]
    with pytest.raises(ValueError, match="Unknown calibration category"):
        distill.dataset(folder, load(), rows)
    held[0]["input"] = "A 3 | B 7 | Grade new"
    cfg["prompts_sha256"] = write("prompts", held)
    with pytest.raises(ValueError, match="Unknown calibration category"):
        calibration_data(folder, load())


def test_reject_ambiguous_or_sparse_category():
    from faraday_compute.efficiency.numeric import categories

    with pytest.raises(ValueError, match="distinct"):
        NumericSpec(category="A", fields=["A"], labels=["low", "high"], sha256="b" * 64)
    for bad in ('{"QA":2}', "A 3", "QA " + "A" * 65, '{"QA":" "}'):
        with pytest.raises(ValueError, match="short category"):
            categories([{"input": bad}], [], "QA")
    for symbols in (["ok"], list("abcdefghijklm"), ["ok", "skip", "ok"]):
        with pytest.raises(ValueError, match="categories"):
            categories([{"input": "QA " + s} for s in symbols] * 7, [], "QA")


def test_learned_integer_cutoffs_keep_ties_and_require_coverage():
    np = pytest.importorskip("numpy")
    from faraday_compute.efficiency.numeric import learned_partition

    y = np.array([0] * 4 + [1] * 4)
    # Both values exceed 32-bit precision. Fractional cutoffs would risk rounding.
    x = np.array([9999999998] * 4 + [9999999999] * 4, dtype=np.int64)[:, None]
    assert learned_partition(x, y) == ((1,), (9999999999,))
    assert learned_partition(-x, y) == ((1,), (-9999999998,))
    assert learned_partition(np.array([-70] * 4 + [100] * 4)[:, None], y) == ((1,), (0,))
    x[3] = x[4]
    with pytest.raises(ValueError, match="both sides"):
        learned_partition(x, y)
    with pytest.raises(ValueError, match="both sides"):
        learned_partition(np.arange(16)[:, None], np.tile(y, 2), np.array([0] * 9 + [1] * 7))
    with pytest.raises(ValueError):
        NumericSpec(sha256="a" * 64, fields=["A"], labels=["no", "yes"], learn_cutoffs=1)
