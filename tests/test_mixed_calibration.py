import json
from time import monotonic, sleep
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_inference_study import URL, receipt
from test_inference_study import study as study

from faraday_compute.api import create_app
from faraday_compute.efficiency import runs
from faraday_compute.efficiency.numeric import Calibration, MixedCalibration
from faraday_compute.efficiency.study import Study, calibration_data, digest, labels, load_study


def install(folder):
    config = json.loads((folder / "study.json").read_text())
    data = [
        dict(id="x", input="Stock 42", task="release"),
        dict(id="y", input="Cost 20", task="quote"),
    ]
    questions = folder / "prompts.jsonl"
    questions.write_text("".join(json.dumps(row) + "\n" for row in data))
    answers = folder / "answers.jsonl"
    answers.write_text('{"id":"y","expected":"no"}\n{"id":"x","expected":"ship"}\n')
    tasks = {}
    for name, field, pair in [
        ("release", "Stock", ["ship", "hold"]),
        ("quote", "Cost", ["no", "yes"]),
    ]:
        path = folder / f"calibration-{name}.jsonl"
        rows = [
            dict(id=f"{name}-{i}", input=f"{field} {i}", expected=pair[i // 8]) for i in range(16)
        ]
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        tasks[name] = dict(fields=[field], labels=pair, single_token=True, sha256=digest(path))
    config.update(
        tasks=tasks, prompts_sha256=digest(questions), answers_sha256=digest(answers), max_tokens=1
    )
    runs.save(folder / "study.json", config)
    return config


def test_mixed_split_pinning_and_contract(study):
    folder, settings = study
    cfg = install(folder)
    spec, _ = load_study(folder, settings.tenant)
    assert len(calibration_data(folder, spec)) == 32
    assert labels(folder, spec) == ["ship", "no"]
    first = cfg["tasks"]["release"]
    for override in (
        dict(max_tokens=2),
        dict(numeric=first),
        dict(tasks={"../bad": first, "ok": first}),
        dict(tasks={"x": first, "y": dict(first, single_token=False)}),
        dict(tasks={"x": first}),
    ):
        with pytest.raises(ValueError):
            Study(**{**cfg, **override})
    path = folder / "calibration-quote.jsonl"
    path.write_text(path.read_text().replace("quote-1", "release-1"))
    with pytest.raises(ValueError, match="changed"):
        calibration_data(folder, spec)
    spec.tasks["quote"].sha256 = digest(path)
    with pytest.raises(ValueError, match="overlapping"):
        calibration_data(folder, spec)
    questions = folder / "prompts.jsonl"
    original = questions.read_text()
    questions.write_text(original.replace("quote", "other"))
    spec.prompts_sha256 = digest(questions)
    with pytest.raises(ValueError, match="installed tasks"):
        labels(folder, spec)
    questions.write_text(original)
    spec.prompts_sha256 = digest(questions)
    answers = folder / "answers.jsonl"
    answers.write_text(answers.read_text().replace('"no"', '"hold"'))
    spec.answers_sha256 = digest(answers)
    with pytest.raises(ValueError, match="task labels"):
        labels(folder, spec)


def test_mixed_runs_expose_aggregates_and_score_the_right_task(study, monkeypatch):
    folder, settings = study
    install(folder)

    def worker(folder, tenant, job, bits, fd):
        items = []
        for fitted in (False, True):
            item = receipt()
            if fitted:
                item.update(calibrated=True, fit_s=1, fit_examples=32)
            item["result"]["answers"] = [
                dict(tokens=1, batch=0, stop=False, output=x)
                for x in ["ship", "no" if fitted else "ship"]
            ]
            items.append(item)
        (job / "receipts.jsonl").write_text("".join(json.dumps(x) + "\n" for x in items))

    monkeypatch.setattr(runs, "work", worker)
    with TestClient(create_app(settings)) as api:
        api.headers["Authorization"] = "Bearer " + settings.token
        snapshot = api.get(URL).json()
        assert snapshot["task_count"] == 2 and snapshot["single_token"]
        assert not snapshot["can_distill"] and "Cost" not in json.dumps(snapshot)
        payload = dict(
            id=str(uuid4()),
            model="test",
            study=snapshot["study"],
            repeats=1,
            approved=True,
            variants=[dict(bits=16, width=4, mode="prefix")],
        )
        assert api.post(URL, json=payload).status_code == 409
        assert api.post(URL, json=dict(payload, calibrate=True)).status_code == 202
        deadline = monotonic() + 5
        while monotonic() < deadline:
            run = api.get(URL, params={"run_id": payload["id"]}).json()["runs"][0]
            if run["state"] != "running":
                break
            sleep(0.01)
        assert run["state"] == "completed"
        raw, tuned = run["rows"]
        assert raw["worst_task_accuracy"] == 0 and tuned["worst_task_accuracy"] == 1
        assert raw["correct"] == raw["truncated"] == 1
        assert tuned["correct"] == 2 and tuned["fit_examples"] == 32
        assert "quote" not in json.dumps(run)


@pytest.mark.parametrize("backend", ["torch", "mlx"])
def test_mixed_corrections_follow_sorted_rows_without_masking(backend):
    np = pytest.importorskip("numpy")
    xp = pytest.importorskip("torch" if backend == "torch" else "mlx.core")
    vec = np.array([[1.0, 0.0], [0.0, 1.0]], dtype=np.float32)
    offsets = np.zeros(2, dtype=np.float32)
    a = Calibration(("A",), (2, 3), (1,), 5, vec, offsets)
    b = Calibration(("B",), (1, 4), (1,), 1, vec, offsets)
    adjust = MixedCalibration({"a": a, "b": b}, ("a", "a", "b")).bind(["A 5", "A 2", "B 0"])
    scores = xp.ones((2, 6), dtype=xp.bfloat16)
    h = xp.ones((2, 2), dtype=xp.bfloat16)
    h[:, 0] = 2
    h[:, 1] = 4
    actual = adjust(h, scores, [2, 0])
    assert actual.tolist() == [[1, 0, 1, 1, 2, 1], [1, 1, -1, 3, 1, 1]]
